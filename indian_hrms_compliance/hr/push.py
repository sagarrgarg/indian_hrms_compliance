# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The phone or browser of a user, registered for the push messages of the app.

The app registers it again each time it opens (frontend/public/frappe-push-notification.js), so a
registration that was lost comes back by itself.
Push Registration keeps when each user's last one went through. Who has none is in the report
Employees Without App Notifications.
"""

import frappe
from frappe import _
from frappe.utils import now_datetime

from indian_hrms_compliance.utils.settings import hr_setting

# Frappe's relay (push-notification-relay.frappe.cloud) keeps the Firebase project and the VAPID
# key under a project name, and knows only names registered with it. "indian_hrms_compliance" is
# not one of them; "hrms" is, and this app is a fork of Frappe HRMS. The app uses the same name.
PROJECT = "hrms"


@frappe.whitelist()
def get_rules() -> dict:
	"""What the app asks for (frontend/src/data/pushGate.js): whether the site sends push messages,
	and whether the app opens only with them allowed (HR Settings)."""
	from indian_hrms_compliance.api import are_push_notifications_enabled

	return {
		"enabled": bool(are_push_notifications_enabled()),
		"compulsory": bool(hr_setting("push_notifications_required")),
	}


@frappe.whitelist(methods=["POST"])
def subscribe(fcm_token: str) -> dict:
	"""Register the device of the user. success is what the relay said, not only that it answered."""
	try:
		from frappe.push_notification import PushNotification

		relay = PushNotification(PROJECT)
		if not relay.is_enabled():
			return {"success": False, "message": _("Push notifications are turned off on this site.")}
		success, message = relay.add_token(frappe.session.user, fcm_token)
	except Exception:
		_log_once_an_hour()
		return {"success": False, "message": _("The notification service could not be reached.")}
	if success:
		_remember(frappe.session.user)
	return {"success": bool(success), "message": message}


def _log_once_an_hour():
	"""Every phone asks when the app opens: a relay that is down is one entry, not hundreds."""
	key = "push_registration_failed"
	if not frappe.cache.get_value(key):
		frappe.cache.set_value(key, 1, expires_in_sec=3600)
		frappe.log_error(title="Push registration failed")


def _remember(user):
	values = {"registered_on": now_datetime()}
	name = frappe.db.get_value("Push Registration", {"user": user})
	if not name:
		try:
			frappe.get_doc({"doctype": "Push Registration", "user": user, **values}).insert(
				ignore_permissions=True
			)
			return
		except frappe.UniqueValidationError:  # two devices at the same moment
			frappe.clear_last_message()
			name = frappe.db.get_value("Push Registration", {"user": user})
	frappe.db.set_value("Push Registration", name, values)
