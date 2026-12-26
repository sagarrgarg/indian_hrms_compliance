# Copyright (c) 2023, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt
import frappe
from frappe import bold

import indian_hrms_compliance


def tell(users, message, doc, refetch=None):
	"""An app notification, and the push that goes with it, to each of the users: once the save
	is through, and away from it, as there may be hundreds. `message` is HTML. `refetch` names
	the cached list of the app that shows the change."""
	users = sorted({user for user in users if user})
	if users:
		frappe.enqueue(
			send_to_users,
			queue="long",
			enqueue_after_commit=True,
			users=users,
			message=message,
			doctype=doc.doctype,
			name=doc.name,
			sender=frappe.session.user,
			refetch=refetch,
		)


def send_to_users(users, message, doctype, name, sender=None, refetch=None):
	for user in frappe.get_all("User", filters={"name": ("in", users), "enabled": 1}, pluck="name"):
		frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": user,
				"from_user": sender,
				"message": message,
				"reference_document_type": doctype,
				"reference_document_name": name,
			}
		).insert(ignore_permissions=True)
		if refetch:
			indian_hrms_compliance.refetch_resource(refetch, user)


def tell_quietly(to_user, message, ref_type, ref_name, from_user=None):
	"""An app notification that must never stop what it is about, nor leave its own errors on the
	screen (a push that fails, a mail account not set up). Returns the notice, or None."""
	shown = len(frappe.local.message_log or [])
	try:
		return frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": to_user,
				"from_user": from_user or frappe.session.user or "Administrator",
				"message": message,
				"reference_document_type": ref_type,
				"reference_document_name": ref_name,
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.local.message_log = (frappe.local.message_log or [])[:shown]
		frappe.log_error(title=f"App notification failed: {ref_type}", message=frappe.get_traceback())


class PWANotificationsMixin:
	"""Mixin class for managing PWA updates"""

	def notify_approval_status(self):
		"""Send Leave Application, Expense Claim & Shift Request Approval status notification - to employees"""
		status_field = self._get_doc_status_field()
		status = self.get(status_field)

		if self.has_value_changed(status_field) and status in ["Approved", "Rejected"]:
			from_user = frappe.session.user
			from_user_name = self._get_user_name(from_user)
			to_user = self._get_employee_user()

			if from_user == to_user:
				return

			notification = frappe.new_doc("PWA Notification")
			notification.from_user = from_user
			notification.to_user = to_user

			notification.message = f"{bold('Your')} {bold(self.doctype)} {self.name} has been {bold(status)} by {bold(from_user_name)}"

			notification.reference_document_type = self.doctype
			notification.reference_document_name = self.name
			notification.insert(ignore_permissions=True)

	def notify_approver(self):
		"""Send new Leave Application, Expense Claim & Shift Request request notification - to approvers"""
		from_user = self._get_employee_user()
		to_user = self._get_doc_approver()

		if not to_user or from_user == to_user:
			return

		notification = frappe.new_doc("PWA Notification")
		notification.message = (
			f"{bold(self.employee_name)} raised a new {bold(self.doctype)} for approval: {self.name}"
		)
		notification.from_user = from_user
		notification.to_user = to_user

		notification.reference_document_type = self.doctype
		notification.reference_document_name = self.name
		notification.insert(ignore_permissions=True)

	def _get_doc_status_field(self) -> str:
		APPROVAL_STATUS_FIELD = {
			"Leave Application": "status",
			"Expense Claim": "approval_status",
			"Shift Request": "status",
		}
		return APPROVAL_STATUS_FIELD[self.doctype]

	def _get_doc_approver(self) -> str:
		APPROVER_FIELD = {
			"Leave Application": "leave_approver",
			"Expense Claim": "expense_approver",
			"Shift Request": "approver",
		}
		approver_field = APPROVER_FIELD[self.doctype]
		return self.get(approver_field)

	def _get_employee_user(self) -> str:
		return frappe.db.get_value("Employee", self.employee, "user_id", cache=True)

	def _get_user_name(self, user) -> str:
		return frappe.db.get_value("User", user, "full_name", cache=True)
