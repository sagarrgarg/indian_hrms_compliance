# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What differs from state to state in an employee's working day: when overtime starts, how
much of it a quarter may hold, what work on a weekly off earns, and the leave policy.

The figures are kept on the Indian State and reach an employee through the State of their
Branch. Only the Branch counts here: professional tax also falls back on addresses
(overrides/_state_resolver.py), but a change of pay should follow from something HR set.
Whatever a state leaves blank, and everybody whose branch has no state, follows HR Settings
and the company's leave policy.
"""

import frappe

DAY_OFF_ONLY = "Day Off Only"
PAY_AND_DAY_OFF = "Double Pay and a Day Off"


def work_rules(employees):
	"""{employee: state, daily, weekly, quarter, weekly_off_paid}; None where the state is silent."""
	employees = list(set(employees))
	if not employees:
		return {}
	branches = dict(
		frappe.get_all(
			"Employee", filters={"name": ("in", employees)}, fields=["name", "branch"], as_list=True
		)
	)
	states = dict(
		frappe.get_all(
			"Branch",
			filters={"name": ("in", list({b for b in branches.values() if b} or {""}))},
			fields=["name", "indian_state"],
			as_list=True,
		)
	)
	rules = {
		row.name: frappe._dict(
			state=row.name,
			daily=row.ot_daily_hours or None,
			weekly=row.ot_weekly_hours or None,
			quarter=row.ot_quarter_limit or None,
			weekly_off_paid=row.weekly_off_work == PAY_AND_DAY_OFF,
		)
		for row in frappe.get_all(
			"Indian State",
			filters={"name": ("in", list({s for s in states.values() if s} or {""}))},
			fields=["name", "ot_daily_hours", "ot_weekly_hours", "ot_quarter_limit", "weekly_off_work"],
		)
	}
	silent = frappe._dict(state=None, daily=None, weekly=None, quarter=None, weekly_off_paid=False)
	return {e: rules.get(states.get(branches.get(e)), silent) for e in employees}


def leave_policy_for(company, branch=None, own=None):
	"""The employee's own leave policy, else that of the state they work in, else the company's."""
	if own:
		return own
	state = branch and frappe.get_cached_value("Branch", branch, "indian_state")
	return (state and frappe.get_cached_value("Indian State", state, "leave_policy")) or (
		company and frappe.get_cached_value("Company", company, "default_leave_policy")
	)
