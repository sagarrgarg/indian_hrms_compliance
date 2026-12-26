# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt, formatdate

from indian_hrms_compliance.hr.kpi import compute_kpis, is_done, is_lower_better, is_missed


def show_kra_performance(doc, method=None):
	"""Appraisal onload: what the employee's tasks of the cycle say, worked out from the
	Task Instances each time the form opens. appraisal.js puts it into the HTML field
	`kra_performance_html`, which has no column to keep anything in.

	The scoring stays HR's call; this shows the evidence. Off with HR Settings >
	Show KRA Performance on Appraisal."""
	if not cint(frappe.db.get_single_value("HR Settings", "appraisal_auto_populate_kra_performance")):
		return
	if doc.employee and doc.appraisal_cycle:
		doc.set_onload("kra_performance", kra_performance_html(doc.employee, doc.appraisal_cycle))


def kra_performance_html(employee: str, appraisal_cycle: str) -> str:
	start, end = frappe.db.get_value("Appraisal Cycle", appraisal_cycle, ["start_date", "end_date"]) or (
		None,
		None,
	)
	if not (start and end):
		return _note(_("The Appraisal Cycle has no start or end date."))
	kras = kra_compliance(employee, start, end)
	if not kras:
		return _note(
			_("No tasks of this employee fall due between {0} and {1}.").format(
				formatdate(start), formatdate(end)
			)
		)

	html = _note(_("Tasks due between {0} and {1}.").format(formatdate(start), formatdate(end)))
	html += _table(
		_("Tasks Done"),
		[_("KRA"), _("Done"), _("Missed"), _("Still Open"), _("Compliance %")],
		[
			[
				kra or _("No KRA"),
				str(row["done"]),
				str(row["missed"]),
				str(row["open"]),
				row["compliance_pct"],
			]
			for kra, row in sorted(kras.items(), key=lambda item: item[0] or "")
		],
	)
	kpis = compute_kpis([employee], start, end).get(employee, {}).values()
	if kpis:
		html += _table(
			_("KPI Results"),
			[_("KRA"), _("Task"), _("Readings"), _("Result"), _("Target"), _("Achievement %")],
			[
				[
					kpi["kra"] or "",
					kpi["task_name"] or "",
					_("{0} of {1}").format(kpi["readings"], kpi["expected"]),
					f"{_number(kpi['actual_value'], kpi)} ({_(kpi['rollup_method'])})"
					if kpi["readings"]
					else "–",
					_target(kpi),
					kpi["achievement_pct"],
				]
				for kpi in sorted(kpis, key=lambda k: (k["kra"] or "", k["task_name"] or ""))
			],
		)
	return html


def kra_compliance(employee: str, start, end) -> dict:
	"""{KRA: {done, missed, open, compliance_pct}} for the tasks due between the dates.
	What is not due yet, or waits for its approver, counts neither way."""
	kras = defaultdict(lambda: {"done": 0, "missed": 0, "open": 0})
	for row in frappe.get_all(
		"Goal",
		filters={
			"goal_type": "Task Instance",
			"employee": employee,
			"due_date": ("between", [start, end]),
		},
		fields=["kra", "status", "progress", "due_date", "submitted_at"],
	):
		if row.status == "Closed":
			continue  # not needed
		kras[row.kra]["done" if is_done(row) else "missed" if is_missed(row) else "open"] += 1
	for row in kras.values():
		due = row["done"] + row["missed"]
		row["compliance_pct"] = flt(row["done"] / due * 100, 1) if due else None
	return dict(kras)


def _number(value, kpi) -> str:
	return " ".join(
		filter(None, (f"{flt(value, 2):g}" if abs(value) < 1e5 else f"{value:.2f}", kpi["measurement_unit"]))
	)


def _target(kpi) -> str:
	if is_lower_better(kpi):
		return _("at most {0}").format(_number(kpi["target_value"], kpi))
	return _number(kpi["target_value"], kpi) if kpi["target_value"] else "–"


def _note(text: str) -> str:
	return f"<p class='text-muted small'>{escape_html(text)}</p>"


def _table(title: str, head: list, rows: list) -> str:
	"""The last column is a percentage, or None when there is nothing to score."""

	def percent(value):
		if value is None:
			return "–"
		color = "green" if value >= 90 else "orange" if value >= 70 else "red"
		return f"<span class='indicator-pill {color}'>{value:g}%</span>"

	return (
		f"<h5>{escape_html(title)}</h5><table class='table table-bordered table-condensed'><thead><tr>"
		+ "".join(f"<th>{escape_html(h)}</th>" for h in head)
		+ "</tr></thead><tbody>"
		+ "".join(
			"<tr>"
			+ "".join(f"<td>{escape_html(c)}</td>" for c in row[:-1])
			+ f"<td>{percent(row[-1])}</td></tr>"
			for row in rows
		)
		+ "</tbody></table>"
	)
