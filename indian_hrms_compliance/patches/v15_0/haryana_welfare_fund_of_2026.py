"""Haryana's Labour Welfare Fund on the figures in force.

The contribution is 0.2% of the month's wages, capped (35 from January 2026), and
twice that from the employer (Punjab Labour Welfare Fund Act, 1965, s.9A as it
applies in Haryana; Board notification of 8 May 2026). The state was first given
the flat 31 and 62 of 2023, deducted once a year. A record still on exactly those
figures is moved; one HR has changed is left alone.
"""

import frappe
from frappe.utils import flt

from indian_hrms_compliance.patches.v15_0.seed_indian_states import STATES

SHIPPED = {"lwf_employee_amount": 31, "lwf_employer_amount": 62}


def execute():
	state = frappe.db.get_value("Indian State", "HR", ["lwf_calculation", *SHIPPED], as_dict=True)
	if not state or (state.lwf_calculation or "Flat") != "Flat":
		return
	if any(flt(state.get(field)) != amount for field, amount in SHIPPED.items()):
		return
	seeded = next(spec for spec in STATES if spec["state_code"] == "HR")
	frappe.db.set_value(
		"Indian State", "HR", {field: value for field, value in seeded.items() if field.startswith("lwf_")}
	)
