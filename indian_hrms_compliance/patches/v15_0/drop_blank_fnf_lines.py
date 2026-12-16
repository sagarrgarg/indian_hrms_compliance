"""Remove the blank lines from draft Full and Final Statements.

Every statement used to start with one blank line per kind of document (Gratuity,
Expense Claim, Bonus, Leave Encashment, Employee Advance). A line with a document
type and no document fails the form's mandatory check, so a statement could not be
saved or submitted in the browser until each blank line was deleted by hand.
Statements no longer start with them; this clears the ones already on drafts.
"""

import frappe
from frappe.query_builder.functions import IfNull


def execute():
	line = frappe.qb.DocType("Full and Final Outstanding Statement")
	statement = frappe.qb.DocType("Full and Final Statement")
	drafts = frappe.qb.from_(statement).select(statement.name).where(statement.docstatus == 0)
	(
		frappe.qb.from_(line)
		.delete()
		.where(line.parenttype == "Full and Final Statement")
		.where(line.parent.isin(drafts))
		.where(IfNull(line.reference_document_type, "") != "")
		.where(IfNull(line.reference_document, "") == "")
		.where(IfNull(line.amount, 0) == 0)
	).run()
