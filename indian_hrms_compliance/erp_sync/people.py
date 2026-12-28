# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who somebody of the ERP is here. Only pairs that were confirmed on the ERP Company Link count: a person can
have an Employee record in several companies, and two people can have one name."""

import frappe
from frappe import _
from frappe.utils import cint, cstr


def employee_here(link, erp_employee) -> str:
	found = next((row.employee for row in link.employees if row.erp_employee == cstr(erp_employee)), None)
	if not found:
		frappe.throw(
			_("The employee {0} of the ERP is not matched with one in the HRMS. HR adds the pair in the ERP Company Link of {1}.").format(
				cstr(erp_employee)[:140], link.company
			)
		)
	return found


def employee_there(link, employee) -> str:
	found = next((row.erp_employee for row in link.employees if row.employee == employee), None)
	if not found:
		frappe.throw(
			_("{0} is not matched with an employee of the ERP. Add the pair in the ERP Company Link of {1}.").format(
				employee, link.company
			)
		)
	return found


def check_pairs(link, known: list):
	"""validate of the link: each record once on both sides, ours of this company, theirs one the ERP named."""
	names = {row["name"]: row.get("employee_name") for row in known}
	here, there = set(), set()
	for row in link.employees:
		person = frappe.db.get_value("Employee", row.employee, ["company", "employee_name"], as_dict=True)
		if not person or person.company != link.company:
			frappe.throw(_("Row {0}: {1} does not work for {2}.").format(row.idx, row.employee, link.company))
		if row.erp_employee not in names:
			frappe.throw(_("Row {0}: the ERP has no active employee {1}.").format(row.idx, row.erp_employee))
		if row.employee in here or row.erp_employee in there:
			frappe.throw(_("Row {0}: {1} is matched twice.").format(row.idx, person.employee_name))
		here.add(row.employee)
		there.add(row.erp_employee)
		row.employee_name, row.erp_employee_name = person.employee_name, names[row.erp_employee]


def likely_pairs(link, known: list) -> list:
	"""Pairs with the same number, or the same name where nobody else has it. For somebody to look over."""
	filters = {"company": link.company, "status": "Active"}
	ours = frappe.get_all("Employee", filters, ["name", "employee_name"], order_by="name")
	taken = {row.employee for row in link.employees} | {row.erp_employee for row in link.employees}
	theirs = {row["name"]: row for row in known if row["name"] not in taken}

	def plain(name):
		return " ".join(cstr(name).lower().split())

	def once(rows):
		count = {}
		for row in rows:
			count.setdefault(plain(row["employee_name"]), []).append(row["name"])
		return {name: some[0] for name, some in count.items() if name and len(some) == 1}

	by_name, own_names, pairs, used = once(theirs.values()), once(ours), [], set()
	for person in ours:
		if person.name in taken:
			continue
		name = plain(person.employee_name)
		same_number = person.name if person.name in theirs and plain(theirs[person.name]["employee_name"]) == name else None
		found = same_number or (by_name.get(name) if own_names.get(name) == person.name else None)
		if found and found not in used:
			used.add(found)
			pairs.append(
				{
					"employee": person.name,
					"employee_name": person.employee_name,
					"erp_employee": found,
					"erp_employee_name": theirs[found]["employee_name"],
				}
			)
	return pairs


def is_virtual(employee) -> bool:
	return frappe.get_meta("Employee").has_field("is_virtual_employee") and bool(
		cint(frappe.db.get_value("Employee", employee, "is_virtual_employee"))
	)
