# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""One reader for HR Settings, and the defaults a Single never gets by itself.

A Single keeps its values as rows, one per field. A field added later has no row, so the
default in its form definition never applies: a switch that is on by default reads as off,
and the form shows 0 where the code means 7. `seed_missing_defaults` writes those rows
after every migrate, so a new setting needs no patch of its own.

Only a field that has no row is seeded. Saving the form writes a row for every field, an
empty one included, so a row means somebody has had the chance to choose and is left alone.
"""

import frappe
from frappe.utils import cint, flt

HR_SETTINGS = "HR Settings"
SEEDED_SINGLES = (HR_SETTINGS, "Payroll Settings")
ALERTS_ROLE = "HR Manager"
NUMBERS = {"Check": cint, "Int": cint, "Float": flt, "Currency": flt, "Percent": flt}
NO_VALUE = ("Section Break", "Column Break", "Tab Break", "HTML", "Button", "Table", "Table MultiSelect")


def hr_setting(fieldname, default=None):
	"""An HR Settings value. Empty gives `default`, else the default the form defines.

	A field the site does not have yet (code ahead of its migrate) also gives `default`.
	A stored 0 is a choice, and comes back as 0.
	"""
	df = frappe.get_meta(HR_SETTINGS).get_field(fieldname)
	if not df:
		return default
	value = frappe.db.get_single_value(HR_SETTINGS, fieldname)
	if value in (None, ""):
		return default if default is not None else field_default(df)
	return value


def field_default(df):
	"""The default a field carries in its form definition, in the field's own type."""
	if df.default in (None, ""):
		return None
	cast = NUMBERS.get(df.fieldtype)
	return cast(df.default) if cast else df.default


def hr_alerts_role():
	"""The role whose users get the HR digests and escalations."""
	return hr_setting("hr_alerts_role") or ALERTS_ROLE


def seed_missing_defaults():
	"""Store the default of every settings field that has one and was never saved."""
	for doctype in SEEDED_SINGLES:
		if not frappe.db.exists("DocType", doctype):
			continue
		stored = frappe.db.get_singles_dict(doctype)
		seeded = False
		for df in frappe.get_meta(doctype).fields:
			if df.fieldtype in NO_VALUE or df.fieldname in stored:
				continue
			value = field_default(df)
			if value in (None, ""):
				continue
			if df.fieldtype == "Link" and not frappe.db.exists(df.options, value):
				continue
			frappe.db.set_single_value(doctype, df.fieldname, value, update_modified=False)
			seeded = True
		if seeded:
			frappe.clear_cache(doctype=doctype)
