# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who approves what: the roles chosen in HR Settings > Approvals.

One person asks (the maker), another approves (the checker). Which roles may be the checker
is a setting, one multi-select per approval; only a System Manager opens HR Settings. The
rules around it are not a setting and stay with each document: nobody decides what they
raised, nobody decides about themselves. The MD, with nobody above, decides the changes of an
employee's record they ask for, their own included (employee_profile_change_request), and the
salary of others they prepared (salary_approval).

A setting is never empty: with no role chosen, the roles in DEFAULTS apply.
"""

import frappe
from frappe import _
from frappe.permissions import AUTOMATIC_ROLES, add_permission

SETTINGS = "HR Settings"

HIRING_FIRST = "hiring_first_approvers"
HIRING_FINAL = "hiring_final_approvers"
EMPLOYEE_CHANGE = "employee_change_approvers"
PAY = "pay_approvers"
SALARY_STRUCTURE = "salary_structure_approvers"
SALARY_ASSIGNMENT = "salary_assignment_approvers"
WORK = "work_approvers"
EXIT ="exit_approvers"
HR_EXIT = "hr_exit_approvers"
FILED_RETURNS = "filed_return_reopeners"
OLD_ATTENDANCE = "backdated_attendance_approvers"

DEFAULTS = {
	HIRING_FIRST: ("HR Manager",),
	HIRING_FINAL: ("Hiring Approver",),
	EMPLOYEE_CHANGE: ("Employee Change Approver",),
	PAY: ("HR Manager", "HR User"),
	# the HR Head; the MD
	SALARY_STRUCTURE: ("HR Manager",),
	SALARY_ASSIGNMENT: ("Hiring Approver",),
	# the HR Head: who does which KRA with which target, and the jobs themselves
	WORK: ("HR Manager",),
	EXIT: ("HR Manager", "HR User"),
	# the HR Head or the MD, one of them
	HR_EXIT: ("HR Manager", "Hiring Approver"),
	FILED_RETURNS: ("HR Manager",),
	OLD_ATTENDANCE: ("HRMS Master Manager",),
}

# what an approver has to be able to open
READS = {
	HIRING_FIRST: ("Job Requisition", "Job Offer"),
	# the MD, who stands in for the HR Head on a KRA Assignment
	HIRING_FINAL: ("Job Requisition", "Job Offer", "KRA Assignment"),
	EMPLOYEE_CHANGE: ("Employee Profile Change Request", "Employee"),
	PAY: ("Additional Salary", "Employee Advance"),
	# each stands in for the other (salary_approval.deciders)
	SALARY_STRUCTURE: ("Salary Structure", "Salary Structure Assignment"),
	SALARY_ASSIGNMENT: ("Salary Structure", "Salary Structure Assignment"),
	WORK: ("KRA Assignment", "KRA", "HRMS Task"),
	EXIT: ("Exit Request",),
	HR_EXIT: ("Exit Request",),
}

# held by everybody, or by every employee: such a role would make everybody an approver
NOT_APPROVERS = (*AUTOMATIC_ROLES, "Employee", "Employee Self Service")


def roles(approval: str) -> tuple:
	"""The roles that may give this approval."""
	if not frappe.get_meta(SETTINGS).has_field(approval):
		return DEFAULTS[approval]  # the code is ahead of the site's migrate
	chosen = frappe.get_all(
		"HR Approver Role",
		filters={"parenttype": SETTINGS, "parentfield": approval},
		pluck="role",
		order_by="idx",
	)
	# the form refuses them; a row written past it would make everybody an approver
	return tuple(role for role in chosen if role not in NOT_APPROVERS) or DEFAULTS[approval]


def holds(approval: str, user: str | None = None) -> bool:
	"""Whether the user has one of the approval's roles. Administrator has every role."""
	return not set(roles(approval)).isdisjoint(frappe.get_roles(user or frappe.session.user))


def was_given(approval: str, user: str | None = None) -> bool:
	"""Whether the user was given one of the approval's roles by hand. Administrator has every
	role without being the HR Head or the Director, and so does not count."""
	return bool(
		frappe.db.exists(
			"Has Role",
			{
				"parenttype": "User",
				"parent": user or frappe.session.user,
				"role": ("in", roles(approval)),
			},
		)
	)


def holders(*approvals: str) -> list:
	"""Enabled users with a role of any of these approvals, without Administrator."""
	from indian_hrms_compliance.hr.utils import get_users_with_roles

	return get_users_with_roles(*{role for approval in approvals for role in roles(approval)})


def named(approval: str) -> str:
	"""The roles by name, for a message."""
	return ", ".join(_(role) for role in roles(approval))


# --------------------------------------------------------------------------- #
# The setting itself
# --------------------------------------------------------------------------- #
def check_setting(doc):
	"""HR Settings validate: no role that everybody holds, and never an empty list."""
	for approval, default in DEFAULTS.items():
		field = doc.meta.get_field(approval)
		if not field:
			continue
		chosen = list(dict.fromkeys(row.role for row in doc.get(approval) if row.role))
		for role in chosen:
			if role in NOT_APPROVERS:
				frappe.throw(
					_("{0}: the role {1} is held by everybody, so it cannot approve.").format(
						_(field.label), frappe.bold(_(role))
					),
					title=_("Choose another role"),
				)
			if frappe.db.get_value("Role", role, "disabled"):
				frappe.throw(_("{0}: the role {1} is disabled.").format(_(field.label), frappe.bold(_(role))))
		if not chosen:
			chosen = [role for role in default if frappe.db.exists("Role", role)]
		if chosen != [row.role for row in doc.get(approval)]:
			doc.set(approval, [{"role": role} for role in chosen])


def let_approvers_read(doc):
	"""HR Settings on_update: a role chosen here can open what it approves."""
	before = doc.get_doc_before_save()
	given = []
	for approval, doctypes in READS.items():
		known = {row.role for row in before.get(approval)} if before else set()
		for role in [row.role for row in doc.get(approval) or [] if row.role not in known]:
			given += [(role, doctype) for doctype in doctypes if give_read(doctype, role)]
	if given:
		frappe.msgprint(
			_("So that they can open what they approve, these roles can now read: {0}.").format(
				"; ".join(f"{_(role)}: {_(doctype)}" for role, doctype in given)
			),
			alert=True,
		)


def give_read(doctype, role) -> bool:
	table = "Custom DocPerm" if frappe.db.exists("Custom DocPerm", {"parent": doctype}) else "DocPerm"
	row = {"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0}
	if frappe.db.exists(table, {**row, "read": 1}):
		return False
	if frappe.db.exists(table, row):  # a rule without read: whoever wrote it decides
		return False
	add_permission(doctype, role)
	return True


def seed():
	"""after_migrate and after_install: the default roles, where none was ever chosen."""
	meta = frappe.get_meta(SETTINGS)
	for approval, default in DEFAULTS.items():
		if not meta.has_field(approval) or frappe.db.exists(
			"HR Approver Role", {"parenttype": SETTINGS, "parentfield": approval}
		):
			continue
		for idx, role in enumerate((r for r in default if frappe.db.exists("Role", r)), start=1):
			frappe.get_doc(
				{
					"doctype": "HR Approver Role",
					"parenttype": SETTINGS,
					"parent": SETTINGS,
					"parentfield": approval,
					"idx": idx,
					"role": role,
				}
			).insert(ignore_permissions=True)
			for doctype in READS.get(approval, ()):
				give_read(doctype, role)
	frappe.clear_document_cache(SETTINGS, SETTINGS)
