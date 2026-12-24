"""People whose attendance is not tracked (SOP HR-03).

Directors, and anyone the MD exempts in writing, do not punch. Without this they get
a shift, the night run marks them Absent every day, and HR files requests to undo it.
HR ticks 'Attendance not tracked' on the employee instead. Then

- no shift is needed, and auto attendance marks nothing for them;
- the org chart shows 'Not tracked' and leaves them out of its 'x/y in' counts;
- they are not listed as people with no shift, missed punches or missing attendance;
- the salary slip pays every unmarked day as present, whatever the payroll setting;
- leave still works when they apply for it.

The tick pays a full month without attendance, so only an HR Manager may set or clear
it, and the Command Centre lists everyone who has it.
"""

import frappe
from frappe import _

from indian_hrms_compliance.hr.employee_lock import is_approved

FIELD = "attendance_not_tracked"
SETTERS = frozenset({"HR Manager", "System Manager"})


def _has_field() -> bool:
	return frappe.get_meta("Employee").has_field(FIELD)


def untracked(employees=None) -> set:
	"""The people (of those given, or all) whose attendance is not tracked."""
	if not _has_field():
		return set()
	filters = {FIELD: 1}
	if employees is not None:
		employees = list(employees)
		if not employees:
			return set()
		filters["name"] = ("in", employees)
	return set(frappe.get_all("Employee", filters=filters, pluck="name"))


def is_untracked(employee: str | None) -> bool:
	return bool(employee) and _has_field() and bool(frappe.db.get_value("Employee", employee, FIELD))


def guard_employee(doc, method=None):
	"""validate hook on Employee: only an HR Manager sets or clears the tick."""
	if not _has_field() or frappe.flags.in_migrate or frappe.flags.in_install or is_approved():
		return
	changed = bool(doc.get(FIELD)) if doc.is_new() else doc.has_value_changed(FIELD)
	if not changed:
		return
	user = frappe.session.user
	if user == "Administrator" or SETTERS & set(frappe.get_roles(user)):
		return
	frappe.throw(
		_("Only an HR Manager can change 'Attendance not tracked': it pays a full month without attendance."),
		frappe.PermissionError,
		title=_("Not allowed"),
	)
