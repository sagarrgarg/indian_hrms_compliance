# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""KPI Snapshot — a weekly cache of KPI rollups per employee × task (Phase 4).

So a measure is visible mid-quarter, not only when an Appraisal is saved. The
scheduler recomputes the CURRENT period's snapshot each week (idempotent per
employee::task::period via dedup_key) and the PWA scorecard reads the latest.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, getdate, today

# A period that has ended is scored again for its late readings, this many days
CLOSING_DAYS = 14


class KPISnapshot(Document):
	pass


def _dedup_key(employee: str, task_template: str, period_label: str) -> str:
	return f"{employee}::{task_template}::{period_label}"


def _upsert_snapshot(employee: str, employee_name: str, period_label: str, kpi: dict, as_on) -> None:
	key = _dedup_key(employee, kpi["task_template"], period_label)
	# Match by dedup_key first; fall back to the natural key so a stale dedup_key
	# (after an Employee / HRMS Task rename) doesn't create a duplicate row.
	name = frappe.db.get_value("KPI Snapshot", {"dedup_key": key}) or frappe.db.get_value(
		"KPI Snapshot",
		{"employee": employee, "task_template": kpi["task_template"], "period_label": period_label},
	)
	fields = {
		"employee": employee,
		"employee_name": employee_name,
		"task_template": kpi["task_template"],
		"task_name": kpi["task_name"],
		"kra": kpi.get("kra"),
		"company": kpi.get("company"),
		"period_label": period_label,
		"snapshot_date": as_on,
		"target_value": kpi["target_value"],
		"actual_value": kpi["actual_value"],
		"achievement_pct": kpi["achievement_pct"],
		"measurement_unit": kpi.get("measurement_unit"),
		"rollup_method": kpi.get("rollup_method"),
		"kpi_direction": kpi.get("kpi_direction"),
	}
	if name:
		# Refresh the dedup_key too, so a rename self-heals the stored key.
		frappe.db.set_value("KPI Snapshot", name, {"dedup_key": key, **fields}, update_modified=False)
	else:
		doc = frappe.get_doc({"doctype": "KPI Snapshot", "dedup_key": key, **fields})
		doc.insert(ignore_permissions=True)


def snapshot_kpis() -> dict:
	"""Scheduler (weekly): refresh the KPI snapshot of every active KPI-measuring task ×
	assigned employee, for the period running today and the one that has just ended.
	Self-contained + idempotent.
	"""
	if not frappe.db.table_exists("KPI Snapshot"):
		return {"skipped": "doctype missing"}
	from indian_hrms_compliance.hr.doctype.hrms_task.hrms_task import resolve_assigned_employees
	from indian_hrms_compliance.hr.kpi import LOWER_IS_BETTER, compute_kpis

	# KPI-measuring tasks: something to measure against. A limit may be 0.
	tasks = frappe.get_all(
		"HRMS Task",
		filters={"status": "Active", "completion_type": "Numeric Entry"},
		or_filters={"target_value": (">", 0), "kpi_direction": LOWER_IS_BETTER},
		fields=["name", "frequency", "kpi_rollup_method", "target_period", "effective_from", "effective_to"],
	)
	written = 0
	for t in tasks:
		try:
			employees = resolve_assigned_employees(frappe.get_doc("HRMS Task", t.name))
			if not employees:
				continue
			for start, end, label in _windows_for(t):
				# One SQL for all employees, one name preload — not N per employee.
				kpis = {
					employee: by_task[t.name]
					for employee, by_task in compute_kpis(employees, start, end, t.name).items()
					if by_task[t.name]["achievement_pct"] is not None
				}
				if not kpis:
					continue
				names = dict(
					frappe.get_all(
						"Employee",
						filters={"name": ("in", list(kpis))},
						fields=["name", "employee_name"],
						as_list=True,
					)
				)
				for employee, kpi in kpis.items():
					_upsert_snapshot(employee, names.get(employee), label, kpi, min(getdate(today()), end))
					written += 1
		except Exception:
			frappe.log_error(title=f"KPI snapshot failed for task {t.name}")
	frappe.db.commit()
	return {"snapshots": written, "tasks": len(tasks)}


def _windows_for(task) -> list[tuple]:
	"""The measurement windows (start, end, label) of a task, oldest first.

	The window is the longer of the task's period and its target's: a month at least, so
	that daily readings add up to something, and the running one is scored again after it
	ended, or its last readings would never count. A One-time task uses its own effective
	span; On-demand falls back to a rolling 12 months.
	"""
	from indian_hrms_compliance.hr.doctype.hrms_task.hrms_task import compute_period_for_today
	from indian_hrms_compliance.hr.kpi import MONTHS, TARGET_FREQUENCY

	today_d = getdate(today())
	frequency = "Monthly" if task.frequency == "Daily" else task.frequency
	target_frequency = TARGET_FREQUENCY.get(task.get("target_period"))
	if target_frequency and (task.get("kpi_rollup_method") or "Sum") == "Sum":
		if frequency == "On-demand" or MONTHS[target_frequency] > MONTHS.get(frequency, 0):
			frequency = target_frequency

	period = compute_period_for_today(frequency)
	if period:
		windows = [(period["start"], period["end"], period["label"])]
		last = compute_period_for_today(frequency, add_days(period["start"], -1))
		if (today_d - last["end"]).days <= CLOSING_DAYS:
			windows.insert(0, (last["start"], last["end"], last["label"]))
		return windows
	if task.frequency == "One-time" and task.get("effective_from"):
		end = getdate(task.effective_to) if task.get("effective_to") else today_d
		return [(getdate(task.effective_from), end, _("One-time"))]
	return [(add_days(today_d, -365), today_d, _("Last 12 months"))]
