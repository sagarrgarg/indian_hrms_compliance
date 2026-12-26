# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Disciplinary Action — Phase 5 Stage 3.

The closer of the compliance arc. Receives input from Grievance / POSH
Complaint / direct HR initiation, runs the show-cause → inquiry →
outcome workflow, and fires downstream documents based on outcome:

  Termination / Dismissal → auto-create a draft Exit Request
                           (request_type=Termination, reason=Misconduct)
                           → triggers the full Phase 4 exit chain.
  Written / Final Warning → auto-create Appointment Letter with
                           letter_type='Warning Letter' (requires
                           Phase 5 Stage 4 to seed the type).
  Suspension              → auto-create Salary Withholding for the
                           suspension period.
  PIP                     → currently informational; future hook can
                           create a Probation Review re-trigger.

All triggers are idempotent — re-saving the doc doesn't re-create.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, today
from indian_hrms_compliance.utils.settings import hr_setting as _hr_setting


STATE_DATE_FIELD_MAP = {
	"Show-Cause Issued": "show_cause_issued_on",
	"Response Received": "response_received_on",
	"Under Inquiry": "inquiry_completed_on",
	"Outcome Decided": "outcome_decided_on",
	"Closed": "closed_on",
}


# the reason a warning letter gives; the others are not put in a letter
LETTER_CATEGORY = {
	"Performance": "Performance",
	"Misconduct": "Misconduct",
	"Attendance": "Attendance",
	"Policy Breach": "Policy",
}


class DisciplinaryAction(Document):
	def before_insert(self):
		if not self.workflow_state:
			self.workflow_state = "Initiated"

	def validate(self):
		self._stamp_state_dates()
		self._validate_suspension_dates()

	def on_trash(self):
		"""The grievance that led to this names it, and Frappe deletes neither while the other
		names it. A POSH complaint keeps its action: that record is not deleted."""
		frappe.db.set_value(
			"Employee Grievance",
			{"linked_disciplinary_action": self.name},
			"linked_disciplinary_action",
			None,
		)

	def _stamp_state_dates(self):
		field = STATE_DATE_FIELD_MAP.get(self.workflow_state)
		if field and not self.get(field):
			self.set(field, today())

	def _validate_suspension_dates(self):
		if self.outcome != "Suspension":
			return
		if self.suspension_from and self.suspension_to:
			if getdate(self.suspension_to) < getdate(self.suspension_from):
				frappe.throw(_("Suspension To cannot be before Suspension From."))

	def on_update(self):
		# Fire outcome triggers once workflow lands at Outcome Decided (or Closed
		# if HR went straight there). Idempotent — each trigger checks its own
		# linkage field before creating.
		if self.workflow_state not in ("Outcome Decided", "Closed"):
			return
		if not self.outcome:
			return
		self._trigger_termination()
		self._trigger_warning_letter()
		self._trigger_salary_withholding()
		self._back_link_source()

	def _trigger_termination(self):
		"""A Termination / Dismissal outcome opens a draft Exit Request, with the
		outcome date as the last working day. HR sends it to the HR Head or the MD;
		nothing happens to the employee before they approve."""
		if self.outcome not in ("Termination", "Dismissal"):
			return
		if self.linked_exit_request:
			return  # already triggered
		if not int(_hr_setting("auto_trigger_resignation_on_termination_outcome", 1) or 0):
			return
		from indian_hrms_compliance.hr.doctype.exit_request.exit_request import open_exit_request

		name = open_exit_request(self.employee)
		other = name and frappe.db.get_value("Exit Request", name, "request_type")
		if other and other != "Termination":
			frappe.msgprint(
				_(
					"{0} already has an open Exit Request {1} ({2}), so none was made for the termination. "
					"Call that one off and save this record again."
				).format(
					self.employee_name or self.employee,
					frappe.utils.get_link_to_form("Exit Request", name),
					_(other),
				),
				title=_("Another exit is open"),
				indicator="orange",
			)
			return
		if not name:
			decided_on = self.outcome_decided_on or today()
			exit_request = frappe.get_doc(
				{
					"doctype": "Exit Request",
					"request_type": "Termination",
					"employee": self.employee,
					"submission_date": decided_on,
					"intended_last_working_date": decided_on,
					"reason_category": "Misconduct (Termination)",
					"reason_details": (
						f"Auto-created from Disciplinary Action {self.name}: "
						f"{self.outcome}. {self.outcome_narrative or ''}"
					).strip(),
				}
			)
			exit_request.insert(ignore_permissions=True)
			name = exit_request.name
		self.db_set("linked_exit_request", name, update_modified=False)
		frappe.msgprint(
			_("Exit Request {0} (Termination) is ready to be sent for approval.").format(
				frappe.utils.get_link_to_form("Exit Request", name)
			)
		)

	def _trigger_warning_letter(self):
		if self.outcome not in ("Written Warning", "Final Warning"):
			return
		if self.linked_warning_letter:
			return  # already triggered
		if not int(_hr_setting("auto_trigger_warning_letter", 1) or 0):
			return
		from indian_hrms_compliance.hr.warning_letter import WARNING_TEMPLATE, create_warning_letter

		if not frappe.db.exists("Appointment Letter Template", WARNING_TEMPLATE):
			return  # template not seeded yet — HR can issue from the Employee's Warnings tab
		try:
			name = create_warning_letter(
				self.employee,
				letter_date=self.outcome_decided_on or today(),
				warning_level="Final Warning" if self.outcome == "Final Warning" else None,
				warning_category=LETTER_CATEGORY.get(self.nature_of_misconduct),
				incident_date=self.incident_date,
				incident_details=self.incident_description,
				ignore_permissions=True,
			)
			self.db_set("linked_warning_letter", name, update_modified=False)
			frappe.msgprint(
				_("Created Warning Letter {0} for this outcome.").format(
					frappe.utils.get_link_to_form("Appointment Letter", name)
				)
			)
		except Exception:
			frappe.log_error(
				title=f"Warning Letter auto-create failed: {self.name}",
				message=frappe.get_traceback(),
			)
			frappe.msgprint(
				_("The warning letter was not made. Issue it from the Warnings tab of the employee."),
				indicator="red",
			)

	def _trigger_salary_withholding(self):
		if self.outcome != "Suspension":
			return
		if self.linked_salary_withholding:
			return
		if not (self.suspension_from and self.suspension_to):
			return
		if not int(_hr_setting("auto_trigger_salary_withholding_on_suspension", 1) or 0):
			return
		try:
			# Salary Withholding requires payroll_frequency + cycles. We'll
			# create a single-cycle hold covering the suspension period; HR
			# can extend it manually if needed.
			from frappe.utils import date_diff

			days = max(date_diff(self.suspension_to, self.suspension_from) + 1, 1)
			# Approximate cycles by treating one month per cycle.
			cycles = max(round(days / 30), 1)

			sw = frappe.get_doc(
				{
					"doctype": "Salary Withholding",
					"employee": self.employee,
					"posting_date": self.suspension_from,
					"from_date": self.suspension_from,
					"to_date": self.suspension_to,
					"number_of_withholding_cycles": cycles,
					"reason_for_withholding_salary": (
						f"Suspension per Disciplinary Action {self.name}. "
						f"{self.outcome_narrative or ''}"
					).strip(),
				}
			)
			sw.insert(ignore_permissions=True, ignore_mandatory=True)
			self.db_set("linked_salary_withholding", sw.name, update_modified=False)
			frappe.msgprint(
				_("Created Salary Withholding {0} for the suspension period.").format(
					frappe.utils.get_link_to_form("Salary Withholding", sw.name)
				)
			)
		except Exception:
			frappe.log_error(
				title=f"Salary Withholding auto-create failed: {self.name}",
				message=frappe.get_traceback(),
			)
			frappe.msgprint(
				_("The salary was not held back for the suspension. Make a Salary Withholding by hand."),
				indicator="red",
			)

	def _back_link_source(self):
		"""Update linked Grievance / POSH Complaint with this Disciplinary
		Action — closes the loop visually."""
		if self.linked_grievance:
			frappe.db.set_value(
				"Employee Grievance",
				self.linked_grievance,
				"linked_disciplinary_action",
				self.name,
				update_modified=False,
			)
		if self.linked_posh_complaint:
			frappe.db.set_value(
				"POSH Complaint",
				self.linked_posh_complaint,
				"linked_disciplinary_action",
				self.name,
				update_modified=False,
			)
