# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe


def execute():
	"""Frappe fills an empty Employee link with the record a login is limited to. So a grievance
	named the person who filed it as the Employee Responsible, and a task its own employee as the
	one it was delegated from, or as who performed it before anybody did. The fields no longer
	take that default (ignore_user_permissions); what it left on open documents goes."""
	grievance = frappe.qb.DocType("Employee Grievance")
	(
		frappe.qb.update(grievance)
		.set(grievance.employee_responsible, None)
		.where((grievance.docstatus == 0) & (grievance.employee_responsible == grievance.raised_by))
	).run()

	meta = frappe.get_meta("Goal")
	if not (meta.has_field("delegated_from") and meta.has_field("performed_by")):
		return
	goal = frappe.qb.DocType("Goal")
	open_task = goal.status.isin(("Pending", "In Progress"))
	frappe.qb.update(goal).set(goal.delegated_from, None).where(
		open_task & (goal.delegated_from == goal.employee)
	).run()
	# a task handed in and waiting for its approval was performed by somebody
	not_done = goal.submitted_at.isnull() if meta.has_field("submitted_at") else goal.status == "Pending"
	frappe.qb.update(goal).set(goal.performed_by, None).where(
		open_task & not_done & goal.performed_by.isnotnull()
	).run()
