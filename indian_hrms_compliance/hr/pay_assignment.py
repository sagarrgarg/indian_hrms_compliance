# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Every employee but a virtual record is paid through a salary structure assignment
on an active salary structure.

- Create Employee makes the assignment in the same step as the employee (employee_setup).
- An assignment on a structure that is not submitted and active is refused.
- A structure stays active while it is the current assignment of an active employee.
- The Command Centre lists, in red, active employees without such an assignment (people
  added directly by a System Manager, moved by an Employee Transfer, or from before).

The current assignment of an employee is the submitted one with the latest From Date on
or before the day; a joiner whose pay starts later has the first one to come.
"""

import frappe
from frappe import _
from frappe.utils import getdate, today

ACTIVE = "Yes"


def structure_usable(structure: str | None) -> bool:
	if not structure:
		return False
	row = frappe.db.get_value("Salary Structure", structure, ["docstatus", "is_active"], as_dict=True)
	return bool(row and row.docstatus == 1 and row.is_active == ACTIVE)


def check_structure_usable(structure: str | None):
	if not structure_usable(structure):
		frappe.throw(
			_("Salary Structure {0} is not active. Pick a submitted, active salary structure.").format(
				frappe.bold(structure or "")
			),
			title=_("Inactive Salary Structure"),
		)


def refuse_inactive_structure(doc, method=None):
	"""Salary Structure Assignment validate: only an active structure can be assigned."""
	if doc.get("salary_structure"):
		check_structure_usable(doc.salary_structure)


def current_assignments(employees, on=None) -> dict:
	"""{employee: salary structure of the current assignment} for those that have one."""
	employees = list(employees or [])
	if not employees:
		return {}
	on = getdate(on or today())
	current, upcoming = {}, {}
	for row in frappe.get_all(
		"Salary Structure Assignment",
		filters={"docstatus": 1, "employee": ("in", employees)},
		fields=["employee", "salary_structure", "from_date"],
		order_by="from_date asc",
	):
		if getdate(row.from_date) <= on:
			current[row.employee] = row.salary_structure  # the latest on or before the day wins
		else:
			upcoming.setdefault(row.employee, row.salary_structure)
	# an assignment in force wins over one to come, even one with no structure on it
	return {e: current[e] if e in current else upcoming[e] for e in set(current) | set(upcoming)}


def without_working_assignment(employees, on=None) -> set:
	"""Of these employees, those with no current assignment on an active structure."""
	employees = list(employees or [])
	if not employees:
		return set()
	current = current_assignments(employees, on)
	usable = {
		s.name
		for s in frappe.get_all(
			"Salary Structure",
			filters={
				"docstatus": 1,
				"is_active": ACTIVE,
				"name": ("in", list(set(current.values())) or [""]),
			},
			fields=["name"],
		)
	}
	return {e for e in employees if current.get(e) not in usable}


def paid_employees(filters=None) -> list:
	"""Active employees who must have a salary assignment: everyone but virtual records."""
	from indian_hrms_compliance.overrides.employee_master import exclude_virtual

	return frappe.get_all(
		"Employee", filters=exclude_virtual({"status": "Active", **(filters or {})}), pluck="name"
	)


def guard_structure_deactivation(doc, method=None):
	"""Salary Structure: it cannot be made inactive while active employees are paid on it."""
	if doc.get("is_active") == ACTIVE or doc.docstatus != 1:
		return
	before = doc.get_doc_before_save()
	if before and before.is_active != ACTIVE:
		return
	people = paid_employees()
	using = sorted(e for e, s in current_assignments(people).items() if s == doc.name)
	if not using:
		return
	names = frappe.get_all("Employee", filters={"name": ("in", using[:10])}, pluck="employee_name")
	more = _(" and {0} more").format(len(using) - 10) if len(using) > 10 else ""
	frappe.throw(
		_(
			"{0} active employees are paid on this structure ({1}{2}). Move them to another "
			"structure with a new salary structure assignment first."
		).format(len(using), ", ".join(names), more),
		title=_("Structure in Use"),
	)
