# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The User Permissions of HR's own logins.

ERPNext gives a login, together with its Employee record, a User Permission on that employee and
on the company. For an employee that is right. HR, who work with the records of others, then see
nobody but themselves, and a virtual record does the same to them again. So the one on their own
record is not made for them, and goes when somebody becomes HR. A limit to companies stays, and so
does one an administrator has made to certain other people.
"""

import frappe

HR_ROLES = {"HR Manager", "HR User", "System Manager"}


def is_hr(user) -> bool:
	# read from the table: the roles in memory may be older than the save this is part of
	return bool(
		user
		and frappe.db.exists(
			"Has Role", {"parenttype": "User", "parent": user, "role": ("in", sorted(HR_ROLES))}
		)
	)


def keep_to_company(user, company, employee):
	"""The company of a new record. HR who are limited to no company, and have a record already,
	see all of them: a second record, as a virtual one, does not take that away."""
	from frappe.permissions import add_user_permission

	limited = frappe.db.exists("User Permission", {"user": user, "allow": "Company"})
	if limited or not frappe.db.exists("Employee", {"user_id": user, "name": ("!=", employee)}):
		add_user_permission("Company", company, user, ignore_permissions=True)


def lift_own_limit(user) -> int:
	"""Take away the User Permissions on the user's own records, unless there are some on other
	people too: then somebody has chosen whom this user looks after."""
	rows = frappe.get_all(
		"User Permission", filters={"user": user, "allow": "Employee"}, fields=["name", "for_value"]
	)
	own = set(frappe.get_all("Employee", filters={"user_id": user}, pluck="name"))
	if not rows or any(row.for_value not in own for row in rows):
		return 0
	for row in rows:
		frappe.delete_doc("User Permission", row.name, force=True, ignore_permissions=True)
	return len(rows)


def on_user_update(doc, method=None):
	"""Somebody becomes HR after their Employee record was made."""
	if is_hr(doc.name):
		lift_own_limit(doc.name)


def lift_all():
	"""For the patch: every HR login there is."""
	users = frappe.get_all(
		"Has Role", filters={"parenttype": "User", "role": ("in", sorted(HR_ROLES))}, pluck="parent"
	)
	for user in sorted(set(users)):
		lift_own_limit(user)
