# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Day-by-day attendance totals: how many employees were on the rolls, present,
absent, on leave, off for a holiday, and how many have no attendance marked."""

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, get_first_day, getdate, today

from indian_hrms_compliance.hr.employee_access import within_companies
from indian_hrms_compliance.hr.day_counts import get_employee_holidays, get_employees, is_employed_on

MAX_DAYS = 366


@within_companies
def execute(filters=None):
	filters = frappe._dict(filters or {})
	from_date = getdate(filters.get("from_date") or get_first_day(today()))
	to_date = getdate(filters.get("to_date") or today())
	if from_date > to_date:
		frappe.throw(_("From Date must be before To Date."))
	if date_diff(to_date, from_date) >= MAX_DAYS:
		frappe.throw(_("Pick a range of at most {0} days.").format(MAX_DAYS))

	employees = get_employees(
		frappe._dict({key: filters.get(key) for key in ("company", "branch", "department")}),
		["name", "company", "date_of_joining", "relieving_date", "status"],
	)
	if not employees:
		return get_columns(), []

	marked = get_marked_attendance([e.name for e in employees], from_date, to_date)
	holidays = get_employee_holidays({e.name: e.company for e in employees}, from_date, to_date)

	data = []
	day = from_date
	while day <= to_date:
		row = frappe._dict(
			{
				"date": day,
				"weekday": _(day.strftime("%A")),
				"employees": 0,
				"present": 0,
				"work_from_home": 0,
				"half_day": 0,
				"on_leave": 0,
				"absent": 0,
				"holiday": 0,
				"not_marked": 0,
			}
		)
		for employee in employees:
			if not is_employed_on(employee, day):
				continue
			row.employees += 1
			status = marked.get((employee.name, day))
			if status:
				row[STATUS_FIELD[status]] += 1
			elif day in holidays.get(employee.name, {}):
				row.holiday += 1
			else:
				row.not_marked += 1
		row.total_present = row.present + row.work_from_home + row.half_day
		data.append(row)
		day = add_days(day, 1)

	return get_columns(), data, None, get_chart(data)


STATUS_FIELD = {
	"Present": "present",
	"Work From Home": "work_from_home",
	"Half Day": "half_day",
	"On Leave": "on_leave",
	"Absent": "absent",
}


def get_marked_attendance(employees, from_date, to_date) -> dict:
	rows = frappe.get_all(
		"Attendance",
		filters={
			"docstatus": 1,
			"employee": ("in", employees),
			"attendance_date": ("between", [from_date, to_date]),
		},
		fields=["employee", "attendance_date", "status"],
	)
	return {
		(row.employee, getdate(row.attendance_date)): row.status for row in rows if row.status in STATUS_FIELD
	}


def get_columns():
	return [
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date", "width": 110},
		{"fieldname": "weekday", "label": _("Day"), "fieldtype": "Data", "width": 100},
		{"fieldname": "employees", "label": _("Employees"), "fieldtype": "Int", "width": 100},
		{"fieldname": "total_present", "label": _("Total Present"), "fieldtype": "Int", "width": 110},
		{"fieldname": "absent", "label": _("Absent"), "fieldtype": "Int", "width": 90},
		{"fieldname": "present", "label": _("Present"), "fieldtype": "Int", "width": 90},
		{"fieldname": "work_from_home", "label": _("Work From Home"), "fieldtype": "Int", "width": 120},
		{"fieldname": "half_day", "label": _("Half Day"), "fieldtype": "Int", "width": 90},
		{"fieldname": "on_leave", "label": _("On Leave"), "fieldtype": "Int", "width": 90},
		{"fieldname": "holiday", "label": _("Holiday / Weekly Off"), "fieldtype": "Int", "width": 140},
		{"fieldname": "not_marked", "label": _("Not Marked"), "fieldtype": "Int", "width": 100},
	]


def get_chart(data):
	return {
		"data": {
			"labels": [frappe.format(row.date, "Date") for row in data],
			"datasets": [
				{"name": _("Total Present"), "values": [row.total_present for row in data]},
				{"name": _("Absent"), "values": [row.absent for row in data]},
				{"name": _("On Leave"), "values": [row.on_leave for row in data]},
			],
		},
		"type": "bar",
		"barOptions": {"stacked": 1},
	}
