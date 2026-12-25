# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""An employee's training in the app (api/training.py) and the messages about it."""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from indian_hrms_compliance.api import training
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HiringFixtures
from indian_hrms_compliance.tests.test_notices import told_at_once

LEARNER, OTHER = "training.learner@example.com", "training.other@example.com"


class TestTrainingApp(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(LEARNER, ["Employee"])
		cls.user(OTHER, ["Employee"])
		cls.learner = cls.employee("ZZ Training Learner", cls.dept, cls.op, user_id=LEARNER)
		cls.other = cls.employee("ZZ Training Other", cls.dept, cls.op, user_id=OTHER)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("training")
		job = patch("frappe.enqueue", side_effect=told_at_once)
		job.start()
		self.addCleanup(job.stop)

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="training")

	# ------------------------------------------------------------------ helpers
	def event(self, title="ZZ Fire drill", starts_in=24, people=None, submit=True, **values):
		start = add_to_date(now_datetime(), hours=starts_in)
		doc = frappe.get_doc(
			{
				"doctype": "Training Event",
				"event_name": title,
				"event_status": "Scheduled",
				"type": "Workshop",
				"company": self.company,
				"trainer_name": "ZZ Trainer",
				"location": "ZZ Yard",
				"start_time": start,
				"end_time": add_to_date(start, hours=2),
				"introduction": "<p>Bring shoes.</p>",
				"employees": [{"employee": employee} for employee in people or [self.learner]],
				**values,
			}
		).insert()
		if submit:
			doc.submit()
		return doc

	def mine(self, user=LEARNER):
		frappe.set_user(user)
		try:
			data = training.get_my_training()
			return [r["name"] for r in data["coming"]], [r["name"] for r in data["over"]]
		finally:
			frappe.set_user("Administrator")

	def one(self, name, user=LEARNER):
		frappe.set_user(user)
		try:
			return training.get_training(name)
		finally:
			frappe.set_user("Administrator")

	def give(self, name, text="ZZ Useful", user=LEARNER):
		frappe.set_user(user)
		try:
			return training.give_feedback(name, text)
		finally:
			frappe.set_user("Administrator")

	def messages(self, user=LEARNER):
		return frappe.get_all(
			"PWA Notification",
			filters={"to_user": user, "reference_document_type": "Training Event"},
			pluck="message",
			order_by="creation",
		)

	# --------------------------------------------------------------------- list
	def test_an_employee_sees_their_own_training_only(self):
		coming, over = self.event(), self.event("ZZ Last month", starts_in=-700)
		draft = self.event("ZZ Draft", submit=False)
		self.assertEqual(self.mine(), ([coming.name], [over.name]))
		self.assertEqual(self.mine(OTHER), ([], []))
		self.assertIsNone(self.one(coming.name, OTHER))
		self.assertIsNone(self.one(draft.name))
		self.assertEqual(self.one(coming.name)["introduction"], "<p>Bring shoes.</p>")
		self.assertRaises(frappe.PermissionError, self.give, over.name, user=OTHER)

	def test_the_next_one_is_first_and_the_latest_one_over_is_first(self):
		self.event("ZZ B", starts_in=48)
		self.event("ZZ A", starts_in=24)
		self.event("ZZ D", starts_in=-48)
		self.event("ZZ C", starts_in=-24)
		self.assertEqual(self.mine(), (["ZZ A", "ZZ B"], ["ZZ C", "ZZ D"]))

	def test_attendance_is_said_once_hr_has_closed_the_training(self):
		doc = self.event(starts_in=-5)
		self.assertIsNone(self.one(doc.name)["attendance"])
		doc.event_status = "Completed"
		doc.save()
		self.assertEqual(self.one(doc.name)["attendance"], "Present")

	# ----------------------------------------------------------------- feedback
	def test_feedback_is_given_once_after_the_training(self):
		doc = self.event()
		self.assertFalse(self.one(doc.name)["can_give_feedback"])
		self.assertRaises(frappe.ValidationError, self.give, doc.name)
		over = self.event("ZZ Over", starts_in=-5)
		self.assertRaisesRegex(frappe.ValidationError, "Write your feedback", self.give, over.name, "  ")
		answer = self.give(over.name)
		self.assertEqual((answer["feedback"], answer["can_give_feedback"]), ("ZZ Useful", False))
		self.assertRaises(frappe.ValidationError, self.give, over.name)
		again = frappe.get_doc(
			{
				"doctype": "Training Feedback",
				"training_event": over.name,
				"employee": self.learner,
				"feedback": "ZZ Again",
			}
		)
		self.assertRaisesRegex(frappe.ValidationError, "already given", again.insert)

	def test_who_was_absent_gives_none_and_hr_marks_that_after_the_training(self):
		doc = self.event(starts_in=-5, people=[self.learner, self.other])
		doc.employees[0].attendance = "Absent"
		doc.event_status = "Completed"
		doc.save()
		self.assertEqual(self.one(doc.name)["attendance"], "Absent")
		self.assertRaises(frappe.ValidationError, self.give, doc.name)
		self.assertTrue(self.one(doc.name, OTHER)["can_give_feedback"])

	# ------------------------------------------------------------------- result
	def test_a_result_shows_when_submitted_and_closes_the_training(self):
		doc = self.event(starts_in=-5, people=[self.learner, self.other])
		self.give(doc.name)
		result = frappe.get_doc(
			{
				"doctype": "Training Result",
				"training_event": doc.name,
				"employees": [
					{"employee": self.learner, "grade": "ZZ A", "hours": 2},
					{"employee": self.other, "grade": "ZZ B", "hours": 1},
				],
			}
		).insert()
		self.assertIsNone(self.one(doc.name)["result"])
		result.submit()
		self.assertEqual(self.one(doc.name)["result"]["grade"], "ZZ A")
		self.assertEqual(self.one(doc.name, OTHER)["result"]["grade"], "ZZ B")
		doc.reload()
		self.assertEqual(doc.event_status, "Completed")
		self.assertEqual([row.status for row in doc.employees], ["Feedback Submitted", "Completed"])

	# ----------------------------------------------------------------- messages
	def test_people_are_told_when_planned_added_cancelled_and_over(self):
		doc = self.event()
		self.assertEqual(len(self.messages()), 1)
		self.assertIn("ZZ Yard", self.messages()[0])
		doc.append("employees", {"employee": self.other})
		doc.save()
		self.assertEqual((len(self.messages()), len(self.messages(OTHER))), (1, 1))
		doc.event_status = "Completed"
		doc.save()
		self.assertIn("Give your feedback", self.messages()[-1])
		doc.event_status = "Cancelled"
		doc.save()
		self.assertIn("is cancelled", self.messages()[-1])

	def test_a_cancelled_document_says_so_and_a_past_one_says_nothing(self):
		doc = self.event()
		doc.cancel()
		self.assertIn("is cancelled", self.messages()[-1])
		self.assertIsNone(self.one(doc.name))
		before = len(self.messages())
		self.event("ZZ Entered late", starts_in=-50).cancel()
		self.assertEqual(len(self.messages()), before)

	def test_the_push_opens_the_training_whatever_its_name(self):
		doc = self.event("ZZ Fire & rescue / part 1")
		name = frappe.db.get_value(
			"PWA Notification", {"reference_document_type": "Training Event", "to_user": LEARNER}
		)
		link = frappe.get_doc("PWA Notification", name).get_notification_link()
		self.assertTrue(link.endswith("/training/ZZ%20Fire%20%26%20rescue%20%2F%20part%201"), link)
		self.assertEqual(self.one(doc.name)["name"], doc.name)

	def test_the_email_links_to_the_app(self):
		doc = self.event()
		notification = frappe.get_doc("Notification", "Training Scheduled")
		context = {
			"doc": doc,
			"frappe": frappe._dict(utils=frappe.utils.safe_exec.get_safe_globals().frappe.utils),
		}
		notification.load_standard_properties(context)
		mail = frappe.render_template(notification.message, context)
		self.assertIn("/indian_hrms_compliance/training/ZZ", mail)
		self.assertNotIn("/app/training-event", mail)

	def test_hr_user_marks_attendance_after_submission(self):
		doc = self.event(starts_in=-5)
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Training Event", doc.name)
		self.assertEqual(doc.employees[0].meta.get_field("attendance").allow_on_submit, 1)
