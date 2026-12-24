# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe


def execute():
	"""One person prepares a Full and Final Statement and another submits it. The drafts from
	before that rule: whoever saved it last prepared it."""
	statement = frappe.qb.DocType("Full and Final Statement")
	(
		frappe.qb.update(statement)
		.set(statement.prepared_by, statement.modified_by)
		.where(
			(statement.docstatus == 0)
			& (statement.modified_by != "Administrator")
			& (statement.prepared_by.isnull() | (statement.prepared_by == ""))
		)
	).run()
