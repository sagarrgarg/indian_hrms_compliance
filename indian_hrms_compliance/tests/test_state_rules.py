# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Overtime, weekly-off pay and leave policy by the state of the branch (hr/state_rules.py)."""

from unittest.mock import patch

import frappe

from indian_hrms_compliance.api import command_centre
from indian_hrms_compliance.hr import employee_setup
from indian_hrms_compliance.hr.report.time_and_overtime_register.time_and_overtime_register import (
	execute as register,
)
from indian_hrms_compliance.hr.state_rules import (
	DAY_OFF_ONLY,
	PAY_AND_DAY_OFF,
	leave_policy_for,
	work_rules,
)
from indian_hrms_compliance.patches.v15_0 import state_work_rules_of_2026
from indian_hrms_compliance.payroll import overtime
from indian_hrms_compliance.tests.test_hiring_flow import HiringFixtures

STATE = "ZY"
BRANCH, STATELESS = "ZZ Rules Branch", "ZZ Rules Stateless Branch"
SUNDAY, NEXT_SUNDAY, HOLIDAY = "2026-11-15", "2026-11-22", "2026-11-18"
MONDAY, TUESDAY = "2026-11-16", "2026-11-17"
PERIOD = {"from_date": "2026-11-15", "to_date": "2026-11-28"}


class TestStateRules(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Indian State", STATE):
			frappe.get_doc(
				{"doctype": "Indian State", "state_code": STATE, "state_name": "ZZ State", "pt_applicable": 0}
			).insert()
		for branch, state in ((BRANCH, STATE), (STATELESS, None)):
			if not frappe.db.exists("Branch", branch):
				frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()
			frappe.db.set_value("Branch", branch, "indian_state", state)
		holidays = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "ZZ Rules Holidays",
				"from_date": "2026-11-01",
				"to_date": "2026-11-30",
				"holidays": [
					{"holiday_date": SUNDAY, "description": "Sunday", "weekly_off": 1},
					{"holiday_date": NEXT_SUNDAY, "description": "Sunday", "weekly_off": 1},
					{"holiday_date": HOLIDAY, "description": "Festival"},
				],
			}
		).insert()
		extra = {"holiday_list": holidays.name, "status": "Active"}
		cls.worker = cls.employee("ZZ Rules Worker", cls.dept, cls.op, branch=BRANCH, **extra)
		cls.elsewhere = cls.employee("ZZ Rules Elsewhere", cls.dept, cls.op, branch=STATELESS, **extra)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("state_rules")
		self.rule(ot_daily_hours=8, ot_weekly_hours=48, ot_quarter_limit=115, weekly_off_work=PAY_AND_DAY_OFF)
		self.pay_overtime(1)

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="state_rules")
		frappe.clear_cache()

	# ------------------------------------------------------------------ helpers
	def rule(self, **values):
		frappe.db.set_value("Indian State", STATE, values)

	def pay_overtime(self, on):
		frappe.db.set_single_value("HR Settings", "pay_overtime", on)

	def message(self):
		return register({"company": self.company, **PERIOD})[2]

	def worked(self, employee, day, hours, status="Present", **extra):
		doc = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee,
				"company": self.company,
				"attendance_date": day,
				"status": status,
				"working_hours": hours,
				**extra,
			}
		)
		doc.flags.ignore_validate = True
		doc.flags.ignore_links = True
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc

	def row(self, employee, **filters):
		rows = register({"company": self.company, "employee": employee, **PERIOD, **filters})[1]
		return next((frappe._dict(r) for r in rows if r["employee"] == employee), None)

	def pay(self, wage=20800):
		"""create_overtime_pay with every employee on the same wage; returns what it would book."""
		booked = {}

		def upsert(employee, company, payroll_date, amount, submit):
			booked[employee] = amount
			return "created"

		with (
			patch.object(overtime, "monthly_wage", return_value=wage),
			patch.object(overtime, "_upsert", side_effect=upsert),
			patch.object(frappe.db, "exists", return_value=True),
		):
			summary = overtime.create_overtime_pay(self.company, **PERIOD)
		return booked, summary

	def policy(self, title, submit=True):
		doc = frappe.get_doc(
			{
				"doctype": "Leave Policy",
				"title": title,
				"leave_policy_details": [{"leave_type": self.leave_type(), "annual_allocation": 12}],
			}
		).insert()
		if submit:
			doc.submit()
		return doc.name

	def leave_type(self):
		if not frappe.db.exists("Leave Type", "ZZ Rules Leave"):
			frappe.get_doc({"doctype": "Leave Type", "leave_type_name": "ZZ Rules Leave"}).insert()
		return "ZZ Rules Leave"

	# ------------------------------------------------------------ overtime limits
	def test_overtime_starts_where_the_state_of_the_branch_says(self):
		for employee in (self.worker, self.elsewhere):
			self.worked(employee, MONDAY, 9.75)  # 8.75 without lunch
		self.assertEqual(self.row(self.worker).ot_hours, 0.75)
		self.assertEqual(self.row(self.worker).state, STATE)
		self.assertEqual(self.row(self.elsewhere).ot_hours, 0)  # HR Settings: over 9
		self.assertIsNone(self.row(self.elsewhere).state)

	def test_a_figure_the_state_leaves_blank_is_that_of_hr_settings(self):
		self.rule(ot_daily_hours=0)
		self.worked(self.worker, MONDAY, 9.75)
		self.assertEqual(self.row(self.worker).ot_hours, 0)
		self.assertIsNone(work_rules([self.worker])[self.worker].daily)

	def test_the_weekly_limit_of_the_state_counts_the_whole_week(self):
		self.rule(ot_daily_hours=12, ot_weekly_hours=15)
		self.worked(self.worker, MONDAY, 9)
		self.worked(self.worker, TUESDAY, 9)
		self.assertEqual(self.row(self.worker).ot_hours, 1)  # 16 net hours against 15

	# -------------------------------------------------------------- weekly off pay
	def test_a_weekly_off_pays_a_full_day_and_still_owes_the_day_off(self):
		self.worked(self.worker, SUNDAY, 6)
		row = self.row(self.worker)
		self.assertEqual((row.wo_pay_hours, row.wo_worked, row.compoff_owed), (8, 1, 1))
		self.assertEqual((row.ot_hours, row.net_hours), (0, 0))

	def test_a_longer_day_pays_the_hours_clocked_and_a_half_day_half(self):
		self.worked(self.worker, SUNDAY, 11)
		self.worked(self.worker, NEXT_SUNDAY, 4, status="Half Day")
		self.assertEqual(self.row(self.worker).wo_pay_hours, 14)  # 10 net and 4

	def test_a_holiday_and_a_state_that_gives_the_day_off_only_pay_nothing(self):
		self.worked(self.worker, HOLIDAY, 9)
		self.assertEqual((self.row(self.worker).wo_pay_hours, self.row(self.worker).wo_worked), (0, 1))
		self.worked(self.worker, SUNDAY, 9)
		self.worked(self.elsewhere, SUNDAY, 9)
		self.assertEqual(self.row(self.elsewhere).wo_pay_hours, 0)
		self.rule(weekly_off_work=DAY_OFF_ONLY)
		self.assertEqual((self.row(self.worker).wo_pay_hours, self.row(self.worker).compoff_owed), (0, 2))

	def test_a_weekly_off_nobody_clocked_is_not_paid_unless_a_request_says_so(self):
		self.worked(self.worker, SUNDAY, 0)
		row = self.row(self.worker)
		self.assertEqual((row.wo_pay_hours, row.wo_unclocked), (0, 1))
		self.worked(self.worker, NEXT_SUNDAY, 0, attendance_request="ZZ-REQUEST")
		row = self.row(self.worker)
		self.assertEqual((row.wo_pay_hours, row.wo_unclocked), (8, 1))

	def test_the_weekly_breakdown_adds_up_to_the_same_hours(self):
		self.worked(self.worker, SUNDAY, 9)
		self.worked(self.worker, NEXT_SUNDAY, 9)
		weeks = register({"company": self.company, "employee": self.worker, "weekly_breakdown": 1, **PERIOD})[
			1
		]
		self.assertEqual([week["wo_pay_hours"] for week in weeks], [8, 8])

	# --------------------------------------------------------------------- pay
	def test_a_weekly_off_is_paid_at_twice_the_wage_of_the_day(self):
		self.worked(self.worker, SUNDAY, 9)
		self.worked(self.worker, MONDAY, 10)  # one hour over
		booked, summary = self.pay()
		# 20,800 a month is 800 a day and 100 an hour: 1,600 for the day, 200 for the hour
		self.assertEqual(booked[self.worker], 1800)
		self.assertNotIn(self.elsewhere, booked)
		line = next(r for r in summary["created"] if r["employee"] == self.worker)
		self.assertEqual((line["hours"], line["weekly_off_hours"]), (9, 8))

	def test_the_summary_names_weekly_offs_without_punches(self):
		self.worked(self.worker, SUNDAY, 0)
		booked, summary = self.pay()
		self.assertNotIn(self.worker, booked)
		self.assertTrue(any(line.startswith(f"{self.worker}: 1 weekly off") for line in summary["skipped"]))

	def test_the_quarter_limit_is_that_of_the_state(self):
		self.worked(self.worker, MONDAY, 12)  # three hours over
		self.worked(self.elsewhere, MONDAY, 12)
		self.rule(ot_quarter_limit=2)
		over = self.pay()[1]["over_quarterly_limit"]
		self.assertEqual(
			[(row["employee"], row["quarter_hours"], row["limit"]) for row in over], [(self.worker, 3, 2)]
		)

	def test_until_it_is_switched_on_the_register_reports_and_pays_nothing(self):
		self.assertEqual(frappe.get_meta("HR Settings").get_field("pay_overtime").default, "0")
		self.worked(self.worker, SUNDAY, 9)
		self.worked(self.worker, MONDAY, 12)
		self.pay_overtime(0)
		self.assertFalse(overtime.is_overtime_paid())
		with patch.object(overtime, "_upsert") as booked:
			self.assertRaisesRegex(
				frappe.ValidationError, "only reported", overtime.create_overtime_pay, self.company, **PERIOD
			)
		booked.assert_not_called()
		row = self.row(self.worker)
		self.assertEqual((row.ot_hours, row.wo_pay_hours, row.compoff_owed), (3, 8, 1))
		self.assertIn("For information only", self.message())

	def test_the_register_names_who_is_over_the_quarter_limit(self):
		self.worked(self.worker, "2026-10-05", 11)  # two hours over, before the period shown
		self.worked(self.worker, "2026-09-30", 20)  # the quarter before
		self.worked(self.worker, MONDAY, 11)
		self.assertIsNone(self.message())
		self.rule(ot_quarter_limit=3)
		self.assertIn(f"{self.worker} (4.0 of 3.0 hours)", self.message())

	# ------------------------------------------------------------------- leave
	def test_the_leave_policy_is_the_employees_then_the_states_then_the_companys(self):
		state, company = self.policy("ZZ State"), self.policy("ZZ Company")
		self.rule(leave_policy=state)
		frappe.db.set_value("Company", self.company, "default_leave_policy", company)
		frappe.clear_cache()
		self.assertEqual(leave_policy_for(self.company, BRANCH, "ZZ Own"), "ZZ Own")
		self.assertEqual(leave_policy_for(self.company, BRANCH), state)
		self.assertEqual(leave_policy_for(self.company, STATELESS), company)
		self.assertEqual(leave_policy_for(self.company), company)
		self.assertEqual(employee_setup.get_setup_defaults(self.company, BRANCH)["leave_policy"], state)
		self.assertEqual(employee_setup.get_setup_defaults(self.company)["leave_policy"], company)

	def test_a_joiner_gets_the_policy_of_the_branch_until_hr_chooses_another(self):
		state = self.policy("ZZ State")
		self.rule(leave_policy=state)
		frappe.clear_cache()
		form = frappe.new_doc("Employee Onboarding Application")
		form.update({"target_company": self.company, "target_branch": BRANCH})
		form._suggest_leave_policy()
		self.assertEqual(form.leave_policy, state)
		form.leave_policy = "ZZ Chosen"
		form._suggest_leave_policy()
		self.assertEqual(form.leave_policy, "ZZ Chosen")

	def test_a_new_leave_year_grants_the_policy_of_the_state(self):
		from indian_hrms_compliance.hr import leave_period_setup

		state = self.policy("ZZ State")
		self.rule(leave_policy=state)
		frappe.clear_cache()
		period = (
			frappe.get_doc(
				{
					"doctype": "Leave Period",
					"from_date": "2071-04-01",
					"to_date": "2072-03-31",
					"is_active": 1,
				}
			)
			.insert()
			.name
		)
		with patch.object(frappe.db, "commit"):
			leave_period_setup.grant_default_leave_for_period(period)
		granted = frappe.get_all(
			"Leave Policy Assignment",
			filters={"leave_period": period, "employee": self.worker, "docstatus": 1},
			pluck="leave_policy",
		)
		self.assertEqual(granted, [state])

	def test_a_state_takes_a_submitted_leave_policy_only(self):
		state = frappe.get_doc("Indian State", STATE)
		state.leave_policy = self.policy("ZZ Draft", submit=False)
		self.assertRaisesRegex(frappe.ValidationError, "Submit Leave Policy", state.save)

	# ------------------------------------------------------------- setup and page
	def test_the_patch_fills_what_is_empty_and_keeps_what_hr_set(self):
		for code, name in (("UP", "Uttar Pradesh"), ("HR", "Haryana")):
			if not frappe.db.exists("Indian State", code):
				frappe.get_doc(
					{"doctype": "Indian State", "state_code": code, "state_name": name, "pt_applicable": 0}
				).insert()
			frappe.db.set_value(
				"Indian State",
				code,
				{"ot_daily_hours": 0, "ot_weekly_hours": 0, "ot_quarter_limit": 0, "weekly_off_work": None},
			)
		frappe.db.set_value("Indian State", "UP", "weekly_off_work", DAY_OFF_ONLY)
		state_work_rules_of_2026.execute()
		up = frappe.db.get_value(
			"Indian State", "UP", ["ot_daily_hours", "ot_quarter_limit", "weekly_off_work"], as_dict=True
		)
		self.assertEqual((up.ot_daily_hours, up.ot_quarter_limit, up.weekly_off_work), (8, 115, DAY_OFF_ONLY))
		haryana = frappe.db.get_value(
			"Indian State", "HR", ["ot_daily_hours", "weekly_off_work"], as_dict=True
		)
		self.assertEqual((haryana.ot_daily_hours, haryana.weekly_off_work), (0, DAY_OFF_ONLY))

	def test_the_command_centre_names_branches_in_use_without_a_state(self):
		scope = frappe._dict(company_filter=self.company, branch=None, employees=None)
		named = command_centre._branches_without_state(scope)
		self.assertIn(STATELESS, named)
		self.assertNotIn(BRANCH, named)
		frappe.db.set_value("Employee", self.elsewhere, "status", "Left")
		self.assertNotIn(STATELESS, command_centre._branches_without_state(scope))
