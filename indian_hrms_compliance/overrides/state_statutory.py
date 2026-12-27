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

Both are for a month, or for a half year, and not for a slip: a second slip of the
same month (weekly or twice-monthly pay) is charged on what the month comes to now,
less what the earlier ones took.
"""

from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce, Sum
from frappe.utils import flt, getdate

from indian_hrms_compliance.hr.employee_facts import fact

# In a state with half-yearly slabs, how many months of each half (April to September, October
# to March) go by before a slip carries the tax: it is taken in August and in January, so that
# it is with the local body before the half ends, and the months after only make up the difference.
MONTHS_BEFORE_THE_TAX = {1: 4, 2: 3}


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

	# --- Professional Tax (slab-driven) ---
	if _sets_professional_tax(mapping, state):
		_set_deduction(slip, mapping.pt_component, professional_tax(slip, state, mapping.pt_component))

	# --- LWF (only in the state's deduction months) ---
	if _sets_welfare_fund(mapping, state, month):
		employee, employer = welfare_fund(slip, state, mapping) if flt(slip.payment_days) else (0, 0)
		_set_deduction(slip, mapping.lwf_employee_component, employee)
		if mapping.get("lwf_employer_component"):
			_set_statistical_earning(slip, mapping.lwf_employer_component, employer)


def professional_tax(slip, state, component):
	"""What this slip deducts: the tax of its month, or of its half year, on the pay of the
	whole month or half year, less what the slips before it deducted."""
	from indian_hrms_compliance.overrides import pt_return_generator as pt

	start = getdate(slip.start_date)
	gender = fact(slip.employee, "gender")
	earlier = _earlier_slips(slip, component)
	this_month = [row for row in earlier if getdate(row.start_date).month == start.month]
	month_pay = flt(slip.gross_pay) + sum(flt(row.gross_pay) for row in this_month)

	if not pt.has_half_yearly_slabs(state, gender, start):
		due = pt._compute_expected_pt(state, month_pay, gender, start.month, on=start)
		deducted = sum(flt(row.tax) for row in this_month)
	else:
		half = pt.half_year_of(start)
		months_gone = (start.month - 4) % 6
		months_to_come = 5 - months_gone
		if _is_the_last_slip(slip):
			months_to_come = 0
		elif months_gone < MONTHS_BEFORE_THE_TAX[half]:
			return 0
		this_half = [row for row in earlier if pt.half_year_of(row.start_date) == half]
		pay = flt(slip.gross_pay) + sum(flt(row.gross_pay) for row in this_half)
		due = pt._compute_expected_pt(
			state, pay + month_pay * months_to_come, gender, start.month, on=start
		)
		deducted = sum(flt(row.tax) for row in this_half)

	due = flt(due) - deducted
	if flt(state.get("pt_max_annual_cap")):
		due = min(due, flt(state.pt_max_annual_cap) - sum(flt(row.tax) for row in earlier))
	return max(due, 0)


def welfare_fund(slip, state, mapping):
	"""(employee, employer) of the month, less what an earlier slip of the month took."""
	wages, taken, paid = lwf_wages(slip), 0, 0
	month = getdate(slip.start_date).month
	for row in _earlier_slips(slip, mapping.get("pt_component")):
		if getdate(row.start_date).month != month:
			continue
		other = row.get("slip") or frappe.get_doc("Salary Slip", row.name)
		wages += lwf_wages(other)
		taken += _amount_of(other, "deductions", mapping.lwf_employee_component)
		paid += _amount_of(other, "earnings", mapping.get("lwf_employer_component"))
	employee, employer = lwf_amounts(state, wages)
	return max(flt(employee) - taken, 0), max(flt(employer) - paid, 0)


def _amount_of(slip, table, component):
	return sum(flt(row.amount) for row in slip.get(table) or [] if row.salary_component == component)


def _is_the_last_slip(slip):
	relieving_date = fact(slip.employee, "relieving_date")
	return bool(relieving_date and slip.end_date and getdate(relieving_date) <= getdate(slip.end_date))


def _earlier_slips(slip, tax_component):
	"""The employee's slips of this tax year (April to March) that begin before this one and
	were earned in the same state, each with the professional tax it deducted: what another
	state was paid is no part of this one's. Not the later ones: a slip worked out again must
	come to what it came to before they were made."""
	from indian_hrms_compliance.overrides._state_resolver import resolve_slip_state

	start = getdate(slip.start_date)
	key = (slip.employee, start, tax_component, slip.get("branch"))
	known = getattr(slip, "_slips_before", None)
	if known and known[0] == key:
		return known[1]

	begin = start.replace(year=start.year - (start.month < 4), month=4, day=1)
	slips_before = (getattr(slip, "flags", None) or {}).get("slips_before")
	if slips_before:  # a month worked out ahead follows others that are not saved
		rows = [row for row in slips_before(tax_component) if begin <= getdate(row.start_date) < start]
	else:
		rows = [
			row
			for row in slips_with_tax([slip.employee], begin, tax_component)
			if getdate(row.start_date) < start and row.name != slip.name
		]
	if rows:
		here = resolve_slip_state(slip)
		states = {
			branch: resolve_slip_state(frappe._dict(employee=slip.employee, branch=branch))
			for branch in {row.branch for row in rows}
		}
		rows = [row for row in rows if states[row.branch] == here]
	slip._slips_before = (key, rows)
	return rows


def slips_with_tax(employees, begin, tax_component, submitted=False) -> list:
	"""Their slips from that day on, each with the professional tax it deducted."""
	SalarySlip = frappe.qb.DocType("Salary Slip")
	Row = frappe.qb.DocType("Salary Detail")
	return (
		frappe.qb.from_(SalarySlip)
		.left_join(Row)
		.on(
			(Row.parent == SalarySlip.name)
			& (Row.parentfield == "deductions")
			& (Row.salary_component == (tax_component or ""))
		)
		.select(
			SalarySlip.name,
			SalarySlip.employee,
			SalarySlip.start_date,
			SalarySlip.gross_pay,
			SalarySlip.branch,
			Coalesce(Sum(Row.amount), 0).as_("tax"),
		)
		.where(SalarySlip.employee.isin(employees) & (SalarySlip.start_date >= begin))
		.where(SalarySlip.docstatus == 1 if submitted else SalarySlip.docstatus < 2)
		.groupby(
			SalarySlip.name,
			SalarySlip.employee,
			SalarySlip.start_date,
			SalarySlip.gross_pay,
			SalarySlip.branch,
		)
	).run(as_dict=True)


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

	from indian_hrms_compliance.overrides._state_resolver import resolve_slip_state

	state_code = resolve_slip_state(slip)
	if not state_code or not frappe.db.exists("Indian State", state_code, cache=True):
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
	abbr, exempt = frappe.get_cached_value(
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
