"""The two Income Tax Slabs that ship with the app are for every company.

They were made with no company, and Frappe filled in the default one: the other companies of
the group found no slab, for the default of a new salary and for the old and new regime in the
app's tax declaration.
"""

import frappe

from indian_hrms_compliance.regional.india.tax_defaults import NEW_REGIME_SLAB, OLD_REGIME_SLAB


def execute():
	default = frappe.db.get_single_value("Global Defaults", "default_company")
	for name in (OLD_REGIME_SLAB, NEW_REGIME_SLAB):
		if default and frappe.db.get_value("Income Tax Slab", name, "company") == default:
			frappe.db.set_value("Income Tax Slab", name, "company", None)
