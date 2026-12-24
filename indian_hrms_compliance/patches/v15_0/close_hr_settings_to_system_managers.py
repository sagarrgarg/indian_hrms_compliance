# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe

from indian_hrms_compliance.hr import approvers

OLD_FIELD = {"doctype": "HR Settings", "field": "role_allowed_to_approve_backdated_attendance"}


def execute():
	"""Only a System Manager opens HR Settings, and it names who approves what.

	- the standard permissions of the other roles are gone; a site's copy of them goes here;
	- the role that approves old attendance moves to its multi-select, as it was chosen;
	- nobody approves their own leave or expense claim (a System Manager can allow it again).
	"""
	frappe.db.delete("Custom DocPerm", {"parent": "HR Settings", "role": ("!=", "System Manager")})
	frappe.clear_cache(doctype="HR Settings")

	chosen = frappe.db.get_value("Singles", OLD_FIELD, "value", order_by=None)
	if chosen and frappe.db.exists("Role", chosen):
		settings = {"parenttype": "HR Settings", "parentfield": approvers.OLD_ATTENDANCE}
		if not frappe.db.exists("HR Approver Role", settings):
			frappe.get_doc(
				{"doctype": "HR Approver Role", "parent": "HR Settings", "idx": 1, "role": chosen, **settings}
			).insert(ignore_permissions=True)
	frappe.db.delete("Singles", OLD_FIELD)

	for switch in ("prevent_self_leave_approval", "prevent_self_expense_approval"):
		frappe.db.set_single_value("HR Settings", switch, 1)
