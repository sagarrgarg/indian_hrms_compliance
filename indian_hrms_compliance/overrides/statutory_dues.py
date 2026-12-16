# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Statutory dues: what payroll says is payable, and what paying late costs.

Used by the Compliance Calendar to put an amount on every reminder and to show
the interest, damages and late fee that have built up on a payment made (or
still not made) after its due date.

Rules:
  PF   due within 15 days of the close of the month (EPF Scheme 2026, para 28).
       Interest: simple, 12% a year, from the due date to the day of payment
       (Code on Social Security, s.127). Damages: a percentage of the arrears
       for each month of default, 0.25% when the default is under two months,
       0.50% from two to under four months, 1% beyond, never more than the
       arrears (para 23). Late return: 500 a day, never more than that month's
       administrative charges (para 29).
  ESI  due within 15 days of the end of the month (ESI Regulations 2026,
       reg. 19). Interest as for PF, for each day of delay (reg. 21). Damages:
       1% of the arrears for every month of delay, never more than the
       contribution (reg. 22).
  TDS  on salary is due by the 7th of the next month (30 April for March).
       Interest: 1.5% for every month or part of a month from the month of
       deduction to the month of deposit. The quarterly statement carries a
       fee of 200 a day, never more than the tax.

The figures are estimates for planning: the authority's own order is final.
"""

import math

import frappe
from frappe.utils import flt, fmt_money, getdate

INTEREST_PCT_PER_YEAR = 12
# (default shorter than this many days, % of arrears a month); None = any longer default
PF_DAMAGES = ((60, 0.25), (120, 0.50), (None, 1.0))
PF_LATE_RETURN_FEE_PER_DAY = 500
ESI_DAMAGES_PCT_PER_MONTH = 1.0
TDS_INTEREST_PCT_PER_MONTH = 1.5
TDS_STATEMENT_FEE_PER_DAY = 200

# Payments worked straight from payroll: nothing deducted means nothing to pay.
PAYMENT_RETURN_TYPES = ("PF ECR", "ESI Monthly", "TDS Deposit", "Professional Tax", "LWF")
# The quarterly TDS statement carries the quarter's tax (its late fee stops there),
# but is still due when the quarter's tax is nil.
PAYROLL_RETURN_TYPES = (*PAYMENT_RETURN_TYPES, "TDS Form 24Q", "TDS Form 138")


def late_cost(return_type, amount, due_date, paid_on, period_end=None, admin_charges=0):
	"""Interest, damages and late fee on ``amount`` paid on ``paid_on`` when it was
	due on ``due_date``. Returns a dict with ``days``, ``interest``, ``damages``,
	``fee``, ``total`` and a one-line ``basis``."""
	days = (getdate(paid_on) - getdate(due_date)).days if (paid_on and due_date) else 0
	cost = {"days": max(days, 0), "interest": 0, "damages": 0, "fee": 0, "total": 0, "basis": ""}
	amount = flt(amount)
	if days <= 0:
		return cost

	parts = []
	months = math.ceil(days / 30)
	if return_type in ("PF ECR", "ESI Monthly"):
		cost["interest"] = round(amount * INTEREST_PCT_PER_YEAR / 100 * days / 365)
		parts.append(
			f"interest {INTEREST_PCT_PER_YEAR}% a year for {days} day(s): {_money(cost['interest'])}"
		)
		rate = ESI_DAMAGES_PCT_PER_MONTH if return_type == "ESI Monthly" else _pf_damages_rate(days)
		cost["damages"] = round(min(amount * rate / 100 * months, amount))
		parts.append(f"damages {rate:g}% a month for {months} month(s): {_money(cost['damages'])}")
		if return_type == "PF ECR" and flt(admin_charges):
			cost["fee"] = min(PF_LATE_RETURN_FEE_PER_DAY * days, flt(admin_charges))
			parts.append(
				f"late return fee {PF_LATE_RETURN_FEE_PER_DAY} a day, up to the month's "
				f"administrative charges: {_money(cost['fee'])}"
			)
	elif return_type == "TDS Deposit":
		deducted = getdate(period_end or due_date)
		paid = getdate(paid_on)
		months = (paid.year - deducted.year) * 12 + paid.month - deducted.month + 1
		cost["interest"] = round(amount * TDS_INTEREST_PCT_PER_MONTH / 100 * months)
		parts.append(
			f"interest {TDS_INTEREST_PCT_PER_MONTH:g}% a month for {months} month(s) from the "
			f"month of deduction: {_money(cost['interest'])}"
		)
	elif return_type in ("TDS Form 24Q", "TDS Form 138"):
		fee = TDS_STATEMENT_FEE_PER_DAY * days
		cost["fee"] = min(fee, amount) if amount else fee
		parts.append(
			f"late statement fee {TDS_STATEMENT_FEE_PER_DAY} a day for {days} day(s), up to the "
			f"tax: {_money(cost['fee'])}"
		)
	else:
		return cost

	cost["total"] = cost["interest"] + cost["damages"] + cost["fee"]
	cost["basis"] = (
		f"On {_money(amount)}, {days} day(s) late: "
		+ "; ".join(parts)
		+ ". Estimate; the authority's order is final."
	)
	return cost


def _pf_damages_rate(days):
	for limit, rate in PF_DAMAGES:
		if limit is None or days < limit:
			return rate


def _money(value):
	return fmt_money(value, precision=0, currency="INR")


def less_filed(rows, filed_rows, amount_fields, key="employee"):
	"""What is still to be filed for a month whose return is already filed:
	``rows`` (the month as payroll shows it now) less what the filed returns
	carried, member by member. A member whose figures did not grow drops out; one
	who was not in them comes whole. Returns ``(rows, members already filed)``."""
	filed = {}
	for r in filed_rows:
		bucket = filed.setdefault(r[key], dict.fromkeys(amount_fields, 0))
		for f in amount_fields:
			bucket[f] += flt(r.get(f))
	out = []
	for row in rows:
		before = filed.get(row[key])
		if not before:
			out.append(row)
			continue
		rest = {f: flt(row.get(f)) - before[f] for f in amount_fields}
		if any(v >= 1 for v in rest.values()):
			out.append({**row, **{f: max(v, 0) for f, v in rest.items()}})
	return out, set(filed)


def payroll_dues(return_type, company, period_start, period_end, state=None):
	"""``(amount, has_payroll)``: what the submitted Salary Slips of the period say
	is payable for ``return_type``, and whether the period has any slip at all.
	``amount`` is None for a return that is not worked from payroll."""
	has_payroll = bool(
		frappe.db.exists(
			"Salary Slip",
			{"company": company, "docstatus": 1, "start_date": ("between", [period_start, period_end])},
		)
	)
	if return_type not in PAYROLL_RETURN_TYPES:
		return None, has_payroll
	if not has_payroll:
		return 0, False
	if return_type == "PF ECR":
		return _pf_due(company, period_start), True
	if return_type == "ESI Monthly":
		return _esi_due(company, period_start), True
	if return_type in ("TDS Deposit", "TDS Form 24Q", "TDS Form 138"):
		return _tds_due(company, period_start, period_end), True
	fields = ("pt_component",) if return_type == "Professional Tax" else LWF_COMPONENT_FIELDS
	return _state_due(company, period_start, period_end, state, fields), True


def slips_in_draft(company, period_start, period_end, state=None):
	"""Who has a Salary Slip of the period that is still a draft, as "ID (name)". A
	return is worked from submitted slips: these people are not on it, and what it
	says is due is short by their share. With ``state``, only those who work there."""
	rows = frappe.get_all(
		"Salary Slip",
		filters={"company": company, "docstatus": 0, "start_date": ("between", [period_start, period_end])},
		fields=["employee", "employee_name"],
		order_by="employee",
	)
	if state:
		from indian_hrms_compliance.overrides._state_resolver import resolve_employee_state

		rows = [row for row in rows if resolve_employee_state(row.employee) == state]
	return list(dict.fromkeys(f"{row.employee} ({row.employee_name})" for row in rows))


def drafts_note(company, period_start, period_end, state=None, limit=15):
	"""The line a return carries when slips of its period are still drafts, else ''."""
	names = slips_in_draft(company, period_start, period_end, state)
	if not names:
		return ""
	more = len(names) - limit
	return (
		"- Salary Slips of the period still in draft, so not on this return (submit them, or delete "
		"the ones not to be paid, and make it again): "
		+ "; ".join(names[:limit])
		+ (f"; and {more} more" if more > 0 else "")
		+ "."
	)


def pf_totals(company, wage_month):
	"""Challan heads of the month from its submitted slips (``pf_challan_totals``),
	members without a UAN included: they are owed too. None when no slip has PF."""
	from indian_hrms_compliance.overrides import pf_ecr_generator as pfg

	settings = pfg.pf_settings()
	rows, _exceptions, _stats = pfg.build_pf_ecr_rows(company, wage_month, settings, skip_no_uan=False)
	return pfg.pf_challan_totals(rows, settings) if rows else None


def _pf_due(company, wage_month):
	totals = pf_totals(company, wage_month)
	return totals["remittance"] if totals else 0


def _esi_due(company, wage_month):
	from indian_hrms_compliance.overrides import esi_generator as esig

	rows, _exceptions, _stats = esig.build_esi_rows(company, wage_month)
	return sum(flt(r["employee_contribution"]) + flt(r["employer_contribution"]) for r in rows)


def _component_total(company, period_start, period_end, components, employees=None):
	"""Sum of the given components on the period's submitted slips."""
	components = [c for c in components if c]
	if not components:
		return 0
	slip = frappe.qb.DocType("Salary Slip")
	detail = frappe.qb.DocType("Salary Detail")
	query = (
		frappe.qb.from_(detail)
		.join(slip)
		.on(slip.name == detail.parent)
		.select(frappe.query_builder.functions.Sum(detail.amount))
		.where(
			(detail.parenttype == "Salary Slip")
			& (slip.docstatus == 1)
			& (slip.company == company)
			& (slip.start_date[period_start:period_end])
			& (detail.salary_component.isin(components))
		)
	)
	if employees is not None:
		if not employees:
			return 0
		query = query.where(slip.employee.isin(list(employees)))
	return flt(query.run()[0][0])


def _tds_due(company, period_start, period_end):
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	mapping = get_mapping_for_company(company)
	components = set(
		frappe.get_all(
			"Salary Component",
			filters={"type": "Deduction", "variable_based_on_taxable_salary": 1},
			pluck="name",
		)
	)
	if mapping and mapping.get("income_tax_component"):
		components.add(mapping.income_tax_component)
	return _component_total(company, period_start, period_end, components)


LWF_COMPONENT_FIELDS = ("lwf_employee_component", "lwf_employer_component")


def _state_due(company, period_start, period_end, state, mapping_fields):
	"""Total of the mapped components (Professional Tax, or both LWF shares) on the
	slips of the employees who work in ``state``; of everyone when no state is given."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	mapping = get_mapping_for_company(company)
	if not mapping:
		return 0
	employees = employees_in_state(company, state, period_start, period_end) if state else None
	return _component_total(
		company, period_start, period_end, [mapping.get(f) for f in mapping_fields], employees
	)


def employees_by_state(company, period_start, period_end):
	"""Work state -> employees paid in the period."""
	from indian_hrms_compliance.overrides._state_resolver import resolve_employee_state

	paid = frappe.get_all(
		"Salary Slip",
		filters={"company": company, "docstatus": 1, "start_date": ("between", [period_start, period_end])},
		pluck="employee",
		distinct=True,
	)
	states = {}
	for emp in paid:
		states.setdefault(resolve_employee_state(emp), set()).add(emp)
	return states


def employees_in_state(company, state, period_start, period_end):
	"""Employees paid in the period whose work state is ``state``."""
	return employees_by_state(company, period_start, period_end).get(state, set())
