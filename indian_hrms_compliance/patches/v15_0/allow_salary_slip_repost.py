# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Allow Salary Slip and Expense Claim in Repost Accounting Ledger Settings.

The repost_allowed_doctypes hook routes a repost of these to their
make_gl_entries; ERPNext still refuses any voucher type not ticked in the
settings, so add the rows. Idempotent.
"""

import frappe

TYPES = ("Salary Slip", "Expense Claim")


def execute():
	if not frappe.db.exists("DocType", "Repost Accounting Ledger Settings"):
		# ERPNext v16 moved the allowed types into Accounts Settings
		settings = frappe.get_single("Accounts Settings")
		allowed = [d.document_type for d in settings.repost_allowed_types]
		missing = [kind for kind in TYPES if kind not in allowed]
		if missing:
			for kind in missing:
				settings.append("repost_allowed_types", {"document_type": kind})
			settings.flags.ignore_permissions = True
			settings.save()
		return

	settings = frappe.get_single("Repost Accounting Ledger Settings")
	allowed = {d.document_type: d for d in settings.allowed_types}
	missing = [kind for kind in TYPES if kind not in allowed or not allowed[kind].allowed]
	if not missing:
		return
	for kind in missing:
		if kind in allowed:
			allowed[kind].allowed = 1
		else:
			settings.append("allowed_types", {"document_type": kind, "allowed": 1})
	settings.flags.ignore_permissions = True
	settings.save()
