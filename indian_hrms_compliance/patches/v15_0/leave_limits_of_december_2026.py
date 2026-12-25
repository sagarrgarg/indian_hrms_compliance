# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Leave limits HR asked for in December 2026, on the leave types a site already has.

Casual leave: at most 2 days in a row. Sick leave: more than 2 days in a row only with a
medical certificate. Casual, sick and earned leave are not clubbed. Leave types are found by
their usual names; one with another name is set by HR on the Leave Type.
"""

import frappe

NOT_CLUBBED = {"not_joined_with_other_leave": 1}
LIMITS = {
	("casual leave", "cl"): {"max_continuous_days_allowed": 2, **NOT_CLUBBED},
	("sick leave", "medical leave", "sl"): {"certificate_after_days": 2, **NOT_CLUBBED},
	("earned leave", "privilege leave", "privileged leave", "annual leave", "el", "pl"): NOT_CLUBBED,
}


def execute():
	limits = {name: values for names, values in LIMITS.items() for name in names}
	for leave_type in frappe.get_all("Leave Type", pluck="name"):
		values = limits.get(leave_type.strip().lower())
		if values:
			frappe.db.set_value("Leave Type", leave_type, values)
	frappe.clear_cache(doctype="Leave Type")
