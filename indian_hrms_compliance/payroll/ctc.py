# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""One CTC calculation for every screen.

The Salary Structure Assignment (its CTC field) and the Employee CTC Break-up
report read the same figures from here, so they can be compared line by line, and
the Salary Register shows the same blocks from the submitted slips. Figures are
for a full pay cycle: attendance, joining or leave in the current month never
change CTC.

Per cycle (and x cycles per year):

    Gross Wages                 earnings that are wages
  + Statutory Bonus (Advance)   earnings flagged Exclude from Gross Wages
  = Gross Pay
  + Employer contributions      statistical earnings (Employer PF / ESI / EDLI /
                                admin) and the employer LWF of the employee's state
  + Flexible benefits           the assignment's yearly benefits, per cycle
  = CTC
  + Provisions                  statistical earnings flagged Exclude from CTC
                                (Gratuity): accrued now, paid at exit
  = Total cost to company       what the books expense
  - Deductions and TDS
  = Net take-home
"""

import frappe
from frappe import _
from frappe.utils import flt
from frappe.utils.formatters import fmt_money

BLOCKS = ("wages", "bonus", "employer", "benefits", "provisions", "deductions", "tax")


def get_ctc_breakup(assignment) -> frappe._dict:
	"""CTC ladder for a Salary Structure Assignment (doc or name). Every row has
	component, abbr, per_cycle, annual and note; totals are per cycle and annual."""
	from indian_hrms_compliance.payroll.doctype.salary_structure_assignment.salary_structure_assignment import (
		PERIODS_PER_YEAR,
		salary_preview,
	)

	doc = (
		frappe.get_doc("Salary Structure Assignment", assignment)
		if isinstance(assignment, str)
		else assignment
	)
	frequency = frappe.get_cached_value("Salary Structure", doc.salary_structure, "payroll_frequency")
	periods = PERIODS_PER_YEAR.get(frequency, 12)
	preview = salary_preview(
		doc.salary_structure,
		base=doc.base,
		variable=doc.variable,
		employee=doc.employee,
		income_tax_slab=doc.income_tax_slab,
	)
	flags = _component_flags()
	out = frappe._dict({block: [] for block in BLOCKS})
	out.update(periods=periods, frequency=frequency, currency=preview.get("currency") or doc.currency)

	def add(block, component, per_cycle, annual=None, note=""):
		per_cycle = flt(per_cycle, 2)
		if not per_cycle and annual is None:
			return
		out[block].append(
			frappe._dict(
				component=component,
				abbr=flags.get(component, {}).get("salary_component_abbr") or "",
				per_cycle=per_cycle,
				annual=flt(annual if annual is not None else per_cycle * periods, 2),
				note=note,
			)
		)

	benefits = {
		b.salary_component: flt(b.amount) for b in doc.get("employee_benefits") or [] if flt(b.amount)
	}
	for e in preview.get("earnings") or []:
		f = flags.get(e["component"], {})
		if f.get("is_flexible_benefit"):
			# paid from the benefits block; a v15 structure row only counts when the
			# assignment has no yearly figure for it
			benefits.setdefault(e["component"], flt(e["amount"]) * periods)
		elif e.get("statistical"):
			add("provisions" if f.get("exclude_from_ctc") else "employer", e["component"], e["amount"])
		elif f.get("exclude_from_gross_wages"):
			add("bonus", e["component"], e["amount"])
		else:
			add("wages", e["component"], e["amount"])
	for component, yearly in benefits.items():
		add(
			"benefits",
			component,
			yearly / periods,
			annual=yearly,
			note=_("{0} a year").format(fmt_money(yearly, currency=out.currency)),
		)

	gross_wages = sum(r.per_cycle for r in out.wages)
	gross_pay = gross_wages + sum(r.per_cycle for r in out.bonus)
	deductions = {}
	for d in preview.get("deductions") or []:
		if d.get("statistical"):
			continue
		deductions[d["component"]] = (flt(d["amount"]), None, d.get("note") or "")

	state_deductions, state_employer = _state_statutory(doc, gross_pay, gross_wages, periods)
	deductions.update(state_deductions)
	for component, (per_cycle, yearly, note) in state_employer.items():
		out.employer = [r for r in out.employer if r.component != component]
		add("employer", component, per_cycle, annual=yearly, note=note)

	for component, (amount, yearly, note) in deductions.items():
		block = "tax" if flags.get(component, {}).get("variable_based_on_taxable_salary") else "deductions"
		add(block, component, amount, annual=yearly, note=note)

	def total(*blocks, key="per_cycle"):
		return flt(sum(r[key] for block in blocks for r in out[block]), 2)

	for key, suffix in (("per_cycle", ""), ("annual", "_annual")):
		out["gross_wages" + suffix] = total("wages", key=key)
		out["bonus_advance" + suffix] = total("bonus", key=key)
		out["gross_pay" + suffix] = total("wages", "bonus", key=key)
		out["employer_total" + suffix] = total("employer", key=key)
		out["benefits_total" + suffix] = total("benefits", key=key)
		out["ctc" + suffix] = total("wages", "bonus", "employer", "benefits", key=key)
		out["provisions_total" + suffix] = total("provisions", key=key)
		out["total_cost" + suffix] = total("wages", "bonus", "employer", "benefits", "provisions", key=key)
		out["total_deduction" + suffix] = total("deductions", key=key)
		out["tax_total" + suffix] = total("tax", key=key)
		out["net_pay" + suffix] = flt(out["gross_pay" + suffix] - total("deductions", "tax", key=key), 2)
	return out


def _component_flags() -> dict:
	meta = frappe.get_meta("Salary Component")
	fields = [
		"name",
		"salary_component_abbr",
		"statistical_component",
		"is_flexible_benefit",
		"variable_based_on_taxable_salary",
	]
	fields += [f for f in ("exclude_from_ctc", "exclude_from_gross_wages") if meta.has_field(f)]
	return {c.name: c for c in frappe.get_all("Salary Component", fields=fields)}


def _state_statutory(doc, gross_pay, gross_wages, periods):
	"""PT and LWF of the employee's work state, as the salary slip applies them
	(state_statutory.apply_state_statutory_overrides), spread over the year:
	PT from the state's slab for each month (February extra included), LWF only in
	the state's deduction months. Returns ({deduction: (per_cycle, yearly, note)},
	{employer component: (per_cycle, yearly, note)})."""
	if not isinstance(doc.employee, str) or not doc.employee:
		return {}, {}
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	mapping = get_mapping_for_company(doc.company)
	if not mapping or not (mapping.get("pt_component") or mapping.get("lwf_employee_component")):
		return {}, {}

	from indian_hrms_compliance.overrides._state_resolver import resolve_employee_state
	from indian_hrms_compliance.overrides.pt_return_generator import yearly_pt
	from indian_hrms_compliance.overrides.state_statutory import _is_lwf_month, lwf_amounts

	state_code = resolve_employee_state(doc.employee)
	if not state_code or not frappe.db.exists("Indian State", state_code):
		return {}, {}
	state = frappe.get_cached_doc("Indian State", state_code)
	gender = frappe.db.get_value("Employee", doc.employee, "gender")
	deductions, employer = {}, {}
	# the state's rules go by the month, whatever the pay cycle
	gross_pay, gross_wages = gross_pay * periods / 12, gross_wages * periods / 12

	if mapping.get("pt_component") and state.pt_applicable:
		yearly = yearly_pt(state, gross_pay, gender)
		deductions[mapping.pt_component] = (
			yearly / periods,
			yearly or None,
			_("{0} slab, {1} a year").format(state_code, fmt_money(yearly, currency=doc.currency)),
		)

	if mapping.get("lwf_employee_component") and state.lwf_applicable:
		months = sum(1 for month in range(1, 13) if _is_lwf_month(state, month))
		emp_share, employer_share = lwf_amounts(state, gross_wages)
		note = _("{0}, {1} month(s) a year").format(state_code, months)
		yearly = flt(emp_share) * months
		deductions[mapping.lwf_employee_component] = (yearly / periods, yearly if yearly else None, note)
		if mapping.get("lwf_employer_component"):
			yearly = flt(employer_share) * months
			employer[mapping.lwf_employer_component] = (yearly / periods, yearly if yearly else None, note)
	return deductions, employer
