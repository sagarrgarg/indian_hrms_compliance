# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe import _
from frappe.utils import cint, flt

from indian_hrms_compliance.hr.doctype.leave_application.leave_application import leave_balance_on
from indian_hrms_compliance.hr.employee_access import own_team_only, within_companies
from indian_hrms_compliance.hr.leave_book import LeaveBook


@within_companies
@own_team_only
def execute(filters=None):
	leave_types = frappe.db.sql_list("select name from `tabLeave Type` order by name asc")

	columns = get_columns(leave_types)
	data = get_data(filters, leave_types)

	return columns, data


def get_columns(leave_types):
	columns = [
		_("Employee") + ":Link/Employee:150",
		_("Employee Name") + "::200",
		_("Department") + ":Link/Department:150",
	]

	for leave_type in leave_types:
		columns.append(_(leave_type) + ":Float:160")

	return columns


def get_conditions(filters):
	conditions = {
		"company": filters.company,
	}
	if filters.get("employee_status"):
		conditions.update({"status": filters.get("employee_status")})
	if filters.get("department"):
		conditions.update({"department": filters.get("department")})
	if filters.get("employee"):
		conditions.update({"employee": filters.get("employee")})

	return conditions


def get_data(filters, leave_types):
	conditions = get_conditions(filters)

	active_employees = frappe.get_list(
		"Employee",
		filters=conditions,
		fields=["name", "employee_name", "department", "user_id"],
		order_by="modified desc",
	)

	precision = cint(frappe.db.get_single_value("System Settings", "float_precision")) or 2
	book = LeaveBook(employee.name for employee in active_employees)

	data = []
	for employee in active_employees:
		row = [employee.name, employee.employee_name, employee.department]
		allocations = book.allocations(employee.name, filters.date)
		for leave_type in leave_types:
			remaining = 0
			if leave_type in allocations:
				# as get_leave_details has it: until the allocation ends
				remaining = leave_balance_on(
					employee.name,
					leave_type,
					filters.date,
					to_date=allocations[leave_type].to_date,
					consider_all_leaves_in_the_allocation_period=True,
					book=book,
				)

			row += [flt(remaining, precision)]

		data.append(row)

	return data
