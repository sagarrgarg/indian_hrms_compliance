# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Settings now says whether an employee accepts approved work (hr/work.py). Until HR changes it
everything stays as it was: they accept it, and what waited for them still does."""

import frappe

from indian_hrms_compliance.hr.work import ACCEPTS

SETTING = ("HR Settings", "work_acceptance")


def execute():
	# Once. A second run must not undo what HR chose, nor ask for work assigned directly since.
	if frappe.db.sql(
		"SELECT 1 FROM `tabSingles` WHERE doctype = %s AND field = %s AND IFNULL(value, '') != ''", SETTING
	):
		return
	frappe.db.sql("UPDATE `tabKRA Assignment` SET needs_acceptance = 1 WHERE docstatus = 1")
	frappe.db.set_single_value(*SETTING, ACCEPTS, update_modified=False)
