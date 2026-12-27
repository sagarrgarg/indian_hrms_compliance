# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who approves an employee's leave, expense claim or shift request.

Only people of the employee's company: whoever has an active Employee record there, a virtual
one included, shown as that record names them. The choices are the approver on the Employee
record and those of the department and the departments above it. With none of them left, the
reporting manager; without one, whoever approves pay (HR Settings > Approvals). Never the
person who asks, nor anybody they decide for themselves (hr/approval_lines.py).

An employee picks from these choices only, on the server as well as on the screen. HR may
name anybody else of the company. Who may see the choices is whoever may see the employee.

Whoever stands at the top has nobody to choose: their request needs no approver, and HR
submits it.
"""

import frappe
from frappe import _
from frappe.utils import get_fullname

from indian_hrms_compliance.hr import approvers
from indian_hrms_compliance.hr.approval_lines import KINDS, Lines, check_works_for

# HR Settings that allow a person to approve their own
SELF_APPROVAL_SWITCH = {
	"Leave Application": "prevent_self_leave_approval",
	"Expense Claim": "prevent_self_expense_approval",
}
HR_ROLES = {"HR Manager", "HR User"}


def choices(doctype: str, employee: str) -> list:
	"""[{name, full_name, designation, employee}] of the users who may approve it, the usual one
	first. The name is the login: a screen shows the other three."""
	company = frappe.db.get_value("Employee", employee, "company")
	if not company:
		return []
	lines = Lines(company, also=employee)
	return [
		frappe._dict(
			name=person.user_id, full_name=person.full_name, designation=person.designation, employee=person.name
		)
		for person in (lines.people[record] for record in _who(lines, doctype, employee))
	]


def _who(lines, doctype, employee) -> list:
	def usable(records):
		return [
			record
			for record in dict.fromkeys(records)
			if record
			and lines.can_decide(record)
			and (
				not self_approval_barred(doctype)
				if record == employee
				else not _below(lines, doctype, record, employee, chosen=record == lines.own(employee, doctype))
			)
		]

	manager = lines.manager(employee)
	found = usable(lines.named(employee, doctype))
	# the managers are a tree already, so theirs is never the line that closes a circle
	if not found and manager and manager != employee and lines.can_decide(manager):
		found = [manager]
	if not found and not _anybody_above(lines, doctype, employee):
		pay = _pay(lines)
		found = usable([employee] if employee in pay else pay)
	return found


def _pay(lines) -> list:
	"""Who approves pay and works for the company."""
	if lines.pay is None:
		records = (lines.by_login.get(user) for user in sorted(approvers.holders(approvers.PAY)))
		lines.pay = [record for record in records if record]
	return lines.pay


def _anybody_above(lines, doctype, employee) -> bool:
	return any(lines.can_decide(record) for record in lines.above(employee, doctype, departments=True))


def _below(lines, doctype, approver, employee, chosen=False) -> list | None:
	"""The way up from the approver to the employee, if the employee decides for the approver.
	chosen: the approver is the one on the employee's record. Only what is on other records
	stands against that; an approver of a department, or for pay, gives way to it."""
	pay = _pay(lines)

	def above(record):
		if chosen:
			return lines.above(record, doctype)
		found = lines.above(record, doctype, departments=True)
		if any(lines.can_decide(one) for one in found) or record in pay:
			return found
		return [*found, *pay]  # with nobody else, those who approve pay decide

	return lines.path(approver, employee, above)


def at_the_top(doctype, employee) -> bool:
	"""Whether nobody of the company stands above the employee, so that there is nobody to choose."""
	company = employee and frappe.db.get_value("Employee", employee, "company")
	if not company:
		return False
	lines = Lines(company, also=employee)
	return not _anybody_above(lines, doctype, employee) and not _who(lines, doctype, employee)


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
	if chosen in {c.name for c in choices(doc.doctype, doc.employee)}:
		return
	if is_hr():
		company = frappe.db.get_value("Employee", doc.employee, "company")
		check_works_for(chosen, company)
		lines = Lines(company, also=doc.employee)
		way = _below(lines, doc.doctype, lines.by_login[chosen], doc.employee)
		if way and chosen != person:
			frappe.throw(
				_("Approval would go in a circle: {0}. Each of them is decided on by the next.").format(
					frappe.bold(lines.names([doc.employee, *way]))
				),
				title=_("Choose another approver"),
			)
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
