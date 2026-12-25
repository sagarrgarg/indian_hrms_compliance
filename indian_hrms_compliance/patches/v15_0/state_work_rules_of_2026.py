# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Overtime limits and weekly-off pay of the states whose rules were read, December 2026.

Uttar Pradesh and Delhi have final rules under the Code on Wages, Haryana only drafts, so
Haryana keeps the figures of HR Settings and the day off. Only what is empty is filled: a
figure HR changed stays. The figures reach nobody until a Branch has the State.
"""

import frappe

from indian_hrms_compliance.hr.state_rules import DAY_OFF_ONLY, PAY_AND_DAY_OFF

WORK_RULES = {
	"UP": {
		"ot_daily_hours": 8,
		"ot_weekly_hours": 48,
		"ot_quarter_limit": 115,
		"weekly_off_work": PAY_AND_DAY_OFF,
		"work_rules_basis": (
			"Overtime: Uttar Pradesh OSH Rules, final 27 August 2026: over 8 hours a day or 48 a week, "
			"at most 115 hours a quarter (144 with the approval of the government).\n"
			"Weekly off: Uttar Pradesh Wages Rules, final 12 August 2026, rule 10: the overtime rate for "
			"the day, and another day off within the week before or after.\n"
			"Leave: OSH Code, section 32: after 180 days worked in the year, 1 day for every 20 worked; "
			"holidays inside the leave are not counted; 30 days go on to the next year."
		),
	},
	"DL": {
		"ot_weekly_hours": 48,
		"ot_quarter_limit": 144,
		"weekly_off_work": PAY_AND_DAY_OFF,
		"work_rules_basis": (
			"Overtime: Delhi Wages Rules, final 20 November 2026: over 48 hours a week, or 8 a day for the "
			"daily paid; at most 144 hours a quarter (offices: Delhi Shops and Establishments Act). The "
			"daily figure is left to HR Settings.\n"
			"Weekly off: the same rules, rule 6: the overtime rate for the day, and another day off within "
			"the week before or after.\n"
			"Leave: offices under the Shops and Establishments Act, section 22: 15 days of privilege leave "
			"a year, up to 45 kept, and 12 days of sick or casual leave, not kept. Others: OSH Code, "
			"section 32: 1 day for every 20 worked, 30 days go on to the next year."
		),
	},
	"HR": {
		"weekly_off_work": DAY_OFF_ONLY,
		"work_rules_basis": (
			"Haryana had only draft rules under the Labour Codes in December 2026, so overtime follows HR "
			"Settings and a worked weekly off earns another day off. The draft pays for it as well.\n"
			"Offices under the Shops and Commercial Establishments Act as amended in 2025: 10 hours a day, "
			"48 a week, 156 hours of overtime a quarter.\n"
			"Leave: OSH Code, section 32: after 180 days worked in the year, 1 day for every 20 worked; "
			"30 days go on to the next year."
		),
	},
}


def execute():
	for state, rules in WORK_RULES.items():
		held = frappe.db.get_value("Indian State", state, list(rules), as_dict=True)
		if not held:
			continue
		empty = {field: value for field, value in rules.items() if not held[field]}
		if empty:
			frappe.db.set_value("Indian State", state, empty)
