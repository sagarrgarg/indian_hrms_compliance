# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Per employee: days worked against the shift's Required Working Hours, the
hours worked, and how many days fell short and by how much."""

import frappe
from frappe import _
from frappe.utils import flt, get_first_day, getdate, today

from indian_hrms_compliance.hr.employee_access import within_companies
from indian_hrms_compliance.hr.day_counts import get_employees


@within_companies
def execute(filters=None):
	filters = frappe._dict(filters or {})
	from_date = getdate(filters.get("from_date") or get_first_day(today()))
	to_date = getdate(filters.get("to_date") or today())
	if from_date > to_date:
		frappe.throw(_("From Date must be before To Date."))

	employee_filters = frappe._dict({key: filters.get(key) for key in ("company", "branch", "department")})
	employees = {e.name: e for e in get_employees(employee_filters, ["name", "employee_name", "branch"])}
	if filters.get("employee"):
		employees = {k: v for k, v in employees.items() if k == filters.employee}
	if not employees:
		return get_columns(), []

	required = dict(
		frappe.get_all(
			"Shift Type", filters={"required_working_hours": (">", 0)}, fields=["name", "required_working_hours"], as_list=True
		)
	)
	attendance = frappe.get_all(
		"Attendance",
		filters={
			"docstatus": 1,
			"employee": ("in", list(employees)),
			"attendance_date": ("between", [from_date, to_date]),
			"status": ("in", ["Present", "Work From Home"]),
			"shift": ("in", list(required) or [""]),
			"working_hours": (">", 0),
		},
		fields=["employee", "shift", "working_hours", "short_hours"],
	)

	rows = {}
	for att in attendance:
		row = rows.setdefault(
			att.employee,
			frappe._dict(
				{
					"employee": att.employee,
					"employee_name": employees[att.employee].employee_name,
					"branch": employees[att.employee].branch,
					"days_measured": 0,
					"required_hours": 0,
					"worked_hours": 0,
					"short_days": 0,
					"hours_short": 0,
				}
			),
		)
		row.days_measured += 1
		row.required_hours += flt(required.get(att.shift))
		row.worked_hours += flt(att.working_hours)
		short = flt(att.short_hours) or max(flt(required.get(att.shift)) - flt(att.working_hours), 0)
		if short > 0:
			row.short_days += 1
			row.hours_short += short

	data = []
	for row in rows.values():
		row.compliance = flt(100 * (row.days_measured - row.short_days) / row.days_measured, 1)
		row.worked_hours, row.required_hours, row.hours_short = (
			flt(row.worked_hours, 2),
			flt(row.required_hours, 2),
			flt(row.hours_short, 2),
		)
		if filters.get("only_short") and not row.short_days:
			continue
		data.append(row)
	data.sort(key=lambda r: (-r.hours_short, r.employee))
	return get_columns(), data


def get_columns():
	return [
		{"fieldname": "employee", "label": _("Employee"), "fieldtype": "Link", "options": "Employee", "width": 130},
		{"fieldname": "employee_name", "label": _("Employee Name"), "fieldtype": "Data", "width": 170},
		{"fieldname": "branch", "label": _("Location (Branch)"), "fieldtype": "Link", "options": "Branch", "width": 130},
		{"fieldname": "days_measured", "label": _("Days Worked"), "fieldtype": "Int", "width": 110},
		{"fieldname": "required_hours", "label": _("Required Hours"), "fieldtype": "Float", "width": 120},
		{"fieldname": "worked_hours", "label": _("Worked Hours"), "fieldtype": "Float", "width": 120},
		{"fieldname": "short_days", "label": _("Days Short"), "fieldtype": "Int", "width": 100},
		{"fieldname": "hours_short", "label": _("Hours Short"), "fieldtype": "Float", "width": 110},
		{"fieldname": "compliance", "label": _("Days Complete %"), "fieldtype": "Percent", "width": 130},
	]
