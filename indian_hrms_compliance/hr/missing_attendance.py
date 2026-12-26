# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Missing attendance alerts (HR Settings > Missing Attendance Alerts).

A day is missing for an employee when they were on the rolls, it was not a
holiday or weekly off for them, and there is no attendance, leave application or
attendance request covering it. Daily mode checks the previous day each morning;
Weekly mode checks the previous Monday to Sunday each Monday."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, escape_html, formatdate, getdate, today

from indian_hrms_compliance.hr.day_counts import get_employee_holidays, is_employed_on
from indian_hrms_compliance.hr.utils import hr_of_company
from indian_hrms_compliance.utils.settings import hr_alerts_role


def send_missing_attendance_alerts(on_date=None):
	"""Daily scheduler job; does nothing unless HR Settings turns the alerts on."""
	settings = get_settings()
	if settings.mode not in ("Daily", "Weekly"):
		return

	on_date = getdate(on_date or today())
	if settings.mode == "Daily":
		start = end = add_days(on_date, -1)
	elif on_date.weekday() == 0:
		start, end = add_days(on_date, -7), add_days(on_date, -1)
	else:
		return

	missing = get_missing_attendance(add_days(start, -1), end)
	at_night = night_workers([e.name for e in missing], add_days(start, -1), end)
	for employee in missing:
		# last night's shift is still running: for these people the days are one earlier
		back = -1 if employee.name in at_night else 0
		employee.dates = [
			day for day in employee.dates if add_days(start, back) <= day <= add_days(end, back)
		]
	missing = [employee for employee in missing if employee.dates]
	if not missing:
		return

	if settings.notify_employee:
		notify_employees(missing)
	if settings.notify_reporting_manager:
		notify_reporting_managers(missing, start, end)
	if settings.notify_hr:
		send_company_digests(missing, start, end, hr_alerts_role())


def get_settings():
	meta = frappe.get_meta("HR Settings")
	if not meta.has_field("missing_attendance_alerts"):
		return frappe._dict()
	values = frappe.db.get_singles_dict("HR Settings")
	return frappe._dict(
		{
			"mode": values.get("missing_attendance_alerts"),
			"notify_employee": frappe.utils.cint(values.get("missing_attendance_notify_employee")),
			"notify_reporting_manager": frappe.utils.cint(values.get("missing_attendance_notify_reporting_manager")),
			# no row yet (code ahead of its migrate) means the default: on
			"notify_hr": frappe.utils.cint(values.get("missing_attendance_notify_hr", 1)),
		}
	)


def get_missing_attendance(start, end, company=None) -> list[frappe._dict]:
	"""[{employee, employee_name, company, user_id, reports_to, dates: [date, ...]}]"""
	start, end = getdate(start), getdate(end)
	filters = {"status": "Active"}
	if company:
		filters["company"] = company
	if frappe.get_meta("Employee").has_field("is_virtual_employee"):
		filters["is_virtual_employee"] = 0
	if frappe.get_meta("Employee").has_field("attendance_not_tracked"):
		filters["attendance_not_tracked"] = 0  # nothing to miss (SOP HR-03)
	employees = frappe.get_all(
		"Employee",
		filters=filters,
		fields=["name", "employee_name", "company", "user_id", "reports_to", "date_of_joining", "relieving_date", "status"],
		order_by="name asc",
	)
	if not employees:
		return []

	names = [e.name for e in employees]
	covered = get_covered_dates(names, start, end)
	holidays = get_employee_holidays({e.name: e.company for e in employees}, start, end)

	result = []
	for employee in employees:
		dates = []
		day = start
		while day <= end:
			if (
				is_employed_on(employee, day)
				and day not in holidays.get(employee.name, {})
				and (employee.name, day) not in covered
			):
				dates.append(day)
			day = add_days(day, 1)
		if dates:
			employee.dates = dates
			result.append(employee)
	return result


def night_workers(employees, start, end) -> set:
	"""Those with a shift over midnight in the period."""
	at_night = [
		shift.name
		for shift in frappe.get_all("Shift Type", fields=["name", "start_time", "end_time"])
		if shift.end_time <= shift.start_time
	]
	if not at_night or not employees:
		return set()
	assigned = frappe.get_all(
		"Shift Assignment",
		filters={
			"employee": ("in", employees),
			"shift_type": ("in", at_night),
			"docstatus": 1,
			"start_date": ("<=", end),
		},
		or_filters=[["end_date", ">=", start], ["end_date", "is", "not set"]],
		pluck="employee",
	)
	usual = frappe.get_all(
		"Employee", filters={"name": ("in", employees), "default_shift": ("in", at_night)}, pluck="name"
	)
	return {*assigned, *usual}


def get_covered_dates(employees, start, end) -> set:
	"""(employee, date) pairs with attendance (draft or submitted), or with a leave
	application or attendance request that is not rejected or cancelled."""
	covered = set()
	for row in frappe.get_all(
		"Attendance",
		filters={"employee": ("in", employees), "docstatus": ("!=", 2), "attendance_date": ("between", [start, end])},
		fields=["employee", "attendance_date"],
	):
		covered.add((row.employee, getdate(row.attendance_date)))

	ranges = frappe.get_all(
		"Leave Application",
		filters={
			"employee": ("in", employees),
			"docstatus": ("!=", 2),
			"status": ("in", ["Open", "Approved"]),
			"from_date": ("<=", end),
			"to_date": (">=", start),
		},
		fields=["employee", "from_date", "to_date"],
	) + frappe.get_all(
		"Attendance Request",
		filters={"employee": ("in", employees), "docstatus": ("!=", 2), "from_date": ("<=", end), "to_date": (">=", start)},
		fields=["employee", "from_date", "to_date", "status"],
	)
	for row in ranges:
		if row.status == "Rejected":
			continue
		day = max(getdate(row.from_date), start)
		while day <= min(getdate(row.to_date), end):
			covered.add((row.employee, day))
			day = add_days(day, 1)
	return covered


def format_dates(dates) -> str:
	return ", ".join(formatdate(day) for day in dates)


def notify_employees(missing):
	for employee in missing:
		if not employee.user_id:
			continue
		try:
			frappe.get_doc(
				{
					"doctype": "PWA Notification",
					"to_user": employee.user_id,
					"from_user": "Administrator",
					"message": _(
						"Your attendance is missing for {0}. If you were at work, raise an attendance request."
					).format(format_dates(employee.dates)),
					"reference_document_type": "Attendance Request",
				}
			).insert(ignore_permissions=True)
		except Exception:
			frappe.log_error(title="Missing attendance: employee notification failed")


def notify_reporting_managers(missing, start, end):
	team = defaultdict(list)
	for employee in missing:
		if employee.reports_to:
			team[employee.reports_to].append(employee)
	if not team:
		return
	managers = {
		row.name: row.user_id
		for row in frappe.get_all("Employee", filters={"name": ("in", list(team))}, fields=["name", "user_id"])
		if row.user_id
	}
	for manager, members in team.items():
		if manager not in managers:
			continue
		send_mail(
			[managers[manager]],
			_("Missing attendance in your team: {0}").format(period_label(start, end)),
			_("These team members have no attendance, leave or attendance request for the days listed."),
			members,
		)


def send_company_digests(missing, start, end, role):
	by_company = defaultdict(list)
	for employee in missing:
		by_company[employee.company].append(employee)
	for company, members in by_company.items():
		users = hr_of_company(company, role)
		if not users:
			continue
		send_mail(
			users,
			_("Missing attendance at {0}: {1}").format(company, period_label(start, end)),
			_("{0} employees have days with no attendance, leave or attendance request.").format(len(members)),
			members,
		)


def period_label(start, end) -> str:
	return formatdate(start) if start == end else f"{formatdate(start)} - {formatdate(end)}"


def send_mail(recipients, subject, intro, members):
	rows = "".join(
		f"<tr><td>{escape_html(m.name)}</td><td>{escape_html(m.employee_name or '')}</td>"
		f"<td>{escape_html(format_dates(m.dates))}</td></tr>"
		for m in members
	)
	message = (
		f"<p>{escape_html(intro)}</p>"
		"<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;font-size:13px'>"
		f"<tr><th>{_('Employee')}</th><th>{_('Name')}</th><th>{_('Missing Days')}</th></tr>{rows}</table>"
	)
	try:
		frappe.sendmail(recipients=recipients, subject=subject, message=message)
	except Exception:
		frappe.log_error(title="Missing attendance: email failed")
