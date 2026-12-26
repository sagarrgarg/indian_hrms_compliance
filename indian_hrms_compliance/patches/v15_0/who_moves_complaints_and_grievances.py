"""The members of the Internal Committee can move a POSH Complaint, and the reviewers of a
grievance can finish it: the steps of both workflows asked for roles they do not have. Open
workflow steps of both, listed to all staff with the login of whoever filed, are removed."""

import frappe

from indian_hrms_compliance.overrides.grievance_workflow import let_reviewers_finish
from indian_hrms_compliance.overrides.posh_workflow import let_the_committee_work


def execute():
	let_the_committee_work()
	let_reviewers_finish()
	actions = frappe.get_all(
		"Workflow Action",
		filters={"reference_doctype": ("in", ("POSH Complaint", "Employee Grievance"))},
		pluck="name",
	)
	if actions:
		frappe.db.delete("Workflow Action Permitted Role", {"parent": ("in", actions)})
		frappe.db.delete("Workflow Action", {"name": ("in", actions)})
