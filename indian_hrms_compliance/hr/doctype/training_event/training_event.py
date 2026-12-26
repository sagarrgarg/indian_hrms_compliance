# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import escape_html, format_datetime, get_datetime, now_datetime, time_diff_in_seconds

from erpnext.setup.doctype.employee.employee import get_employee_emails

from indian_hrms_compliance.mixins.pwa_notifications import tell


class TrainingEvent(Document):
	def validate(self):
		self.set_employee_emails()
		self.validate_period()

	def on_submit(self):
		self.tell_of_training(self.employees)

	def on_update_after_submit(self):
		self.set_status_for_attendees()
		self.tell_of_changes()

	def on_cancel(self):
		self.tell_of_cancellation()

	def set_employee_emails(self):
		self.employee_emails = ", ".join(get_employee_emails([d.employee for d in self.employees]))

	def validate_period(self):
		if time_diff_in_seconds(self.end_time, self.start_time) <= 0:
			frappe.throw(_("End time cannot be before start time"))

	def set_status_for_attendees(self):
		if self.event_status == "Completed":
			for employee in self.employees:
				if employee.attendance == "Present" and employee.status != "Feedback Submitted":
					employee.status = "Completed"

		elif self.event_status == "Scheduled":
			for employee in self.employees:
				if employee.status != "Feedback Submitted":
					employee.status = "Open"

		self.db_update_all()

	# the app shows employees their own training (api/training.py); these messages open it

	def tell_of_changes(self):
		before = self.get_doc_before_save()
		if not before:
			return
		if self.event_status != before.event_status:
			if self.event_status == "Cancelled":
				self.tell_of_cancellation()
			elif self.event_status == "Completed":
				self._tell(
					[row for row in self.employees if row.status == "Completed"],
					_("How was the training {0}? Give your feedback in the app."),
				)
		if self.event_status == "Scheduled":
			invited = {row.employee for row in before.employees}
			self.tell_of_training([row for row in self.employees if row.employee not in invited])

	def tell_of_training(self, rows):
		if self.event_status == "Scheduled" and get_datetime(self.end_time) > now_datetime():
			self._tell(rows, _("Training {0}: {1}, {2}."))

	def tell_of_cancellation(self):
		if get_datetime(self.end_time) > now_datetime():
			self._tell(self.employees, _("The training {0} on {1} is cancelled."))

	def _tell(self, rows, message):
		employees = [row.employee for row in rows if row.employee]
		if not employees:
			return
		tell(
			frappe.get_all(
				"Employee", filters={"name": ("in", employees), "status": "Active"}, pluck="user_id"
			),
			message.format(
				frappe.bold(escape_html(self.event_name)),
				format_datetime(self.start_time, "d MMM, h:mm a"),
				escape_html(self.location),
			),
			self,
			refetch="indian_hrms_compliance:my_training",
		)
