# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Slip-time, state-aware Professional Tax + Labour Welfare Fund.

A single Salary Structure can serve employees across states: at slip time we
resolve the employee's work state and overwrite the mapped PT / LWF deduction
with the amount that state actually mandates (PT from the state's slab, LWF in
the state's deduction months, flat or a capped percentage of gross wages,
which leave out the Statutory Bonus).

The employer LWF share goes on the slip as a statistical earning (employer cost,
never a deduction) when the mapping names an lwf_employer_component.

Opt-in & backward-compatible: nothing happens unless the Company has a
Statutory Component Mapping pointing at the PT / LWF salary components.
"""

from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.utils import flt, getdate


def apply_state_statutory_overrides(slip):
	"""Write the professional tax and the welfare fund of the slip's work state.

	Only what the state gives is written. A row of these components that nothing
	writes (the state levies none, not in the slip's month, the work state is not
	known; a row of an earlier save, or one typed on the slip) goes with the other
	rows nothing gives: ``SalarySlip.drop_rows_nothing_gives``."""
	mapping, state = _rules_for(slip, say=True)
	if not state:
		return

	month = getdate(slip.start_date).month
	gender = frappe.db.get_value("Employee", slip.employee, "gender")

	# --- Professional Tax (slab-driven) ---
	if _sets_professional_tax(mapping, state):
		from indian_hrms_compliance.overrides.pt_return_generator import _compute_expected_pt

		pt = flt(_compute_expected_pt(state, flt(slip.gross_pay), gender, month))
		_set_deduction(slip, mapping.pt_component, pt)

	# --- LWF (only in the state's deduction months) ---
	if _sets_welfare_fund(mapping, state, month):
		employee, employer = lwf_amounts(state, lwf_wages(slip)) if flt(slip.payment_days) else (0, 0)
		_set_deduction(slip, mapping.lwf_employee_component, employee)
		if mapping.get("lwf_employer_component"):
			_set_statistical_earning(slip, mapping.lwf_employer_component, employer)


def written_by_state_rules(slip, among=None):
	"""The Salary Components whose rows ``apply_state_statutory_overrides`` sets on
	this slip, whatever the Salary Structure gives. A structure may name them too
	(its validator asks for the professional tax row): a row of it that gives
	nothing does not take the state's amount off the slip.

	``among``: the components the caller asks about. Where none of them is mapped
	to professional tax or the welfare fund, the work state is not looked up."""
	if among is not None and not (mapped_components(slip.company) & set(among)):
		return set()
	mapping, state = _rules_for(slip)
	if not state:
		return set()
	written = set()
	if _sets_professional_tax(mapping, state):
		written.add(mapping.pt_component)
	if _sets_welfare_fund(mapping, state, getdate(slip.start_date).month):
		written.add(mapping.lwf_employee_component)
		if mapping.get("lwf_employer_component"):
			written.add(mapping.lwf_employer_component)
	return written


def mapped_components(company):
	"""The Salary Components the state's rules set for this company: professional tax
	and both shares of the welfare fund."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	mapping = get_mapping_for_company(company) or {}
	fields = ("pt_component", "lwf_employee_component", "lwf_employer_component")
	return {mapping.get(field) for field in fields} - {None, ""}


def _rules_for(slip, say=False):
	"""(mapping, Indian State) the slip's professional tax and welfare fund follow,
	or (None, None) where neither is mapped or the work state is not known."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	mapping = get_mapping_for_company(slip.company)
	if not mapping:
		return None, None
	if not (mapping.get("pt_component") or mapping.get("lwf_employee_component")):
		return None, None

	from indian_hrms_compliance.overrides._state_resolver import resolve_employee_state

	state_code = resolve_employee_state(slip.employee)
	if not state_code or not frappe.db.exists("Indian State", state_code):
		# said once for a slip, however often it is worked out
		if (
			say
			and not getattr(slip, "_work_state_not_known", False)
			and not getattr(slip, "_working_copy", False)
		):
			slip._work_state_not_known = True
			# kept for a slip that is saved (a payroll run shows the alert to nobody),
			# not for every working out on a form
			if getattr(slip, "_action", None):
				frappe.log_error(
					title="PT/LWF: work state not resolved",
					message=f"Employee {slip.employee} ({slip.name or 'new slip'}): no Indian State from "
					f"Branch State, Office address, Company address or HR Settings default ({state_code!r}). "
					"PT / LWF not applied.",
				)
			frappe.msgprint(
				_(
					"Professional tax and the welfare fund are not worked out for {0}: the work state "
					"is not known (Branch, office address, Company address or the default in HR Settings)."
				).format(slip.employee),
				alert=True,
				indicator="orange",
			)
		return None, None
	return mapping, frappe.get_cached_doc("Indian State", state_code)


def _sets_professional_tax(mapping, state):
	return bool(mapping.get("pt_component") and state.pt_applicable)


def _sets_welfare_fund(mapping, state, month):
	return bool(
		mapping.get("lwf_employee_component") and state.lwf_applicable and _is_lwf_month(state, month)
	)


def welfare_row_is_not_income(slip):
	"""The employer's welfare fund share is on the slip for information, not as pay.
	Its tax flag is fetched from the Salary Component on every draft save, where it
	is on by default, before the tax is worked out: taken off here, the share is not
	taxed as the employee's income."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	component = (get_mapping_for_company(slip.company) or {}).get("lwf_employer_component")
	for row in slip.get("earnings") or []:
		if component and row.salary_component == component and row.do_not_include_in_total:
			row.is_tax_applicable = 0


def lwf_wages(slip):
	"""Wages LWF is worked out on: gross pay without the earnings flagged
	'Exclude from Gross Wages' on Salary Component (the monthly Statutory Bonus).
	Bonus is not wages, so it must not raise a percentage-of-gross LWF."""
	excluded = set()
	if frappe.get_meta("Salary Component").has_field("exclude_from_gross_wages"):
		excluded = set(
			frappe.get_all("Salary Component", filters={"exclude_from_gross_wages": 1}, pluck="name")
		)
	bonus = sum(
		flt(row.amount)
		for row in slip.get("earnings") or []
		if row.salary_component in excluded
		and not row.get("do_not_include_in_total")
		and not row.get("statistical_component")
	)
	return flt(slip.gross_pay) - bonus


def lwf_amounts(state, gross):
	"""(employee, employer) LWF for one deduction period, in whole rupees.

	Flat states: the state's amounts as-is.
	Percentage of Gross (Haryana): employee = % x gross capped at the employee
	amount; employer = multiple x employee, capped at the employer amount."""
	if (state.get("lwf_calculation") or "Flat") != "Percentage of Gross":
		return flt(state.lwf_employee_amount), flt(state.lwf_employer_amount)

	employee = flt(gross) * flt(state.lwf_employee_percent) / 100
	if flt(state.lwf_employee_amount):
		employee = min(employee, flt(state.lwf_employee_amount))
	employer = employee * flt(state.get("lwf_employer_multiplier") or 0)
	if flt(state.lwf_employer_amount):
		employer = min(employer, flt(state.lwf_employer_amount))
	return _round_rupee(employee), _round_rupee(employer)


def _round_rupee(value):
	return float(Decimal(str(flt(value))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _is_lwf_month(state, month) -> bool:
	freq = (state.lwf_filing_frequency or "Monthly").strip().lower()
	if freq.startswith("month"):
		return True
	if "half" in freq:
		return month in (6, 12)
	if freq.startswith("year") or freq.startswith("annual"):
		return month == 12
	if "quarter" in freq:
		return month in (3, 6, 9, 12)
	return True


def _set_statistical_earning(slip, component, amount):
	"""Employer-side contribution: a statistical earning row, so it shows on the
	slip and in reports without touching gross or net pay. It is the employer's
	cost, so it is kept out of the accounts as pay (or it would be credited to
	Payroll Payable and paid with the salary) and is not taxed."""
	amount = flt(amount)
	row, fixed = _own_row(slip, "earnings", component)
	if fixed:
		return
	if row:
		if _goes_at_nil(row, amount):
			return
		row.amount = amount
		row.default_amount = amount
		row.depends_on_payment_days = 0
		row.statistical_component = 1
		row.do_not_include_in_total = 1
		row.do_not_include_in_accounts = 1
		row.is_tax_applicable = 0
		slip.given(row)
		return
	if amount <= 0:
		return
	abbr = frappe.db.get_value("Salary Component", component, "salary_component_abbr")
	row = slip.append(
		"earnings",
		{
			"salary_component": component,
			"abbr": abbr,
			"amount": amount,
			"default_amount": amount,
			"statistical_component": 1,
			# Slip totals skip rows by this flag, not by statistical_component.
			"do_not_include_in_total": 1,
			"do_not_include_in_accounts": 1,
			"depends_on_payment_days": 0,
			"is_tax_applicable": 0,
		},
	)
	slip.given(row)


def _own_row(slip, table, component):
	"""(row, fixed): where the state's amount of a component goes on the slip.

	``row`` is the component's own row, the Salary Structure's or the one these rules
	wrote before. What an Additional Salary put there is not it: an arrear stands next
	to the state's amount, it is not written over with it.

	``fixed``: an Additional Salary that overwrites is on the slip. It fixes the
	amount against the Salary Structure, and so against the state: nothing is set."""
	own, fixed = None, False
	for row in slip.get(table) or []:
		if row.salary_component != component:
			continue
		if not row.get("additional_salary"):
			own = own or row
		elif frappe.db.get_value(
			"Additional Salary", row.additional_salary, "overwrite_salary_structure_amount"
		):
			fixed = True
	return own, fixed


def _goes_at_nil(row, amount):
	"""A row brought to nothing (no paid days now, wages under the slab) is not
	written, as none is written for nothing on a new slip: it goes with the rows
	nothing gives. Not a component kept at nil on purpose."""
	return amount <= 0 and bool(
		frappe.get_cached_value("Salary Component", row.salary_component, "remove_if_zero_valued")
	)


def _set_deduction(slip, component, amount):
	"""Overwrite an existing deduction row's amount, or append one if the state
	mandates a non-zero amount and the structure didn't include it."""
	amount = flt(amount)
	row, fixed = _own_row(slip, "deductions", component)
	if fixed:
		return
	if row:
		if _goes_at_nil(row, amount):
			return
		row.amount = amount
		row.default_amount = amount
		# The state's amount is for the month as it is, not for the paid days (the flag
		# of a row the Salary Structure wrote): the tax sets off what is deducted.
		row.depends_on_payment_days = 0
		slip.given(row)
		return
	if amount <= 0:
		return
	# PT is deductible u/s 16(iii); LWF is not — take it from the component master.
	abbr, exempt = frappe.db.get_value(
		"Salary Component", component, ["salary_component_abbr", "exempted_from_income_tax"]
	)
	row = slip.append(
		"deductions",
		{
			"salary_component": component,
			"abbr": abbr,
			"amount": amount,
			"default_amount": amount,
			# the tax reads both amounts of a row it sets off against the salary
			"additional_amount": 0,
			"exempted_from_income_tax": exempt,
		},
	)
	slip.given(row)
