# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt
from copy import deepcopy

import frappe
from frappe import _

from indian_hrms_compliance.compat import agg
from indian_hrms_compliance.hr.employee_access import own_team_only

PARAMETERS = ("Branch", "Grade", "Department", "Designation", "Employment Type")


@own_team_only
def execute(filters=None):
	if not filters:
		filters = {}

	if not filters.get("company"):
		frappe.throw(_("{0} is mandatory").format(_("Company")))
	if filters.get("parameter") not in PARAMETERS:
		frappe.throw(_("{0} is mandatory").format(_("Parameter")))

	columns = get_columns()
	employees = get_employees(filters)
	parameters = get_parameters(filters)

	chart = get_chart_data(parameters, filters)
	return columns, employees, None, chart


def get_columns():
	return [
		_("Employee") + ":Link/Employee:120",
		_("Name") + ":Data:200",
		_("Date of Birth") + ":Date:100",
		_("Branch") + ":Link/Branch:120",
		_("Department") + ":Link/Department:120",
		_("Designation") + ":Link/Designation:120",
		_("Gender") + "::100",
		_("Company") + ":Link/Company:120",
	]


def get_employees(filters):
	filters_for_employees = frappe._dict(deepcopy(filters) or {})
	filters_for_employees["status"] = "Active"
	filters_for_employees[filters.get("parameter").lower().replace(" ", "_")] = ["is", "set"]
	filters_for_employees.pop("parameter")
	return frappe.get_list(
		"Employee",
		filters=filters_for_employees,
		order_by="modified desc",
		fields=[
			"name",
			"employee_name",
			"date_of_birth",
			"branch",
			"department",
			"designation",
			"gender",
			"company",
		],
		as_list=True,
	)


def get_parameters(filters):
	if filters.get("parameter") == "Grade":
		parameter = "Employee Grade"
	else:
		parameter = filters.get("parameter")
	return frappe.get_all(parameter, pluck="name")


def get_chart_data(parameters, filters):
	"""How many of the people the user may see are in each branch, grade, and so on."""
	field = filters.get("parameter").lower().replace(" ", "_")
	counts = dict(
		frappe.get_list(
			"Employee",
			filters={"company": filters.get("company"), "status": "Active"},
			fields=[field, agg("COUNT", "*", "count")],
			group_by=field,
			order_by=field,
			as_list=True,
		)
	)

	labels = [parameter for parameter in parameters if counts.get(parameter)]
	values = [counts[label] for label in labels]

	labels.append("Not Set")
	values.append(sum(counts.values()) - sum(values))
	return {
		"data": {"labels": labels, "datasets": [{"name": "Employees", "values": values}]},
		"type": "donut",
	}
