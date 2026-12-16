"""Give the new-regime Income Tax Slab its marginal relief limit.

Under the new regime no tax is payable up to a taxable income of 12,00,000, and
just above it the tax cannot exceed the income over 12,00,000 (marginal relief).
The slab this app ships, and slabs copied from it, carried the 12,00,000 limit and
no marginal relief limit, so an income a little above 12,00,000 was taxed in full:
at 12,45,000 the slips deducted 69,420 a year where 46,800 is due.

The relief stops by itself where the slab tax falls below the excess (12,70,588),
so 12,75,000 switches it on over the whole range. The field can now be changed on
a submitted slab; set it to 0 there to switch the relief off.
"""

import frappe
from frappe.utils import flt

from indian_hrms_compliance.regional.india.setup import make_custom_fields

MARGINAL_RELIEF_LIMIT = 1275000


def execute():
	if not frappe.db.exists("Company", {"country": "India"}):
		return
	make_custom_fields()
	frappe.clear_cache(doctype="Income Tax Slab")
	set_limits()


def set_limits():
	for slab in frappe.get_all(
		"Income Tax Slab",
		filters={
			"allow_tax_exemption": 0,
			"tax_relief_limit": 1200000,
			"currency": "INR",
			"docstatus": ("<", 2),
		},
		fields=["name", "marginal_relief_limit"],
	):
		if not flt(slab.marginal_relief_limit):
			frappe.db.set_value(
				"Income Tax Slab",
				slab.name,
				"marginal_relief_limit",
				MARGINAL_RELIEF_LIMIT,
				update_modified=False,
			)
