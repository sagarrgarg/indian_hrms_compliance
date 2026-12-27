# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What a statutory return asks of each employee, read once for everybody on it.

The rules ask for one person at a time (`fact`), which is right for one slip. A register of a few
hundred people runs them inside `read_once`, which answers from one query."""

from contextlib import contextmanager

import frappe

FACTS = (
	"date_of_birth",
	"date_of_joining",
	"relieving_date",
	"eps_member",
	"uan_number",
	"esic_ip_number",
	"differently_abled",
	"gender",
	"branch",
	"company",
)


@contextmanager
def read_once(employees):
	before = frappe.flags.employee_facts
	frappe.flags.employee_facts = {
		row.name: row
		for row in frappe.get_all(
			"Employee",
			filters={"name": ("in", list(employees) or [""])},
			fields=["name", *(field for field in FACTS if _on_this_site(field))],
		)
	}
	try:
		yield
	finally:
		frappe.flags.employee_facts = before


def fact(employee, field):
	"""One field of the employee; None where the site does not have it."""
	known = (frappe.flags.employee_facts or {}).get(employee)
	if known is not None:
		return known.get(field)
	return frappe.db.get_value("Employee", employee, field) if _on_this_site(field) else None


def _on_this_site(field) -> bool:
	return frappe.get_meta("Employee").has_field(field)
