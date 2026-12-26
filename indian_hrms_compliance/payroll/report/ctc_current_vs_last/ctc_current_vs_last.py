# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Everybody's yearly CTC today next to what it was before the last change.

The figures are the CTC kept on the submitted Salary Structure Assignments. An assignment
that left the CTC as it was (a new tax slab, another cost centre) is no change of pay: the
report looks past it to the last one with another CTC.
"""

import frappe
from frappe import _
from frappe.utils import flt, getdate, today

from indian_hrms_compliance.hr.employee_access import within_companies

SAME = 1  # a rupee a year is rounding


@within_companies
def execute(filters=None):
	filters = frappe._dict(filters or {})
	return get_columns(), get_data(filters)


def get_columns():
	def column(label, fieldname, fieldtype, width, options=None):
		return {
			"label": label,
			"fieldname": fieldname,
			"fieldtype": fieldtype,
			"width": width,
			"options": options,
		}

	return [
		column(_("Employee"), "employee", "Link", 120, "Employee"),
		column(_("Employee Name"), "employee_name", "Data", 170),
		column(_("Department"), "department", "Link", 150, "Department"),
		column(_("Designation"), "designation", "Link", 150, "Designation"),
		column(_("Last Yearly CTC"), "last_ctc", "Currency", 150, "currency"),
		column(_("Current Yearly CTC"), "current_ctc", "Currency", 170, "currency"),
		column(_("Change"), "change", "Currency", 120, "currency"),
		column(_("Change %"), "change_percent", "Percent", 95),
		column(_("Changed On"), "changed_on", "Date", 110),
		column(_("Last CTC From"), "last_from", "Date", 120),
		column(_("Current Salary"), "current_assignment", "Link", 170, "Salary Structure Assignment"),
		column(_("Last Salary"), "last_assignment", "Link", 170, "Salary Structure Assignment"),
	]


def get_data(filters):
	conditions = {"docstatus": 1, "from_date": ("<=", getdate(filters.get("as_on") or today()))}
	for field in ("company", "employee"):
		if filters.get(field):
			conditions[field] = filters[field]
	history = {}
	# get_list: whoever is limited to certain companies or people sees the pay of those only
	for row in frappe.get_list(
		"Salary Structure Assignment",
		filters=conditions,
		fields=["name", "employee", "company", "from_date", "ctc", "currency"],
		order_by="from_date desc, creation desc",
		limit_page_length=0,
	):
		history.setdefault(row.employee, []).append(row)
	if not history:
		return []

	people = {"name": ("in", list(history)), "status": "Active"}
	if filters.get("department"):
		people["department"] = filters.department
	data = [
		_compare(person, history[person.name])
		for person in frappe.get_all(
			"Employee",
			filters=people,
			fields=["name", "employee_name", "department", "designation"],
			order_by="employee_name",
		)
	]
	if filters.get("only_changed"):
		data = [row for row in data if row["last_assignment"]]
	return data


def _compare(person, assignments):
	current = assignments[0]
	since, last = current, None
	for row in assignments[1:]:
		if not flt(row.ctc):
			continue  # never worked out: nothing to compare with
		if abs(flt(row.ctc) - flt(current.ctc)) > SAME:
			last = row
			break
		since = row
	change = flt(current.ctc) - flt(last.ctc) if last else None
	return {
		"employee": person.name,
		"employee_name": person.employee_name,
		"department": person.department,
		"designation": person.designation,
		"company": current.company,
		"currency": current.currency,
		"current_ctc": flt(current.ctc),
		"current_assignment": current.name,
		"last_ctc": flt(last.ctc) if last else None,
		"last_assignment": last.name if last else None,
		"last_from": last.from_date if last else None,
		"changed_on": since.from_date if last else None,
		"change": change,
		"change_percent": flt(change * 100 / last.ctc, 2) if last and flt(last.ctc) else None,
	}
