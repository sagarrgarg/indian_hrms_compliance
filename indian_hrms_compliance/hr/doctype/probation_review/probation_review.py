# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cstr, getdate

from indian_hrms_compliance.hr.approval_lines import check_works_for, stands_below
from indian_hrms_compliance.hr.utils import hr_of_company


class ProbationReview(Document):
	def validate(self):
		self._validate_period_dates()
		self._validate_extension_days()
		self._validate_employee_status()
		self._compute_new_scheduled_date()
		self._validate_reviewer()

	def _validate_reviewer(self):
		"""Somebody of the company, and nobody who reports to the person under review."""
		if self.docstatus or not self.reviewer or not self.has_value_changed("reviewer"):
			return
		company, user = frappe.db.get_value("Employee", self.employee, ["company", "user_id"])
		if self.reviewer != self.owner:  # HR writes it, and is the reviewer until another is named
			check_works_for(self.reviewer, company)
		if self.reviewer == user or stands_below(self.reviewer, user, company):
			frappe.throw(
				_("{0} cannot be reviewed by themselves or by somebody who reports to them.").format(
					self.employee_name or self.employee
				),
				title=_("Choose another reviewer"),
			)

	def _validate_period_dates(self):
		if self.period_evaluated_from and self.period_evaluated_to:
			if getdate(self.period_evaluated_to) < getdate(self.period_evaluated_from):
				frappe.throw(_("Period 'To' date cannot be before 'From' date."))

	def _validate_extension_days(self):
		if self.recommendation == "Extend Probation":
			if not self.extension_days or self.extension_days <= 0:
				frappe.throw(_("Extension Days must be a positive number when extending probation."))

	def _validate_employee_status(self):
		# Only meaningful for Active employees on probation (or about to be).
		emp_status = frappe.db.get_value("Employee", self.employee, "status")
		if emp_status not in ("Active",):
			frappe.throw(
				_("Probation Review can only be filed for Active Employees. {0} is currently {1}.").format(
					self.employee, emp_status
				)
			)

	def _compute_new_scheduled_date(self):
		if self.recommendation == "Extend Probation" and self.extension_days:
			current = frappe.db.get_value("Employee", self.employee, "scheduled_confirmation_date")
			base = getdate(current) if current else getdate(self.review_date)
			self.new_scheduled_confirmation_date = add_days(base, self.extension_days)
		else:
			self.new_scheduled_confirmation_date = None

	def on_submit(self):
		if self.recommendation == "Confirm":
			self._apply_confirm()
		elif self.recommendation == "Extend Probation":
			self._apply_extend()
		elif self.recommendation == "Release":
			self._apply_release()

		if self.generate_confirmation_letter and self.recommendation in (
			"Confirm",
			"Extend Probation",
			"Release",
		):
			self._create_letter()

		self.close_reminders()

	def on_cancel(self):
		self.put_back()
		# Best-effort: cancel any linked Appointment Letter draft we generated.
		if self.confirmation_letter and frappe.db.exists("Appointment Letter", self.confirmation_letter):
			letter = frappe.get_doc("Appointment Letter", self.confirmation_letter)
			# If it's still draft and was auto-generated, delete it; one that was given stays.
			if getattr(letter, "probation_review", None) == self.name and not letter.get("given_on"):
				frappe.delete_doc(
					"Appointment Letter", letter.name, force=1, ignore_permissions=True
				)
				self.db_set("confirmation_letter", None, update_modified=False)

	def _apply(self, values):
		"""Write the outcome on the Employee, and keep what was there for on_cancel."""
		before = frappe.db.get_value("Employee", self.employee, list(values), as_dict=True)
		frappe.db.set_value("Employee", self.employee, dict(values))  # it adds modified to what it gets
		self.db_set(
			"undo_details",
			frappe.as_json(
				{"before": {f: cstr(v) for f, v in before.items()}, "after": {f: cstr(v) for f, v in values.items()}}
			),
			update_modified=False,
		)

	def put_back(self):
		"""The confirmation fields as they were; one that changed again since stays."""
		undo = frappe.parse_json(self.get("undo_details") or "{}")
		if not undo:
			frappe.msgprint(
				_("Check the Confirmation Status and dates of {0}: this review did not note what was there.").format(
					self.employee_name or self.employee
				),
				indicator="orange",
			)
			return
		now = frappe.db.get_value("Employee", self.employee, list(undo["after"]), as_dict=True)
		values = {f: undo["before"][f] or None for f, v in undo["after"].items() if cstr(now[f]) == v}
		if values:
			frappe.db.set_value("Employee", self.employee, values)

	def close_reminders(self):
		"""The review is in: whoever was asked for it need not write it, and the next reminder,
		before the end of an extension, is a new one."""
		for name in _open_reminders(self.employee):
			frappe.db.set_value("ToDo", name, "status", "Closed")

	def _apply_confirm(self):
		self._apply({"confirmation_status": "Confirmed", "final_confirmation_date": self.review_date})

	def _apply_extend(self):
		self._apply(
			{
				"confirmation_status": "Extended",
				"scheduled_confirmation_date": self.new_scheduled_confirmation_date,
			}
		)

	def _apply_release(self):
		# Mark the Employee. The exit itself is HR's: they raise an Exit Request.
		self._apply({"confirmation_status": "Released"})

	def _create_letter(self):
		"""Create a Draft Appointment Letter typed to the recommendation.
		HR picks the template and finalises content."""
		letter_type_map = {
			"Confirm": "Confirmation",
			"Extend Probation": "Probation Extension",
			"Release": "Release",
		}
		letter_type = letter_type_map[self.recommendation]
		applicant_name = self.employee_name or self.employee
		letter = frappe.get_doc(
			{
				"doctype": "Appointment Letter",
				"applicant_name": applicant_name,
				"employee": self.employee,
				"appointment_date": self.review_date,
				"company": self.company,
				"letter_type": letter_type,
				"probation_review": self.name,
			}
		)
		letter.insert(ignore_permissions=True, ignore_mandatory=True)
		self.db_set("confirmation_letter", letter.name, update_modified=False)
		frappe.msgprint(
			_("Created Draft {0} Letter: {1}. Check the letter body (pick a template if it is empty) and finalise it.").format(
				letter_type, frappe.utils.get_link_to_form("Appointment Letter", letter.name)
			)
		)


def _open_reminders(employee):
	return frappe.get_all(
		"ToDo",
		filters={
			"reference_type": "Employee",
			"reference_name": employee,
			"status": "Open",
			"description": ("like", "%Probation review%"),
		},
		pluck="name",
	)


def create_probation_review_reminders():
	"""Scheduler (daily): for Employees in Probation, extended or not, whose
	scheduled_confirmation_date falls within the lookahead window from today,
	create a ToDo for the reports_to manager + the company's HR Managers, unless a
	reminder ToDo is already open. A submitted review closes them and moves the
	employee out of probation, or its date out of the window.

	The lookahead window is HR Settings.probation_review_reminder_window_days
	(default 30)."""
	from frappe.utils import today

	today_d = getdate(today())
	window = int(
		frappe.db.get_single_value("HR Settings", "probation_review_reminder_window_days") or 30
	)
	if window <= 0:
		window = 30
	cutoff = add_days(today_d, window)

	employees = frappe.get_all(
		"Employee",
		filters={
			"status": "Active",
			"confirmation_status": ("in", ("Probation", "Extended")),
			"scheduled_confirmation_date": ("between", [today_d, cutoff]),
		},
		fields=["name", "employee_name", "company", "scheduled_confirmation_date", "reports_to"],
	)

	for emp in employees:
		if _open_reminders(emp.name):
			continue

		recipients = set()
		if emp.reports_to:
			manager_user = frappe.db.get_value("Employee", emp.reports_to, "user_id")
			if manager_user:
				recipients.add(manager_user)
		recipients.update(hr_of_company(emp.company))

		description = _(
			"Probation review due for <a href='/app/employee/{0}'>{1}</a> by {2}. "
			"Please file a Probation Review."
		).format(emp.name, emp.employee_name or emp.name, emp.scheduled_confirmation_date)

		for user in recipients:
			try:
				frappe.get_doc(
					{
						"doctype": "ToDo",
						"allocated_to": user,
						"description": description,
						"reference_type": "Employee",
						"reference_name": emp.name,
						"date": emp.scheduled_confirmation_date,
						"priority": "Medium",
					}
				).insert(ignore_permissions=True)
			except Exception:
				frappe.log_error(
					title=f"Probation reminder ToDo failed for {emp.name}",
					message=frappe.get_traceback(),
				)
