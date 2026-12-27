"""Remote work and directors in everyday attendance (SOP HR-03).

A punch from the phone counts only for yourself, now, with your location, on a shift
that allows the phone; HR and punch machines are not touched. A person whose
attendance is not tracked (a director) gets nothing marked, shows 'Not tracked' on the
chart, is paid for every unmarked day, and only an HR Manager can set that.

Built on its own shifts, holiday list, users and people, so it runs on any site with a company.
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, getdate, now_datetime, today

from indian_hrms_compliance.api import command_centre as cc
from indian_hrms_compliance.hr.missing_attendance import get_missing_attendance
from indian_hrms_compliance.hr.page.organizational_chart.organizational_chart import (
	get_chart_attendance,
	get_person_days,
)
from indian_hrms_compliance.hr.phone_punch import PhonePunchError, guard_checkin
from indian_hrms_compliance.tests.utils import HRMSTestSuite

HR_MANAGER = "pp.hrm@example.com"
HR_USER = "pp.hru@example.com"
FIELD_USER = "pp.field@example.com"
OFFICE_USER = "pp.office@example.com"
LOOSE_USER = "pp.loose@example.com"
FIELD, OFFICE = "ZZ PP Field", "ZZ PP Office"
HOLIDAYS = "ZZ PP Holidays"
WEEK = [getdate(f"2026-11-0{d}") for d in range(2, 7)]  # Monday to Friday, worked


class TestPhonePunchAndDirectors(HRMSTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.flags.mute_emails = True
		cls.company = frappe.db.get_value("Company", {}, "name", order_by="creation asc")
		for email, roles in (
			(HR_MANAGER, ["HR Manager"]),
			(HR_USER, ["HR User"]),
			(FIELD_USER, ["Employee"]),
			(OFFICE_USER, ["Employee"]),
			(LOOSE_USER, ["Employee"]),
		):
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
		if not frappe.db.exists("Holiday List", HOLIDAYS):
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": HOLIDAYS,
					"from_date": "2026-01-01",
					"to_date": "2027-12-31",
					"holidays": [{"holiday_date": "2026-11-08", "description": "ZZ Sunday", "weekly_off": 1}],
				}
			).insert()
		for name, phone in ((FIELD, 1), (OFFICE, 0)):
			if not frappe.db.exists("Shift Type", name):
				frappe.get_doc(
					{
						"doctype": "Shift Type",
						"name": name,
						"start_time": "10:00:00",
						"end_time": "19:00:00",
						"holiday_list": HOLIDAYS,
					}
				).insert()
			# location tracking off: the phone rule asks for the location by itself
			frappe.db.set_value(
				"Shift Type",
				name,
				{"allow_employee_checkin_from_mobile_app": phone, "allow_geolocation_tracking": 0},
			)
		cls.field = cls.employee("ZZ PP Field", user_id=FIELD_USER, default_shift=FIELD)
		cls.office = cls.employee("ZZ PP Office", user_id=OFFICE_USER, default_shift=OFFICE)
		cls.loose = cls.employee("ZZ PP Loose", user_id=LOOSE_USER)
		cls.director = cls.employee("ZZ PP Director", default_shift=OFFICE, attendance_not_tracked=1)
		cls.chair = cls.employee("ZZ PP Chair", attendance_not_tracked=1)  # no shift, no punches

	def setUp(self):
		frappe.db.savepoint("phone_punch")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="phone_punch")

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
					"gender": "Male",
					"status": "Active",
					"holiday_list": HOLIDAYS,
					"create_user_permission": 0,
					**extra,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def phone(self, user, employee, minutes=0, **extra):
		"""A punch posted the way the phone app posts it, as that user."""
		frappe.set_user(user)
		try:
			doc = {
				"doctype": "Employee Checkin",
				"employee": employee,
				"log_type": "IN",
				"time": add_to_date(now_datetime(), minutes=minutes),
				"latitude": 28.4595,
				"longitude": 77.0266,
				**extra,
			}
			return frappe.get_doc(doc).insert()
		finally:
			frappe.set_user("Administrator")

	def refused(self, message, user, employee, **extra):
		with self.assertRaisesRegex(PhonePunchError, message):
			self.phone(user, employee, **extra)

	# --------------------------------------------------------- punches from the phone
	def test_a_phone_punch_counts_for_yourself_now_with_location(self):
		doc = self.phone(FIELD_USER, self.field)
		self.assertEqual(doc.employee, self.field)
		self.assertFalse(doc.device_id)

	def test_a_phone_punch_is_refused_otherwise(self):
		# somebody else's record is not even open to an employee
		self.assertRaises(frappe.PermissionError, self.phone, FIELD_USER, self.office)
		someone_else = frappe._dict(employee=self.office, is_new=lambda: True)
		frappe.set_user(FIELD_USER)
		with self.assertRaisesRegex(PhonePunchError, "only for yourself"):
			guard_checkin(someone_else)
		frappe.set_user("Administrator")
		# inside the shift window the check-in itself asks first; outside it, this rule does
		with self.assertRaisesRegex(frappe.ValidationError, "needs your location|Latitude and longitude"):
			self.phone(FIELD_USER, self.field, latitude=0, longitude=0)
		late = frappe._dict(employee=self.field, time=now_datetime(), shift=None, is_new=lambda: True)
		frappe.set_user(FIELD_USER)
		with self.assertRaisesRegex(PhonePunchError, "needs your location"):
			guard_checkin(late)
		frappe.set_user("Administrator")
		self.refused("punch machine", FIELD_USER, self.field, device_id="gate-1")
		self.refused("machine only", OFFICE_USER, self.office)
		self.refused("no shift today", LOOSE_USER, self.loose)

	def test_a_phone_punch_takes_the_time_it_is_now(self):
		# the time an employee sends is not theirs to set: Frappe stamps the server's time
		doc = self.phone(FIELD_USER, self.field, minutes=-45)
		self.assertLess(abs((doc.time - now_datetime()).total_seconds()), 120)
		# and the rule holds even if the time field is opened to them
		late = frappe._dict(
			employee=self.field,
			time=add_to_date(now_datetime(), minutes=-30),
			shift=FIELD,
			latitude=28.4,
			longitude=77.0,
			is_new=lambda: True,
		)
		frappe.set_user(FIELD_USER)
		for minutes in (-30, 10):
			late.time = add_to_date(now_datetime(), minutes=minutes)
			with self.assertRaisesRegex(PhonePunchError, "time now is"):
				guard_checkin(late)
		late.time = add_to_date(now_datetime(), minutes=-5)
		guard_checkin(late)

	def test_a_punch_taken_cannot_be_changed_or_deleted_from_the_phone(self):
		doc = self.phone(FIELD_USER, self.field)
		frappe.set_user(FIELD_USER)
		doc.reload()
		doc.log_type = "OUT"
		with self.assertRaisesRegex(PhonePunchError, "cannot be changed"):
			doc.save()
		with self.assertRaisesRegex(PhonePunchError, "cannot be deleted"):
			frappe.delete_doc("Employee Checkin", doc.name)
		frappe.set_user(HR_USER)
		frappe.delete_doc("Employee Checkin", doc.name)

	def test_hr_and_punch_machines_are_not_touched(self):
		# a machine posts with an HR account: any person, any time, a device, no location
		frappe.set_user(HR_USER)
		frappe.get_doc(
			{
				"doctype": "Employee Checkin",
				"employee": self.office,
				"time": f"{WEEK[0]} 09:58:00",
				"device_id": "gate-1",
			}
		).insert()
		frappe.set_user("Administrator")
		frappe.get_doc(
			{"doctype": "Employee Checkin", "employee": self.loose, "time": f"{WEEK[1]} 10:02:00"}
		).insert()

	def test_the_app_asks_for_location_when_the_phone_is_allowed(self):
		from indian_hrms_compliance.api import get_hr_settings

		self.assertEqual(frappe.db.get_value("Shift Type", FIELD, "allow_geolocation_tracking"), 0)
		frappe.set_user(FIELD_USER)
		field = get_hr_settings()
		frappe.set_user(OFFICE_USER)
		office = get_hr_settings()
		frappe.set_user("Administrator")
		self.assertEqual(
			(field.allow_employee_checkin_from_mobile_app, field.allow_geolocation_tracking), (1, 1)
		)
		self.assertEqual(
			(office.allow_employee_checkin_from_mobile_app, office.allow_geolocation_tracking), (0, 0)
		)
		# a machine punch on a shift that allows the phone needs no location
		frappe.set_user(HR_USER)
		frappe.get_doc(
			{
				"doctype": "Employee Checkin",
				"employee": self.field,
				"time": f"{WEEK[2]} 10:01:00",
				"device_id": "gate-1",
			}
		).insert()

	# ------------------------------------------------------------------ directors
	def test_only_an_hr_manager_sets_the_tick(self):
		frappe.set_user(HR_USER)
		doc = frappe.get_doc("Employee", self.office)
		doc.attendance_not_tracked = 1
		with self.assertRaisesRegex(frappe.PermissionError, "Only an HR Manager"):
			doc.save()
		frappe.set_user(HR_MANAGER)
		doc = frappe.get_doc("Employee", self.office)
		doc.attendance_not_tracked = 1
		doc.save()
		self.assertEqual(frappe.db.get_value("Employee", self.office, "attendance_not_tracked"), 1)

	def test_auto_attendance_marks_nothing_for_a_director(self):
		shift = frappe.get_doc("Shift Type", OFFICE)
		shift.enable_auto_attendance = 1
		shift.process_attendance_after = WEEK[0]
		shift.save()
		frappe.flags.current_datetime = frappe.utils.get_datetime(f"{WEEK[-1]} 23:30:00")
		try:
			with patch.object(frappe.db, "commit"):
				shift.process_auto_attendance()
		finally:
			frappe.flags.current_datetime = None

		def marked(employee):
			return frappe.get_all(
				"Attendance",
				filters={"employee": employee, "attendance_date": ("between", [WEEK[0], WEEK[-1]])},
				pluck="status",
			)

		self.assertTrue(marked(self.office), "the office person with no punches is marked")
		self.assertEqual(set(marked(self.office)), {"Absent"})
		self.assertEqual(marked(self.director), [])

	def test_a_second_click_while_the_marking_is_queued(self):
		shift = frappe.get_doc("Shift Type", OFFICE)
		shift.update({"enable_auto_attendance": 1, "process_attendance_after": WEEK[0]})
		frappe.flags.test_bg_job = True
		self.addCleanup(frappe.flags.pop, "test_bg_job", None)
		# frappe.enqueue returns nothing for a job that is waiting or running
		for job, answer in ((None, "queued already"), (frappe._dict(id="ZZ-job"), "ZZ-job")):
			with patch("frappe.enqueue", return_value=job):
				self.assertIn(answer, shift.process_auto_attendance(is_manually_triggered=True))

	def test_the_chart_shows_not_tracked_and_leaves_them_out(self):
		people = get_chart_attendance(self.company)["people"]
		self.assertEqual((people[self.director]["s"], people[self.director]["untracked"]), ("untracked", 1))
		self.assertEqual(people[self.chair]["s"], "untracked")
		self.assertEqual(people[self.loose]["s"], "no_shift")
		days = {d["date"]: d["s"] for d in get_person_days(self.director, 14)}
		self.assertTrue(days)
		self.assertTrue(set(days.values()) <= {"untracked", "off"}, days)
		past = get_chart_attendance(self.company, str(WEEK[1]))["people"]
		self.assertEqual((past[self.director]["s"], past[self.office]["s"]), ("untracked", "not_marked"))

	def test_hr_lists_are_clean_of_directors(self):
		scope = frappe._dict(today=getdate(today()), company=self.company)
		yesterday = add_to_date(getdate(today()), days=-1)
		lone = {
			who: frappe.get_doc(
				{"doctype": "Employee Checkin", "employee": who, "time": f"{yesterday} 10:05:00"}
			)
			.insert()
			.name
			for who in (self.office, self.director)
		}
		with patch.object(cc, "_employees", lambda scope, filters: {**filters, "company": self.company}):
			self.assertTrue({self.director, self.chair} <= set(cc._not_tracked(scope)))
			single = set(cc._single_punches(scope))
			self.assertIn(lone[self.office], single)
			self.assertNotIn(lone[self.director], single)
			self.assertIn(self.loose, cc._without_shift(scope))
			self.assertNotIn(self.chair, cc._without_shift(scope))
		missing = {row.name for row in get_missing_attendance(WEEK[0], WEEK[-1], self.company)}
		self.assertIn(self.office, missing)
		self.assertFalse({self.director, self.chair} & missing)

	def test_a_director_is_paid_every_unmarked_day(self):
		settings = frappe.get_single("Payroll Settings")
		before = (settings.payroll_based_on, settings.consider_unmarked_attendance_as)
		frappe.db.set_single_value(
			"Payroll Settings",
			{"payroll_based_on": "Attendance", "consider_unmarked_attendance_as": "Absent"},
		)
		frappe.clear_cache(doctype="Payroll Settings")
		try:
			days = {}
			for employee in (self.director, self.office):
				slip = frappe.new_doc("Salary Slip")
				slip.update(
					{
						"employee": employee,
						"company": self.company,
						"start_date": "2026-11-01",
						"end_date": "2026-11-30",
						"posting_date": "2026-11-30",
						"payroll_frequency": "Monthly",
					}
				)
				slip.get_working_days_details()
				days[employee] = (slip.payment_days, slip.total_working_days)
		finally:
			frappe.db.set_single_value(
				"Payroll Settings",
				{"payroll_based_on": before[0], "consider_unmarked_attendance_as": before[1]},
			)
			frappe.clear_cache(doctype="Payroll Settings")
		self.assertEqual(days[self.director][0], days[self.director][1])
		self.assertLess(days[self.office][0], days[self.office][1])
