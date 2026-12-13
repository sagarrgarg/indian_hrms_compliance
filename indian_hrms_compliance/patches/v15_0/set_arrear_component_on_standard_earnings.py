# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Arrears and Payroll Corrections recalculate only components marked Arrear
Component. Mark the standard pay heads (Basic, HRA, Conveyance) that follow payment days so back-dated
increments and LWP reversals work out of the box. Statutory deductions (PF, ESI,
PT, TDS) stay unmarked: the slip that pays the arrear computes them again."""

import frappe

STANDARD_EARNINGS = ("Basic", "House Rent Allowance", "Conveyance Allowance", "Special Allowance", "Dearness Allowance")


def execute():
	# only where the head already follows payment days: a head a company pays as a
	# fixed amount keeps its proration setting (arrears need a payment-days head)
	for name in STANDARD_EARNINGS:
		if frappe.db.exists(
			"Salary Component",
			{"name": name, "type": "Earning", "statistical_component": 0, "depends_on_payment_days": 1},
		):
			frappe.db.set_value("Salary Component", name, "arrear_component", 1, update_modified=False)
