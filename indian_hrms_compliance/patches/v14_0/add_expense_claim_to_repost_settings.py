import frappe


def execute():
	"""
	Add `Expense Claim` to Repost settings
	"""
	if not frappe.db.exists("DocType", "Repost Accounting Ledger Settings"):
		return  # ERPNext v16: see v15_0.allow_salary_slip_repost
	allowed_types = ["Expense Claim"]
	repost_settings = frappe.get_doc("Repost Accounting Ledger Settings")
	for x in allowed_types:
		repost_settings.append("allowed_types", {"document_type": x, "allowed": True})
	repost_settings.save()
