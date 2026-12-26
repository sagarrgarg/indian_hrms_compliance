# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Records whose state said something else than what was done:

- the workflow of erasure requests had an action that marked them Executed and erased nothing;
- erased fields of the Employee held the text "[Anonymized]", which reads as a mail address or a
  bank account;
- Standing Orders put out of force by the workflow stayed Active;
- the calendar row of the year's Form 16 was never filed, whatever was issued."""

import frappe
from frappe.utils import cint

ERASED = "[Anonymized]"


def execute():
	erasure_by_the_button()
	erased_fields_are_empty()
	standing_orders_in_step()
	form_16_rows()


def erasure_by_the_button():
	from indian_hrms_compliance.overrides.dpdp_erasure_workflow import ERASURE_WORKFLOW

	if not frappe.db.exists("Workflow", ERASURE_WORKFLOW):
		return
	workflow = frappe.get_doc("Workflow", ERASURE_WORKFLOW)
	kept = [row for row in workflow.transitions if row.next_state != "Executed"]
	if len(kept) < len(workflow.transitions):
		workflow.set("transitions", kept)
		workflow.save(ignore_permissions=True)
	# what that action marked: the button does it now
	frappe.db.set_value(
		"Data Erasure Request",
		{"workflow_state": "Executed", "erasure_executed_on": ("is", "not set")},
		"workflow_state",
		"Decision Made",
	)


def erased_fields_are_empty():
	for df in frappe.get_meta("Employee").fields:
		if df.fieldtype in ("Data", "Small Text", "Text", "Long Text", "Text Editor", "Select"):
			frappe.db.sql(
				f"update `tabEmployee` set `{df.fieldname}` = NULL where `{df.fieldname}` = %s", ERASED
			)


def standing_orders_in_step():
	if frappe.db.has_column("Standing Orders", "workflow_state"):
		frappe.db.sql(
			"""update `tabStanding Orders` set status = 'Superseded'
			where docstatus = 1 and workflow_state = 'Superseded' and status = 'Active'"""
		)
		frappe.db.sql(
			"""update `tabStanding Orders` set workflow_state = 'Superseded'
			where docstatus = 1 and workflow_state = 'Active' and status = 'Superseded'"""
		)


def form_16_rows():
	from indian_hrms_compliance.overrides.compliance_calendar import OPEN_STATUSES, _follow
	from indian_hrms_compliance.utils.settings import hr_setting

	if not cint(hr_setting("auto_link_filings_to_calendar", 1)):
		return
	for row in frappe.get_all(
		"Compliance Filing",
		filters={"linked_filing_doctype": "Form 16", "filing_status": ("in", OPEN_STATUSES)},
		fields=["name", "linked_filing_name"],
	):
		if frappe.db.exists("Form 16", row.linked_filing_name):
			filing = frappe.get_doc("Compliance Filing", row.name)
			_follow(filing, "Form 16", row.linked_filing_name)
			filing.save(ignore_permissions=True)
