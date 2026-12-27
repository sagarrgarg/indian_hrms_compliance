# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Settings > Approvals > Work: whether the employee accepts approved work or is assigned it
directly (hr/work.py: not_accepted)."""

import csv
from unittest.mock import patch

import frappe
from frappe.utils import add_days, formatdate, now_datetime, today

from indian_hrms_compliance.api import command_centre, my_work
from indian_hrms_compliance.hr import work
from indian_hrms_compliance.overrides.employee_master import get_employee_readiness
from indian_hrms_compliance.patches.v15_0 import work_is_accepted_as_before as the_patch
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD
from indian_hrms_compliance.tests.test_scores import ScoreFixtures
from indian_hrms_compliance.tests.test_work import ANNA, SHEET

SETTING = ("HR Settings", "work_acceptance")
LATE = "Work not accepted after a week"
CHECK = "Accepted by the employee"


class AcceptanceFixtures(ScoreFixtures):
	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.db.value_cache.pop, "HR Settings", None)
		self.choose(work.ACCEPTS)

	def choose(self, value):
		frappe.db.set_single_value(*SETTING, value)

	def given(self, from_date="2025-01-01", employee=None, kras=None):
		return self.sheet(employee or self.anna, kras or {self.gst: 100}, from_date)

	def as_anna(self, fn, *args):
		frappe.set_user(ANNA)
		try:
			return fn(*args)
		finally:
			frappe.set_user("Administrator")

	def page(self):
		page = self.as_anna(my_work.get_my_work)
		return [[sheet["name"] for sheet in page[part]] for part in ("to_accept", "assigned")]

	def centre(self):
		rows = command_centre._actions(command_centre.get_scope(self.company))
		return next((row["count"] for row in rows if row["label"] == LATE), 0)

	def check(self):
		"""The item of the employee's checklist: None where there is none."""
		items = [i for c in get_employee_readiness(self.anna)["categories"] for i in c["items"]]
		return next((item["done"] for item in items if item["label"] == CHECK), None)

	def asks(self, doc):
		"""Whether the employee is asked, which every place has to say alike."""
		doc.db_set("approved_on", add_days(now_datetime(), -9))
		asked = doc.name in self.page()[0]
		self.assertEqual(self.page()[1], [] if asked else [doc.name])
		self.assertEqual(self.centre(), int(asked))
		self.assertEqual(work.names_not_accepted([doc.name]), [doc.name] if asked else [])
		self.assertEqual(self.check(), False if asked else None)
		return asked

	def told(self, doc):
		return frappe.get_all(
			"PWA Notification", {"reference_document_name": doc.name, "to_user": ANNA}, pluck="message"
		)


class TestAccepts(AcceptanceFixtures):
	def test_it_is_what_happens_unless_told_otherwise(self):
		self.assertEqual(frappe.get_meta("HR Settings").get_field("work_acceptance").default, work.ACCEPTS)
		frappe.db.delete("Singles", {"doctype": SETTING[0], "field": SETTING[1]})
		frappe.db.value_cache.pop("HR Settings", None)
		self.assertTrue(work.asks_acceptance())
		self.assertTrue(self.asks(self.given()))

	def test_only_the_employee_accepts(self):
		doc = self.given()
		frappe.set_user(HR_HEAD)
		self.refused(work.accept, doc.name, exc=frappe.PermissionError)
		self.as_anna(work.accept, doc.name)
		self.assertTrue(doc.reload().accepted_on)
		self.assertEqual(self.page(), [[], []])
		self.assertEqual((self.centre(), self.check()), (0, True))
		# a second tap changes nothing
		self.assertEqual(self.as_anna(work.accept, doc.name)["accepted_on"], str(doc.accepted_on))


class TestDirect(AcceptanceFixtures):
	def setUp(self):
		super().setUp()
		self.choose(work.DIRECT)

	def test_nothing_asks_anywhere(self):
		doc = self.given()
		self.assertFalse(self.asks(doc))
		self.assertEqual(doc.needs_acceptance, 0)
		self.refused(self.as_anna, work.accept, doc.name, says="nothing to accept")
		self.assertIsNone(doc.reload().accepted_on)

	def test_the_employee_sees_the_work_and_its_weights(self):
		self.given()
		later = self.given(add_days(today(), 20), kras={self.gst: 30, self.tds: 70})
		now, coming = self.as_anna(my_work.get_my_work)["assigned"]
		self.assertEqual([row["weight"] for row in now["kras"]], [100])
		self.assertEqual((coming["name"], [row["weight"] for row in coming["kras"]]), (later.name, [30, 70]))

	def test_jobs_and_scores_do_not_depend_on_it(self):
		job, found = self.job(frequency="Daily"), []
		for value in (work.ACCEPTS, work.DIRECT):
			frappe.db.savepoint("mode")
			self.choose(value)
			self.given()
			self.night("2025-06-02")
			self.days(job, done=3, missed=1)
			found.append((self.given_jobs(job), self.month()))
			frappe.db.rollback(save_point="mode")
			frappe.db.value_cache.pop("HR Settings", None)
		self.assertTrue(found[0][0])
		self.assertEqual(*found)

	def given_jobs(self, job):
		return frappe.get_all(
			"Goal", {"task_template": job.name}, ["employee", "due_date", "status"], order_by="due_date, status"
		)


class TestSwitching(AcceptanceFixtures):
	def test_to_direct_ends_the_question_and_back_asks_again(self):
		doc = self.given()
		self.assertTrue(self.asks(doc))
		self.choose(work.DIRECT)
		self.assertFalse(self.asks(doc))
		self.refused(self.as_anna, work.accept, doc.name, says="nothing to accept")
		self.assertIsNone(doc.reload().accepted_on)
		self.choose(work.ACCEPTS)
		self.assertTrue(self.asks(doc))

	def test_an_accepted_date_stays(self):
		doc = self.given()
		self.as_anna(work.accept, doc.name)
		on = doc.reload().accepted_on
		self.choose(work.DIRECT)
		self.assertEqual(doc.reload().accepted_on, on)
		self.assertIsNone(self.check())
		self.choose(work.ACCEPTS)
		self.assertTrue(self.check())

	def test_work_assigned_in_between_never_asks(self):
		self.choose(work.DIRECT)
		between = self.given()
		self.choose(work.ACCEPTS)
		self.assertFalse(self.asks(between))
		self.refused(self.as_anna, work.accept, between.name, says="nothing to accept")
		after = self.given(today())
		self.assertEqual(self.page()[0], [after.name])

	def test_an_amendment_follows_the_setting_at_its_approval(self):
		for before, after in ((work.ACCEPTS, work.DIRECT), (work.DIRECT, work.ACCEPTS)):
			with self.subTest(after):
				self.choose(before)
				doc = self.given()
				doc.cancel()
				copy = frappe.copy_doc(doc)
				copy.amended_from = doc.name
				# nobody types it in
				copy.needs_acceptance = 1
				copy.insert()
				self.assertEqual(copy.needs_acceptance, 0)
				self.choose(after)
				copy.submit()
				self.assertEqual(copy.reload().needs_acceptance, int(after == work.ACCEPTS))
				copy.cancel()


class TestTelling(AcceptanceFixtures):
	BELL = "frappe.desk.doctype.notification_log.notification_log.enqueue_create_notification"

	def test_one_message_for_each_approval(self):
		future = add_days(today(), 20)
		for value, says in (
			(work.ACCEPTS, "Your work from {0} is ready. Please read and accept it."),
			(work.DIRECT, "Your work from {0} has been assigned. Open Tasks to see it."),
		):
			self.choose(value)
			for day, ends in (("2025-01-01", ""), (future, " It starts on that day, not today.")):
				with self.subTest(value, day=day):
					with patch(self.BELL) as bell:
						doc = self.given(day)
					bell.assert_called_once()
					self.assertEqual(bell.call_args.args[0], [ANNA])
					self.assertEqual(self.told(doc), [says.format(formatdate(day)) + ends])
			for name in frappe.get_all(SHEET, {"employee": self.anna, "docstatus": 1}, pluck="name"):
				frappe.get_doc(SHEET, name).cancel()

	def test_all_work_taken_away_is_told_too(self):
		self.given()
		doc = self.sheet(self.anna, {}, today())
		self.assertIn("no work is assigned to you", self.told(doc)[0])

	def test_the_approval_stands_when_the_message_fails(self):
		for fails in (
			"indian_hrms_compliance.hr.salary_approval.tell",
			"indian_hrms_compliance.hr.doctype.pwa_notification.pwa_notification.PWANotification.after_insert",
		):
			with self.subTest(fails), patch(fails, side_effect=Exception("ZZ down")):
				doc = self.given()
				self.assertEqual(frappe.db.get_value(SHEET, doc.name, "docstatus"), 1)
				doc.cancel()


class TestSetUp(AcceptanceFixtures):
	def test_the_patch_keeps_everything_and_runs_once(self):
		asked, accepted = self.given(), self.given(employee=self.bina)
		draft = self.sheet(self.carl, {self.tds: 100}, submit=False)
		accepted.db_set("accepted_on", now_datetime())
		frappe.db.sql("UPDATE `tabKRA Assignment` SET needs_acceptance = 0")
		frappe.db.delete("Singles", {"doctype": SETTING[0], "field": SETTING[1]})
		frappe.db.value_cache.pop("HR Settings", None)
		the_patch.execute()
		self.assertEqual(frappe.db.get_single_value(*SETTING), work.ACCEPTS)
		flags = [frappe.db.get_value(SHEET, d.name, "needs_acceptance") for d in (asked, accepted, draft)]
		self.assertEqual(flags, [1, 1, 0])
		self.assertTrue(self.asks(asked))
		# HR changes it and assigns something; running the patch again undoes neither
		self.choose(work.DIRECT)
		direct = self.given(today())
		the_patch.execute()
		self.assertEqual(frappe.db.get_single_value(*SETTING), work.DIRECT)
		self.assertEqual(frappe.db.get_value(SHEET, direct.name, "needs_acceptance"), 0)

	def test_who_changes_the_setting_and_where_it_is_kept(self):
		meta = frappe.get_meta("HR Settings")
		self.assertTrue(meta.track_changes)
		self.assertFalse(frappe.has_permission("HR Settings", "write", user=HR_HEAD))
		doc = frappe.get_doc("HR Settings")
		doc.work_acceptance = work.DIRECT
		doc.save()
		last = frappe.get_last_doc("Version", {"ref_doctype": "HR Settings"})
		self.assertIn(["work_acceptance", work.ACCEPTS, work.DIRECT], frappe.parse_json(last.data)["changed"])

	def test_hindi(self):
		with open(frappe.get_app_path("indian_hrms_compliance", "translations", "hi.csv"), encoding="utf-8") as f:
			known = {row[0] for row in csv.reader(f) if row}
		field = frappe.get_meta("HR Settings").get_field("work_acceptance")
		self.assertEqual({field.label, field.description, *field.options.split("\n")} - known, set())
