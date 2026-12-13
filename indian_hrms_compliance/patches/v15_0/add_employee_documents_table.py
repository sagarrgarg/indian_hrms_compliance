# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Superseded: Employee documents live in Employee.documents (Employee Document, Frappe HR v16),
created by setup.get_custom_fields. migrate_employee_documents_table moves the rows this patch's
table held, and the old field is removed after migrate. Kept as a no-op so patches.txt is stable
and a fresh install does not recreate the old table."""


def execute():
	pass
