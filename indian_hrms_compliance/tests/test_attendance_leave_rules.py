# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Attendance, shifts and leave where they went wrong without a word: punches that arrive late,
night shifts, half days shared by two leaves, days that are paid, schedules with a gap.

Built on its own shifts, holiday list, leave types, users and people, so it runs on any site
with a company.
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, get_datetime, getdate, today

from indian_hrms_compliance.api import approve_request
from indian_hrms_compliance.api.roster import insert_shift
from indian_hrms_compliance.hr import missing_attendance
from indian_hrms_compliance.hr.attendance_lock import PaidPeriodError, guard_leave_application
from indian_hrms_compliance.hr.doctype.attendance.attendance import (
	process_bulk_attendance_in_batches,
	repost_attendance,
)
from indian_hrms_compliance.hr.doctype.employee_checkin.employee_checkin import (
	get_existing_half_day_attendance,
	heal_attendance_for_date,
)
from indian_hrms_compliance.hr.doctype.leave_application.leave_application import (
	get_number_of_leave_days,
)
from indian_hrms_compliance.hr.doctype.leave_encashment.leave_encashment import create_leave_encashment
from indian_hrms_compliance.hr.doctype.leave_ledger_entry.leave_ledger_entry import (
	get_previous_expiry_ledger_entry,
)
from indian_hrms_compliance.hr.doctype.shift_assignment.shift_assignment import (
	mark_expired_shift_assignments_as_inactive,
)
from indian_hrms_compliance.hr.report.time_and_overtime_register.time_and_overtime_register import (
	_compute,
)
from indian_hrms_compliance.tests.utils import HRMSTestSuite

HR = "alr.hr@example.com"
MANAGER = "alr.mgr@example.com"
DAY, NIGHT = "ZZ ALR Day", "ZZ ALR Night"
HOLIDAYS = "ZZ ALR Holidays"
PAID_LEAVE, UNPAID_LEAVE, EARNED = "ZZ ALR Paid", "ZZ ALR Unpaid", "ZZ ALR Earned"
SUNDAY = getdate("2026-11-15")
MONDAY, TUESDAY, WEDNESDAY = (getdate(f"2026-11-{d}") for d in (16, 17, 18))
CHECKIN = "indian_hrms_compliance.hr.doctype.employee_checkin.employee_checkin"
ENCASHMENT = "indian_hrms_compliance.hr.doctype.leave_encashment.leave_encashment"


class TestAttendanceLeaveRules(HRMSTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.flags.mute_emails = True
		cls.company = frappe.db.get_value("Company", {}, "name", order_by="creation asc")
		for email, roles in ((HR, ["HR Manager"]), (MANAGER, ["Employee"])):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
					}
				).insert(ignore_permissions=True)
			frappe.get_doc("User", email).add_roles(*roles)
		frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": HOLIDAYS,
				"from_date": "2026-01-01",
				"to_date": "2027-12-31",
				"holidays": [{"holiday_date": SUNDAY, "description": "Sunday", "weekly_off": 1}],
			}
		).insert()
		for name, start, end in ((DAY, "10:00:00", "19:00:00"), (NIGHT, "22:00:00", "06:00:00")):
			frappe.get_doc(
				{
					"doctype": "Shift Type",
					"name": name,
					"start_time": start,
					"end_time": end,
					"holiday_list": HOLIDAYS,
					"begin_check_in_before_shift_start_time": 60,
					"allow_check_out_after_shift_end_time": 60,
					"determine_check_in_and_check_out": "Alternating entries as IN and OUT during the same shift",
					"working_hours_calculation_based_on": "First Check-in and Last Check-out",
					"working_hours_threshold_for_half_day": 6,
					"working_hours_threshold_for_absent": 3,
					"enable_auto_attendance": 1,
					"process_attendance_after": "2026-11-01",
					"last_sync_of_checkin": "2026-11-30 23:00:00",
				}
			).insert()
		for name, unpaid in ((PAID_LEAVE, 0), (UNPAID_LEAVE, 1)):
			frappe.get_doc({"doctype": "Leave Type", "leave_type_name": name, "is_lwp": unpaid}).insert()
		cls.boss = cls.employee("ZZ ALR Boss", user_id=MANAGER, default_shift=DAY)
		cls.worker = cls.employee("ZZ ALR Worker", default_shift=DAY, reports_to=cls.boss)
		cls.guard = cls.employee("ZZ ALR Guard", default_shift=NIGHT)

	def setUp(self):
		frappe.db.savepoint("attendance_leave_rules")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.flags.current_datetime = None
		frappe.flags.current_date = None
		frappe.db.rollback(save_point="attendance_leave_rules")
		frappe.clear_cache()

	# ----------------------------------------------------------------- builders
	@classmethod
	def employee(cls, first_name, **extra):
		return (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": first_name,
					"company": cls.company,
					"date_of_birth": "1990-05-08",
					"date_of_joining": "2024-01-01",
					"gender": "Female",
					"status": "Active",
					"holiday_list": HOLIDAYS,
					**extra,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def raw(self, doctype, **values):
		"""A document as another day has left it: written without its own checks."""
		doc = frappe.new_doc(doctype)
		doc.update({"employee": self.worker, "company": self.company, "docstatus": 1, **values})
		doc.name = "ZZ-ALR-" + frappe.generate_hash(length=8)
		doc.db_insert()
		return doc

	def punch(self, employee, when):
		return frappe.get_doc({"doctype": "Employee Checkin", "employee": employee, "time": when}).insert(
			ignore_permissions=True
		)

	def mark(self, employee, day, status, **extra):
		doc = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee,
				"attendance_date": day,
				"status": status,
				"company": self.company,
				**extra,
			}
		)
		doc.flags.ignore_validate = True
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc

	def leave(self, employee, from_date, leave_type=PAID_LEAVE, half_day_date=None):
		"""An approved leave of a day with its attendance."""
		doc = self.raw(
			"Leave Application",
			employee=employee,
			leave_type=leave_type,
			from_date=from_date,
			to_date=from_date,
			half_day=1 if half_day_date else 0,
			half_day_date=half_day_date,
			status="Approved",
		)
		doc.update_attendance()
		return doc

	def pay(self, employee, start, end):
		self.raw("Salary Slip", employee=employee, start_date=start, end_date=end, posting_date=end)

	def assign(self, employee, shift, start, end=None):
		doc = frappe.get_doc(
			{
				"doctype": "Shift Assignment",
				"employee": employee,
				"company": self.company,
				"shift_type": shift,
				"start_date": start,
				"end_date": end,
				"status": "Active",
			}
		).insert(ignore_permissions=True)
		doc.submit()
		return doc

	def shift(self, name, **values):
		frappe.db.set_value("Shift Type", name, values)
		frappe.clear_document_cache("Shift Type", name)

	def day(self, employee, day):
		return frappe.db.get_value(
			"Attendance",
			{"employee": employee, "attendance_date": day, "docstatus": 1},
			[
				"name",
				"status",
				"working_hours",
				"leave_type",
				"leave_application",
				"half_day_status",
				"modify_half_day_status",
			],
			as_dict=True,
		)

	# ------------------------------------------------------------- late punches
	def test_a_late_sync_completes_the_day(self):
		self.mark(self.worker, MONDAY, "Absent", shift=DAY)
		self.punch(self.worker, f"{MONDAY} 10:00:00")
		self.punch(self.worker, f"{MONDAY} 14:00:00")
		heal_attendance_for_date(self.worker, DAY, MONDAY)
		day = self.day(self.worker, MONDAY)
		self.assertEqual((day.status, day.working_hours), ("Half Day", 4))
		# the device sends the rest of the day
		self.punch(self.worker, f"{MONDAY} 19:00:00")
		heal_attendance_for_date(self.worker, DAY, MONDAY)
		day = self.day(self.worker, MONDAY)
		self.assertEqual((day.status, day.working_hours), ("Present", 9))
		self.assertEqual(
			frappe.db.count("Attendance", {"employee": self.worker, "attendance_date": MONDAY}), 1
		)

	def test_a_day_marked_by_hand_stays(self):
		name = self.mark(self.worker, MONDAY, "Half Day", shift=DAY, half_day_status="Absent").name
		self.assertIsNone(repost_attendance(self.worker, MONDAY, DAY, "Present", working_hours=9))
		self.assertEqual(frappe.db.get_value("Attendance", name, "status"), "Half Day")

	def test_the_hours_of_another_shift_of_the_day_stay(self):
		morning = self.mark(self.worker, MONDAY, "Present", shift=DAY, working_hours=4)
		self.punch(self.worker, f"{MONDAY} 10:00:00").db_set("attendance", morning.name)
		self.assertIsNone(repost_attendance(self.worker, MONDAY, NIGHT, "Present", working_hours=5))
		self.assertEqual(
			frappe.db.get_value("Attendance", morning.name, ["shift", "working_hours"]), (DAY, 4)
		)
		# with both on the day, the one of the shift is taken
		evening = self.mark(self.worker, MONDAY, "Absent", shift=NIGHT)
		self.assertEqual(
			repost_attendance(self.worker, MONDAY, NIGHT, "Present", working_hours=5), evening.name
		)
		self.assertEqual(frappe.db.get_value("Attendance", morning.name, "working_hours"), 4)

	def test_the_repair_follows_the_rules_of_the_hourly_run(self):
		changes = {
			"paid": lambda: self.pay(self.worker, "2026-11-01", "2026-11-30"),
			"not tracked": lambda: frappe.db.set_value("Employee", self.worker, "attendance_not_tracked", 1),
			"switched off": lambda: self.shift(DAY, enable_auto_attendance=0),
			"before the start": lambda: self.shift(DAY, process_attendance_after="2026-11-20"),
		}
		for label, change in changes.items():
			with self.subTest(label):
				frappe.db.savepoint("repair")
				self.mark(self.worker, MONDAY, "Absent", shift=DAY)
				first = self.punch(self.worker, f"{MONDAY} 10:00:00")
				self.punch(self.worker, f"{MONDAY} 19:00:00")
				change()
				heal_attendance_for_date(self.worker, DAY, MONDAY)
				self.assertEqual(self.day(self.worker, MONDAY).status, "Absent")
				# only a paid day is closed for good, with the reason on the punch
				self.assertEqual(
					frappe.db.get_value("Employee Checkin", first.name, "skip_auto_attendance"),
					1 if label == "paid" else 0,
				)
				frappe.db.rollback(save_point="repair")
				frappe.clear_document_cache("Shift Type", DAY)

	def test_a_running_night_shift_is_not_closed(self):
		for now, when, repaired in (
			(f"{TUESDAY} 01:10:00", f"{TUESDAY} 01:10:00", False),
			(f"{TUESDAY} 09:00:00", f"{TUESDAY} 06:05:00", True),
		):
			frappe.flags.current_datetime = get_datetime(now)
			with patch(f"{CHECKIN}.frappe.enqueue") as enqueue:
				self.punch(self.guard, when)
			jobs = [call for call in enqueue.call_args_list if "heal_attendance_for_date" in str(call)]
			self.assertEqual(bool(jobs), repaired, now)

	# ------------------------------------------------------------ leave and days
	def test_cancelling_a_leave_touches_only_its_own_days(self):
		worked = self.mark(self.worker, TUESDAY, "Half Day", shift=DAY, half_day_status="Absent")
		leave = self.leave(self.worker, MONDAY)
		leave.update({"to_date": WEDNESDAY, "docstatus": 2})
		punch = self.punch(self.worker, f"{MONDAY} 10:00:00")
		punch.db_set("attendance", self.day(self.worker, MONDAY).name)
		leave.cancel_attendance()
		self.assertIsNone(self.day(self.worker, MONDAY))
		self.assertEqual(frappe.db.get_value("Attendance", worked.name, "docstatus"), 1)
		self.assertFalse(frappe.db.get_value("Employee Checkin", punch.name, "attendance"))

	def test_two_leaves_share_a_day(self):
		unpaid = self.leave(self.worker, MONDAY, UNPAID_LEAVE, half_day_date=MONDAY)
		paid = self.leave(self.worker, MONDAY, half_day_date=MONDAY)
		day = self.day(self.worker, MONDAY)
		# payroll still sees the unpaid half, and the other half is settled
		self.assertEqual(
			(day.status, day.leave_type, day.half_day_status, day.modify_half_day_status),
			("Half Day", UNPAID_LEAVE, "Present", 0),
		)
		# the unpaid one is taken back: the paid one keeps its half, the other half is open
		unpaid.docstatus = 2
		unpaid.db_set("docstatus", 2)
		unpaid.cancel_attendance()
		day = self.day(self.worker, MONDAY)
		self.assertEqual(
			(day.status, day.leave_application, day.modify_half_day_status), ("Half Day", paid.name, 1)
		)

	def test_two_unpaid_halves_are_one_unpaid_day(self):
		for taken_back in (0, 1):
			with self.subTest(taken_back):
				frappe.db.savepoint("halves")
				leaves = [
					self.leave(self.worker, MONDAY, UNPAID_LEAVE, half_day_date=MONDAY) for _half in range(2)
				]
				self.assertEqual(self.day(self.worker, MONDAY).status, "On Leave")
				gone, stays = leaves[taken_back], leaves[1 - taken_back]
				gone.docstatus = 2
				gone.db_set("docstatus", 2)
				gone.cancel_attendance()
				day = self.day(self.worker, MONDAY)
				self.assertEqual(
					(day.status, day.leave_application, day.half_day_status, day.modify_half_day_status),
					("Half Day", stays.name, "Present", 1),
				)
				frappe.db.rollback(save_point="halves")

	def test_a_leave_inside_paid_days_is_not_cancelled(self):
		leave = self.leave(self.worker, MONDAY)
		self.pay(self.worker, "2026-11-01", "2026-11-30")
		leave.status = "Cancelled"  # what LeaveApplication.before_cancel has done by then
		with self.assertRaises(PaidPeriodError):
			guard_leave_application(leave, "before_cancel")

	def test_a_half_day_counts_only_on_its_own_day(self):
		def days(from_date, to_date):
			return get_number_of_leave_days(self.worker, PAID_LEAVE, from_date, to_date, 1, TUESDAY)

		self.assertEqual(days(MONDAY, TUESDAY), 1.5)
		self.assertEqual(days(MONDAY, MONDAY), 1)
		self.assertEqual(days(TUESDAY, TUESDAY), 0.5)

	def test_a_cancelled_half_day_takes_no_punches(self):
		leave = self.leave(self.worker, MONDAY, half_day_date=MONDAY)
		self.assertTrue(get_existing_half_day_attendance(self.worker, MONDAY))
		leave.docstatus = 2
		leave.cancel_attendance()
		self.assertFalse(get_existing_half_day_attendance(self.worker, MONDAY))

	def test_the_other_half_waits_for_the_shift_to_end(self):
		for employee, shift, still_open, closed in (
			(self.worker, DAY, f"{MONDAY} 21:00:00", f"{TUESDAY} 21:00:00"),
			(self.guard, NIGHT, f"{TUESDAY} 07:30:00", f"{WEDNESDAY} 07:30:00"),
		):
			self.leave(employee, MONDAY, half_day_date=MONDAY)
			frappe.db.set_value("Attendance", self.day(employee, MONDAY).name, "shift", shift)
			for now, status in ((still_open, "Present"), (closed, "Absent")):
				frappe.flags.current_datetime = get_datetime(now)
				frappe.get_doc("Shift Type", shift).mark_absent_for_half_day_dates(employee)
				self.assertEqual(self.day(employee, MONDAY).half_day_status, status, (shift, now))

	# ---------------------------------------------------------------- allocations
	def test_a_leave_has_no_expiry_entry_to_remove(self):
		self.raw(
			"Leave Ledger Entry",
			leave_type=PAID_LEAVE,
			is_expired=1,
			leaves=-3,
			from_date=MONDAY,
			to_date=MONDAY,
			transaction_type="Leave Allocation",
			transaction_name="ZZ-OTHER",
		)
		ledger = frappe._dict(transaction_name="ZZ-NONE", employee=self.worker, leave_type=PAID_LEAVE)
		self.assertIsNone(get_previous_expiry_ledger_entry(ledger))

	def earned_leave_of_a_joiner(self, joined="2026-06-15"):
		"""Twelve days a year, a day at the end of each month, given on the day after joining."""
		frappe.get_doc(
			{
				"doctype": "Leave Type",
				"leave_type_name": EARNED,
				"is_earned_leave": 1,
				"earned_leave_frequency": "Monthly",
				"allocate_on_day": "Last Day",
				"rounding": "",
			}
		).insert()
		frappe.db.delete("Leave Period")  # rolled back with the test
		period = frappe.get_doc(
			{
				"doctype": "Leave Period",
				"from_date": "2026-04-01",
				"to_date": "2027-03-31",
				"company": self.company,
				"is_active": 1,
			}
		).insert()
		policy = frappe.get_doc(
			{
				"doctype": "Leave Policy",
				"title": "ZZ ALR",
				"leave_policy_details": [{"leave_type": EARNED, "annual_allocation": 12}],
			}
		).insert()
		policy.submit()
		joiner = self.employee("ZZ ALR Joiner", date_of_joining=joined)
		frappe.flags.current_date = add_days(getdate(joined), 1)
		assignment = frappe.get_doc(
			{
				"doctype": "Leave Policy Assignment",
				"employee": joiner,
				"leave_policy": policy.name,
				"assignment_based_on": "Leave Period",
				"leave_period": period.name,
				"effective_from": period.from_date,
				"effective_to": period.to_date,
			}
		).insert()
		assignment.submit()
		name = frappe.db.get_value("Leave Allocation", {"leave_policy_assignment": assignment.name})
		return frappe.get_doc("Leave Allocation", name), period

	def test_a_joiner_earns_from_the_joining_date(self):
		allocation, period = self.earned_leave_of_a_joiner()
		# automatic encashment needs the period
		self.assertEqual(allocation.leave_period, period.name)
		schedule = allocation.earned_leave_schedule
		self.assertEqual(getdate(schedule[0].allocation_date), getdate("2026-06-30"))
		self.assertAlmostEqual(schedule[0].number_of_leaves, 16 / 30, 2)
		self.assertEqual([row.number_of_leaves for row in schedule[1:3]], [1, 1])
		self.assertEqual(len(schedule), 10)

	def test_encashment_counts_adjustments_and_survives_a_bad_row(self):
		allocation, period = self.earned_leave_of_a_joiner()
		doc = frappe.new_doc("Leave Encashment")
		doc.update({"employee": allocation.employee, "leave_type": EARNED})
		self.assertEqual(doc.get_leaves_adjusted(allocation), 0)
		self.raw(
			"Leave Ledger Entry",
			employee=allocation.employee,
			leave_type=EARNED,
			leaves=-2,
			transaction_type="Leave Adjustment",
			transaction_name="ZZ-ADJ",
			from_date=allocation.from_date,
			to_date=allocation.to_date,
		)
		self.assertEqual(doc.get_leaves_adjusted(allocation), -2)

		bad = frappe._dict(
			employee=allocation.employee, leave_type="ZZ no such type", to_date=allocation.to_date
		)
		with patch(f"{ENCASHMENT}.get_assigned_salary_structure", return_value="ZZ"):
			create_leave_encashment([bad])  # logged, not raised: the others go on
		self.assertFalse(frappe.db.exists("Leave Encashment", {"employee": allocation.employee}))

	# --------------------------------------------------------------------- shifts
	def test_a_shift_stays_active_until_its_last_night_is_marked(self):
		recent = self.assign(self.guard, NIGHT, add_days(today(), -9), add_days(today(), -2))
		old = self.assign(self.worker, DAY, add_days(today(), -9), add_days(today(), -4))
		mark_expired_shift_assignments_as_inactive()
		self.assertEqual(frappe.db.get_value("Shift Assignment", recent.name, "status"), "Active")
		self.assertEqual(frappe.db.get_value("Shift Assignment", old.name, "status"), "Inactive")

	def test_a_cancelled_attendance_does_not_hold_the_shift(self):
		shift = self.assign(self.worker, DAY, MONDAY, WEDNESDAY)
		self.mark(self.worker, MONDAY, "Present", shift=DAY).cancel()
		shift.reload()
		shift.cancel()
		self.assertEqual(shift.docstatus, 2)

	def schedule(self, frequency="Every 2 Weeks"):
		schedule = frappe.get_doc(
			{
				"doctype": "Shift Schedule",
				"name": "ZZ ALR Schedule",
				"shift_type": DAY,
				"frequency": frequency,
				"repeat_on_days": [{"day": day} for day in ("Monday", "Tuesday")],
			}
		).insert()
		return frappe.get_doc(
			{
				"doctype": "Shift Schedule Assignment",
				"employee": self.worker,
				"company": self.company,
				"shift_schedule": schedule.name,
				"shift_status": "Active",
				"enabled": 1,
				"create_shifts_after": add_days(MONDAY, -1),
			}
		).insert()

	def shifts_of(self, assignment):
		return [
			(str(row.start_date), str(row.end_date))
			for row in frappe.get_all(
				"Shift Assignment",
				filters={"shift_schedule_assignment": assignment.name, "docstatus": 1},
				fields=["start_date", "end_date"],
				order_by="start_date",
			)
		]

	def test_every_second_week_stays_every_second_week(self):
		doc = self.schedule()
		doc.create_shifts("2026-11-16", "2026-12-06")
		# the daily job goes on from there, in the same weeks
		doc.create_shifts("2026-12-07", "2026-12-20")
		self.assertEqual(
			self.shifts_of(doc),
			[("2026-11-16", "2026-11-17"), ("2026-11-30", "2026-12-01"), ("2026-12-14", "2026-12-15")],
		)

	def test_a_schedule_goes_on_after_a_day_with_another_shift(self):
		frappe.db.set_single_value("HR Settings", "allow_multiple_shift_assignments", 0)
		self.assign(self.worker, NIGHT, "2026-11-24", "2026-11-24")
		doc = self.schedule("Every Week")
		frappe.db.savepoint("strict")
		with self.assertRaises(frappe.ValidationError):
			doc.create_shifts("2026-11-16", "2026-12-06")
		frappe.db.rollback(save_point="strict")
		doc.create_shifts("2026-11-16", "2026-12-06", skip_overlaps=True)
		self.assertEqual(
			self.shifts_of(doc),
			[("2026-11-16", "2026-11-17"), ("2026-11-23", "2026-11-23"), ("2026-11-30", "2026-12-01")],
		)

	def test_a_shift_may_be_asked_for_again_after_a_refusal(self):
		dates = {"shift_type": DAY, "from_date": MONDAY, "to_date": TUESDAY}
		refused = self.raw("Shift Request", status="Rejected", **dates)
		again = frappe.new_doc("Shift Request")
		again.update({"employee": self.worker, "company": self.company, **dates})
		self.assertEqual(again.get_overlapping_dates(), [])
		refused.db_set("status", "Approved")
		self.assertEqual(len(again.get_overlapping_dates()), 1)

	def test_the_roster_checks_who_makes_a_shift_longer(self):
		self.assign(self.worker, DAY, MONDAY, TUESDAY)
		args = (self.worker, self.company, DAY, str(WEDNESDAY), str(WEDNESDAY), "Active")
		frappe.set_user(MANAGER)
		with self.assertRaises(frappe.PermissionError):
			insert_shift(*args)
		frappe.set_user(HR)
		insert_shift(*args)
		self.assertEqual(
			frappe.get_all("Shift Assignment", {"employee": self.worker, "docstatus": 1}, pluck="end_date"),
			[WEDNESDAY],
		)

	# ------------------------------------------------------- requests and alerts
	def test_the_reporting_manager_approves_without_an_hr_role(self):
		request = frappe.get_doc(
			{
				"doctype": "Attendance Request",
				"employee": self.worker,
				"company": self.company,
				"from_date": MONDAY,
				"to_date": MONDAY,
				"reason": "On Duty",
			}
		).insert(ignore_permissions=True)
		frappe.set_user(MANAGER)
		with patch("frappe.db.commit"):
			approve_request("Attendance Request", request.name)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Attendance Request", request.name, "docstatus"), 1)
		self.assertEqual(self.day(self.worker, MONDAY).status, "Present")

	def test_a_shift_without_an_end_is_found_for_a_request(self):
		self.assign(self.worker, NIGHT, "2026-11-01")
		doc = frappe.new_doc("Attendance Request")
		doc.update({"employee": self.worker, "from_date": MONDAY, "to_date": TUESDAY})
		self.assertEqual(doc.get_active_shifts(), [NIGHT])

	def test_a_refused_request_does_not_hide_a_missing_day(self):
		request = self.raw(
			"Attendance Request",
			docstatus=0,
			from_date=MONDAY,
			to_date=MONDAY,
			reason="On Duty",
			status="Rejected",
		)
		day = (self.worker, MONDAY)
		self.assertNotIn(day, missing_attendance.get_covered_dates([self.worker], MONDAY, MONDAY))
		request.db_set("status", "Open")
		self.assertIn(day, missing_attendance.get_covered_dates([self.worker], MONDAY, MONDAY))

	def test_night_workers_are_asked_about_the_night_before(self):
		sent = {}
		settings = frappe._dict(mode="Daily", notify_employee=1)
		with (
			patch.object(missing_attendance, "get_settings", return_value=settings),
			patch.object(
				missing_attendance,
				"notify_employees",
				lambda rows: sent.update({row.name: row.dates for row in rows}),
			),
		):
			missing_attendance.send_missing_attendance_alerts(WEDNESDAY)
		self.assertEqual(sent[self.worker], [TUESDAY])
		self.assertEqual(sent[self.guard], [MONDAY])

	def test_bulk_marking_says_which_days_were_refused(self):
		self.pay(self.worker, MONDAY, MONDAY)
		refused = process_bulk_attendance_in_batches(
			frappe._dict(employee=self.worker, status="Present", unmarked_days=[str(MONDAY), str(TUESDAY)])
		)
		self.assertEqual([str(day) for day, reason in refused], [str(MONDAY)])
		self.assertIn("salary slip", refused[0][1].lower())
		self.assertEqual(self.day(self.worker, TUESDAY).status, "Present")

	# ------------------------------------------------------------------- overtime
	def test_the_overtime_of_a_week_over_two_months_is_booked_once(self):
		settings = frappe._dict(lunch_hours=0, daily=9, weekly=48, assumed_hours=7, day_hours=8)

		def overtime(hours, first=None):
			"""``hours`` from Monday 30 November on."""
			rows = [
				frappe._dict(
					employee="E",
					attendance_date=add_days("2026-11-30", n),
					working_hours=worked,
					status="Present",
				)
				for n, worked in enumerate(hours)
			]
			data = _compute(rows, settings, {}, set(), first=getdate(first) if first else None)
			return data[0]["ot_hours"] if data else 0

		for week in ([9] * 6, [11, 8, 8, 8, 8, 8], [8, 8, 8, 8, 8, 11], [4] * 6):
			with self.subTest(week):
				november, december = overtime(week[:1]), overtime(week, first="2026-12-01")
				self.assertEqual(november + december, overtime(week))
		self.assertEqual(overtime([9] * 6, first="2026-12-01"), 6)
