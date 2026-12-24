# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe

from indian_hrms_compliance.hr.request_approvers import KINDS, choices, self_approval_barred


def execute():
	"""Leave, claims and shift requests that wait for the very person who asked: nobody can
	decide them any more (hr/request_approvers.py), so they go to the next approver. The role of
	an approver no longer opens everybody's requests (hr/employee_access.py), so each open one is
	shared with its approver, as it is when it is saved."""
	for doctype, (approver_field, *_rest) in KINDS.items():
		barred = self_approval_barred(doctype)
		waiting = frappe.get_all(
			doctype,
			filters={"docstatus": 0, approver_field: ("is", "set")},
			fields=["name", "employee", f"{approver_field} as approver"],
		)
		for row in waiting:
			own = row.approver == frappe.db.get_value("Employee", row.employee, "user_id")
			if not (own and barred):
				share(doctype, row.name, row.approver)
				continue
			usual = choices(doctype, row.employee)
			if not usual:
				continue
			values = {approver_field: usual[0].name}
			if doctype == "Leave Application":
				values["leave_approver_name"] = usual[0].full_name
			frappe.db.set_value(doctype, row.name, values)
			share(doctype, row.name, usual[0].name)


def share(doctype, name, approver):
	if frappe.db.get_value("User", approver, "enabled") and not frappe.has_permission(
		doctype, "submit", doc=name, user=approver
	):
		frappe.share.add_docshare(
			doctype, name, approver, submit=1, flags={"ignore_share_permission": True}
		)
