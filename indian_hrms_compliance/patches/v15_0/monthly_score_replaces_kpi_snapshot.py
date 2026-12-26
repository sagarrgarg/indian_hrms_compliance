# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The score of a month takes the place of the weekly KPI Snapshot, which only the app read.
Its table stays in the database, as Frappe leaves it."""

import frappe


def execute():
	frappe.delete_doc("DocType", "KPI Snapshot", ignore_missing=True, force=True)
