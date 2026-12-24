# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe

from indian_hrms_compliance.hr import employee_access
from indian_hrms_compliance.overrides.grievance_workflow import let_reviewer_open


def execute():
	"""An employee sees their own records, a manager their team's; pay, identity numbers, bank
	and grievances only their own (hr/employee_access.py).

	- HR keeps reading and writing the private fields of the Employee record;
	- the manager who reviews a grievance now keeps access to it.
	"""
	employee_access.let_hr_see_private_fields()
	employee_access.hide_private_fields()
	for todo in frappe.get_all(
		"ToDo",
		filters={"reference_type": "Employee Grievance", "status": "Open", "allocated_to": ("is", "set")},
		fields=["reference_name", "allocated_to"],
	):
		if frappe.db.exists("Employee Grievance", todo.reference_name):
			let_reviewer_open(todo.reference_name, todo.allocated_to)
