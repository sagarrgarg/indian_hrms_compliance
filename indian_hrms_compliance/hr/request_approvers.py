# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who approves an employee's leave, expense claim or shift request.

The choices are the approver on the Employee record and those of the department and the
departments above it. With none of them left, the reporting manager; without one, whoever
approves pay (HR Settings > Approvals). The person who asks is never among them.

An employee picks from these choices only, on the server as well as on the screen. HR may
name anybody else. Who may see the choices is whoever may see the employee.
"""

import frappe
from frappe import _
from frappe.utils import get_fullname

from indian_hrms_compliance.hr import approvers, people

# document: its approver field, the field on the Employee, the table on the Department
KINDS = {
	"Leave Application": ("leave_approver", "leave_approver", "leave_approvers"),
	"Expense Claim": ("expense_approver", "expense_approver", "expense_approvers"),
	"Shift Request": ("approver", "shift_request_approver", "shift_request_approver"),
}
# HR Settings that allow a person to approve their own
SELF_APPROVAL_SWITCH = {
	"Leave Application": "prevent_self_leave_approval",
	"Expense Claim": "prevent_self_expense_approval",
}
HR_ROLES = {"HR Manager", "HR User"}


def choices(doctype: str, employee: str) -> list:
	"""[{name, full_name, designation, employee}] of the users who may approve it, the usual one
	first. The name is the login: a screen shows the other three."""
	from indian_hrms_compliance.overrides.employee_master import resolve_employee_approver

	_approver, own_field, table = KINDS[doctype]
	record = frappe.db.get_value(
		"Employee", employee, [own_field, "department", "reports_to", "user_id"], as_dict=True
	)
	if not record:
		return []
	users = [resolve_employee_approver(record.get(own_field)), *_of_department(record.department, table)]
	usable = _usable(users, doctype, record.user_id)
	if not usable and record.reports_to:
		usable = _usable([resolve_employee_approver(record.reports_to)], doctype, record.user_id)
	if not usable:
		usable = _usable(sorted(approvers.holders(approvers.PAY)), doctype, record.user_id)
	return usable


def _of_department(department, table) -> list:
	"""The approvers of the department, then of the ones above it, nearest first."""
	place = department and frappe.db.get_value("Department", department, ["lft", "rgt"], as_dict=True)
	if not place:
		return []
	users = []
	for name in frappe.get_all(
		"Department",
		filters={"lft": ("<=", place.lft), "rgt": (">=", place.rgt), "disabled": 0},
		order_by="lft desc",
		pluck="name",
	):
		users += frappe.get_all(
			"Department Approver",
			filters={"parent": name, "parentfield": table},
			order_by="idx",
			pluck="approver",
		)
	return users


def _usable(users, doctype, person) -> list:
	users = [u for u in dict.fromkeys(users) if u and (u != person or not self_approval_barred(doctype))]
	names = dict(
		frappe.get_all(
			"User", filters={"name": ("in", users or [""]), "enabled": 1}, fields=["name", "full_name"], as_list=True
		)
	)
	records = people.records(names)
	return [
		frappe._dict(
			name=u,
			full_name=names[u],
			designation=records[u].designation if u in records else None,
			employee=records[u].name if u in records else None,
		)
		for u in users
		if u in names
	]


def self_approval_barred(doctype) -> bool:
	"""Always for a shift request; for leave and claims unless HR Settings allows it."""
	switch = SELF_APPROVAL_SWITCH.get(doctype)
	return not switch or bool(frappe.db.get_single_value("HR Settings", switch))


def is_hr(user=None) -> bool:
	return not HR_ROLES.isdisjoint(frappe.get_roles(user or frappe.session.user))


def check_choice(doc):
	"""validate: a new or changed approver is one of the choices, and never the person who asks."""
	field = KINDS[doc.doctype][0]
	chosen = doc.get(field)
	if not chosen or doc.docstatus != 0 or not (doc.is_new() or doc.has_value_changed(field)):
		return
	person = frappe.db.get_value("Employee", doc.employee, "user_id")
	if chosen == person and self_approval_barred(doc.doctype):
		frappe.throw(
			_("{0} cannot approve their own request. Choose someone else as the approver.").format(
				frappe.bold(doc.get("employee_name") or doc.employee)
			),
			title=_("Choose another approver"),
		)
	if is_hr() or chosen in {c.name for c in choices(doc.doctype, doc.employee)}:
		return
	frappe.throw(
		_("{0} does not approve this for {1}. Choose an approver from the list, or ask HR.").format(
			frappe.bold(get_fullname(chosen)), frappe.bold(doc.get("employee_name") or doc.employee)
		),
		title=_("Choose another approver"),
	)


def is_about(doc, user=None) -> bool:
	"""Whether the document is the user's own, or a grievance that names them."""
	people = [doc.get(f) for f in ("employee", "raised_by", "employee_responsible") if doc.get(f)]
	# asked now and not remembered: the login may have been linked earlier in this request
	return bool(
		people
		and frappe.db.exists("Employee", {"name": ("in", people), "user_id": user or frappe.session.user})
	)


def forbid_own_record(doc, method=None):
	"""validate and on_trash of what HR writes about somebody, a disciplinary action or a letter:
	nobody in HR writes, changes or deletes their own."""
	if not doc.flags.ignore_permissions and is_about(doc):
		frappe.throw(
			_("This {0} is about yourself, so someone else in HR looks after it.").format(_(doc.doctype)),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)


def forbid_own_decision(doc, method=None):
	"""before_submit of what gives an employee days, pay or a post: somebody else submits it, HR
	included. The person asks by saving a draft."""
	if is_about(doc):
		frappe.throw(
			_("This {0} is about yourself, so someone else has to approve and submit it.").format(
				_(doc.doctype)
			),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)
