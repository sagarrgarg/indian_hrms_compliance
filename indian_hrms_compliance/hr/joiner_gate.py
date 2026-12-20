# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A new employee comes only through an Employee Onboarding Application.

The candidate fills the form from an invite link, or HR fills it with a walk-in
candidate on the desk; Create Employee on the application then makes the
Employee. Nobody else adds an Employee: not from the Employee list, a link
field, Duplicate, a Job Offer, Data Import or the API. Only a System Manager
may still add one directly, for setup, repair or a bulk import.

Two approved paths open the gate for their own insert (approved_path): Create
Employee on the application, and an Employee Transfer that gives the person a
new Employee ID in another company (an existing employee, not a joiner).
"""

from contextlib import contextmanager

import frappe
from frappe import _

DIRECT_ADD_ROLE = "System Manager"
FLAG = "employee_insert_approved"


def may_add_directly(user: str | None = None) -> bool:
	return DIRECT_ADD_ROLE in frappe.get_roles(user or frappe.session.user)


@contextmanager
def approved_path():
	"""Let the inserts inside this block through (Create Employee, Employee Transfer)."""
	previous = frappe.flags.get(FLAG)
	frappe.flags[FLAG] = True
	try:
		yield
	finally:
		frappe.flags[FLAG] = previous


def guard_employee_insert(doc, method=None):
	"""Employee before_insert: refuse an employee that skipped the onboarding application."""
	if frappe.flags.get(FLAG) or may_add_directly():
		return
	# site install, migration and the setup wizard make their own records
	if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
		return
	if frappe.flags.in_setup_wizard:
		return
	frappe.throw(
		_(
			"Add employees through an Employee Onboarding Application: send the candidate the invite link, "
			"or for a walk-in open a new application and fill it in with them. Only a System Manager can add "
			"an employee directly."
		),
		title=_("Use an Onboarding Application"),
	)


def hide_direct_add(bootinfo):
	"""Take Employee out of what the desk offers to create or import, so the
	Employee list, link fields and Duplicate show no Add for this user."""
	user = bootinfo.get("user")
	if not user or user.get("name") in (None, "Guest") or may_add_directly(user.get("name")):
		return
	for key in ("can_create", "can_import", "in_create"):
		if isinstance(user.get(key), list) and "Employee" in user[key]:
			user[key] = [dt for dt in user[key] if dt != "Employee"]
