# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Active employees whose phone or browser was never registered for the messages of the app."""

import frappe
from frappe import _

from indian_hrms_compliance.hr.employee_access import readable_only


@readable_only
def execute(filters=None):
	return _columns(), _rows(frappe._dict(filters or {}))


def _columns():
	return [
		{"label": _("Employee"), "fieldname": "employee", "fieldtype": "Link", "options": "Employee", "width": 130},
		{"label": _("Employee Name"), "fieldname": "employee_name", "fieldtype": "Data", "width": 180},
		{"label": _("Designation"), "fieldname": "designation", "fieldtype": "Link", "options": "Designation", "width": 160},
		{"label": _("Department"), "fieldname": "department", "fieldtype": "Link", "options": "Department", "width": 160},
		{"label": _("Branch"), "fieldname": "branch", "fieldtype": "Link", "options": "Branch", "width": 130},
		{"label": _("Company"), "fieldname": "company", "fieldtype": "Link", "options": "Company", "width": 180},
		{"label": _("Why"), "fieldname": "why", "fieldtype": "Data", "width": 260},
	]


def _rows(filters):
	Employee, User = frappe.qb.DocType("Employee"), frappe.qb.DocType("User")
	Registration = frappe.qb.DocType("Push Registration")
	query = (
		frappe.qb.from_(Employee)
		.left_join(User)
		.on(User.name == Employee.user_id)
		.left_join(Registration)
		.on(Registration.user == Employee.user_id)
		.select(
			Employee.name.as_("employee"),
			Employee.employee_name,
			Employee.designation,
			Employee.department,
			Employee.branch,
			Employee.company,
			User.enabled,
		)
		.where((Employee.status == "Active") & Registration.name.isnull())
		.orderby(Employee.company)
		.orderby(Employee.employee_name)
	)
	# the same person has a real record
	if frappe.get_meta("Employee").has_field("is_virtual_employee"):
		query = query.where(Employee.is_virtual_employee != 1)
	for field in ("company", "branch"):
		if filters.get(field):
			query = query.where(Employee[field] == filters[field])
	rows = query.run(as_dict=True)
	for row in rows:
		enabled = row.pop("enabled")
		if enabled is None:
			row.why = _("Has no login")
		elif not enabled:
			row.why = _("The login is disabled")
		else:
			row.why = _("Has not allowed notifications in the app yet")
	return rows
