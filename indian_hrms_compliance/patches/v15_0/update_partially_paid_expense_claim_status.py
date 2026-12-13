import frappe


def execute():
	"""Frappe HR v16: a claim reimbursed in part is Partially Paid, not Unpaid."""
	claim = frappe.qb.DocType("Expense Claim")
	(
		frappe.qb.update(claim)
		.set(claim.status, "Partially Paid")
		.where(
			(claim.docstatus == 1)
			& (claim.total_amount_reimbursed > 0)
			& (claim.total_amount_reimbursed < claim.grand_total)
			& (claim.status == "Unpaid")
		)
	).run()
