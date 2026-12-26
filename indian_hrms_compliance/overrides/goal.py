# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe

from indian_hrms_compliance.hr import employee_access

_HR_ROLES = {"HR Manager", "HR User", "System Manager"}


def _employees_of(user):
	return frappe.get_all("Employee", filters={"user_id": user, "status": "Active"}, pluck="name")


def get_permission_query_conditions(user):
	"""Goal permission scoping.

	Task Instances (goal_type='Task Instance'): non-HR users see ONLY their own.
	SMART goals: their own and those of the people below them, like any other record
	about a person (hr/employee_access.py)."""
	if not user:
		user = frappe.session.user
	if _HR_ROLES & set(frappe.get_roles(user)):
		return ""
	rules = []
	for rule, employees in (
		("IFNULL(`tabGoal`.goal_type, '') != 'Task Instance'", employee_access.seen("Goal", user)),
		("`tabGoal`.goal_type = 'Task Instance'", _employees_of(user)),
	):
		if employees:
			names = ", ".join(frappe.db.escape(e) for e in sorted(employees))
			rules.append(f"({rule} AND `tabGoal`.employee IN ({names}))")
	return f"({' OR '.join(rules)})" if rules else "1=0"


def has_permission(doc, ptype=None, user=None):
	"""Row-level gate for Goal — the teeth `get_permission_query_conditions` lacks.

	Query conditions only scope list/report reads; they are never consulted by
	`Document.save()`. Without this, the Employee role's blanket write perm let
	ANY employee load and re-save ANY Task Instance (another person's included) —
	the hole that made the whole approval cycle bypassable via Goal's own
	whitelisted `update_status` / `update_progress`.

	Rule, matching the query conditions exactly: a non-HR user may only touch a
	Task Instance that is their OWN, and a SMART goal of their own or of somebody
	below them.
	The document-level governance guard in the controller still enforces WHAT may
	change on an instance you legitimately own; this decides WHOSE you may touch.
	"""
	user = user or frappe.session.user
	if _HR_ROLES & set(frappe.get_roles(user)) or not doc.get("employee"):
		return True  # HR, or a new form before the employee is chosen
	if doc.get("goal_type") != "Task Instance":
		return doc.employee in employee_access.seen("Goal", user)
	return doc.employee in _employees_of(user)
