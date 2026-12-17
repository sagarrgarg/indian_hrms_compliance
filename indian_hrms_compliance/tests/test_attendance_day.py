"""Everyday attendance (SOP HR-03): the day of each person on the org chart, who may see it,
the days a submitted salary slip has paid staying closed, and HR's daily rows.

Built on its own shift, holiday list, users and people, so it runs on any site with a company.
"""

import frappe
from frappe.utils import add_days, getdate, today

from indian_hrms_compliance.api import command_centre as cc
from indian_hrms_compliance.hr.attendance_lock import (
	PaidPeriodError,
	guard_attendance_request,
	guard_leave_application,
	paid_dates,
)
from indian_hrms_compliance.hr.doctype.employee_checkin.employee_checkin import mark_attendance_and_link_log
from indian_hrms_compliance.hr.page.organizational_chart.organizational_chart import (
	get_chart_attendance,
	get_person_days,
)
from indian_hrms_compliance.tests.utils import HRMSTestSuite

HR = "att.hr@example.com"
MANAGER = "att.mgr@example.com"
STAFF = "att.staff@example.com"
STRANGER = "att.nobody@example.com"
SHIFT = "ZZ Att Day"
HOLIDAYS = "ZZ Att Holidays"
PAST = getdate("2026-11-10")  # a Tuesday, worked
HOLIDAY = getdate("2026-11-12")
PAID_FROM, PAID_TO = getdate("2026-10-01"), getdate("2026-10-31")


class TestAttendanceDay(HRMSTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.flags.mute_emails = True
		cls.company = frappe.db.get_value("Company", {}, "name", order_by="creation asc")
		for email, roles in ((HR, ["HR Manager"]), (MANAGER, []), (STAFF, []), (STRANGER, [])):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
					}
				).insert(ignore_permissions=True)
			if roles:
				frappe.get_doc("User", email).add_roles(*roles)
		if not frappe.db.exists("Holiday List", HOLIDAYS):
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": HOLIDAYS,
					"from_date": "2026-01-01",
					"to_date": "2027-12-31",
					"holidays": [{"holiday_date": HOLIDAY, "description": "ZZ fair"}],
				}
			).insert()
		if not frappe.db.exists("Shift Type", SHIFT):
			frappe.get_doc(
				{
					"doctype": "Shift Type",
					"name": SHIFT,
					"start_time": "10:00:00",
					"end_time": "19:00:00",
					"enable_late_entry_marking": 1,
					"late_entry_grace_period": 15,
					"holiday_list": HOLIDAYS,
				}
			).insert()
		cls.boss = cls.employee("ZZ Att Boss", user_id=MANAGER, default_shift=SHIFT)
		cls.late = cls.employee("ZZ Att Late", reports_to=cls.boss, user_id=STAFF, default_shift=SHIFT)
		cls.early = cls.employee("ZZ Att Early", reports_to=cls.boss, default_shift=SHIFT)
		cls.away = cls.employee("ZZ Att Away", reports_to=cls.boss, default_shift=SHIFT)
		cls.missing = cls.employee("ZZ Att Missing", reports_to=cls.boss, default_shift=SHIFT)
		cls.loose = cls.employee("ZZ Att Loose")  # no shift, no manager

	def setUp(self):
		# each test starts from the class's people: what one marks, the next does not see
		frappe.db.savepoint("attendance_day")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="attendance_day")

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

	def punch(self, employee, when, log_type=None):
		return frappe.get_doc(
			{"doctype": "Employee Checkin", "employee": employee, "time": when, "log_type": log_type}
		).insert(ignore_permissions=True)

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
		).insert(ignore_permissions=True)
		doc.submit()
		return doc

	def leave(self, employee, from_date, to_date):
		doc = frappe.new_doc("Leave Application")
		doc.update(
			{
				"employee": employee,
				"leave_type": frappe.db.get_value("Leave Type", {}, "name") or "Casual Leave",
				"from_date": from_date,
				"to_date": to_date,
				"status": "Approved",
				"company": self.company,
				"docstatus": 1,
			}
		)
		doc.name = frappe.generate_hash(length=10)
		doc.db_insert()
		return doc

	def pay(self, employee, start=PAID_FROM, end=PAID_TO):
		"""A submitted salary slip for the period: all the lock looks at."""
		doc = frappe.new_doc("Salary Slip")
		doc.update(
			{
				"employee": employee,
				"company": self.company,
				"start_date": start,
				"end_date": end,
				"posting_date": end,
				"docstatus": 1,
			}
		)
		doc.name = "ZZ-ATT-" + frappe.generate_hash(length=8)
		doc.db_insert()
		return doc

	# ------------------------------------------------------------- the paid lock
	def test_paid_days_are_closed_to_attendance(self):
		self.pay(self.early)
		self.assertEqual(len(paid_dates(self.early, "2026-09-25", "2026-10-05")), 5)
		with self.assertRaisesRegex(PaidPeriodError, "already submitted"):
			self.mark(self.early, "2026-10-14", "Present")
		# the day after the slip is open
		self.mark(self.early, "2026-11-02", "Present")

	def test_marked_day_cannot_be_cancelled_once_paid(self):
		marked = self.mark(self.away, "2026-10-20", "Absent")
		self.pay(self.away)
		with self.assertRaises(PaidPeriodError):
			marked.cancel()

	def test_requests_and_leave_inside_paid_days_are_refused(self):
		self.pay(self.missing)
		request = frappe._dict(employee=self.missing, from_date="2026-10-30", to_date="2026-11-02")
		with self.assertRaises(PaidPeriodError):
			guard_attendance_request(request)
		with self.assertRaises(PaidPeriodError):
			guard_leave_application(frappe._dict(request, status="Approved"))
		# a rejected application changes no day
		guard_leave_application(frappe._dict(request, status="Rejected"))
		guard_attendance_request(frappe._dict(request, from_date="2026-11-01"))
		events = frappe.get_hooks("doc_events")
		for doctype, path in (
			("Attendance", "guard_attendance"),
			("Attendance Request", "guard_attendance_request"),
			("Leave Application", "guard_leave_application"),
		):
			for event in ("before_submit", "before_cancel"):
				hooked = events[doctype][event]
				hooked = hooked if isinstance(hooked, list) else [hooked]
				self.assertIn(f"indian_hrms_compliance.hr.attendance_lock.{path}", hooked, (doctype, event))

	def test_a_late_punch_for_a_paid_day_is_skipped(self):
		self.pay(self.boss)
		log = self.punch(self.boss, "2026-10-15 10:05:00", "IN")
		self.assertIsNone(
			mark_attendance_and_link_log([log], "Present", getdate("2026-10-15"), 8, shift=SHIFT)
		)
		self.assertEqual(frappe.db.get_value("Employee Checkin", log.name, "skip_auto_attendance"), 1)
		self.assertFalse(
			frappe.db.exists("Attendance", {"employee": self.boss, "attendance_date": "2026-10-15"})
		)

	def test_auto_attendance_leaves_paid_days_alone(self):
		shift = frappe.get_doc("Shift Type", SHIFT)
		shift.enable_auto_attendance = 1
		shift.process_attendance_after = "2026-10-26"
		shift.save()
		self.pay(self.loose, PAID_FROM, PAID_TO)
		frappe.db.set_value("Employee", self.loose, "default_shift", SHIFT)
		frappe.flags.current_datetime = frappe.utils.get_datetime("2026-11-05 23:00:00")
		try:
			dates = [getdate(d) for d in shift.get_dates_for_attendance(self.loose)]
		finally:
			frappe.flags.current_datetime = None
		self.assertTrue(dates, "the open days after the slip are still marked")
		self.assertTrue(all(d > PAID_TO for d in dates), dates)

	# --------------------------------------------------------- the day on the chart
	def test_today_from_the_punches(self):
		now = today()
		self.punch(self.late, f"{now} 10:20:00")
		self.punch(self.boss, f"{now} 10:14:00")  # inside the 15 minutes of grace
		self.punch(self.early, f"{now} 09:55:00")
		self.punch(self.early, f"{now} 18:30:00")
		self.leave(self.away, now, now)
		day = get_chart_attendance(self.company)
		self.assertTrue(day["today"])
		people = day["people"]
		self.assertEqual(
			(people[self.late]["s"], people[self.late]["late"], people[self.late]["in"]), ("in", 1, "10:20")
		)
		self.assertEqual(
			(people[self.early]["s"], people[self.early]["late"], people[self.early]["out"]),
			("out", 0, "18:30"),
		)
		self.assertEqual((people[self.boss]["s"], people[self.boss]["late"]), ("in", 0))
		self.assertEqual(people[self.away]["s"], "leave")
		self.assertEqual((people[self.missing]["s"], people[self.missing]["starts"]), ("not_in", "10:00"))
		self.assertEqual(people[self.loose]["s"], "no_shift")

	def test_a_past_day_from_the_attendance_marked(self):
		self.mark(self.late, PAST, "Present", late_entry=1, in_time=f"{PAST} 10:31:00")
		self.mark(self.early, PAST, "Absent")
		self.mark(self.boss, PAST, "Half Day")
		people = get_chart_attendance(self.company, str(PAST))["people"]
		self.assertEqual(
			(people[self.late]["s"], people[self.late]["late"], people[self.late]["in"]),
			("present", 1, "10:31"),
		)
		self.assertEqual(people[self.early]["s"], "absent")
		self.assertEqual(people[self.boss]["s"], "half")
		self.assertEqual(people[self.missing]["s"], "not_marked")
		self.assertEqual(get_chart_attendance(self.company, str(HOLIDAY))["people"][self.missing]["s"], "off")
		# a day still to come is shown as today
		self.assertTrue(get_chart_attendance(self.company, str(add_days(today(), 3)))["today"])

	def test_each_person_sees_what_they_may(self):
		frappe.set_user(HR)
		self.assertTrue(
			{self.boss, self.late, self.loose} <= set(get_chart_attendance(self.company)["people"])
		)
		frappe.set_user(MANAGER)
		self.assertEqual(
			set(get_chart_attendance()["people"]), {self.boss, self.late, self.early, self.away, self.missing}
		)
		frappe.set_user(STAFF)
		self.assertEqual(set(get_chart_attendance()["people"]), {self.late})
		frappe.set_user(STRANGER)
		self.assertEqual(get_chart_attendance()["people"], {})

	def test_the_last_days_of_one_person(self):
		self.mark(self.late, add_days(today(), -2), "Absent")
		frappe.set_user(MANAGER)
		days = get_person_days(self.late, 5)
		self.assertEqual([d["date"] for d in days], [str(add_days(today(), n)) for n in range(-4, 1)])
		self.assertEqual(days[2]["s"], "absent")
		frappe.set_user(STAFF)
		with self.assertRaises(frappe.PermissionError):
			get_person_days(self.early)

	# --------------------------------------------------------- HR's daily rows
	def test_hr_daily_rows(self):
		scope = cc.get_scope(self.company)
		self.assertIn(self.loose, cc._without_shift(scope))
		self.assertNotIn(self.late, cc._without_shift(scope))

		yesterday = add_days(today(), -1)
		lone = self.punch(self.missing, f"{yesterday} 10:02:00")
		self.punch(self.early, f"{yesterday} 10:00:00")
		self.punch(self.early, f"{yesterday} 19:01:00")
		found = cc._single_punches(scope)
		self.assertIn(lone.name, found)
		self.assertFalse(
			set(found) & set(frappe.get_all("Employee Checkin", {"employee": self.early}, pluck="name"))
		)
		frappe.get_doc(
			{
				"doctype": "Attendance Request",
				"employee": self.missing,
				"company": self.company,
				"from_date": yesterday,
				"to_date": yesterday,
				"reason": "On Duty",
			}
		).insert(ignore_permissions=True)
		self.assertNotIn(lone.name, cc._single_punches(scope))

		month = cc.get_scope(self.company, month=str(PAST))
		for day in ("2026-11-03", "2026-11-04"):
			self.mark(self.late, day, "Present", late_entry=1)
		self.assertNotIn(self.late, cc._late_often(month))
		self.mark(self.late, "2026-11-05", "Present", late_entry=1)
		self.assertIn(self.late, cc._late_often(month))
