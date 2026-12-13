import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.utils import getdate

from indian_hrms_compliance.hr.doctype.employee_document_type.employee_document_type import (
	ensure_document_type,
)


def execute():
	"""Move the documents on Employee.employee_documents (rows of Employee Onboarding Document)
	to Employee.documents (Employee Document, Frappe HR v16), which records a number, expiry and
	HR's verification. The rows came from verified onboarding applications or from HR, so they
	are Verified. The old rows stay where they are; the old field is removed after migrate."""
	from indian_hrms_compliance.setup import get_custom_fields

	fields = [f for f in get_custom_fields()["Employee"] if f["fieldname"] in ("documents_section", "documents")]
	create_custom_fields({"Employee": fields}, ignore_validate=True)

	old_rows = frappe.get_all(
		"Employee Onboarding Document",
		filters={"parenttype": "Employee", "parentfield": "employee_documents"},
		fields=["parent", "document_type", "document", "notes", "creation"],
		order_by="parent, idx",
	)
	for row in old_rows:
		if not row.document or not frappe.db.exists("Employee", row.parent):
			continue
		if frappe.db.exists(
			"Employee Document",
			{"parent": row.parent, "parentfield": "documents", "attachment": row.document},
		):
			continue
		idx = frappe.db.count("Employee Document", {"parent": row.parent, "parentfield": "documents"})
		frappe.get_doc(
			{
				"doctype": "Employee Document",
				"parenttype": "Employee",
				"parent": row.parent,
				"parentfield": "documents",
				"idx": idx + 1,
				"document_type": ensure_document_type(row.document_type or "Other"),
				"attachment": row.document,
				"status": "Verified",
				"verified_on": getdate(row.creation),
				"remarks": row.notes,
			}
		).db_insert()
