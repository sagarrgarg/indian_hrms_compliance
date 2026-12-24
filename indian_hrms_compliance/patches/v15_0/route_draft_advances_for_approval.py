import frappe

from indian_hrms_compliance.hr import pay_approval


def execute():
	"""An advance raised in the app stayed a Draft: the app has no Send for Approval, and
	the approvals inbox lists only advances Pending Approval, so nobody ever saw it. A new
	advance now goes for approval when it is raised; send the drafts waiting since then."""
	if not frappe.get_meta("Employee Advance").has_field("approval_status"):
		return
	drafts = frappe.db.sql_list(
		"""select name from `tabEmployee Advance`
		where docstatus = 0 and ifnull(approval_status, '') in ('', 'Draft')"""
	)
	for name in drafts:
		doc = frappe.get_doc("Employee Advance", name)
		doc.db_set(
			{"approver": pay_approval.approver_for(doc), "approval_status": "Pending Approval"}, update_modified=False
		)
