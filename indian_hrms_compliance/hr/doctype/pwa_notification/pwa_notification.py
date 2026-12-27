# Copyright (c) 2023, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt
from urllib.parse import quote

import frappe
from frappe import _
from frappe.model.document import Document

import indian_hrms_compliance
from indian_hrms_compliance.hr.push import PROJECT


class PWANotification(Document):
	def on_update(self):
		indian_hrms_compliance.refetch_resource("indian_hrms_compliance:notifications", self.to_user)

	def after_insert(self):
		from indian_hrms_compliance.api import are_push_notifications_enabled

		if self.reference_document_type == "Goal":
			self.show_on_the_desk()

		# a call to another server: neither the request nor the night's jobs wait for it
		if are_push_notifications_enabled():
			frappe.enqueue(push, queue="short", enqueue_after_commit=True, notification=self.name)

	def show_on_the_desk(self):
		"""What the app says about a job, on the bell of the desk as well. As an Alert, which
		sends no email. Nothing about it stops the message of the app."""
		from frappe.desk.doctype.notification_settings.notification_settings import is_notifications_enabled

		if frappe.db.get_value("User", self.to_user, "user_type") != "System User":
			return
		if not is_notifications_enabled(self.to_user):
			return
		frappe.db.savepoint("desk_bell")
		try:
			frappe.get_doc(
				{
					"doctype": "Notification Log",
					"type": "Alert",
					"for_user": self.to_user,
					"from_user": self.from_user,
					"subject": self.message,
					"document_type": "Goal",
					"document_name": self.reference_document_name,
					# several jobs in one message: the list
					"link": None if self.reference_document_name else frappe.utils.get_url_to_list("Goal"),
				}
			).insert(ignore_permissions=True)
		except Exception:
			frappe.db.rollback(save_point="desk_bell")
			self.log_error(f"Not shown on the desk: {self.name}")

	def send_push_notification(self):
		try:
			from frappe.push_notification import PushNotification

			push_notification = PushNotification(PROJECT)
			if push_notification.is_enabled():
				sent = push_notification.send_notification_to_user(
					self.to_user,
					_("Job") if self.reference_document_type == "Goal" else self.reference_document_type,
					self.message,
					link=self.get_notification_link(),
					icon=f"{frappe.utils.get_url()}/assets/indian_hrms_compliance/manifest/favicon-196.png",
				)
				if not sent:
					self.log_error(
						f"Push notification not sent: {self.name}",
						f"The relay took no message for {self.to_user}. Their phone or browser may not be "
						"registered: see the report Employees Without App Notifications.",
					)
		except ImportError:
			# push notifications are not supported in the current framework version
			pass
		except Exception:
			self.log_error(f"Error sending push notification: {self.name}")

	def waits_for_reader(self) -> bool:
		"""Whether the message asks somebody else than the doer to decide about the job."""
		job = self.reference_document_name and frappe.db.get_value(
			"Goal", self.reference_document_name, ["employee", "status", "submitted_at", "cannot_do_reason"], as_dict=True
		)
		if not job or frappe.db.get_value("Employee", job.employee, "user_id") == self.to_user:
			return False
		return bool(job.cannot_do_reason or (job.submitted_at and job.status == "In Progress"))

	def get_notification_link(self):
		base_url = f"{frappe.utils.get_url()}/indian_hrms_compliance"

		if self.reference_document_type == "Leave Application":
			return f"{base_url}/leave-applications/{self.reference_document_name}"
		elif self.reference_document_type == "Expense Claim":
			return f"{base_url}/expense-claims/{self.reference_document_name}"
		elif self.reference_document_type == "Attendance Request":
			# no name: a prompt to raise one (missing attendance alerts)
			return f"{base_url}/attendance-requests/{self.reference_document_name or 'new'}"
		elif self.reference_document_type == "Goal" and self.waits_for_reader():
			return f"{base_url}/approvals"
		elif self.reference_document_type == "Goal":
			# Task Instances are Goals under the hood; the PWA routes them at /tasks.
			return f"{base_url}/tasks/{self.reference_document_name or ''}".rstrip("/")
		elif self.reference_document_type in ("KRA Assignment", "Monthly Score"):
			return f"{base_url}/tasks"
		elif self.reference_document_type == "Compliance Filing":
			return f"{base_url}/due/{quote(self.reference_document_name, safe='')}"
		elif self.reference_document_type == "HRMS Notice":
			return f"{base_url}/notices/{self.reference_document_name}"
		elif self.reference_document_type == "Training Event":
			# named by its title, which may hold any character
			return f"{base_url}/training/{quote(self.reference_document_name, safe='')}"

		return base_url


def push(notification: int | str):
	if frappe.db.exists("PWA Notification", notification):
		frappe.get_doc("PWA Notification", notification).send_push_notification()
