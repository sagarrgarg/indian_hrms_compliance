import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.model.utils.rename_field import rename_field

from indian_hrms_compliance.patches.v15_0.add_phase4_fields_to_fnf import get_phase4_fnf_fields

STATUS = {
	"Draft": "Draft",
	"Pending Manager Acknowledgement": "Pending Approval",
	"Pending HR Approval": "Pending Approval",
	"Approved": "Approved",
	"Rejected": "Rejected",
	"Withdrawn": "Withdrawn",
}


def execute():
	"""Carry existing Resignation Requests into the Exit Request model: workflow
	state becomes status, the two approval stamps become one decision, clearance
	moves from the Employee Separation onto the request, and the links on Full
	and Final Statement and Disciplinary Action take their new field names."""
	migrate_status()
	rename_links()


def migrate_status():
	if not frappe.db.has_column("Exit Request", "workflow_state"):
		return
	rows = frappe.db.sql(
		"""select name, employee, workflow_state, hr_approval_date, hr_comments,
			manager_acknowledgement_date, manager_comments, linked_employee_separation
		from `tabExit Request` where ifnull(workflow_state, '') != ''""",
		as_dict=True,
	)
	for row in rows:
		status = STATUS.get(row.workflow_state, "Draft")
		settled = frappe.db.exists("Full and Final Statement", {"employee": row.employee, "docstatus": 1})
		if (
			status == "Approved"
			and settled
			and frappe.db.get_value("Employee", row.employee, "status") == "Left"
		):
			status = "Completed"
		values = {"status": status}
		if status not in ("Draft", "Pending Approval"):
			values["decided_on"] = row.hr_approval_date or row.manager_acknowledgement_date
			values["decision_comment"] = row.hr_comments or row.manager_comments
		frappe.db.set_value("Exit Request", row.name, values, update_modified=False)
		if status == "Approved":
			copy_clearance(row)


def copy_clearance(row):
	"""An approved exit keeps its clearance on the request itself from now on."""
	if not row.linked_employee_separation or frappe.db.exists(
		"Employee No Dues Item", {"parent": row.name, "parenttype": "Exit Request"}
	):
		return
	for item in frappe.get_all(
		"Employee No Dues Item",
		filters={"parent": row.linked_employee_separation, "parenttype": "Employee Separation"},
		fields=["*"],
		order_by="idx",
	):
		item.update(
			{
				"doctype": "Employee No Dues Item",
				"name": None,
				"parent": row.name,
				"parenttype": "Exit Request",
				"parentfield": "no_dues_items",
			}
		)
		frappe.get_doc(item).db_insert()


def rename_links():
	# Custom field on Full and Final Statement: create the new one, move the values, drop the old.
	old_custom_field = "Full and Final Statement-resignation_request"
	if frappe.db.exists("Custom Field", old_custom_field):
		create_custom_fields(get_phase4_fnf_fields(), ignore_validate=True)
		rename_field("Full and Final Statement", "resignation_request", "exit_request")
		frappe.delete_doc("Custom Field", old_custom_field, force=True, ignore_permissions=True)

	if frappe.db.has_column("Disciplinary Action", "linked_resignation_request"):
		rename_field("Disciplinary Action", "linked_resignation_request", "linked_exit_request")
