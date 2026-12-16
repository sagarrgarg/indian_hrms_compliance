"""The reasons on ESI monthly rows become ESIC's own codes.

The list this app shipped was not ESIC's: there 5 is "Expired" and 7 "Compliance by
Immediate Employer", where rows here said "Disciplinary Action" and "Out of
Employment". Rows already saved are moved by what they meant.
"""

import frappe

MEANT = {
	"2 - Strike": "9 - Strike/Lockout",
	"3 - Lockout": "9 - Strike/Lockout",
	"5 - Disciplinary Action": "0 - Without Reason",
	"6 - Retired": "3 - Retired",
	"7 - Out of Employment": "2 - Left Service",
	"8 - Expired": "5 - Expired",
}


def execute():
	for old, new in MEANT.items():
		frappe.db.set_value(
			"ESI Monthly Row",
			{"reason_code_for_zero": old},
			"reason_code_for_zero",
			new,
			update_modified=False,
		)
