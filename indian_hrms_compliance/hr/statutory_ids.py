# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Employees who should have a UAN or an ESI number and have none, for the red rows at
the top of the HR Command Centre.

Both are judged on basic pay (Basic + DA, the wages PF is worked on), as HR asked:

- no UAN: basic within the EPF wage ceiling in force, or PF was deducted on the latest slip;
- no ESI number: basic within the ESI wage ceiling of HR Settings (the higher ceiling for a
  person with a disability).

Basic pay is not below the wages ESI is judged on, so the ESI row never misses someone ESI
covers; it can list someone whose basic is within the ceiling and whose gross is above it.

Basic pay is worked out from the current salary structure assignment at its base, the same
way the structure checks do, so a joiner shows on the joining day, before any slip.
Virtual records draw no pay and are never listed.
"""

from functools import cache

import frappe
from frappe.utils import flt, getdate, today

from indian_hrms_compliance.overrides.employee_master import exclude_virtual


def _current_rows(employees, on):
	"""{employee: assignment row} of the current assignment (see hr/pay_assignment.py)."""
	current, upcoming = {}, {}
	for row in frappe.get_all(
		"Salary Structure Assignment",
		filters={"docstatus": 1, "employee": ("in", employees)},
		fields=["employee", "salary_structure", "base", "company", "from_date"],
		order_by="from_date asc",
	):
		if getdate(row.from_date) <= on:
			current[row.employee] = row
		else:
			upcoming.setdefault(row.employee, row)
	return {e: current[e] if e in current else upcoming[e] for e in set(current) | set(upcoming)}


def monthly_basic(employees, on=None) -> dict:
	"""{employee: monthly Basic + DA} from the current assignment. Someone with no assignment,
	or whose structure has no Basic or DA row, is left out: their basic is not known."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)
	from indian_hrms_compliance.overrides.salary_structure_validator import (
		_is_pf_wage_row,
		_row_monthly_amount,
	)

	employees = list(employees or [])
	if not employees:
		return {}
	out = {}
	rows = _current_rows(employees, getdate(on or today()))
	# an old assignment with no structure, or one since deleted: basic not known
	structures = {
		name: frappe.get_cached_doc("Salary Structure", name)
		for name in frappe.get_all(
			"Salary Structure",
			filters={"name": ("in", list({r.salary_structure for r in rows.values() if r.salary_structure}))},
			pluck="name",
		)
	}
	mapping_of = cache(get_mapping_for_company)
	for employee, row in rows.items():
		structure = structures.get(row.salary_structure)
		if not structure:
			continue
		mapping = mapping_of(row.company or structure.company)
		wage_rows = [
			r for r in structure.earnings or [] if not r.statistical_component and _is_pf_wage_row(r, mapping)
		]
		if wage_rows:
			out[employee] = sum(_row_monthly_amount(r, flt(row.base)) for r in wage_rows)
	return out


def _pf_on_latest_slip(employees) -> set:
	"""Employees whose latest salary slip deducts the employee's PF."""
	from indian_hrms_compliance.overrides.salary_structure_validator import _is_employee_pf_row

	latest = {}
	for slip in frappe.get_all(
		"Salary Slip",
		filters={"docstatus": ("<", 2), "employee": ("in", employees)},
		fields=["name", "employee", "company"],
		order_by="start_date desc, creation desc",
	):
		latest.setdefault(slip.employee, slip)
	if not latest:
		return set()
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	by_slip = {s.name: s for s in latest.values()}
	mapping_of = cache(get_mapping_for_company)
	out = set()
	for row in frappe.get_all(
		"Salary Detail",
		filters={
			"parenttype": "Salary Slip",
			"parentfield": "deductions",
			"parent": ("in", list(by_slip)),
			"amount": (">", 0),
		},
		fields=["parent", "salary_component"],
	):
		slip = by_slip[row.parent]
		if _is_employee_pf_row(row, mapping_of(slip.company)):
			out.add(slip.employee)
	return out


def pf_members(employees) -> set:
	"""Who has a PF account to close: a UAN or PF number on record, or PF on the latest slip."""
	employees = list(employees or [])
	if not employees:
		return set()
	rows = frappe.get_all(
		"Employee",
		filters={"name": ("in", employees)},
		fields=["name", "uan_number", "provident_fund_account"],
	)
	known = {r.name for r in rows if (r.uan_number or "").strip() or (r.provident_fund_account or "").strip()}
	others = [e for e in employees if e not in known]
	return known | (_pf_on_latest_slip(others) if others else set())


def _people(filters):
	fields = ["name", "uan_number", "esic_ip_number"]
	if frappe.get_meta("Employee").has_field("differently_abled"):
		fields.append("differently_abled")
	return frappe.get_all(
		"Employee",
		filters=exclude_virtual({"status": "Active", "date_of_joining": ("<=", today()), **(filters or {})}),
		fields=fields,
	)


def without_uan(filters=None, on=None) -> set:
	from indian_hrms_compliance.overrides.pf_ecr_generator import pf_wage_ceiling_on

	people = [p.name for p in _people(filters) if not (p.uan_number or "").strip()]
	if not people:
		return set()
	ceiling = pf_wage_ceiling_on(on or today())
	basic = monthly_basic(people, on)
	within = {e for e, amount in basic.items() if amount <= ceiling}
	return within | _pf_on_latest_slip(people)


def without_esi_number(filters=None, on=None) -> set:
	settings = frappe.get_cached_doc("HR Settings")
	people = [p for p in _people(filters) if not (p.esic_ip_number or "").strip()]
	if not people:
		return set()
	basic = monthly_basic([p.name for p in people], on)
	out = set()
	for p in people:
		if p.name not in basic:
			continue
		ceiling = flt(
			settings.get("esi_wage_ceiling_disabled")
			if p.get("differently_abled")
			else settings.get("esi_wage_ceiling")
		)
		if ceiling and basic[p.name] <= ceiling:
			out.add(p.name)
	return out


def pf_ceiling_today() -> float:
	from indian_hrms_compliance.overrides.pf_ecr_generator import pf_wage_ceiling_on

	return pf_wage_ceiling_on(today())
