# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Which tasks count as done, and what a KPI scores. Used by the Appraisal, the
score of the month, the Task Compliance report and the dashboards, so a person
is never judged by two different sums.

- Done: completed, or completed and archived since. Not done: past its due date
  and neither. A task that is not due yet counts neither way, nor does one the manager
  called not needed (Closed).
- A reading is the number given with a finished task. Until then the database
  holds 0, which is not a reading.
- A total (Sum) is compared with the target of the same stretch of time: twelve
  monthly targets for a year of monthly readings. An average, highest, lowest or
  latest value is compared with the target as it stands.
- Lower is better: at or under the limit is 100%, twice the limit is 50%.
- The target is the one the task was given out with (Goal.target_value): the person's own, or
  the standard target of the job at that time.
"""

from collections import defaultdict

import frappe
from frappe.utils import add_days, cint, flt, getdate, today

DONE_FILTERS = {"status": ("in", ("Completed", "Archived")), "progress": (">=", 100)}
# is_done and is_missed below, for counting in the database; `today_d` is a parameter
DONE_SQL = "(status IN ('Completed', 'Archived') AND progress >= 100)"
MISSED_SQL = f"(due_date < %(today_d)s AND status != 'Closed' AND NOT {DONE_SQL} AND NOT (status = 'In Progress' AND submitted_at IS NOT NULL))"

LOWER_IS_BETTER = "Lower is better"
# The task frequency whose period is the target's own period
TARGET_FREQUENCY = {"Per Month": "Monthly", "Per Quarter": "Quarterly", "Per Year": "Yearly"}
MONTHS = {"Monthly": 1, "Quarterly": 3, "Yearly": 12}

TASK_FIELDS = (
	"name",
	"task_name",
	"kra",
	"company",
	"frequency",
	"use_cadence_schedule",
	"target_period",
	"kpi_direction",
	"kpi_rollup_method",
	"measurement_unit",
)
READING_FIELDS = (
	"employee",
	"task_template",
	"status",
	"progress",
	"numeric_value",
	"target_value",
	"submitted_at",
	"start_date",
	"end_date",
	"due_date",
)


def is_done(row) -> bool:
	"""Finished. A task put away unfinished is Archived too, but below 100% progress."""
	return row.get("status") in ("Completed", "Archived") and flt(row.get("progress")) >= 100


def is_missed(row) -> bool:
	"""Past its due date and not done. Work handed in and waiting for its approver is
	not the employee's miss."""
	if is_done(row) or row.get("status") == "Closed":
		return False
	if not row.get("due_date") or getdate(row.get("due_date")) >= getdate(today()):
		return False
	return not (row.get("submitted_at") and row.get("status") == "In Progress")


def has_reading(row) -> bool:
	"""The task is done and a number came with it. Marked done on the Goal form, a task
	carries no submission: there a 0 cannot be told from no number at all."""
	return is_done(row) and bool(row.get("submitted_at") or flt(row.get("numeric_value")))


def is_lower_better(task) -> bool:
	return task.get("kpi_direction") == LOWER_IS_BETTER


def aggregate(values, method: str) -> float:
	"""Roll a period's numeric readings into one figure, per the task's method."""
	if not values:
		return 0.0
	if method == "Average":
		return sum(values) / len(values)
	if method == "Max":
		return max(values)
	if method == "Min":
		return min(values)
	if method == "Latest":
		return values[-1]
	return sum(values)  # Sum (default)


def achievement(actual: float, target: float, lower_is_better: bool = False) -> float | None:
	"""Percent of the target reached; None when there is nothing to measure against.
	A limit of 0 means none allowed."""
	if lower_is_better:
		if actual <= target:
			return 100.0
		return target / actual * 100 if target > 0 else 0.0
	return actual / target * 100 if target else None


def compute_kpis(employees, start, end, task_template: str | None = None) -> dict:
	"""{employee: {task: KPI}} for the numeric tasks due between the two dates."""
	employees = [e for e in (employees or []) if e]
	if not employees:
		return {}
	rows = frappe.get_all(
		"Goal",
		filters={
			"goal_type": "Task Instance",
			"completion_type": "Numeric Entry",
			"employee": ("in", employees),
			"task_template": task_template or ("is", "set"),
			"due_date": ("between", [getdate(start), getdate(end)]),
		},
		fields=list(READING_FIELDS),
		order_by="due_date asc, creation asc",
	)
	if not rows:
		return {}

	tasks = {
		t.name: t
		for t in frappe.get_all(
			"HRMS Task",
			filters={"name": ("in", list({r.task_template for r in rows}))},
			fields=list(TASK_FIELDS),
		)
	}
	by_task = defaultdict(list)
	for row in rows:
		if row.task_template in tasks:
			by_task[(row.employee, row.task_template)].append(row)

	days_off = _days_off([r for r in rows if _counts_working_days(tasks.get(r.task_template))])
	kpis = defaultdict(dict)
	for (employee, task), task_rows in by_task.items():
		kpis[employee][task] = measure(tasks[task], task_rows, days_off.get(employee))
	return dict(kpis)


def measure(task, rows, days_off=None) -> dict:
	"""The KPI of one employee on one task, from its rows in due date order."""
	lower = is_lower_better(task)
	method = task.get("kpi_rollup_method") or "Sum"
	given = [r for r in rows if has_reading(r)]
	missed = [r for r in rows if is_missed(r) or (is_done(r) and not has_reading(r))]
	actual = aggregate([flt(r.numeric_value) for r in given], method)
	if method == "Sum":
		# A missed reading leaves the target to be met. It must not widen a limit.
		by_target = defaultdict(list)
		for row in given if lower else given + missed:
			by_target[flt(row.get("target_value"))].append(row)
		target = sum(one * _target_shares(task, some, days_off) for one, some in by_target.items())
	else:
		target = flt((given or missed)[-1].get("target_value")) if given or missed else 0.0

	score = achievement(actual, target, lower) if given else None
	return {
		"task_template": task.get("name"),
		"task_name": task.get("task_name"),
		"kra": task.get("kra"),
		"company": task.get("company"),
		"rollup_method": method,
		"kpi_direction": task.get("kpi_direction"),
		"measurement_unit": task.get("measurement_unit"),
		"target_value": flt(target, 3),
		"actual_value": flt(actual, 3),
		"achievement_pct": None if score is None else flt(score, 1),
		"readings": len(given),
		"expected": len(given) + len(missed),
	}


def _split_between_tasks(task) -> bool:
	"""The target belongs to a month, quarter or year, and the task comes several times in
	it on no fixed number of occasions."""
	return bool(
		TARGET_FREQUENCY.get(task.get("target_period"))
		and not cint(task.get("use_cadence_schedule"))
		and task.get("frequency") not in MONTHS
	)


def _counts_working_days(task) -> bool:
	return bool(
		task
		and task.get("frequency") == "Daily"
		and (task.get("kpi_rollup_method") or "Sum") == "Sum"
		and _split_between_tasks(task)
	)


def _target_shares(task, rows, days_off=None) -> float:
	"""How many times the target applies to these rows."""
	from indian_hrms_compliance.hr.doctype.hrms_task.hrms_task import compute_period_for_today

	target_frequency = TARGET_FREQUENCY.get(task.get("target_period"))
	if not target_frequency:
		return len(rows)
	if not _split_between_tasks(task):
		return sum(_months(r) for r in rows) / MONTHS[target_frequency]

	in_period = defaultdict(int)
	for row in rows:
		period = compute_period_for_today(target_frequency, row.due_date)
		in_period[(period["start"], period["end"])] += 1
	return sum(
		min(1, count / (_occasions(task.get("frequency"), *period, days_off) or count))
		for period, count in in_period.items()
	)


def _months(row) -> int:
	"""Whole months a task's own period covers."""
	start, end = getdate(row.get("start_date")), getdate(row.get("end_date") or row.get("start_date"))
	return max(1, (end.year - start.year) * 12 + end.month - start.month + 1)


def _occasions(frequency, start, end, days_off=None) -> int:
	"""How often a daily or weekly task falls due in the period: every working day, every
	Sunday. 0 for a task with no rhythm of its own."""
	days = [add_days(start, n) for n in range((end - start).days + 1)]
	if frequency == "Daily":
		return sum(1 for day in days if day not in (days_off or {}))
	if frequency == "Weekly":
		return sum(1 for day in days if day.weekday() == 6)
	return 0


def _days_off(rows) -> dict:
	"""{employee: {date: is_weekly_off}} over the whole years the rows fall in."""
	from indian_hrms_compliance.hr.day_counts import get_employee_holidays

	if not rows:
		return {}
	years = [getdate(r.due_date).year for r in rows]
	return get_employee_holidays(
		employee_companies({r.employee for r in rows}), f"{min(years)}-01-01", f"{max(years)}-12-31"
	)


def employee_companies(employees) -> dict:
	return dict(
		frappe.get_all(
			"Employee",
			filters={"name": ("in", list(employees))},
			fields=["name", "company"],
			as_list=True,
		)
	)
