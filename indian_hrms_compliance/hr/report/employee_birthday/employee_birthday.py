# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe import _
from frappe.query_builder import Criterion
from frappe.query_builder.functions import Extract
from frappe.utils import getdate

from erpnext.accounts.utils import build_qb_match_conditions

from indian_hrms_compliance.hr.employee_access import own_team_only


@own_team_only
def execute(filters=None):
	# Company is optional (blank: every company the user may see); month defaults
	# to the current one. A cleared filter used to raise KeyError.
	filters = frappe._dict(filters or {})
	columns = get_columns()
	data = get_employees(filters)

	return columns, data


def get_columns():
	return [
		_("Employee") + ":Link/Employee:120",
		_("Name") + ":Data:200",
		_("Date of Birth") + ":Date:100",
		_("Branch") + ":Link/Branch:120",
		_("Department") + ":Link/Department:120",
		_("Designation") + ":Link/Designation:120",
		_("Gender") + "::60",
		_("Company") + ":Link/Company:120",
	]


def get_employees(filters):
	month = get_filtered_month(filters)

	employee = frappe.qb.DocType("Employee")
	query = (
		frappe.qb.from_(employee)
		.select(
			employee.name,
			employee.employee_name,
			employee.date_of_birth,
			employee.branch,
			employee.department,
			employee.designation,
			employee.gender,
			employee.company,
		)
		.where(employee.status == "Active")
		.where(Extract("month", employee.date_of_birth) == month)
		.where(Criterion.all(build_qb_match_conditions("Employee")))
	)
	if filters.get("company"):
		query = query.where(employee.company == filters.company)
	return query.run()


def get_filtered_month(filters):
	months = [
		"Jan",
		"Feb",
		"Mar",
		"Apr",
		"May",
		"Jun",
		"Jul",
		"Aug",
		"Sep",
		"Oct",
		"Nov",
		"Dec",
	]
	month = filters.get("month")
	return months.index(month) + 1 if month in months else getdate().month
