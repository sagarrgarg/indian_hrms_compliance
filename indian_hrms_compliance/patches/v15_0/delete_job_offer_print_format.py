import frappe


def execute():
	"""The Frappe HR v16 Job Offer prints with Job Offer Classic / Minimal / with Salary
	Breakup; the old standard "Job Offer" format is gone."""
	if frappe.db.exists("Print Format", {"name": "Job Offer", "standard": "Yes"}):
		frappe.delete_doc("Print Format", "Job Offer", ignore_permissions=True, force=True)

	frappe.db.delete(
		"Property Setter",
		{"doc_type": "Job Offer", "property": "default_print_format", "value": "Job Offer"},
	)
