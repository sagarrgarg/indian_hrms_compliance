# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Shared helpers for headcount and day-count figures: who was employed on a date,
and which dates are holidays or weekly offs for each employee.

Used by the Employee Master Register, Gender Headcount and Daily Attendance
Summary reports and by the day counts on Salary Slip and Payroll Entry."""

import frappe
from frappe.utils import getdate

from indian_hrms_compliance.utils.holiday_list import (
	get_holiday_list_ranges_for_employees,
	get_holiday_weekly_off_map,
)

EMPLOYEE_FILTER_FIELDS = ("company", "branch", "department", "designation", "employment_type")


def get_employees(filters, fields, include_virtual=False, order_by="name asc"):
	"""Employees matching the report filters, through get_list so a user's
	permissions (company, branch) narrow the result."""
	conditions = {key: filters.get(key) for key in EMPLOYEE_FILTER_FIELDS if filters.get(key)}
	if filters.get("status"):
		conditions["status"] = filters.get("status")
	if not include_virtual and frappe.get_meta("Employee").has_field("is_virtual_employee"):
		conditions["is_virtual_employee"] = 0
	return frappe.get_list("Employee", filters=conditions, fields=list(fields), order_by=order_by)


def is_employed_on(employee, day) -> bool:
	"""On the rolls on `day`: joined on or before it and not relieved before it.
	A Left employee with no relieving date counts as gone."""
	day = getdate(day)
	if not employee.get("date_of_joining") or getdate(employee.date_of_joining) > day:
		return False
	if employee.get("relieving_date"):
		return getdate(employee.relieving_date) >= day
	return employee.get("status") != "Left"


def get_employee_holidays(employee_company_map: dict, start_date, end_date) -> dict:
	"""{employee: {date: is_weekly_off}} from the holiday list in effect on each
	date (Holiday List Assignment, Employee, then Company default)."""
	ranges = get_holiday_list_ranges_for_employees(employee_company_map, start_date, end_date)
	cache = {}
	holidays = {}
	for employee, employee_ranges in ranges.items():
		days = holidays.setdefault(employee, {})
		for row in employee_ranges:
			key = (row.holiday_list, row.from_date, row.to_date)
			if key not in cache:
				cache[key] = get_holiday_weekly_off_map(row.holiday_list, row.from_date, row.to_date)
			days.update(cache[key])
	return holidays


def count_holidays(holiday_map: dict, start_date, end_date) -> tuple[int, int]:
	"""(weekly offs, other holidays) within [start_date, end_date]."""
	start_date, end_date = getdate(start_date), getdate(end_date)
	weekly_offs = holidays = 0
	for day, weekly_off in (holiday_map or {}).items():
		if start_date <= day <= end_date:
			if weekly_off:
				weekly_offs += 1
			else:
				holidays += 1
	return weekly_offs, holidays
