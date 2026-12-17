# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The Job Requisition Approval workflow gives way to the requisition's own two-level approval
(HR Head, then MD; see job_requisition.decide). Left active, the workflow would keep its own
states, buttons and emails beside the new ones."""

import frappe

# what each workflow state means in the new flow; the old final approver (HR Manager) is the
# new first one, so a requisition waiting for them is simply Pending
STATUS_OF = {
	"Draft": "Sent Back",
	"Pending HR Review": "Pending",
	"Pending Final Approval": "Pending",
	"Approved": "Open & Approved",
	"Rejected": "Rejected",
	"Cancelled": "Cancelled",
}


def execute():
	if frappe.db.has_column("Job Requisition", "workflow_state"):
		for row in frappe.get_all(
			"Job Requisition",
			filters={"workflow_state": ("in", list(STATUS_OF))},
			fields=["name", "workflow_state", "status"],
		):
			status = STATUS_OF[row.workflow_state]
			if row.status in ("Filled", "On Hold") and status == "Open & Approved":
				continue
			if row.status != status:
				frappe.db.set_value("Job Requisition", row.name, "status", status, update_modified=False)

	for workflow in frappe.get_all("Workflow", filters={"document_type": "Job Requisition"}, pluck="name"):
		frappe.delete_doc("Workflow", workflow, force=True, ignore_permissions=True)
	frappe.db.delete("Workflow Action", {"reference_doctype": "Job Requisition"})
	if frappe.db.exists("Custom Field", "Job Requisition-workflow_state"):
		frappe.delete_doc(
			"Custom Field", "Job Requisition-workflow_state", force=True, ignore_permissions=True
		)
