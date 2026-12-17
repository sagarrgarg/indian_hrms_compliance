from datetime import datetime, timedelta

import frappe
from frappe.query_builder.functions import Count
from frappe.utils import add_days, cint, get_datetime, getdate, to_timedelta, today

from indian_hrms_compliance.hr.day_counts import get_employee_holidays
from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import (
	HIRING_MANAGER,
	MD,
	_scoped,
	is_hr,
	joined,
	own_employees,
	team_of,
)
from indian_hrms_compliance.hr.untracked import untracked

# requisitions shown on the chart as seats: asked for and not yet given up
SEAT_STATUSES = ("Pending", "Waiting for MD", "Sent Back", "Open & Approved", "On Hold")


@frappe.whitelist()
def get_org_chart(company: str | None = None) -> dict:
	"""Everything the org chart page draws, in one call.

	People (active employees) and departments for both views, the open requisitions as seats
	on the places they were raised for, and the staffing plan in force. Requisitions and leaving
	dates are shown to those who work with hiring only: HR, the MD and Hiring Managers (their
	own part of the chart, through the requisition's permission rules).
	"""
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	companies = frappe.get_list("Company", pluck="name", order_by="name")
	if company and company not in companies:
		frappe.throw(frappe._("You cannot see company {0}.").format(company), frappe.PermissionError)
	scope = [company] if company else companies
	hiring = is_hr(user) or bool(roles & {MD, HIRING_MANAGER})

	people = frappe.get_all(
		"Employee",
		filters={"status": "Active", "company": ("in", scope or [""])},
		fields=[
			"name as id",
			"employee_name as name",
			"designation",
			"department",
			"company",
			"branch",
			"reports_to",
			"image",
			"relieving_date",
		],
		order_by="employee_name",
	)
	for person in people:
		if not hiring or not person.relieving_date or str(person.relieving_date) < today():
			person.relieving_date = None

	departments = frappe.get_all(
		"Department",
		filters={"company": ("in", scope or [""]), "disabled": 0},
		fields=["name", "department_name", "parent_department", "company", "department_head", "is_group"],
		order_by="department_name",
	)

	seats, plans = [], []
	if hiring:
		seats = frappe.get_list(
			"Job Requisition",
			filters={"status": ("in", SEAT_STATUSES), "company": ("in", scope or [""])},
			fields=[
				"name",
				"designation",
				"no_of_positions",
				"status",
				"reports_to",
				"department",
				"company",
				"request_type",
				"replaces",
				"replaces_name",
				"in_plan",
				"job_opening",
				"expected_by",
			],
			order_by="creation",
		)
		for seat in seats:
			asked = cint(seat.no_of_positions)
			seat.open = max(asked - joined(seat.name), 0) if seat.status == "Open & Approved" else asked
		plans = frappe.db.sql(
			"""select sp.name as plan, sp.company, sp.department, spd.designation,
				spd.number_of_positions as planned
			from `tabStaffing Plan Detail` spd join `tabStaffing Plan` sp on spd.parent = sp.name
			where sp.docstatus = 1 and sp.from_date <= %(today)s and sp.to_date >= %(today)s
			and sp.company in %(scope)s""",
			{"today": today(), "scope": tuple(scope or [""])},
			as_dict=True,
		)

	if is_hr(user):
		can_ask = "all"
	elif _scoped(user):
		# a Hiring Manager asks for their own team and the teams under it
		can_ask = sorted(team_of(own_employees(user)))
	else:
		can_ask = []

	return {
		"companies": companies,
		"company": company,
		"people": people,
		"departments": departments,
		"seats": seats,
		"plans": plans,
		"hiring": hiring,
		"can_ask": can_ask,
		"me": own_employees(user),
	}


@frappe.whitelist()
def get_children(parent=None, company=None, exclude_node=None):
	"""Kept for the mobile hierarchy chart and old links."""
	filters = [["status", "=", "Active"]]
	if company and company != "All Companies":
		filters.append(["company", "=", company])

	if parent and company and parent != company:
		filters.append(["reports_to", "=", parent])
	else:
		filters.append(["reports_to", "=", ""])

	if exclude_node:
		filters.append(["name", "!=", exclude_node])

	employees = frappe.get_all(
		"Employee",
		fields=[
			"employee_name as name",
			"name as id",
			"lft",
			"rgt",
			"reports_to",
			"image",
			"designation as title",
		],
		filters=filters,
		order_by="name",
	)

	for employee in employees:
		employee.connections = get_connections(employee.id, employee.lft, employee.rgt)
		employee.expandable = bool(employee.connections)

	return employees


def get_connections(employee: str, lft: int, rgt: int) -> int:
	Employee = frappe.qb.DocType("Employee")
	query = (
		frappe.qb.from_(Employee)
		.select(Count(Employee.name))
		.where((Employee.lft > lft) & (Employee.rgt < rgt) & (Employee.status == "Active"))
	).run()

	return query[0][0]


# ---------------------------------------------------------------------------- attendance
# The chart shows each person's day (SOP HR-03). Today is read from the punches as they
# come in; a past day from the attendance marked for it.
DAY_STATUS = {
	"Present": "present",
	"Work From Home": "present",
	"Half Day": "half",
	"On Leave": "leave",
	"Absent": "absent",
}


def _attendance_people(company, user):
	"""Active people whose day the user may see: HR everyone in the companies open to them,
	anyone else their own team."""
	filters = {"status": "Active"}
	if is_hr(user):
		companies = frappe.get_list("Company", pluck="name")
		if company and company not in companies:
			frappe.throw(frappe._("You cannot see company {0}.").format(company), frappe.PermissionError)
		filters["company"] = ("in", [company] if company else companies or [""])
	else:
		team = team_of(own_employees(user))
		if not team:
			return []
		filters["name"] = ("in", sorted(team))
		if company:
			filters["company"] = company
	return frappe.get_all(
		"Employee", filters=filters, fields=["name", "company", "default_shift", "date_of_joining"]
	)


def _shifts_on(people, day) -> dict:
	"""{employee: shift type} on the day: an active assignment first, else the default shift."""
	shift = {p.name: p.default_shift for p in people}
	if not people:
		return shift
	for row in frappe.db.sql(
		"""select employee, shift_type from `tabShift Assignment`
		where docstatus = 1 and status = 'Active' and employee in %(people)s
		and start_date <= %(day)s and (end_date is null or end_date >= %(day)s)
		order by start_date""",
		{"people": tuple(shift), "day": day},
		as_dict=True,
	):
		shift[row.employee] = row.shift_type
	return shift


def _hhmm(value) -> str | None:
	return get_datetime(value).strftime("%H:%M") if value else None


def _leaves(names, from_date, to_date) -> dict:
	"""{(employee, date): leave type} for approved leave."""
	out = {}
	for row in frappe.get_all(
		"Leave Application",
		filters={
			"employee": ("in", names),
			"docstatus": 1,
			"status": "Approved",
			"from_date": ("<=", to_date),
			"to_date": (">=", from_date),
		},
		fields=["employee", "leave_type", "from_date", "to_date"],
	):
		day = max(getdate(row.from_date), from_date)
		while day <= min(getdate(row.to_date), to_date):
			out[(row.employee, day)] = row.leave_type
			day = add_days(day, 1)
	return out


def _past_days(people, from_date, to_date) -> dict:
	"""{employee: {date: state}} for days before today, from the attendance marked."""
	names = [p.name for p in people] or [""]
	marked = {}
	for row in frappe.get_all(
		"Attendance",
		filters={
			"employee": ("in", names),
			"docstatus": 1,
			"attendance_date": ("between", [from_date, to_date]),
		},
		fields=[
			"employee",
			"attendance_date",
			"status",
			"late_entry",
			"early_exit",
			"in_time",
			"out_time",
			"leave_type",
		],
	):
		marked[(row.employee, getdate(row.attendance_date))] = row
	leave = _leaves(names, from_date, to_date)
	holidays = get_employee_holidays({p.name: p.company for p in people}, from_date, to_date)
	not_tracked = untracked(names)
	out = {}
	for p in people:
		days = out.setdefault(p.name, {})
		day = from_date
		while day <= to_date:
			row = marked.get((p.name, day))
			if row:
				state = {
					"s": DAY_STATUS.get(row.status, "present"),
					"in": _hhmm(row.in_time),
					"out": _hhmm(row.out_time),
					"late": cint(row.late_entry),
					"early": cint(row.early_exit),
				}
				if row.leave_type:
					state["leave"] = row.leave_type
			elif (p.name, day) in leave:
				state = {"s": "leave", "leave": leave[(p.name, day)]}
			elif day in holidays.get(p.name, {}):
				state = {"s": "off", "weekly": cint(holidays[p.name][day])}
			elif p.date_of_joining and getdate(p.date_of_joining) > day:
				state = {"s": "none"}
			else:
				state = {"s": "untracked" if p.name in not_tracked else "not_marked"}
			days[str(day)] = state
			day = add_days(day, 1)
	return out


def _today(people, day) -> dict:
	"""{employee: state} for today, from the punches so far."""
	from indian_hrms_compliance.hr.doctype.employee_checkin.employee_checkin import dedupe_rapid_checkins

	names = [p.name for p in people] or [""]
	punches = {}
	for row in frappe.db.sql(
		"""select employee, log_type, time from `tabEmployee Checkin`
		where employee in %(names)s and time >= %(day)s and time < %(next)s order by employee, time""",
		{"names": tuple(names), "day": day, "next": add_days(day, 1)},
		as_dict=True,
	):
		punches.setdefault(row.employee, []).append(row)
	window = frappe.db.get_single_value("HR Settings", "duplicate_checkin_window_minutes")
	shifts = _shifts_on(people, day)
	shift_types = {
		row.name: row
		for row in frappe.get_all(
			"Shift Type",
			fields=["name", "start_time", "enable_late_entry_marking", "late_entry_grace_period"],
		)
	}
	leave = _leaves(names, day, day)
	holidays = get_employee_holidays({p.name: p.company for p in people}, day, day)
	not_tracked = untracked(names)
	out = {}
	for p in people:
		logs = dedupe_rapid_checkins(punches.get(p.name, []), window)
		shift = shift_types.get(shifts.get(p.name))
		state = {"shift": shift.name if shift else None}
		if shift:
			state["starts"] = str(to_timedelta(shift.start_time))[:-3].zfill(5)
		if p.name in not_tracked:
			# a director's day is not counted: their leave and holidays show, nothing else
			state["untracked"] = 1
			if (p.name, day) in leave:
				state.update({"s": "leave", "leave": leave[(p.name, day)]})
			elif day in holidays.get(p.name, {}):
				state.update({"s": "off", "weekly": cint(holidays[p.name][day])})
			else:
				state["s"] = "untracked"
		elif logs:
			first, last = logs[0], logs[-1]
			kind = (last.log_type or "").upper()
			inside = kind == "IN" if kind in ("IN", "OUT") else len(logs) % 2 == 1
			state.update({"s": "in" if inside else "out", "in": _hhmm(first.time), "punches": len(logs)})
			if not inside:
				state["out"] = _hhmm(last.time)
			if shift and cint(shift.enable_late_entry_marking):
				due = datetime.combine(day, datetime.min.time()) + to_timedelta(shift.start_time)
				state["late"] = int(
					get_datetime(first.time) > due + timedelta(minutes=cint(shift.late_entry_grace_period))
				)
			if (p.name, day) in leave:
				state["leave"] = leave[(p.name, day)]
		elif (p.name, day) in leave:
			state.update({"s": "leave", "leave": leave[(p.name, day)]})
		elif day in holidays.get(p.name, {}):
			state.update({"s": "off", "weekly": cint(holidays[p.name][day])})
		else:
			state["s"] = "not_in" if shift else "no_shift"
		out[p.name] = state
	return out


@frappe.whitelist()
def get_chart_attendance(company: str | None = None, for_date: str | None = None) -> dict:
	"""Each person's day for the chart. HR sees everyone; anyone else their own team, that is
	themselves and everyone below them by the reports-to lines."""
	day = min(getdate(for_date or today()), getdate(today()))
	people = _attendance_people(company, frappe.session.user)
	if day == getdate(today()):
		states = _today(people, day)
	else:
		states = {name: days[str(day)] for name, days in _past_days(people, day, day).items()}
	return {"date": str(day), "today": day == getdate(today()), "people": states}


@frappe.whitelist()
def get_person_days(employee: str, days: int = 14) -> list:
	"""The last days of one person, oldest first, for the chart's side panel."""
	people = [p for p in _attendance_people(None, frappe.session.user) if p.name == employee]
	if not people:
		frappe.throw(frappe._("You cannot see this person's attendance."), frappe.PermissionError)
	end = getdate(today())
	start = add_days(end, -max(min(cint(days), 62), 1) + 1)
	past = _past_days(people, start, add_days(end, -1)).get(employee, {}) if start < end else {}
	rows = [{"date": d, **state} for d, state in sorted(past.items())]
	rows.append({"date": str(end), **_today(people, end)[employee]})
	return rows
