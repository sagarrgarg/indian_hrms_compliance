"""Professional tax and Labour Welfare Fund on the rates in force.

Four states were first given older rates:

- Karnataka: welfare fund 40 and 20 a year; 50 and 100 since January 2025.
- Maharashtra: welfare fund 6 and 18 a half-year; 25 and 75 since March 2024. Men pay 175
  a month on 7,501 to 10,000.
- Punjab: 200 a month from everybody; it is due only above the income tax limit of
  2.5 lakh a year.
- Kerala: the half-yearly slabs before October 2024.

A record still on exactly the figures it was given is moved; one HR has changed is left alone.
"""

import frappe
from frappe.utils import flt

from indian_hrms_compliance.patches.v15_0.seed_indian_states import STATES

WELFARE_FUND = {"KA": (40, 20), "MH": (6, 18)}

# gender, from, to, amount, amount of the special month
SLABS = {
	"MH": [
		("Female", 0, 25000, 0, 0),
		("Female", 25001, 0, 200, 300),
		("Male", 0, 10000, 0, 0),
		("Male", 10001, 0, 200, 300),
	],
	"PB": [("Any", 0, 0, 200, 0)],
	"KL": [
		("Any", 0, 11999, 0, 0),
		("Any", 12000, 17999, 120, 0),
		("Any", 18000, 29999, 180, 0),
		("Any", 30000, 44999, 300, 0),
		("Any", 45000, 59999, 450, 0),
		("Any", 60000, 74999, 600, 0),
		("Any", 75000, 99999, 750, 0),
		("Any", 100000, 124999, 1000, 0),
		("Any", 125000, 0, 1250, 0),
	],
}


def execute():
	for spec in STATES:
		code = spec["state_code"]
		if code not in WELFARE_FUND and code not in SLABS:
			continue
		if not frappe.db.exists("Indian State", code):
			continue
		state = frappe.get_doc("Indian State", code)
		if move(state, spec):
			state.save(ignore_permissions=True)


def move(state, spec):
	moved = False
	fund = (flt(state.lwf_employee_amount), flt(state.lwf_employer_amount))
	if (state.lwf_calculation or "Flat") == "Flat" and fund == WELFARE_FUND.get(spec["state_code"]):
		state.lwf_employee_amount = spec["lwf_employee_amount"]
		state.lwf_employer_amount = spec["lwf_employer_amount"]
		moved = True
	slabs = sorted(
		(r.gender, flt(r.from_amount), flt(r.to_amount), flt(r.amount), flt(r.special_month_amount))
		for r in state.pt_slabs
	)
	if slabs == sorted(SLABS.get(spec["state_code"]) or []) and slabs:
		state.set("pt_slabs", [])
		for slab in spec["pt_slabs"]:
			state.append("pt_slabs", slab)
		moved = True
	return moved
