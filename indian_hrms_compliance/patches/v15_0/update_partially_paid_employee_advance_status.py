import frappe


def execute():
	"""Frappe HR v16: an advance paid in part is Partially Paid, not Unpaid."""
	advance = frappe.qb.DocType("Employee Advance")
	(
		frappe.qb.update(advance)
		.set(advance.status, "Partially Paid")
		.where(
			(advance.docstatus == 1)
			& (advance.paid_amount > 0)
			& (advance.paid_amount < advance.advance_amount)
			& (advance.status == "Unpaid")
		)
	).run()
