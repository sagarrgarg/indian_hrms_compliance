# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Month-wise male and female headcount: employees on the rolls on the last day
of each month, with the month's joiners and leavers."""

import frappe
from frappe import _
from frappe.utils import add_months, flt, get_first_day, get_last_day, getdate

from indian_hrms_compliance.hr.employee_access import within_companies
from indian_hrms_compliance.hr.day_counts import get_employees, is_employed_on


@within_companies
def execute(filters=None):
	filters = frappe._dict(filters or {})
	from_date = get_first_day(filters.get("from_date") or getdate())
	to_date = get_last_day(filters.get("to_date") or getdate())
	if from_date > to_date:
		frappe.throw(_("From Date must be before To Date."))

	employees = get_employees(
		frappe._dict({key: filters.get(key) for key in ("company", "branch", "department")}),
		["name", "gender", "date_of_joining", "relieving_date", "status"],
		include_virtual=bool(filters.get("include_virtual_employees")),
	)

	data = []
	month = from_date
	while month <= to_date:
		month_end = get_last_day(month)
		row = frappe._dict(
			{"month": month.strftime("%b %Y"), "male": 0, "female": 0, "other": 0, "joined": 0, "left": 0}
		)
		for employee in employees:
			key = bucket(employee.gender)
			if is_employed_on(employee, month_end):
				row[key] += 1
			if employee.date_of_joining and month <= getdate(employee.date_of_joining) <= month_end:
				row.joined += 1
			if employee.relieving_date and month <= getdate(employee.relieving_date) <= month_end:
				row.left += 1
		row.total = row.male + row.female + row.other
		row.female_percent = flt(row.female * 100 / row.total, 1) if row.total else 0
		data.append(row)
		month = add_months(month, 1)

	return get_columns(), data, None, get_chart(data)


def bucket(gender) -> str:
	gender = (gender or "").strip().lower()
	if gender == "male":
		return "male"
	if gender == "female":
		return "female"
	return "other"


def get_columns():
	return [
		{"fieldname": "month", "label": _("Month"), "fieldtype": "Data", "width": 110},
		{"fieldname": "male", "label": _("Male"), "fieldtype": "Int", "width": 90},
		{"fieldname": "female", "label": _("Female"), "fieldtype": "Int", "width": 90},
		{"fieldname": "other", "label": _("Other / Not Set"), "fieldtype": "Int", "width": 120},
		{"fieldname": "total", "label": _("Total"), "fieldtype": "Int", "width": 90},
		{"fieldname": "female_percent", "label": _("Female %"), "fieldtype": "Percent", "width": 90},
		{"fieldname": "joined", "label": _("Joined in Month"), "fieldtype": "Int", "width": 120},
		{"fieldname": "left", "label": _("Left in Month"), "fieldtype": "Int", "width": 110},
	]


def get_chart(data):
	return {
		"data": {
			"labels": [row.month for row in data],
			"datasets": [
				{"name": _("Male"), "values": [row.male for row in data]},
				{"name": _("Female"), "values": [row.female for row in data]},
			],
		},
		"type": "bar",
		"barOptions": {"stacked": 1},
	}
