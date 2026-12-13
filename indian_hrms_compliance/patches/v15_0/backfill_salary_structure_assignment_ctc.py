# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Fill CTC and Annual Gross Earning on submitted Salary Structure Assignments
(new in this release) so the CTC break-up report has figures for existing staff."""

import frappe


def execute():
	for name in frappe.get_all(
		"Salary Structure Assignment", filters={"docstatus": 1, "ctc": 0}, pluck="name"
	):
		try:
			doc = frappe.get_doc("Salary Structure Assignment", name)
			doc.calculate_ctc_and_gross()
			if doc.ctc or doc.annual_gross_earning:
				doc.db_set(
					{"ctc": doc.ctc, "annual_gross_earning": doc.annual_gross_earning}, update_modified=False
				)
		except Exception:
			frappe.log_error(title=f"CTC backfill failed: {name}", message=frappe.get_traceback())
		finally:
			frappe.clear_messages()
