import frappe


def execute():
	"""New employees are now created from the Employee Setup tab of an
	Employee Onboarding Application, so the separate page is gone."""
	frappe.delete_doc_if_exists("Page", "new-employee-setup", force=True)
