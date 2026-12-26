# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Reading many Salary Slips at once, for the returns made from them."""

import frappe

TABLES = ("earnings", "deductions", "employer_provisions")
AT_ONCE = 200


def slips_with_rows(names):
	"""The slips with their component rows, in the order of the names, to read only. Two
	queries for every 200 slips, where get_doc makes one for each table of each slip."""
	names = list(names)
	for start in range(0, len(names), AT_ONCE):
		batch = names[start : start + AT_ONCE]
		slips = {
			slip.name: slip
			for slip in frappe.get_all("Salary Slip", filters={"name": ("in", batch)}, fields=["*"])
		}
		for slip in slips.values():
			slip.update({table: [] for table in TABLES})
		for row in frappe.get_all(
			"Salary Detail",
			filters={"parent": ("in", batch), "parenttype": "Salary Slip", "parentfield": ("in", TABLES)},
			fields=["*"],
			order_by="idx",
		):
			slips[row.parent][row.parentfield].append(row)
		yield from (slips[name] for name in batch if name in slips)
