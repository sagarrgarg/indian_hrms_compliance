# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Data Erasure Request — DPDP Sec 12 right-to-erasure workflow.

Phase 6D. The state machine is:

  Filed → Under Legal Review → Decision Made → Executed
                            ↘ Rejected

Legal review is mandatory because some employee data (PF/ESI, payroll
ledgers, statutory tax records) has hard retention obligations and
cannot legally be erased on demand. The reviewer documents what can be
erased and what cannot.

The actual erasure is NOT auto-executed — HR clicks 'Execute Erasure' on
the form after Decision Made, which calls execute_erasure() to anonymise
the agreed-upon fields/records and log them.
"""

import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import today


class DataErasureRequest(Document):
	def before_insert(self):
		if not self.workflow_state:
			self.workflow_state = "Filed"
		if not self.requested_by:
			# Default to the employee's own user if not set
			emp_user = frappe.db.get_value("Employee", self.employee, "user_id")
			if emp_user:
				self.requested_by = emp_user

	def validate(self):
		# When advancing to Decision Made, decision + rationale required.
		if self.workflow_state == "Decision Made":
			if not self.decision:
				frappe.throw(_("Decision is required before moving to 'Decision Made'."))
			if not self.legal_reviewed_by:
				frappe.throw(
					_("Legal Reviewed By is required before moving to 'Decision Made'.")
				)
			if not self.legal_reviewed_on:
				self.legal_reviewed_on = today()
		if self.workflow_state == "Rejected" and not self.decision_rationale:
			frappe.throw(_("Decision Rationale is required to Reject."))
		if self.workflow_state == "Executed" and not self.erasure_executed_on:
			frappe.throw(_("Nothing is erased yet. Use the button Execute Erasure."))


# Employee-level fields no law asks the employer to keep.
ERASABLE = (
	"personal_email",
	"emergency_phone_number",
	"current_address",
	"permanent_address",
	"bio",
	"person_of_contact",
	"emergency_contact_name",
)


@frappe.whitelist()
def execute_erasure(name):
	"""Whitelisted — performs the erasure for an approved Data Erasure
	Request: empties the fields, and logs each into erasure_log + Data Access Log.

	v1 SAFETY: This is conservative. It ONLY empties fields on the
	Employee record itself (ERASABLE). It does NOT delete payroll or
	statutory records (Salary Slip, PF, Form 16) — those have hard
	retention obligations that the legal reviewer must have honoured.
	"""
	from indian_hrms_compliance.overrides.dpdp_access_logger import log_field_access
	from indian_hrms_compliance.overrides.dpdp_purge_scheduler import erase

	doc = frappe.get_doc("Data Erasure Request", name, for_update=True)
	doc.check_permission("write")
	if doc.workflow_state != "Decision Made":
		frappe.throw(_("Erasure can only be executed from 'Decision Made' state."))
	if doc.decision not in ("Approved Full", "Approved Partial"):
		frappe.throw(_("Decision must be Approved Full or Approved Partial."))

	touched = [
		{"doctype": "Employee", "name": doc.employee, "field": field}
		for field in erase("Employee", doc.employee, ERASABLE)
	]
	doc.db_set(
		{
			"erasure_executed_on": today(),
			"erasure_log": json.dumps(touched, indent=2),
			"workflow_state": "Executed",
		},
		update_modified=False,
	)

	# access_type has no 'Erase': the request_context says what it was
	for t in touched:
		log_field_access(
			subject_doctype=t["doctype"],
			subject_record=t["name"],
			subject_employee=doc.employee,
			field_accessed=t["field"],
			access_type="Read",
			request_context=f"DPDP Erasure: {doc.name}",
		)
	return {"touched_count": len(touched), "touched": touched}
