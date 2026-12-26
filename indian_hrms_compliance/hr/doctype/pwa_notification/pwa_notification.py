# Copyright (c) 2023, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt
from urllib.parse import quote

import frappe
from frappe.model.document import Document

import indian_hrms_compliance


class PWANotification(Document):
	def on_update(self):
		indian_hrms_compliance.refetch_resource("indian_hrms_compliance:notifications", self.to_user)

	def after_insert(self):
		from indian_hrms_compliance.api import are_push_notifications_enabled

		# a call to another server: neither the request nor the night's jobs wait for it
		if are_push_notifications_enabled():
			frappe.enqueue(push, queue="short", enqueue_after_commit=True, notification=self.name)

	def send_push_notification(self):
		try:
			from frappe.push_notification import PushNotification

			# Project name is what Frappe's push-notification relay
			# (push-notification-relay.frappe.cloud) keys Firebase project + VAPID
			# config under. The relay only knows pre-registered projects;
			# "indian_hrms_compliance" isn't on its allowlist but "hrms" is, and
			# this app is a fork of Frappe HRMS so reusing the official project
			# is appropriate. Switch to a self-hosted relay if you need
			# Firebase isolation.
			push_notification = PushNotification("hrms")
			if push_notification.is_enabled():
				push_notification.send_notification_to_user(
					self.to_user,
					self.reference_document_type,
					self.message,
					link=self.get_notification_link(),
					icon=f"{frappe.utils.get_url()}/assets/indian_hrms_compliance/manifest/favicon-196.png",
				)
		except ImportError:
			# push notifications are not supported in the current framework version
			pass
		except Exception:
			self.log_error(f"Error sending push notification: {self.name}")

	def get_notification_link(self):
		base_url = f"{frappe.utils.get_url()}/indian_hrms_compliance"

		if self.reference_document_type == "Leave Application":
			return f"{base_url}/leave-applications/{self.reference_document_name}"
		elif self.reference_document_type == "Expense Claim":
			return f"{base_url}/expense-claims/{self.reference_document_name}"
		elif self.reference_document_type == "Attendance Request":
			# no name: a prompt to raise one (missing attendance alerts)
			return f"{base_url}/attendance-requests/{self.reference_document_name or 'new'}"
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
