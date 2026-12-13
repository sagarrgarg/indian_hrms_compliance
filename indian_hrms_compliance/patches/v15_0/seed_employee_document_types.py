import frappe

from indian_hrms_compliance.hr.doctype.employee_document_type.employee_document_type import (
	STANDARD_DOCUMENT_TYPES,
)


def execute():
	"""Create the standard Employee Document Types that are missing. Runs once, so a type HR
	deletes later stays deleted."""
	frappe.reload_doc("hr", "doctype", "employee_document_type")
	for spec in STANDARD_DOCUMENT_TYPES:
		if not frappe.db.exists("Employee Document Type", spec["document_type"]):
			frappe.get_doc({"doctype": "Employee Document Type", **spec}).insert(ignore_permissions=True)
