# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Casual leave at most two days in a row, no clubbing of casual, sick and earned leave, and
a medical certificate for a longer sick leave."""

import frappe

from indian_hrms_compliance.api import get_pending_approvals
from indian_hrms_compliance.hr.doctype.leave_application.leave_application import is_certificate_missing
from indian_hrms_compliance.patches.v15_0 import leave_limits_of_december_2026
from indian_hrms_compliance.tests.test_hiring_flow import MANAGER, HiringFixtures

CASUAL, SICK, EARNED, UNPAID = "ZZ Casual", "ZZ Sick", "ZZ Earned", "ZZ Unpaid"
WORKER, STRANGER = "leave.limits.worker@example.com", "leave.limits.stranger@example.com"
# 1 November 2026 is a Sunday; the festival is on Wednesday the 18th
MONDAY, SUNDAYS, FESTIVAL = 2, (1, 8, 15, 22, 29), 18


class TestLeaveLimits(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(MANAGER, ["Leave Approver"])
		cls.user(WORKER, ["Employee"])
		cls.user(STRANGER, ["Employee"])
		for name, values in (
			(CASUAL, {"max_continuous_days_allowed": 2, "not_joined_with_other_leave": 1}),
			(SICK, {"certificate_after_days": 2, "not_joined_with_other_leave": 1}),
			(EARNED, {"not_joined_with_other_leave": 1}),
			(UNPAID, {}),
		):
			if not frappe.db.exists("Leave Type", name):
				frappe.get_doc({"doctype": "Leave Type", "leave_type_name": name}).insert()
			# without pay: no allocation is needed to ask for it
			frappe.db.set_value("Leave Type", name, {"is_lwp": 1, "include_holiday": 0, **values})
		holidays = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "ZZ Leave Limits",
				"from_date": "2026-11-01",
				"to_date": "2026-11-30",
				"holidays": [
					*(
						{"holiday_date": cls.day(n), "description": "Sunday", "weekly_off": 1}
						for n in SUNDAYS
					),
					{"holiday_date": cls.day(FESTIVAL), "description": "Festival"},
				],
			}
		).insert()
		cls.worker = cls.employee(
			"ZZ Leave Worker",
			cls.dept,
			cls.op,
			user_id=WORKER,
			holiday_list=holidays.name,
			reports_to=cls.manager,
			leave_approver=cls.manager,
			date_of_joining="2024-01-01",
		)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("leave_limits")

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="leave_limits")

	# ------------------------------------------------------------------ helpers
	@staticmethod
	def day(n):
		return f"2026-11-{n:02d}"

	def leave(self, leave_type, first, last=None, status="Open", **values):
		return frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.worker,
				"company": self.company,
				"leave_type": leave_type,
				"from_date": self.day(first),
				"to_date": self.day(last or first),
				"leave_approver": MANAGER,
				"status": status,
				"follow_via_email": 0,
				**values,
			}
		).insert()

	def refused(self, message, *args, **kwargs):
		self.assertRaisesRegex(frappe.ValidationError, message, self.leave, *args, **kwargs)

	def certificate(self, leave):
		frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "zz-certificate.txt",
				"content": frappe.generate_hash(),
				"is_private": 1,
				"attached_to_doctype": "Leave Application",
				"attached_to_name": leave.name,
			}
		).insert(ignore_permissions=True)

	def approve(self, leave):
		leave = frappe.get_doc("Leave Application", leave.name)
		leave.status = "Approved"
		leave.submit()
		return leave

	# ------------------------------------------------------- two days of casual leave
	def test_casual_leave_is_two_days_in_a_row(self):
		self.leave(CASUAL, MONDAY, 3)
		self.refused("cannot be longer than 2", CASUAL, 9, 11)

	def test_two_applications_do_not_make_it_longer(self):
		self.leave(CASUAL, 5, 6)
		self.refused("cannot be longer than 2", CASUAL, 7)
		self.leave(CASUAL, 10)
		self.leave(CASUAL, 12)  # a working day between

	def test_a_sunday_or_holiday_between_does_not_either_and_is_not_counted(self):
		self.leave(CASUAL, 7)  # Saturday
		monday = self.leave(CASUAL, 9)
		self.assertEqual(monday.get_consecutive_leave_details().total_consecutive_leaves, 2)
		self.refused("cannot be longer than 2", CASUAL, 10)
		self.leave(CASUAL, 16, 17)
		self.refused("cannot be longer than 2", CASUAL, 19)  # over the festival

	def test_a_leave_turned_down_does_not_count(self):
		self.leave(CASUAL, 5, 6).db_set("status", "Rejected")
		self.leave(CASUAL, 7)

	# --------------------------------------------------------------------- clubbing
	def test_casual_sick_and_earned_leave_are_not_clubbed(self):
		self.leave(EARNED, 10, 11)
		self.refused("cannot be clubbed with ZZ Earned", CASUAL, 9)
		self.refused("cannot be clubbed with ZZ Earned", SICK, 12)
		self.leave(CASUAL, 13)
		self.refused("cannot be clubbed with ZZ Casual", SICK, 14)

	def test_a_sunday_does_not_separate_them_a_working_day_does(self):
		self.leave(CASUAL, 7)
		self.refused("cannot be clubbed", EARNED, 9, 11)
		self.leave(EARNED, 10, 11)

	def test_two_halves_of_a_day_are_clubbed_as_well(self):
		half = {"half_day": 1, "half_day_date": self.day(4)}
		self.leave(CASUAL, 4, **half)
		self.refused("cannot be clubbed", SICK, 4, **half)
		self.leave(UNPAID, 4, **half)

	def test_a_type_without_the_tick_may_follow_any(self):
		self.leave(CASUAL, 5, 6)
		self.leave(UNPAID, 7)

	# ----------------------------------------------------------- medical certificate
	def test_more_than_two_days_of_sick_leave_need_a_certificate_to_be_approved(self):
		short = self.leave(SICK, MONDAY, 3)
		self.assertEqual(self.approve(short).docstatus, 1)
		long = self.leave(SICK, 10, 12)  # asking is allowed: somebody ill sends it later
		self.assertRaisesRegex(frappe.ValidationError, "Attach the medical certificate", self.approve, long)
		self.certificate(long)
		self.assertEqual(self.approve(long).docstatus, 1)

	def test_a_second_application_makes_a_sick_leave_longer(self):
		self.approve(self.leave(SICK, 10, 11))
		more = self.leave(SICK, 12)
		self.assertRaisesRegex(frappe.ValidationError, "Attach the medical certificate", self.approve, more)

	def test_the_form_says_so_before_it_is_saved(self):
		def needed(first, last, days, leave=None):
			return is_certificate_missing(self.worker, SICK, self.day(first), self.day(last), days, leave)

		frappe.set_user(WORKER)
		self.assertFalse(needed(10, 11, 2))
		self.assertTrue(needed(10, 12, 3))
		frappe.set_user("Administrator")
		leave = self.leave(SICK, 10, 12)
		self.assertTrue(needed(10, 12, 3, leave.name))
		self.certificate(leave)
		self.assertFalse(needed(10, 12, 3, leave.name))
		frappe.set_user(STRANGER)
		self.assertRaises(frappe.PermissionError, needed, 10, 12, 3)

	def test_the_open_form_knows_the_certificate_is_missing(self):
		leave = self.leave(SICK, 10, 12)
		leave.run_method("onload")
		self.assertTrue(leave.get_onload("certificate_missing"))
		self.certificate(leave)
		leave.run_method("onload")
		self.assertFalse(leave.get_onload("certificate_missing"))

	def test_the_approver_sees_the_certificate_or_that_it_is_missing(self):
		def card(leave):
			frappe.set_user(MANAGER)
			items = {i["name"]: i for i in get_pending_approvals() if i["doctype"] == "Leave Application"}
			frappe.set_user("Administrator")
			return items[leave.name]

		short, long = self.leave(SICK, MONDAY, 3), self.leave(SICK, 10, 12)
		self.assertIsNone(card(short)["note"])
		self.assertIn("medical certificate", card(long)["note"])
		self.certificate(long)
		self.assertIsNone(card(long)["note"])
		self.assertEqual(len(card(long)["files"]), 1)

	# --------------------------------------------------------------- turning down
	def test_what_breaks_a_new_rule_can_still_be_turned_down(self):
		frappe.db.set_value("Leave Type", CASUAL, "max_continuous_days_allowed", 9)
		self.leave(EARNED, 12)
		casual = self.leave(CASUAL, 14, 17)
		frappe.db.set_value("Leave Type", CASUAL, "max_continuous_days_allowed", 2)
		casual.db_set("from_date", self.day(13))
		casual.reload()
		casual.status = "Rejected"
		casual.submit()
		self.assertEqual(casual.docstatus, 1)

	# ------------------------------------------------------------------- the patch
	def test_the_patch_sets_the_usual_leave_types_and_no_others(self):
		names = ("Casual Leave", "Sick Leave", "Earned Leave", "ZZ Study Leave")
		for name in names:
			if not frappe.db.exists("Leave Type", name):
				frappe.get_doc({"doctype": "Leave Type", "leave_type_name": name}).insert()
			frappe.db.set_value(
				"Leave Type",
				name,
				{
					"max_continuous_days_allowed": 3,
					"certificate_after_days": 0,
					"not_joined_with_other_leave": 0,
				},
			)
		leave_limits_of_december_2026.execute()
		fields = ["max_continuous_days_allowed", "certificate_after_days", "not_joined_with_other_leave"]
		held = [frappe.db.get_value("Leave Type", name, fields) for name in names]
		self.assertEqual(held, [(2, 0, 1), (3, 2, 1), (3, 0, 1), (3, 0, 0)])
