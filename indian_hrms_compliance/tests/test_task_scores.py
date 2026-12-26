# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What a task or KPI scores: a year against twelve monthly targets, lower is better, archived
tasks that stay done, and no daily task on a day the person does not work."""

import io
import zipfile
from datetime import date, timedelta
from unittest.mock import patch

import frappe
from frappe.utils import add_days, get_datetime, getdate

from indian_hrms_compliance import api
from indian_hrms_compliance.api import governance
from indian_hrms_compliance.hr.doctype.hrms_task import hrms_task
from indian_hrms_compliance.hr.doctype.kpi_snapshot import kpi_snapshot
from indian_hrms_compliance.hr.kpi import (
	DONE_SQL,
	LOWER_IS_BETTER,
	MISSED_SQL,
	compute_kpis,
	is_done,
	is_missed,
)
from indian_hrms_compliance.hr.report.task_compliance.task_compliance import execute
from indian_hrms_compliance.overrides.appraisal import kra_compliance, kra_performance_html
from indian_hrms_compliance.tests.test_hiring_flow import MANAGER, HiringFixtures

WORKER = "task.scores.worker@example.com"
YEAR = ("2025-01-01", "2025-12-31")
JUNE = ("2025-06-01", "2025-06-30")
SUNDAYS = [date(2025, 1, 5) + timedelta(days=7 * n) for n in range(52)]
FESTIVAL = date(2025, 6, 18)  # a Wednesday
SUNDAY, MONDAY = date(2025, 6, 15), date(2025, 6, 16)


class TestTaskScores(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(WORKER, ["Employee"])
		cls.holidays = (
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": "ZZ Task Scores",
					"from_date": YEAR[0],
					"to_date": YEAR[1],
					"holidays": [
						*({"holiday_date": d, "description": "Sunday", "weekly_off": 1} for d in SUNDAYS),
						{"holiday_date": FESTIVAL, "description": "Festival"},
					],
				}
			)
			.insert()
			.name
		)
		cls.worker = cls.employee(
			"ZZ Task Worker",
			cls.dept,
			cls.designation("ZZ Task Scores"),
			cls.manager,
			WORKER,
			holiday_list=cls.holidays,
		)
		cls.kra = (
			frappe.get_doc(
				{
					"doctype": "KRA",
					"title": "ZZ Stock & Store",
					"company": cls.company,
					"status": "Active",
					"dri": cls.manager,
				}
			)
			.insert()
			.name
		)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("task_scores")
		commit = patch.object(frappe.db, "commit")  # the scheduler jobs commit
		commit.start()
		self.addCleanup(commit.stop)

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="task_scores")

	# ------------------------------------------------------------------ helpers
	def task(self, **values):
		return frappe.get_doc(
			{
				"doctype": "HRMS Task",
				"task_name": "ZZ Count",
				"kra": self.kra,
				"company": self.company,
				"status": "Active",
				"effective_from": "2025-01-01",
				"frequency": "Monthly",
				"completion_type": "Numeric Entry",
				"target_value": 100,
				"assigned_to_designation": "ZZ Task Scores",
				"task_owner": "Administrator",
				**values,
			}
		).insert()

	def goal(self, task, day, value=None, status="Completed", **values):
		"""One task of the period `day` falls in; done and handed in, unless told otherwise."""
		period = hrms_task.compute_period_for_today(task.frequency, day) or {
			"label": str(day),
			"start": day,
			"end": day,
			"due_date": day,
		}
		goal = hrms_task._create_task_instance(task, self.worker, period)
		done = status in ("Completed", "Archived")
		goal.db_set(
			{
				"status": status,
				"progress": 100 if done else 0,
				"submitted_at": f"{period['due_date']} 18:00:00" if done else None,
				"numeric_value": value or 0,
				**values,
			}
		)
		return goal

	def months(self, task, values):
		for month, value in enumerate(values, 1):
			self.goal(task, date(2025, month, 10), value, "Pending" if value is None else "Completed")

	def kpi(self, task, window=YEAR):
		return compute_kpis([self.worker], *window).get(self.worker, {}).get(task.name)

	def score(self, task, window=YEAR):
		return self.kpi(task, window)["achievement_pct"]

	def made(self, task, day=None):
		filters = {"task_template": task.name, **({"due_date": day} if day else {})}
		return frappe.get_all(
			"Goal",
			filters=filters,
			fields=["name", "employee", "delegated_from", "approver_user", "due_date"],
		)

	def on_leave(self, first, last, **values):
		leave = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"name": frappe.generate_hash(),
				"employee": self.worker,
				"company": self.company,
				"from_date": first,
				"to_date": last,
				"status": "Approved",
				"docstatus": 1,
				**values,
			}
		)
		leave.db_insert()

	def report(self, window=YEAR):
		filters = {"from_date": window[0], "to_date": window[1], "employee": self.worker}
		return execute(filters)[1][0]

	@staticmethod
	def counts(done, missed, open_, pct):
		return {"done": done, "missed": missed, "open": open_, "compliance_pct": pct}

	# ------------------------------------------------------- 1. the target of the window
	def test_a_year_is_compared_with_twelve_monthly_targets(self):
		task = self.task()
		self.months(task, [100] * 12)
		kpi = self.kpi(task)
		self.assertEqual(
			(kpi["achievement_pct"], kpi["target_value"], kpi["actual_value"]), (100, 1200, 1200)
		)
		self.assertEqual(self.score(task, ("2025-03-01", "2025-03-31")), 100)
		self.assertEqual(self.score(task, ("2025-01-01", "2025-03-31")), 100)

	def test_a_missed_reading_leaves_the_target_to_be_met(self):
		task = self.task()
		self.months(task, [100] * 6 + [None] * 6)
		kpi = self.kpi(task)
		self.assertEqual((kpi["achievement_pct"], kpi["readings"], kpi["expected"]), (50, 6, 12))

	def test_the_target_period_is_followed(self):
		yearly = self.task(target_value=1200, target_period="Per Year")
		self.months(yearly, [100] * 12)
		self.assertEqual(self.score(yearly), 100)
		self.assertEqual(self.score(yearly, ("2025-01-01", "2025-03-31")), 100)

		quarterly = self.task(frequency="Quarterly", target_period="Per Month")
		self.goal(quarterly, date(2025, 5, 10), 300)
		self.assertEqual(self.score(quarterly), 100)

		weekly = self.task(frequency="Weekly", target_period="Per Month")
		for sunday in (d for d in SUNDAYS if d.month == 6):  # five of them
			self.goal(weekly, sunday, 20)
		self.assertEqual(self.score(weekly), 100)

		on_demand = self.task(frequency="On-demand", target_period="Per Month")
		self.goal(on_demand, MONDAY, 30)
		self.goal(on_demand, MONDAY + timedelta(days=1), 20)
		self.assertEqual(self.score(on_demand), 50)

	def test_a_monthly_target_is_shared_by_the_working_days(self):
		"""June 2025: 30 days, five Sundays and a festival."""
		task = self.task(frequency="Daily", target_value=240, target_period="Per Month")
		days = [date(2025, 6, n) for n in range(1, 31)]
		working = [d for d in days if d not in SUNDAYS and d != FESTIVAL]
		self.assertEqual(len(working), 24)
		for day in working[:12]:
			self.goal(task, day, 10)
		self.assertEqual((self.score(task), self.kpi(task)["target_value"]), (100, 120))
		for day in working[12:]:
			self.goal(task, day, 5)
		self.assertEqual((self.score(task), self.kpi(task)["target_value"]), (75, 240))
		# work on a Sunday helps and does not raise the target
		self.goal(task, SUNDAY, 60)
		self.assertEqual((self.score(task), self.kpi(task)["target_value"]), (100, 240))

	def test_a_schedule_with_its_own_dates_counts_the_months_it_covers(self):
		task = self.task(target_value=100, target_period="Per Month")
		self.goal(task, date(2025, 9, 30), 600, start_date="2025-04-01", end_date="2025-09-30")
		frappe.db.set_value("HRMS Task", task.name, "use_cadence_schedule", 1)
		self.assertEqual(self.score(task), 100)

	def test_only_a_sum_grows_with_the_window(self):
		for method, result in (("Average", 90), ("Latest", 60), ("Max", 120), ("Min", 60)):
			task = self.task(kpi_rollup_method=method)
			self.months(task, [120, 90, 60])
			kpi = self.kpi(task)
			self.assertEqual((method, kpi["achievement_pct"], kpi["target_value"]), (method, result, 100))

	# ----------------------------------------------------------- 2. lower is better
	def test_lower_is_better(self):
		for limit, actual, result in (
			(2, 6, 33.3),
			(2, 4, 50),
			(2, 2, 100),
			(2, 1, 100),
			(0, 0, 100),
			(0, 1, 0),
		):
			task = self.task(target_value=limit, kpi_direction=LOWER_IS_BETTER, kpi_rollup_method="Average")
			self.goal(task, MONDAY, actual)
			self.assertEqual((limit, actual, self.score(task)), (limit, actual, result))

	def test_a_missed_reading_does_not_widen_a_limit(self):
		task = self.task(target_value=2, kpi_direction=LOWER_IS_BETTER)
		self.months(task, [4, 2, 2] + [None] * 9)
		kpi = self.kpi(task)
		self.assertEqual((kpi["target_value"], kpi["achievement_pct"], kpi["expected"]), (6, 75, 12))

	def test_a_target_is_not_negative(self):
		self.assertRaises(frappe.ValidationError, self.task, target_value=-1)

	# ------------------------------------------------------------ what a reading is
	def test_an_open_task_is_not_a_reading_of_zero(self):
		for values in (
			{"kpi_rollup_method": "Average"},
			{"kpi_rollup_method": "Latest"},
			{"kpi_rollup_method": "Min"},
			{"kpi_rollup_method": "Latest", "kpi_direction": LOWER_IS_BETTER},
		):
			task = self.task(**values)
			self.months(task, [100, None])
			self.assertEqual((values, self.score(task)), (values, 100))

		nothing = self.task(kpi_direction=LOWER_IS_BETTER, kpi_rollup_method="Average")
		self.months(nothing, [None, None])
		self.assertEqual((self.score(nothing), self.kpi(nothing)["readings"]), (None, 0))

	def test_done_without_a_number_is_not_a_reading(self):
		task = self.task(kpi_direction=LOWER_IS_BETTER, kpi_rollup_method="Average")
		self.goal(task, MONDAY, 0, submitted_at=None)  # ticked off on the Goal form
		kpi = self.kpi(task)
		self.assertEqual((kpi["achievement_pct"], kpi["readings"], kpi["expected"]), (None, 0, 1))

	def test_the_app_asks_for_the_number(self):
		task = self.task(kpi_direction=LOWER_IS_BETTER, kpi_rollup_method="Average")
		goal = self.goal(task, MONDAY, status="Pending")
		frappe.set_user(WORKER)
		self.assertRaisesRegex(
			frappe.ValidationError, "Enter the number", api.complete_task_instance, goal.name
		)
		api.complete_task_instance(goal.name, numeric_value=0)
		frappe.set_user("Administrator")
		self.assertEqual((self.score(task), self.kpi(task)["readings"]), (100, 1))

	def test_waiting_for_the_approver_counts_neither_way(self):
		task = self.task(requires_approval=1)
		self.months(task, [100])
		self.goal(
			task, date(2025, 2, 10), 900, "In Progress", progress=99, submitted_at="2025-02-20 10:00:00"
		)
		self.assertEqual((self.score(task), self.kpi(task)["expected"]), (100, 1))
		self.assertEqual(kra_compliance(self.worker, *YEAR)[self.kra], self.counts(1, 0, 1, 100))

	# ------------------------------------------------------------ 3. archived is done
	def test_archived_tasks_stay_done(self):
		task = self.task(completion_type="Document Upload", requires_attachment=1)
		goals = [self.goal(task, date(2025, month, 10)) for month in (3, 4, 5, 6)]
		for goal in goals[:3]:
			frappe.db.set_value("Goal", goal.name, "modified", "2025-07-01 10:00:00", update_modified=False)
		self.assertEqual(hrms_task.archive_old_completed_task_instances(), 3)
		self.assertEqual(hrms_task.archive_old_completed_task_instances(), 0)

		archived = frappe.db.get_value("Goal", goals[0].name, ["status", "modified"], as_dict=True)
		self.assertEqual(archived.status, "Archived")
		self.assertEqual(archived.modified, get_datetime("2025-07-01 10:00:00"))
		self.assertEqual(kra_compliance(self.worker, *YEAR)[self.kra], self.counts(4, 0, 0, 100))
		row = self.report()
		self.assertEqual((row.total, row.completed, row.overdue, row.compliance_pct), (4, 4, 0, 100))

	def test_a_task_put_away_unfinished_is_missed(self):
		task = self.task()
		self.months(task, [100])
		self.goal(task, date(2025, 2, 10), status="Archived", progress=0, submitted_at=None)
		self.goal(task, date(2025, 3, 10), status="Closed")
		self.assertEqual(kra_compliance(self.worker, *YEAR)[self.kra], self.counts(1, 2, 0, 33.3))
		self.assertEqual(self.report().overdue, 2)

	def test_what_is_not_due_yet_counts_neither_way(self):
		task = self.task()
		self.months(task, [100])
		self.goal(task, date(2099, 1, 10), status="Pending")
		window = ("2025-01-01", "2099-12-31")
		self.assertEqual(kra_compliance(self.worker, *window)[self.kra], self.counts(1, 0, 1, 100))
		row = self.report(window)
		self.assertEqual((row.pending, row.overdue, row.compliance_pct), (1, 0, 100))
		self.assertIsNone(self.report(("2099-01-01", "2099-12-31")).compliance_pct)

	def test_the_database_and_the_code_agree(self):
		task = self.task()
		for status in ("Pending", "In Progress", "Completed", "Archived", "Closed"):
			for progress in (0, 99, 100):
				for submitted_at in (None, "2025-01-10 10:00:00"):
					for due_date in ("2025-01-31", "2099-01-31", None):
						self.goal(
							task,
							date(2025, 1, 1),
							status=status,
							progress=progress,
							submitted_at=submitted_at,
							due_date=due_date,
						)
		rows = frappe.db.sql(
			f"""SELECT status, progress, submitted_at, due_date, {DONE_SQL} AS done, {MISSED_SQL} AS missed
			FROM tabGoal WHERE task_template = %(task)s""",
			{"task": task.name, "today_d": getdate()},
			as_dict=True,
		)
		self.assertEqual(len(rows), 90)
		for row in rows:
			self.assertEqual((bool(row.done), bool(row.missed)), (is_done(row), is_missed(row)), row)

	def test_archiving_is_no_way_around_the_approver(self):
		task = self.task(requires_approval=1)
		goal = self.goal(task, MONDAY, status="Pending")
		frappe.set_user(WORKER)
		goal = frappe.get_doc("Goal", goal.name)
		goal.update({"status": "Archived", "progress": 100})
		self.assertRaises(frappe.PermissionError, goal.save)

	def test_the_evidence_of_archived_tasks_is_found(self):
		task = self.task(requires_approval=1)
		goal = self.goal(task, MONDAY, 100, "Archived", approved_by=MANAGER)
		row = next(r for r in governance._control_register_rows(self.company) if r["task"] == task.name)
		self.assertEqual(row["last_approved_by"], MANAGER)

		with patch.object(governance.zipfile, "ZipFile", wraps=zipfile.ZipFile) as made:
			governance.export_evidence(*JUNE, company=self.company)
		with zipfile.ZipFile(io.BytesIO(made.call_args_list[0].args[0].getvalue())) as archive:
			manifest = next(n for n in archive.namelist() if n.endswith(".csv"))
			self.assertIn(goal.name, archive.read(manifest).decode())

	def test_a_shared_out_task_ends_when_its_parts_are_done(self):
		task = self.task()
		parent = self.goal(task, MONDAY, status="In Progress", progress=1)
		for status in ("Archived", "Closed"):
			self.goal(task, MONDAY, 1, status, accountable_parent=parent.name)
		api._maybe_complete_accountable_parent(parent.name)
		self.assertEqual(frappe.db.get_value("Goal", parent.name, "status"), "Completed")

	# ------------------------------------------------------------ 4. days off
	def test_no_daily_task_on_a_day_off(self):
		task = self.task(frequency="Daily")
		for day, count in ((SUNDAY, 0), (MONDAY, 1), (FESTIVAL, 0)):
			hrms_task._instantiate_for_date(day)
			self.assertEqual((day, len(self.made(task, day))), (day, count))

	def test_longer_tasks_and_fixed_dates_are_made_on_a_day_off(self):
		weekly, monthly = self.task(frequency="Weekly"), self.task()
		scheduled = self.task(
			frequency="Daily",
			cadence_schedule=[
				{
					"occurrence_label": "June",
					"active": 1,
					"period_start_month": "June",
					"period_end_month": "June",
					"due_month": "June",
					"due_day": 29,
				}
			],
		)
		hrms_task._instantiate_for_date(SUNDAY)
		self.assertEqual([len(self.made(t)) for t in (weekly, monthly, scheduled)], [1, 1, 1])
		hrms_task.remove_tasks_of_days_off()
		self.assertEqual([len(self.made(t)) for t in (weekly, monthly, scheduled)], [1, 1, 1])

	def test_without_a_holiday_list_every_day_is_a_working_day(self):
		task = self.task(frequency="Daily")
		with patch.object(hrms_task, "get_employee_holidays", return_value={}):
			hrms_task._instantiate_for_date(SUNDAY)
		self.assertEqual(len(self.made(task)), 1)

	def test_daily_tasks_of_days_off_are_taken_away(self):
		task = self.task(frequency="Daily")
		goals = {day: self.goal(task, day, status="Pending").name for day in (SUNDAY, MONDAY, FESTIVAL)}
		finding = frappe.get_doc(
			{
				"doctype": "Org Integrity Finding",
				"name": frappe.generate_hash(),
				"check_type": "Critical Overdue",
				"reference_doctype": "Goal",
				"reference_name": goals[SUNDAY],
			}
		)
		finding.db_insert()
		self.assertEqual(hrms_task.remove_tasks_of_days_off(), 2)
		self.assertEqual([r.name for r in self.made(task)], [goals[MONDAY]])
		self.assertFalse(frappe.db.exists("Org Integrity Finding", finding.name))

	def test_a_few_at_a_time_and_only_days_off(self):
		task = self.task(frequency="Daily")
		for sunday in SUNDAYS[:5]:
			self.goal(task, sunday, status="Pending")
			self.goal(task, add_days(sunday, 1), status="Pending")
		self.assertEqual(hrms_task.remove_tasks_of_days_off(limit=3), 3)
		self.assertEqual(hrms_task.remove_tasks_of_days_off(), 2)
		self.assertEqual({getdate(r.due_date).weekday() for r in self.made(task)}, {0})

	def test_a_task_somebody_worked_on_stays(self):
		task = self.task(frequency="Daily")
		for values in (
			{"status": "Completed"},
			{"task_notes": "Half done"},
			{"task_attachment": "/files/zz.pdf"},
			{"approval_notes": "Count again"},
			{"numeric_value": 5},
			{"status": "In Progress", "progress": 40},
		):
			self.goal(task, SUNDAY, **{"status": "Pending", **values})
		# handed to the manager, who works that day
		self.goal(task, SUNDAY, status="Pending", employee=self.manager, delegated_from=self.worker)
		off = {self.worker: {SUNDAY: 1}}
		with patch.object(hrms_task, "get_employee_holidays", return_value=off):
			self.assertEqual(hrms_task.remove_tasks_of_days_off(), 0)
			off[self.manager] = {SUNDAY: 1}
			self.assertEqual(hrms_task.remove_tasks_of_days_off(), 1)

	def test_the_nightly_run_cleans_up_first(self):
		task = self.task(frequency="Daily")
		self.goal(task, SUNDAY, status="Pending")
		hrms_task.instantiate_due_tasks(SUNDAY)
		self.assertEqual([getdate(r.due_date) for r in self.made(task)], [MONDAY])

	def test_one_that_cannot_go_does_not_stop_the_night(self):
		task = self.task(frequency="Daily")
		split = self.goal(task, SUNDAY, status="Pending")
		self.goal(task, MONDAY, status="Pending", accountable_parent=split.name, period_label="Part")
		self.goal(task, FESTIVAL, status="Pending")
		hrms_task.instantiate_due_tasks(SUNDAY)
		self.assertTrue(frappe.db.exists("Goal", split.name))
		self.assertFalse(self.made(task, FESTIVAL))
		self.assertEqual(len(self.made(task, MONDAY)), 2)  # the part, and the day's own

	# ------------------------------------------------------------ approved leave
	def test_the_manager_covers_the_days_of_a_leave(self):
		task = self.task(frequency="Daily", requires_approval=1)
		self.on_leave(MONDAY, MONDAY)
		for _run in range(2):
			hrms_task._instantiate_for_date(MONDAY)
		rows = self.made(task)
		self.assertEqual(
			[(r.employee, r.delegated_from, r.approver_user) for r in rows],
			[(self.manager, self.worker, None)],
		)
		self.assertTrue(
			frappe.db.exists(
				"PWA Notification", {"to_user": MANAGER, "reference_document_name": rows[0].name}
			)
		)

	def test_no_cover_and_no_task(self):
		task, monthly = self.task(frequency="Daily"), self.task()
		frappe.db.set_value("Employee", self.worker, "reports_to", None)
		self.on_leave(*JUNE)
		hrms_task._instantiate_for_date(MONDAY)
		self.assertEqual(self.made(task), [])
		self.assertEqual([r.employee for r in self.made(monthly)], [self.worker])

	def test_part_of_the_period_away_is_no_cover(self):
		daily, monthly = self.task(frequency="Daily"), self.task()
		self.on_leave(MONDAY, MONDAY, half_day=1, half_day_date=MONDAY)
		self.on_leave("2025-06-02", "2025-06-12")
		self.on_leave("2025-06-20", "2025-06-20", status="Rejected")
		for day in (MONDAY, date(2025, 6, 20)):
			hrms_task._instantiate_for_date(day)
		self.assertEqual(len(self.made(daily)), 2)
		self.assertEqual({r.employee for r in self.made(daily) + self.made(monthly)}, {self.worker})

	def test_the_manager_gets_an_own_task_beside_the_covered_one(self):
		task = self.task(frequency="Daily", assigned_to_department=self.dept)
		self.on_leave(MONDAY, MONDAY)
		hrms_task._instantiate_for_date(MONDAY)
		held = [r.delegated_from for r in self.made(task) if r.employee == self.manager]
		self.assertCountEqual(held, [None, self.worker])

	# ------------------------------------------------------------ scorecard, appraisal
	def snapshots(self, task, on):
		with (
			patch.object(kpi_snapshot, "today", return_value=on),
			patch.object(hrms_task, "today", return_value=on),
		):
			kpi_snapshot.snapshot_kpis()
		return frappe.get_all(
			"KPI Snapshot",
			filters={"task_template": task.name},
			fields=["period_label", "snapshot_date", "target_value", "actual_value", "achievement_pct"],
			order_by="snapshot_date asc",
		)

	def test_the_scorecard_adds_up_the_month_and_closes_the_last_one(self):
		task = self.task(frequency="Daily", target_value=10)
		for day in (date(2025, 6, 2), date(2025, 6, 3)):
			self.goal(task, day, 10)
		rows = self.snapshots(task, "2025-06-08")
		self.assertEqual(
			[(r.period_label, r.target_value, r.achievement_pct) for r in rows], [("June 2025", 20, 100)]
		)

		self.goal(task, date(2025, 6, 30), 40)
		self.goal(task, date(2025, 7, 1), 5)
		rows = self.snapshots(task, "2025-07-06")
		self.assertEqual(
			[(r.period_label, getdate(r.snapshot_date), r.achievement_pct) for r in rows],
			[("June 2025", date(2025, 6, 30), 200), ("July 2025", date(2025, 7, 6), 50)],
		)
		# a changed target counts for the work given out from then on
		frappe.db.set_value("HRMS Task", task.name, "target_value", 20)
		self.goal(task, date(2025, 7, 2), 10)
		rows = self.snapshots(task, "2025-07-20")
		self.assertEqual([(r.target_value, r.achievement_pct) for r in rows], [(30, 200), (30, 50)])

	def test_the_scorecard_shows_a_limit_of_none(self):
		task = self.task(target_value=0, kpi_direction=LOWER_IS_BETTER)
		self.goal(task, MONDAY, 0)
		self.goal(self.task(target_value=0), MONDAY, 5)  # no target: nothing to score
		self.assertEqual([r.achievement_pct for r in self.snapshots(task, "2025-06-22")], [100])
		with (
			patch.object(governance, "profile_at_least", return_value=True),
			patch.object(api, "get_current_employee", return_value=self.worker),
		):
			cards = api.get_my_scorecard()
		self.assertEqual(
			[(c["task_template"], c["kpi_direction"]) for c in cards], [(task.name, LOWER_IS_BETTER)]
		)

	def test_the_window_follows_a_longer_target_period(self):
		task = frappe._dict(kpi_rollup_method="Sum")
		with (
			patch.object(kpi_snapshot, "today", return_value="2025-06-22"),
			patch.object(hrms_task, "today", return_value="2025-06-22"),
		):
			for frequency, period, labels in (
				("Daily", "Per Period", ["June 2025"]),
				("Weekly", "Per Period", ["Week 24 2025", "Week 25 2025"]),
				("Weekly", "Per Month", ["June 2025"]),
				("Monthly", "Per Year", ["2025"]),
				("Yearly", "Per Month", ["2025"]),
				("On-demand", "Per Month", ["June 2025"]),
				("On-demand", "Per Period", ["Last 12 months"]),
			):
				task.update({"frequency": frequency, "target_period": period})
				self.assertEqual([w[2] for w in kpi_snapshot._windows_for(task)], labels, (frequency, period))

	def appraisal(self):
		cycle = frappe.get_doc(
			{
				"doctype": "Appraisal Cycle",
				"cycle_name": "ZZ Task Scores",
				"company": self.company,
				"start_date": YEAR[0],
				"end_date": YEAR[1],
			}
		).insert()
		appraisal = frappe.get_doc(
			{
				"doctype": "Appraisal",
				"name": "ZZ-APR",
				"employee": self.worker,
				"appraisal_cycle": cycle.name,
				"company": self.company,
			}
		)
		appraisal.db_insert()
		return frappe.get_doc("Appraisal", "ZZ-APR")

	def test_the_appraisal_shows_the_results(self):
		task = self.task(target_value=2, kpi_direction=LOWER_IS_BETTER, measurement_unit="<i>%</i>")
		appraisal = self.appraisal()
		self.assertIn("No tasks", kra_performance_html(self.worker, appraisal.appraisal_cycle))

		self.months(task, [4, 2, None])
		appraisal.run_method("onload")
		html = appraisal.get_onload("kra_performance")
		for text in ("66.7%", "2 of 3", "at most 4", "6 &lt;i&gt;%&lt;/i&gt; (Sum)", "ZZ Stock &amp; Store"):
			self.assertIn(text, html)
		self.assertNotIn("<i>", html)

		frappe.db.set_single_value("HR Settings", "appraisal_auto_populate_kra_performance", 0)
		appraisal = frappe.get_doc("Appraisal", appraisal.name)
		appraisal.run_method("onload")
		self.assertNotIn("kra_performance", appraisal.get("__onload") or {})
