# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Time & Overtime Register.

Per-employee working time for a period, split so nobody is compensated twice.

For each attendance day (Present / Half Day / WFH):
    net hours = Attendance.working_hours - lunch/break minutes

Each day is ONE of:
  * WORKED WEEKLY-OFF / HOLIDAY — the date is in the employee's Holiday List (or a
    comp-off was already raised for it). Working a rest day is compensated by a
    substitute holiday (comp-off), NOT hourly OT — so it feeds "WO/Holiday Worked"
    and contributes nothing to net hours or OT. Where the state of the employee's
    branch also pays for a worked weekly off, the day feeds "Weekly-off Hours"
    too: a full day (half for Half Day), or the hours clocked if longer.
  * ORDINARY working day — feeds net hours and OT:
        daily OT  = max(0, net_day - daily threshold)
        weekly OT = max(0, week_net - weekly threshold)
        The thresholds are those of the state of the employee's branch
        (hr/state_rules.py), else HR Settings (9h and 48h).
        OT per week = GREATER of the two (never both).
    Permitted = net - OT.
    A week that began before From Date is counted from its Monday, and the period gets what its
    own days added: the overtime of a week over two months is neither lost nor booked twice.

Comp-off suggestion:
    Comp-Off Given = comp-offs already raised (Compensatory Leave Request)
    Comp-Off Owed  = max(0, WO/Holiday Worked - Comp-Off Given)  <- HR's to-do

Missing check-ins:
    When a day is marked present but carries NO working_hours (no punches), we
    impute a modest full day (default 7h net, halved for Half Day) so the person
    is not shown as having worked zero. Imputed hours count towards Net / Permitted
    / Days, but are EXCLUDED from the OT base entirely (both the daily 9h test and
    the weekly 48h test) — a day nobody clocked must never generate overtime pay.
    Nor weekly-off pay, unless an approved Attendance Request says it was worked.

Hours only, and only a report until Pay Overtime and Weekly-off Work is on in HR
Settings; payroll/overtime.py then values and books them. Reads Attendance.working_hours (from
check-ins).
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, escape_html, flt, get_first_day, getdate

from indian_hrms_compliance.hr.employee_access import within_companies
from indian_hrms_compliance.hr.state_rules import work_rules


@within_companies
def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.get("company"):
		frappe.throw(_("Please select a Company."))
	weekly = bool(filters.get("weekly_breakdown"))
	return get_columns(weekly), _data(filters, weekly), _message(filters)


def _data(filters, weekly=False):
	first = getdate(filters.from_date) if filters.get("from_date") else None
	read = frappe._dict(filters)
	if first:
		read.from_date = add_days(first, -first.weekday())
	rows = _attendance_rows(read)
	holidays = _holiday_dates(list({r.employee for r in rows}), read, rows)
	rules = work_rules([r.employee for r in rows])
	return _compute(rows, _ot_settings(), holidays, _compoff_dates(read), weekly, rules, first)


def pays_overtime() -> bool:
	"""Whether anything is paid from this register, or it only reports. Off unless switched on."""
	return bool(cint(frappe.db.get_single_value("HR Settings", "pay_overtime")))


def over_quarter_limit(filters) -> list:
	"""Who has more overtime in the calendar quarter of to_date, up to that day, than their
	state allows, or HR Settings where it is silent."""
	to_date = getdate(filters.get("to_date"))
	quarter = frappe._dict(filters)
	quarter.from_date = add_months(get_first_day(to_date), -((to_date.month - 1) % 3))
	rows = _data(quarter)
	rules, usual = work_rules([row["employee"] for row in rows]), _ot_settings().quarter
	over = []
	for row in rows:
		limit = rules[row["employee"]].quarter or usual
		if row["ot_hours"] > limit:
			over.append(
				{
					"employee": row["employee"],
					"employee_name": row["employee_name"],
					"quarter_hours": row["ot_hours"],
					"limit": limit,
				}
			)
	return over


def _message(filters):
	lines = []
	if not pays_overtime():
		lines.append(_("For information only: no overtime or work on a weekly off is paid from here."))
	if filters.get("to_date"):
		over = over_quarter_limit(filters)
		if over:
			lines.append(
				_("More overtime in the quarter than allowed: {0}").format(
					", ".join(
						_("{0} ({1} of {2} hours)").format(
							escape_html(row["employee_name"] or row["employee"]),
							row["quarter_hours"],
							row["limit"],
						)
						for row in over
					)
				)
			)
	return "<br>".join(lines) or None


def get_columns(weekly=False):
	cols = [
		{"label": _("Employee"), "fieldname": "employee", "fieldtype": "Link", "options": "Employee", "width": 120},
		{"label": _("Employee Name"), "fieldname": "employee_name", "fieldtype": "Data", "width": 160},
		{"label": _("Department"), "fieldname": "department", "fieldtype": "Data", "width": 130},
		{"label": _("State"), "fieldname": "state", "fieldtype": "Link", "options": "Indian State", "width": 65},
	]
	if weekly:
		cols.append({"label": _("Week Starting"), "fieldname": "week", "fieldtype": "Date", "width": 105})
	cols += [
		{"label": _("Days"), "fieldname": "days", "fieldtype": "Int", "width": 55},
		{"label": _("Net Hours"), "fieldname": "net_hours", "fieldtype": "Float", "width": 90},
		{"label": _("Permitted Hours"), "fieldname": "permitted_hours", "fieldtype": "Float", "width": 110},
		{"label": _("Daily-basis OT"), "fieldname": "daily_ot", "fieldtype": "Float", "width": 105},
		{"label": _("Weekly-basis OT"), "fieldname": "weekly_ot", "fieldtype": "Float", "width": 110},
		{"label": _("OT Hours"), "fieldname": "ot_hours", "fieldtype": "Float", "width": 120},
		{"label": _("Weekly-off Hours"), "fieldname": "wo_pay_hours", "fieldtype": "Float", "width": 160},
		{"label": _("WO/Holiday Worked"), "fieldname": "wo_worked", "fieldtype": "Int", "width": 125},
		{"label": _("Comp-Off Given"), "fieldname": "compoff_given", "fieldtype": "Int", "width": 105},
		{"label": _("Comp-Off Owed"), "fieldname": "compoff_owed", "fieldtype": "Int", "width": 105},
	]
	return cols


def _ot_settings():
	meta = frappe.get_meta("HR Settings")

	def g(fieldname, default):
		if meta.has_field(fieldname):
			val = frappe.db.get_single_value("HR Settings", fieldname)
			return flt(val) if val not in (None, "") else default
		return default

	return frappe._dict(
		lunch_hours=g("ot_lunch_break_minutes", 60) / 60.0,
		daily=g("ot_daily_threshold_hours", 9) or 9,
		weekly=g("ot_weekly_threshold_hours", 48) or 48,
		multiplier=g("ot_rate_multiplier", 2) or 2,
		# Imputed net hours for a present day that has NO check-ins. Generous but
		# below the daily OT threshold so it never fabricates overtime.
		assumed_hours=g("ot_assumed_hours_no_checkin", 7) or 7,
		# a day of the monthly wage, as payroll/overtime.py divides it
		day_hours=g("ot_wage_divisor_hours", 8) or 8,
		quarter=g("ot_quarterly_limit_hours", 144) or 144,
	)


def _holiday_dates(employees, filters, rows=()):
	"""{employee: {'YYYY-MM-DD': whether a weekly off}} for the holidays and weekly offs in the
	period, from the holiday list in effect on each date (Holiday List Assignment, Employee,
	Company)."""
	from indian_hrms_compliance.utils.holiday_list import (
		get_holiday_list_ranges_for_employees,
		get_holidays_in_ranges_map,
	)

	if not employees:
		return {}
	dates = [getdate(r.attendance_date) for r in rows if r.get("attendance_date")]
	from_date = filters.get("from_date") or (min(dates) if dates else None)
	to_date = filters.get("to_date") or (max(dates) if dates else None)
	if not (from_date and to_date):
		return {e: {} for e in employees}

	companies = dict(
		frappe.get_all("Employee", filters={"name": ("in", employees)}, fields=["name", "company"], as_list=True)
	)
	ranges = get_holiday_list_ranges_for_employees(companies, from_date, to_date)
	holidays = get_holidays_in_ranges_map(ranges)
	return {e: {str(h.holiday_date): bool(h.weekly_off) for h in holidays.get(e, [])} for e in employees}


def _compoff_dates(filters):
	"""set of (employee, 'YYYY-MM-DD') covered by a submitted Compensatory Leave
	Request — the comp-off already granted."""
	conds = [["docstatus", "=", 1]]
	if filters.get("employee"):
		conds.append(["employee", "=", filters.employee])
	if filters.get("from_date"):
		conds.append(["work_end_date", ">=", filters.from_date])
	if filters.get("to_date"):
		conds.append(["work_from_date", "<=", filters.to_date])

	out = set()
	for r in frappe.get_all(
		"Compensatory Leave Request",
		filters=conds,
		fields=["employee", "work_from_date", "work_end_date"],
	):
		if not r.work_from_date:
			continue
		d, end = getdate(r.work_from_date), getdate(r.work_end_date or r.work_from_date)
		while d <= end:
			out.add((r.employee, d.isoformat()))
			d = add_days(d, 1)
	return out


def _attendance_rows(filters):
	conds = [
		["docstatus", "=", 1],
		["company", "=", filters.company],
		["status", "in", ["Present", "Half Day", "Work From Home"]],
	]
	if filters.get("from_date"):
		conds.append(["attendance_date", ">=", filters.from_date])
	if filters.get("to_date"):
		conds.append(["attendance_date", "<=", filters.to_date])
	if filters.get("employee"):
		conds.append(["employee", "=", filters.employee])
	if filters.get("department"):
		conds.append(["department", "=", filters.department])
	return frappe.get_all(
		"Attendance",
		filters=conds,
		fields=[
			"employee",
			"employee_name",
			"department",
			"attendance_date",
			"working_hours",
			"status",
			"attendance_request",
		],
		order_by="employee asc, attendance_date asc",
	)


def _compute(rows, s, holidays, compoff, weekly=False, rules=None, first=None):
	"""``first``: the period starts here; the rows before it only open its first week."""
	from datetime import date

	rules = rules or {}

	def rule(emp, key):
		return (rules.get(emp) or {}).get(key)

	# Comp-offs already granted — count per employee and per (employee, ISO week).
	comp_emp = defaultdict(int)
	comp_emp_week = defaultdict(int)
	for emp, dstr in compoff:
		if first and getdate(dstr) < first:
			continue
		comp_emp[emp] += 1
		iso = getdate(dstr).isocalendar()
		comp_emp_week[(emp, (iso[0], iso[1]))] += 1

	emp_meta = {}
	wk = defaultdict(
		lambda: {"net": 0.0, "ot_net": 0.0, "dot": 0.0, "days": 0, "wo": 0, "wo_pay": 0.0, "wo_unclocked": 0}
	)
	before = defaultdict(lambda: {"ot_net": 0.0, "dot": 0.0})
	for r in rows:
		if first and getdate(r.attendance_date) < first:
			dstr = str(r.attendance_date)
			if dstr in holidays.get(r.employee, ()) or (r.employee, dstr) in compoff:
				continue
			iso = getdate(r.attendance_date).isocalendar()
			net = max(0.0, flt(r.working_hours) - s.lunch_hours)
			earlier = before[(r.employee, (iso[0], iso[1]))]
			earlier["ot_net"] += net
			earlier["dot"] += max(0.0, net - (rule(r.employee, "daily") or s.daily))
			continue
		emp_meta[r.employee] = (r.employee_name, r.department)
		dstr = str(r.attendance_date)
		iso = getdate(r.attendance_date).isocalendar()
		bucket = wk[(r.employee, (iso[0], iso[1]))]
		# Worked a weekly-off / holiday (or already comp-off'd) -> comp-off, not OT.
		if dstr in holidays.get(r.employee, ()) or (r.employee, dstr) in compoff:
			bucket["wo"] += 1
			if holidays.get(r.employee, {}).get(dstr) and rule(r.employee, "weekly_off_paid"):
				if flt(r.working_hours) > 0 or r.get("attendance_request"):
					day = s.day_hours / 2.0 if r.status == "Half Day" else s.day_hours
					bucket["wo_pay"] += max(day, flt(r.working_hours) - s.lunch_hours)
				else:
					bucket["wo_unclocked"] += 1
			continue
		wh = flt(r.working_hours)
		if wh > 0:
			net = max(0.0, wh - s.lunch_hours)
			# Only measured (clocked) hours feed the OT base, daily and weekly.
			bucket["ot_net"] += net
			bucket["dot"] += max(0.0, net - (rule(r.employee, "daily") or s.daily))
		else:
			# No check-ins captured — impute a modest full day (half for Half Day)
			# so the person is not shown as zero. Already a net figure, so no
			# further lunch deduction. Deliberately kept OUT of the OT base: an
			# imputed day counts for net/days but can never generate overtime.
			net = s.assumed_hours / 2.0 if r.status == "Half Day" else s.assumed_hours
		bucket["net"] += net
		bucket["days"] += 1

	def split(emp, week, b):
		# Weekly OT is measured against clocked hours only (ot_net), never imputed.
		limit = rule(emp, "weekly") or s.weekly
		earlier = before.get((emp, week)) or {"ot_net": 0.0, "dot": 0.0}
		w_before = max(0.0, earlier["ot_net"] - limit)
		w_ot = max(0.0, earlier["ot_net"] + b["ot_net"] - limit)
		ot = max(earlier["dot"] + b["dot"], w_ot) - max(earlier["dot"], w_before)
		return ot, b["dot"], w_ot - w_before

	def row(emp, days, net, dot, wot, ot, wo, given, wo_pay, wo_unclocked, week=None):
		d = {
			"employee": emp,
			"employee_name": emp_meta[emp][0],
			"department": emp_meta[emp][1],
			"state": rule(emp, "state"),
			"days": days,
			"net_hours": round(net, 2),
			"permitted_hours": round(net - ot, 2),
			"daily_ot": round(dot, 2),
			"weekly_ot": round(wot, 2),
			"ot_hours": round(ot, 2),
			"wo_pay_hours": round(wo_pay, 2),
			# weekly offs marked present with nothing to show they were worked
			"wo_unclocked": wo_unclocked,
			"wo_worked": wo,
			"compoff_given": given,
			"compoff_owed": max(0, wo - given),
		}
		if week is not None:
			d["week"] = week
		return d

	if weekly:
		data = []
		for (emp, w), b in sorted(wk.items(), key=lambda kv: (kv[0][0], kv[0][1])):
			ot, dot, wot = split(emp, w, b)
			data.append(
				row(
					emp,
					b["days"],
					b["net"],
					dot,
					wot,
					ot,
					b["wo"],
					comp_emp_week.get((emp, w), 0),
					b["wo_pay"],
					b["wo_unclocked"],
					date.fromisocalendar(w[0], w[1], 1),
				)
			)
		return data

	agg = defaultdict(
		lambda: {
			"days": 0,
			"net": 0.0,
			"dot": 0.0,
			"wot": 0.0,
			"ot": 0.0,
			"wo": 0,
			"wo_pay": 0.0,
			"wo_unclocked": 0,
		}
	)
	for (emp, w), b in wk.items():
		ot, dot, wot = split(emp, w, b)
		a = agg[emp]
		a["days"] += b["days"]
		a["net"] += b["net"]
		a["dot"] += dot
		a["wot"] += wot
		a["ot"] += ot
		for key in ("wo", "wo_pay", "wo_unclocked"):
			a[key] += b[key]

	data = [
		row(
			emp,
			a["days"],
			a["net"],
			a["dot"],
			a["wot"],
			a["ot"],
			a["wo"],
			comp_emp.get(emp, 0),
			a["wo_pay"],
			a["wo_unclocked"],
		)
		for emp, a in agg.items()
	]
	data.sort(key=lambda x: (-x["ot_hours"], -x["compoff_owed"]))
	return data
