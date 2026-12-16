"""Name the bonus head on each Statutory Component Mapping.

A Full and Final Statement counts the bonus paid in the year against the least the
Code on Wages gives, and reads the head from the mapping. Sites that pay it under
"Statutory Bonus" get that head filled in; any other head is HR's to name.
"""

import frappe

BONUS = "Statutory Bonus"


def execute():
	if not frappe.db.exists("Salary Component", BONUS):
		return
	for name in frappe.get_all(
		"Statutory Component Mapping", filters={"bonus_component": ("is", "not set")}, pluck="name"
	):
		frappe.db.set_value(
			"Statutory Component Mapping", name, "bonus_component", BONUS, update_modified=False
		)
