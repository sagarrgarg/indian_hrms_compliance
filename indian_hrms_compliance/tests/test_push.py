# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Push messages: registering a device, the list of who has none, what is logged when one is not
sent, and what the app and the bell of the desk say about a job. The app's own side of it is in
frontend/tests/push.test.js."""

from unittest.mock import patch

import frappe
from frappe.push_notification import PushNotification
from frappe.utils import add_days, now_datetime, today

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import push
from indian_hrms_compliance.hr.report.employees_without_app_notifications.employees_without_app_notifications import (
	execute,
)
from indian_hrms_compliance.hr.salary_approval import tell
from indian_hrms_compliance.mixins.pwa_notifications import tell_quietly
from indian_hrms_compliance.tests.test_hiring_flow import MANAGER
from indian_hrms_compliance.tests.test_scores import ScoreFixtures
from indian_hrms_compliance.tests.test_work import ANNA, BINA
from indian_hrms_compliance.utils.settings import seed_missing_defaults

RECORD = "Push Registration"


class PushFixtures(ScoreFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.delete(RECORD)
		frappe.cache.delete_value("push_registration_failed")
		for method, answer in (("is_enabled", True), ("add_token", (True, "ok"))):
			patcher = patch.object(PushNotification, method, return_value=answer)
			setattr(self, method, patcher.start())
			self.addCleanup(patcher.stop)

	def logged(self, title):
		return frappe.get_all("Error Log", {"method": ("like", f"%{title}%")}, pluck="error")


class TestRegistration(PushFixtures):
	def test_a_registration_that_went_through_is_kept_once_for_a_user(self):
		frappe.set_user(ANNA)
		self.assertEqual(push.subscribe("T1"), {"success": True, "message": "ok"})
		self.add_token.assert_called_once_with(ANNA, "T1")
		frappe.db.set_value(RECORD, {"user": ANNA}, "registered_on", add_days(now_datetime(), -9))
		push.subscribe("T1")
		(registered_on,) = frappe.get_all(RECORD, {"user": ANNA}, pluck="registered_on")
		self.assertEqual(str(registered_on.date()), today())

	def test_a_refusal_is_told_and_keeps_the_last_success(self):
		frappe.set_user(ANNA)
		push.subscribe("T1")
		before = frappe.db.get_value(RECORD, {"user": ANNA}, "registered_on")
		self.add_token.return_value = (False, "no such project")
		self.assertEqual(push.subscribe("T2"), {"success": False, "message": "no such project"})
		self.assertEqual(frappe.db.get_value(RECORD, {"user": ANNA}, "registered_on"), before)
		frappe.set_user(BINA)
		push.subscribe("T3")
		self.assertFalse(frappe.db.exists(RECORD, {"user": BINA}))

	def test_a_relay_that_is_down_is_one_entry_an_hour(self):
		self.add_token.side_effect = ConnectionError("down")
		had = len(self.logged("Push registration failed"))
		for user in (ANNA, BINA):
			frappe.set_user(user)
			self.assertIs(push.subscribe("T1")["success"], False)
		self.assertEqual(len(self.logged("Push registration failed")), had + 1)

	def test_a_site_without_push_asks_nobody(self):
		self.is_enabled.return_value = False
		self.assertIs(push.subscribe("T1")["success"], False)
		self.add_token.assert_not_called()

	def test_only_a_post_registers_and_employees_do_not_read_the_records(self):
		self.assertEqual(list(frappe.allowed_http_methods_for_whitelisted_func[push.subscribe]), ["POST"])
		self.assertNotIn(push.subscribe, frappe.guest_methods)
		frappe.set_user(ANNA)
		self.assertFalse(frappe.has_permission(RECORD, "read"))

	def test_hr_settings_says_whether_the_app_needs_them(self):
		frappe.db.delete("Singles", {"doctype": "HR Settings", "field": "push_notifications_required"})
		frappe.db.value_cache.pop("HR Settings", None)
		seed_missing_defaults()  # as migrate does
		self.addCleanup(frappe.db.value_cache.pop, "HR Settings", None)
		frappe.set_user(ANNA)
		with patch.object(api, "are_push_notifications_enabled", return_value=1):
			self.assertEqual(push.get_rules(), {"enabled": True, "compulsory": True}, "unless told otherwise")
			for value in (0, 1):
				frappe.db.set_single_value("HR Settings", "push_notifications_required", value)
				self.assertIs(push.get_rules()["compulsory"], bool(value))
		with patch.object(api, "are_push_notifications_enabled", return_value=0):
			self.assertIs(push.get_rules()["enabled"], False)
		self.assertNotIn(push.get_rules, frappe.guest_methods)

	def test_the_list_for_hr(self):
		def shown():
			return {row.employee: row.why for row in execute({"company": self.company})[1]}

		self.assertIn("not allowed", shown()[self.anna])
		push._remember(ANNA)
		self.assertNotIn(self.anna, shown())
		self.assertIn(self.bina, shown())
		frappe.db.set_value("User", BINA, "enabled", 0)
		self.assertIn("disabled", shown()[self.bina])
		frappe.db.set_value("Employee", self.bina, "user_id", None)
		self.assertIn("no login", shown()[self.bina])
		frappe.db.set_value("Employee", self.bina, "is_virtual_employee", 1)
		self.assertNotIn(self.bina, shown())
		frappe.db.set_value("Employee", self.bina, {"is_virtual_employee": 0, "status": "Left"})
		self.assertNotIn(self.bina, shown())

	def test_the_list_shows_no_address(self):
		columns, rows = execute({})
		self.assertNotIn("user_id", [column["fieldname"] for column in columns])
		self.assertFalse([row for row in rows if ANNA in map(str, row.values())])


class TestSending(PushFixtures):
	def note(self, doctype="HRMS Task", name=None):
		return tell_quietly(ANNA, "ZZ told", doctype, name)

	def test_a_message_the_relay_did_not_take_is_logged(self):
		note = self.note()
		title = f"Push notification not sent: {note.name}"
		with patch.object(PushNotification, "send_notification_to_user", return_value=True) as send:
			note.send_push_notification()
			self.assertEqual(self.logged(title), [])
			send.return_value = False
			note.send_push_notification()
		(error,) = self.logged(title)
		self.assertIn("Employees Without App Notifications", error)

	def test_nothing_is_logged_on_a_site_without_push(self):
		self.is_enabled.return_value = False
		note = self.note()
		with patch.object(PushNotification, "send_notification_to_user") as send:
			note.send_push_notification()
		send.assert_not_called()
		self.assertEqual(self.logged(f"not sent: {note.name}"), [])


class TestJobs(PushFixtures):
	def setUp(self):
		super().setUp()
		self.sheet(self.anna, {self.gst: 100})
		frappe.db.set_value("User", MANAGER, "user_type", "System User")

	def given(self, **values):
		return self.goal(self.job(**values), today(), status="Pending")

	def told(self, user, goal):
		return frappe.get_all(
			"PWA Notification", {"to_user": user, "reference_document_name": goal.name}, ["name", "message"]
		)

	def bell(self, user, **filters):
		return frappe.get_all(
			"Notification Log", {"for_user": user, "document_type": "Goal", **filters}, ["subject", "document_name", "link", "type"]
		)

	def test_the_approver_is_told_when_a_job_is_handed_in(self):
		goal = self.given(requires_approval=1)
		goal.db_set("approver_user", MANAGER)
		frappe.set_user(ANNA)
		self.assertTrue(api.complete_task_instance(goal.name)["requires_approval"])
		(note,) = self.told(MANAGER, goal)
		self.assertIn("waits for your approval", note.message)
		self.assertIn(goal.goal_name, note.message)
		link = frappe.get_doc("PWA Notification", note.name).get_notification_link()
		self.assertTrue(link.endswith("/approvals"), link)
		# handed in again before anybody looked: they know
		api.complete_task_instance(goal.name)
		self.assertEqual(len(self.told(MANAGER, goal)), 1)
		# sent back and done again: a new question
		frappe.set_user(MANAGER)
		api.reject_request("Goal", goal.name, "Once more")
		frappe.set_user(ANNA)
		api.complete_task_instance(goal.name)
		self.assertEqual(len(self.told(MANAGER, goal)), 2)

	def test_nobody_is_told_of_a_job_without_approval(self):
		goal = self.given()
		frappe.set_user(ANNA)
		api.complete_task_instance(goal.name)
		self.assertEqual(self.told(MANAGER, goal), [])

	def test_a_job_opens_as_a_job_for_whoever_does_it(self):
		goal = self.given(requires_approval=1)
		goal.db_set({"status": "In Progress", "submitted_at": now_datetime()})
		note = tell_quietly(ANNA, "ZZ", "Goal", goal.name)
		self.assertTrue(note.get_notification_link().endswith(f"/tasks/{goal.name}"))

	def test_the_bell_of_the_desk_shows_it_too(self):
		goal = self.given()
		with patch("frappe.desk.doctype.notification_log.notification_log.send_notification_email") as mail:
			tell_quietly(MANAGER, "ZZ about <b>one</b>", "Goal", goal.name, from_user=ANNA)
			tell_quietly(MANAGER, "ZZ about three", "Goal", None, from_user=ANNA)
			tell_quietly(MANAGER, "ZZ something else", "HRMS Task", None, from_user=ANNA)
		mail.assert_not_called()
		(one,) = self.bell(MANAGER, document_name=goal.name)
		self.assertEqual((one.subject, one.type), ("ZZ about <b>one</b>", "Alert"))
		(many,) = self.bell(MANAGER, subject="ZZ about three")
		self.assertIn("goal", many.link)
		self.assertFalse(frappe.db.exists("Notification Log", {"subject": "ZZ something else"}))

	def test_the_bell_says_it_once(self):
		goal = self.given()
		tell(MANAGER, "ZZ cannot be done", frappe.get_doc("Goal", goal.name))
		self.assertEqual(len(self.bell(MANAGER, document_name=goal.name)), 1)
		self.assertEqual(len(self.told(MANAGER, goal)), 1)

	def test_the_bell_keeps_to_the_settings_of_the_user(self):
		goal = self.given()
		frappe.db.set_value("User", MANAGER, "user_type", "Website User")
		tell_quietly(MANAGER, "ZZ", "Goal", goal.name)
		frappe.db.set_value("User", MANAGER, "user_type", "System User")
		with patch(
			"frappe.desk.doctype.notification_settings.notification_settings.is_notifications_enabled",
			return_value=False,
		):
			tell_quietly(MANAGER, "ZZ", "Goal", goal.name)
		self.assertEqual(self.bell(MANAGER, document_name=goal.name), [])

	def test_a_bell_that_fails_does_not_stop_the_app(self):
		goal = self.given()
		with patch(
			"frappe.desk.doctype.notification_log.notification_log.NotificationLog.after_insert",
			side_effect=frappe.ValidationError("ZZ"),
		):
			note = tell_quietly(MANAGER, "ZZ", "Goal", goal.name)
		self.assertTrue(frappe.db.exists("PWA Notification", note.name))
		self.assertEqual(self.bell(MANAGER, document_name=goal.name), [])
