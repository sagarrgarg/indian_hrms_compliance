# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Drop features Frappe HR v16 removed and this app no longer ships.

* Daily Work Summary (+ Group, Group User), its Replies report and the Team Updates
  page: superseded by HRMS Task + KPI. Their tables are dropped only when empty, so
  a site that used them keeps the history (the DocType row stays, without code).
* Upload Attendance: superseded by the Employee Attendance Tool / Data Import.
* Provident Fund Deductions / Professional Tax Deductions reports: superseded by the
  PF ECR / ESI registers and the PT return generator.

Idempotent: every delete tolerates a missing record.
"""

import frappe

REPORTS = ("Daily Work Summary Replies", "Provident Fund Deductions", "Professional Tax Deductions")
WORK_SUMMARY_DOCTYPES = ("Daily Work Summary", "Daily Work Summary Group", "Daily Work Summary Group User")


def execute():
	for report in REPORTS:
		for role in frappe.get_all("Custom Role", filters={"report": report}, pluck="name"):
			frappe.delete_doc("Custom Role", role, force=True, ignore_permissions=True)
		frappe.delete_doc("Report", report, ignore_missing=True, force=True, ignore_permissions=True)

	frappe.delete_doc("Page", "team-updates", ignore_missing=True, force=True, ignore_permissions=True)
	frappe.delete_doc("DocType", "Upload Attendance", ignore_missing=True, force=True, ignore_permissions=True)

	if _has_rows("Daily Work Summary") or _has_rows("Daily Work Summary Group"):
		return
	for doctype in WORK_SUMMARY_DOCTYPES:
		frappe.delete_doc("DocType", doctype, ignore_missing=True, force=True, ignore_permissions=True)


def _has_rows(doctype):
	return frappe.db.table_exists(doctype) and bool(frappe.db.sql(f"select 1 from `tab{doctype}` limit 1"))
