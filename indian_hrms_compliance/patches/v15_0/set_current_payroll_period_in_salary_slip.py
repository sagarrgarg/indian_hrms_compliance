# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Salary Slip.current_payroll_period is new: fill it on existing slips from the
Payroll Period of their company that covers the slip's start date."""

import frappe


def execute():
	frappe.db.sql(
		"""
		update `tabSalary Slip` ss
		join `tabPayroll Period` pp
			on pp.company = ss.company
			and ss.start_date between pp.start_date and pp.end_date
		set ss.current_payroll_period = pp.name
		where ifnull(ss.current_payroll_period, '') = ''
		"""
	)
