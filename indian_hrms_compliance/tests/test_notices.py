# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The notice board: who a notice is for, who sees it, who is told, who has read it."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance.api import notices
from indian_hrms_compliance.hr.doctype.hrms_notice import hrms_notice
from indian_hrms_compliance.mixins import pwa_notifications
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, HiringFixtures

READER, OTHER = "notice.reader@example.com", "notice.other@example.com"
BRANCH = "ZZ Notice Branch"


def told_at_once(method, **how):
	"""frappe.enqueue, without the wait for the commit; other jobs are left out."""
	if method is pwa_notifications.send_to_users:
		method(**{k: v for k, v in how.items() if k not in ("queue", "enqueue_after_commit")})


class TestNotices(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(READER, ["Employee"])
		cls.user(OTHER, ["Employee"])
		if not frappe.db.exists("Branch", BRANCH):
			frappe.get_doc({"doctype": "Branch", "branch": BRANCH}).insert()
		cls.parent = (
			frappe.get_doc(
				{
					"doctype": "Department",
					"department_name": "ZZ Notice Works",
					"company": cls.company,
					"is_group": 1,
				}
			)
			.insert()
			.name
		)
		cls.child = (
			frappe.get_doc(
				{
					"doctype": "Department",
					"department_name": "ZZ Notice Line",
					"company": cls.company,
					"parent_department": cls.parent,
				}
			)
			.insert()
			.name
		)
		cls.reader = cls.employee("ZZ Notice Reader", cls.child, cls.op, user_id=READER, branch=BRANCH)
		cls.other = cls.employee("ZZ Notice Other", cls.other_dept, cls.op, user_id=OTHER)
		cls.no_login = cls.employee("ZZ Notice No Login", cls.child, cls.op, branch=BRANCH)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("notices")
		job = patch("frappe.enqueue", side_effect=told_at_once)
		job.start()
		self.addCleanup(job.stop)

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="notices")
		frappe.clear_cache()

	# ------------------------------------------------------------------ helpers
	def notice(self, publish=True, **values):
		doc = frappe.get_doc(
			{"doctype": "HRMS Notice", "title": "ZZ Power cut", "message": "<p>From 2 to 4.</p>", **values}
		).insert()
		if publish:
			doc.submit()
		return doc

	def board(self, user):
		frappe.set_user(user)
		try:
			return [row["name"] for row in notices.get_notices()]
		finally:
			frappe.set_user("Administrator")

	def opened(self, name, user):
		frappe.set_user(user)
		try:
			return notices.open_notice(name)
		finally:
			frappe.set_user("Administrator")

	def told(self, name):
		return set(
			frappe.get_all(
				"PWA Notification",
				filters={"reference_document_type": "HRMS Notice", "reference_document_name": name},
				pluck="to_user",
			)
		)

	# ---------------------------------------------------------------- who sees it
	def test_a_notice_reaches_the_place_it_names_and_the_departments_below(self):
		for values, seen_by_other in (
			({}, True),
			({"for_company": self.company}, True),
			({"for_branch": BRANCH}, False),
			({"for_department": self.child}, False),
			({"for_department": self.parent}, False),
			(
				{"for_department": self.parent, "for_branch": BRANCH, "for_company": self.company},
				False,
			),
		):
			doc = self.notice(**values)
			self.assertIn(doc.name, self.board(READER), values)
			self.assertEqual(doc.name in self.board(OTHER), seen_by_other, values)
			self.assertEqual(OTHER in self.told(doc.name), seen_by_other, values)
			self.assertIn(READER, self.told(doc.name))

	def test_a_draft_a_past_and_a_cancelled_notice_are_off_the_board(self):
		draft = self.notice(publish=False)
		self.assertNotIn(draft.name, self.board(READER))
		self.assertFalse(self.told(draft.name))
		doc = self.notice(show_until=today())
		self.assertIn(doc.name, self.board(READER))  # the last day counts
		doc.db_set("show_until", add_days(today(), -1))
		self.assertNotIn(doc.name, self.board(READER))
		self.assertIsNone(self.opened(doc.name, READER))
		doc.db_set("show_until", None)
		doc.reload()
		doc.cancel()
		self.assertNotIn(doc.name, self.board(READER))
		self.assertIsNone(self.opened(doc.name, READER))

	def test_a_notice_for_everybody_is_not_narrowed_to_the_default_company(self):
		frappe.defaults.set_global_default("company", self.company)
		frappe.clear_cache()
		doc = self.notice()
		self.assertEqual((doc.for_company, doc.for_branch, doc.for_department), (None, None, None))

	def test_who_left_sees_nothing_and_is_not_told(self):
		frappe.db.set_value("Employee", self.reader, "status", "Left")
		doc = self.notice()
		self.assertNotIn(doc.name, self.board(READER))
		self.assertNotIn(READER, self.told(doc.name))

	def test_a_notice_kept_on_top_comes_before_newer_ones(self):
		old = self.notice(pinned=1)
		old.db_set("published_on", add_days(today(), -30))
		new = self.notice()
		board = self.board(READER)
		self.assertLess(board.index(old.name), board.index(new.name))

	def test_the_desk_and_the_attachment_follow_the_board(self):
		doc = self.notice(for_branch=BRANCH)
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "zz-notice.txt",
				"content": frappe.generate_hash(),
				"is_private": 1,
				"attached_to_doctype": "HRMS Notice",
				"attached_to_name": doc.name,
			}
		).insert(ignore_permissions=True)
		for user, sees in ((READER, True), (OTHER, False), (HR_EXEC, True)):
			self.assertEqual(bool(frappe.has_permission("HRMS Notice", "read", doc, user=user)), sees, user)
			self.assertEqual(bool(frappe.has_permission("File", "read", file, user=user)), sees, user)
			frappe.set_user(user)
			self.assertEqual(doc.name in frappe.get_list("HRMS Notice", pluck="name"), sees, user)
			frappe.set_user("Administrator")
		self.assertFalse(frappe.has_permission("HRMS Notice", "write", doc, user=READER))

	# --------------------------------------------------------------- who publishes
	def test_the_hr_manager_publishes_what_the_hr_user_wrote(self):
		frappe.set_user(HR_EXEC)
		doc = self.notice(publish=False)
		self.assertRaises(frappe.PermissionError, doc.submit)
		frappe.set_user(HR_HEAD)
		doc = frappe.get_doc("HRMS Notice", doc.name)
		doc.submit()
		self.assertTrue(doc.published_on)

	def test_hr_of_one_company_writes_to_that_company_only(self):
		second = frappe.db.get_value("Company", {"name": ("!=", self.company)})
		for company in (self.company, second):
			frappe.set_user("Administrator")
			frappe.get_doc(
				{"doctype": "User Permission", "user": HR_HEAD, "allow": "Company", "for_value": company}
			).insert(ignore_permissions=True)
			frappe.set_user(HR_HEAD)
			if company == self.company:  # the only one is filled in
				self.assertEqual(self.notice().for_company, self.company)
		self.assertRaisesRegex(frappe.ValidationError, "Choose the company", self.notice)
		self.assertEqual(self.notice(for_company=self.company).docstatus, 1)

	def test_a_notice_says_something_and_does_not_end_before_it_starts(self):
		self.assertRaisesRegex(frappe.ValidationError, "Write the message", self.notice, message="<p> </p>")
		self.assertRaisesRegex(
			frappe.ValidationError, "in the past", self.notice, show_until=add_days(today(), -1)
		)
		doc = self.notice()
		doc.show_until = add_days(today(), -1)
		self.assertRaisesRegex(frappe.ValidationError, "in the past", doc.save)

	def test_the_department_brings_its_company(self):
		self.assertEqual(self.notice(for_department=self.child).for_company, self.company)
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)})
		self.assertRaisesRegex(
			frappe.ValidationError, "is not one of", self.notice, for_department=self.child, for_company=other
		)

	# ------------------------------------------------------------------- readers
	def test_opening_a_notice_reads_it_once(self):
		doc = self.notice(for_branch=BRANCH)
		frappe.set_user(READER)
		self.assertTrue(next(r for r in notices.get_notices() if r["name"] == doc.name)["is_new"])
		self.assertEqual(notices.open_notice(doc.name)["message"], "<p>From 2 to 4.</p>")
		notices.open_notice(doc.name)
		self.assertFalse(next(r for r in notices.get_notices() if r["name"] == doc.name)["is_new"])
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count("View Log", {"reference_name": doc.name}), 1)

		reach = hrms_notice.get_reach(doc.name)
		self.assertEqual((reach["people"], reach["read"]), (2, 1))
		self.assertEqual([person.name for person in reach["unread"]], [self.no_login])

	def test_an_employee_does_not_learn_who_has_read_it(self):
		doc = self.notice()
		frappe.set_user(READER)
		self.assertRaises(frappe.PermissionError, hrms_notice.get_reach, doc.name)

	def test_the_title_goes_into_the_message_as_text(self):
		doc = self.notice(title="ZZ <b>Tea</b> & snacks")
		message = frappe.db.get_value(
			"PWA Notification", {"reference_document_name": doc.name, "to_user": READER}, "message"
		)
		self.assertNotIn("<b>", message)

	def test_the_push_opens_the_notice(self):
		doc = self.notice()
		name = frappe.db.get_value("PWA Notification", {"reference_document_name": doc.name})
		link = frappe.get_doc("PWA Notification", name).get_notification_link()
		self.assertTrue(link.endswith(f"/indian_hrms_compliance/notices/{doc.name}"))
