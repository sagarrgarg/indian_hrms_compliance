# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""PF ECR Generator — Phase 6B-1.

Produces the monthly EPFO Electronic Challan-cum-Return (ECR) text
file from submitted Salary Slips for a given (Company × Wage Month).

EPFO ECR 2.0 format reference: epfindia.gov.in → For Employers →
Establishments → ECR Format. Pipe-delimited (separator: '#~#'), one
row per UAN, 11 columns:

  UAN | Member Name | Gross Wages | EPF Wages | EPS Wages | EDLI Wages
  | EPF Contribution Remitted | EPS Contribution Remitted
  | EPF EPS Diff Remitted | NCP Days | Refund of Advances

Computation rules (see ``split_pf``). The return follows the PF payroll
actually deducted, so the challan always equals what was held back:
  EPF Contribution = employee PF deducted on the month's slips
  EPF Wages  = Basic + DA when the deduction is 12% of it (or more: the
               excess is voluntary); otherwise the wages the deduction was
               worked on (deduction / 12%), i.e. the ceiling a structure
               restricts PF to
  EPS Wages  = min(EPF Wages, ceiling); nil for a member outside EPS
  EDLI Wages = min(EPF Wages, ceiling)
  EPS Contribution = round(EPS Wages x 8.33%) — employer share to A/c 10
  EPF EPS Diff     = employer share (the slip's own, else 12% of EPF Wages)
                     minus the EPS contribution — employer share to A/c 1
  NCP Days = Salary Slip.leave_without_pay + Salary Slip.absent_days

The ceiling is the statutory one in force for the wage month
(``PF_WAGE_CEILINGS``): 15,000 until 16 Sep 2026 and 25,000 from 17 Sep 2026
(S.O. 5109(E)); September 2026 is weighted 16/30 + 14/30 and filed as one ECR.

Establishment-level charges are worked on the month's totals (``pf_challan_totals``):
  EDLI (A/c 21)  = EDLI Wages x 0.50%
  Admin (A/c 2)  = EPF Wages x 0.50%, minimum 500 (75 with no contributing member)

The whitelisted entry point is ``generate_pf_ecr(pf_ecr_filing_name)``;
it (1) clears existing rows, (2) loads eligible Salary Slips, (3)
computes each row, (4) sums totals, (5) writes the .txt file, (6)
attaches it to the parent doc, (7) flips status to Generated.

A daily scheduler ``send_pf_ecr_due_reminders`` runs from hooks.py;
when the wage month closed N days ago (N = HR
Settings.pf_ecr_filing_window_days, default 15) and no filing exists
for that (Company × wage_month), it ToDo's HR Managers + sends a PWA
notification.
"""

import csv
import io
import json
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_months,
	add_years,
	cint,
	flt,
	formatdate,
	get_first_day,
	get_last_day,
	getdate,
	now,
	nowdate,
	today,
)

from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
	get_mapping_for_company,
)


# Pension (EPS) contributions stop once a member turns 58.
EPS_AGE_LIMIT = 58

# EPF wage ceiling by the date it took effect, newest first: 25,000 from
# 17 Sep 2026 (S.O. 5109(E)), 15,000 from 1 Sep 2014, 6,500 before that.
PF_WAGE_CEILINGS = (
	(date(2026, 9, 17), 25000),
	(date(2014, 9, 1), 15000),
	(date(2001, 6, 1), 6500),
)

# Administrative charge for a month in which no member contributed.
PF_ADMIN_MIN_NO_MEMBER = 75

# Defaults mirror the verified 2026 PF rates (matches
# overrides/salary_structure_validator.HR_SETTINGS_DEFAULTS).
HR_SETTINGS_DEFAULTS = {
	"pf_employee_rate_pct": 12.0,
	"pf_employer_rate_pct": 12.0,
	"pf_eps_rate_pct": 8.33,
	"pf_edli_rate_pct": 0.50,
	"pf_admin_charges_pct": 0.50,
	"pf_admin_charges_min": 500,
	"pf_ecr_filing_window_days": 15,
	"pf_ecr_exclude_employees_with_no_uan": 1,
}

# EPFO ECR field separator — pipe wrapped in '#~#' per spec.
ECR_FIELD_SEP = "#~#"
# Line terminator — EPFO accepts both LF and CRLF; we use LF for
# consistency.
ECR_LINE_SEP = "\n"


# ---------------------------------------------------------------------------
# HR Settings safe helper (mirrors validator pattern)
# ---------------------------------------------------------------------------


def _hr_setting(field, default=None):
	"""Safe HR Settings read — returns default if the field doesn't exist
	yet (e.g., before the patches that add the fields have run)."""
	meta = frappe.get_meta("HR Settings")
	if not meta.get_field(field):
		if default is not None:
			return default
		return HR_SETTINGS_DEFAULTS.get(field)
	val = frappe.db.get_single_value("HR Settings", field)
	if val in (None, ""):
		if default is not None:
			return default
		return HR_SETTINGS_DEFAULTS.get(field)
	return val


def pf_settings():
	"""PF rates and filing switches from HR Settings, as one dict."""
	return {k: _hr_setting(k) for k in HR_SETTINGS_DEFAULTS}


# ---------------------------------------------------------------------------
# Statutory wage ceiling
# ---------------------------------------------------------------------------


def pf_wage_ceiling_on(day):
	"""EPF wage ceiling in force on ``day``."""
	day = getdate(day)
	for effective_from, ceiling in PF_WAGE_CEILINGS:
		if day >= effective_from:
			return ceiling
	return PF_WAGE_CEILINGS[-1][1]


def pf_wage_ceiling_for_month(wage_month):
	"""Ceiling for a whole wage month. A month in which the ceiling changed is
	weighted by days: September 2026 = 15,000 x 16/30 + 25,000 x 14/30 = 19,666.67
	(EPFO FAQ on the ceiling revision, Q7 to Q9)."""
	start = get_first_day(getdate(wage_month))
	days = (get_last_day(start) - start).days + 1
	return sum(pf_wage_ceiling_on(add_days(start, n)) for n in range(days)) / days


# ---------------------------------------------------------------------------
# Salary Slip loaders
# ---------------------------------------------------------------------------


def _get_eligible_salary_slips(company, wage_month):
	"""Return submitted Salary Slip names whose start_date falls in
	``wage_month`` (month + year) and are for the given Company."""
	wage_month = getdate(wage_month)
	month_start = get_first_day(wage_month)
	month_end = get_last_day(wage_month)
	return frappe.get_all(
		"Salary Slip",
		filters=[
			["company", "=", company],
			["docstatus", "=", 1],
			["start_date", "between", [month_start, month_end]],
		],
		fields=["name", "employee", "employee_name", "start_date", "end_date"],
		order_by="employee",
	)


def _load_slip(slip_name):
	return frappe.get_doc("Salary Slip", slip_name)


# ---------------------------------------------------------------------------
# Per-row computation
# ---------------------------------------------------------------------------


def _component_amount(slip, component_name, parentfield):
	"""Return the amount of a given Salary Component on a slip's
	earnings/deductions table. Returns 0 if not present."""
	if not component_name:
		return 0
	for row in slip.get(parentfield) or []:
		if row.salary_component == component_name:
			return flt(row.amount)
	return 0


def _earnings_amount(slip, component_name):
	return _component_amount(slip, component_name, "earnings")


def _deduction_amount(slip, component_name):
	return _component_amount(slip, component_name, "deductions")


def _slip_basic_plus_da(slip, mapping):
	"""Resolve Basic + DA from the slip using the Statutory Component
	Mapping. Falls back to substring matching when mapping is missing."""
	total = 0
	basic_comp = mapping.basic_component if mapping else None
	da_comp = mapping.da_component if mapping else None
	matched = False
	for row in slip.earnings or []:
		if basic_comp and row.salary_component == basic_comp:
			total += flt(row.amount)
			matched = True
			continue
		if da_comp and row.salary_component == da_comp:
			total += flt(row.amount)
			matched = True
			continue
	if matched:
		return total
	# Fallback — substring match (only kicks in when mapping has neither
	# basic nor DA set; required so the generator still produces *some*
	# output on greenfield setups).
	if not (basic_comp or da_comp):
		for row in slip.earnings or []:
			lower = (row.salary_component or "").lower()
			if "basic" in lower or "dearness" in lower or lower == "da":
				total += flt(row.amount)
	return total


def _slip_gross_wages(slip):
	"""Gross wages = everything the slip pays as wages for the month, whatever
	the EPF wage base: the slip's Gross Wages (gross pay less a bonus advance).
	Statistical rows that only carry employer contributions are not wages."""
	gross = flt(slip.get("gross_wages")) or flt(slip.get("gross_pay"))
	if gross:
		return gross
	return sum(
		flt(r.amount)
		for r in (slip.earnings or [])
		if not (r.get("statistical_component") or r.get("do_not_include_in_total"))
	)


def _slip_ncp_days(slip):
	"""Non-Contributing Period = LOP + absent days. Salary Slip stores
	these as separate fields."""
	return int(flt(slip.leave_without_pay) + flt(slip.absent_days))


def _compute_pf_row(slip, mapping, settings):
	"""Returns a dict ready to be appended to PF ECR Filing.rows, OR
	None if the employee should not be in this ECR (e.g., no PF
	Employee component on their structure → they're not a PF member).

	Side-effect: never raises — pure computation."""
	# Determine PF applicability for this slip. Heuristic: if the slip
	# contains the PF Employee deduction component (per mapping) with a
	# non-zero amount, OR the employer share is present, the employee is
	# a PF member for this month.
	pf_employee_comp = mapping.pf_employee_component if mapping else None
	pf_employer_comp = mapping.pf_employer_component if mapping else None

	pf_emp_amount = _deduction_amount(slip, pf_employee_comp) if pf_employee_comp else 0
	pf_employer_amount = (
		_deduction_amount(slip, pf_employer_comp) if pf_employer_comp else 0
	) or (
		_earnings_amount(slip, pf_employer_comp) if pf_employer_comp else 0
	)

	# Substring fallback whenever no PF employee component was configured (mapping
	# absent OR its pf_employee_component blank) — not just when the whole mapping
	# is None. Otherwise an empty mapping row silently zeroes every PF employee.
	if not pf_emp_amount and not pf_employee_comp:
		for row in slip.deductions or []:
			lower = (row.salary_component or "").lower()
			if (
				("provident fund" in lower or lower == "pf" or "epf" in lower)
				and "loan" not in lower
				and "employer" not in lower
				and "voluntary" not in lower
			):
				pf_emp_amount = flt(row.amount)
				break

	# Same fallback for the employer share (an earning or deduction row).
	if not pf_employer_amount and not pf_employer_comp:
		for row in (slip.earnings or []) + (slip.deductions or []):
			lower = (row.salary_component or "").lower()
			if "employer" in lower and ("provident fund" in lower or "pf" in lower or "epf" in lower):
				pf_employer_amount = flt(row.amount)
				break

	# If the slip has neither PF employee nor employer component, this
	# employee is not a PF member (e.g., excluded employee earning above
	# ceiling and not opted-in).
	if not (pf_emp_amount or pf_employer_amount):
		return None

	wage_base = _slip_basic_plus_da(slip, mapping)
	ceiling = pf_wage_ceiling_for_month(slip.start_date)
	row = {
		"employee": slip.employee,
		"employee_name": slip.employee_name,
		"uan": _employee_uan(slip.employee),
		"salary_slip": slip.name,
		"gross_wages": _slip_gross_wages(slip),
		"wage_base": wage_base,
		"pf_deducted": pf_emp_amount,
		"employer_pf": pf_employer_amount,
		"ceiling": ceiling,
		# The least PF this slip owes: 12% of its Basic + DA, limited to the ceiling
		# pro-rated to the days paid (the lowest restriction a structure may apply).
		"pf_due_floor": min(wage_base, ceiling * _paid_fraction(slip))
		* flt(settings["pf_employee_rate_pct"])
		/ 100.0,
		"eps_eligible": eps_eligible(slip.employee, slip.start_date),
		"ncp_days": _slip_ncp_days(slip),
		"refund_of_advances": 0,
	}
	_finalise_pf_row(row, settings)
	return row


def _paid_fraction(slip):
	"""Share of the month the slip pays for (1 for a full month)."""
	total = flt(slip.get("total_working_days"))
	paid = flt(slip.get("payment_days"))
	return min(paid / total, 1) if total and paid else 1


def eps_eligible(employee, wage_month_start):
	"""Pension (EPS) applies to a PF member unless marked excluded on the Employee
	(eps_member unticked) or they turned 58 before this wage month began."""
	if not employee:
		return True
	fields = ["date_of_birth"]
	if frappe.get_meta("Employee").has_field("eps_member"):
		fields.append("eps_member")
	emp = frappe.db.get_value("Employee", employee, fields, as_dict=True) or {}
	if "eps_member" in emp and not cint(emp.eps_member):
		return False
	dob = emp.get("date_of_birth")
	if dob and wage_month_start and add_years(getdate(dob), EPS_AGE_LIMIT) < getdate(wage_month_start):
		return False
	return True


def round_rupee(amount):
	"""EPFO rounds each contribution to the rupee, half up (8.33% of 25,000 =
	2,082.50 -> 2,083). Python's round() goes half-to-even, and float noise can
	land just below .5, so round via Decimal on a 6-dp string."""
	return int(Decimal(f"{flt(amount):.6f}").quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def split_pf(deducted, wage_base, ceiling, settings, eps_member=True, employer_pf=0):
	"""EPF / EPS / EDLI wages and contributions of one member for one wage month.

	Works from the employee PF actually ``deducted``, so the return can never differ
	from payroll. ``wage_base`` is the Basic + DA paid (0 when not known),
	``employer_pf`` the employer share when the slip carries one; without it the
	employer is taken to match at the statutory rate.

	EPS and EDLI wages stop at ``ceiling``. A member outside EPS has no pension
	wages, so the whole employer share goes to EPF. EPFO rounds each figure to the
	rupee."""
	ee_rate = flt(settings["pf_employee_rate_pct"]) / 100.0
	er_rate = flt(settings["pf_employer_rate_pct"]) / 100.0
	eps_rate = flt(settings["pf_eps_rate_pct"]) / 100.0
	deducted, wage_base, employer_pf = flt(deducted), flt(wage_base), flt(employer_pf)

	if not deducted:
		# employer-only row: work back from the employer's share
		epf_wages = employer_pf / er_rate if er_rate else 0
	elif wage_base and deducted >= round_rupee(wage_base * ee_rate) - 1:
		# contributing on the wages paid; anything above 12% is voluntary
		epf_wages = wage_base
	else:
		# restricted to a ceiling: the wages the deduction was worked on
		epf_wages = deducted / ee_rate if ee_rate else 0

	epf_wages = round_rupee(epf_wages)
	capped = min(epf_wages, round_rupee(ceiling)) if ceiling else epf_wages
	eps_wages = capped if eps_member else 0
	eps = round_rupee(eps_wages * eps_rate)
	employer_total = round_rupee(employer_pf) if employer_pf else round_rupee(epf_wages * er_rate)
	return {
		"epf_wages": epf_wages,
		"eps_wages": eps_wages,
		"edli_wages": capped,
		"epf_contribution": round_rupee(deducted),
		"eps_contribution": eps,
		"epf_eps_diff": max(employer_total - eps, 0),
	}


def pf_challan_totals(rows, settings):
	"""Challan heads for a set of ``split_pf`` rows: A/c 1 (employee and employer
	EPF), A/c 10 (EPS), A/c 21 (EDLI) and A/c 2 (administrative charges)."""
	epf_wages = sum(flt(r["epf_wages"]) for r in rows)
	edli_wages = sum(flt(r["edli_wages"]) for r in rows)
	admin_min = flt(settings["pf_admin_charges_min"]) if rows else PF_ADMIN_MIN_NO_MEMBER
	totals = {
		"members": len(rows),
		"epf_wages": epf_wages,
		"eps_wages": sum(flt(r["eps_wages"]) for r in rows),
		"edli_wages": edli_wages,
		"epf_contribution": sum(flt(r["epf_contribution"]) for r in rows),
		"epf_eps_diff": sum(flt(r["epf_eps_diff"]) for r in rows),
		"eps_contribution": sum(flt(r["eps_contribution"]) for r in rows),
		"edli_contribution": round_rupee(edli_wages * flt(settings["pf_edli_rate_pct"]) / 100.0),
		"admin_charges": max(
			round_rupee(epf_wages * flt(settings["pf_admin_charges_pct"]) / 100.0), admin_min
		),
	}
	totals["remittance"] = (
		totals["epf_contribution"]
		+ totals["epf_eps_diff"]
		+ totals["eps_contribution"]
		+ totals["edli_contribution"]
		+ totals["admin_charges"]
	)
	return totals


def _finalise_pf_row(row, settings):
	"""Fill the EPF / EPS / EDLI figures of a row from what was deducted."""
	row.update(
		split_pf(
			row.get("pf_deducted"),
			row.get("wage_base"),
			row.get("ceiling"),
			settings,
			eps_member=row.get("eps_eligible", True),
			employer_pf=row.get("employer_pf"),
		)
	)


def _employee_uan(employee):
	"""Look up UAN from Employee.uan_number. Returns '' if unset."""
	if not employee:
		return ""
	return frappe.db.get_value("Employee", employee, "uan_number") or ""


# ---------------------------------------------------------------------------
# ECR text file builder
# ---------------------------------------------------------------------------


def _build_ecr_txt(rows):
	"""Build the pipe-delimited ECR body per EPFO ECR 2.0 spec.

	Each row = 11 fields separated by ECR_FIELD_SEP. Numeric fields are
	formatted as integers (EPFO rejects decimals in ECR 2.0). Member
	Name is truncated to 85 chars (EPFO cap) and sanitised to remove
	the separator character defensively."""
	lines = []
	for r in rows:
		name = (r.get("employee_name") or "").replace(ECR_FIELD_SEP, " ").strip()[:85]
		uan = (r.get("uan") or "").strip()
		fields = [
			uan,
			name,
			str(round_rupee(r.get("gross_wages"))),
			str(round_rupee(r.get("epf_wages"))),
			str(round_rupee(r.get("eps_wages"))),
			str(round_rupee(r.get("edli_wages"))),
			str(round_rupee(r.get("epf_contribution"))),
			str(round_rupee(r.get("eps_contribution"))),
			str(round_rupee(r.get("epf_eps_diff"))),
			str(int(r.get("ncp_days") or 0)),
			str(round_rupee(r.get("refund_of_advances"))),
		]
		lines.append(ECR_FIELD_SEP.join(fields))
	return ECR_LINE_SEP.join(lines) + ECR_LINE_SEP


def _attach_ecr_file(doc, txt_content):
	"""Save the .txt as a private File attached to ``doc`` and update
	doc.ecr_file with the resulting file URL."""
	filename = f"{doc.name}.txt"
	# Detach any prior attachment for idempotency (re-running Generate).
	if doc.ecr_file:
		try:
			existing_file = frappe.db.get_value("File", {"file_url": doc.ecr_file}, "name")
			if existing_file:
				frappe.delete_doc("File", existing_file, ignore_permissions=True)
		except Exception:
			# Don't fail the whole generate if old file cleanup fails.
			frappe.log_error(
				title=f"Old ECR file cleanup failed for {doc.name}",
				message=frappe.get_traceback(),
			)
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": filename,
			"content": txt_content,
			"is_private": 1,
			"attached_to_doctype": doc.doctype,
			"attached_to_name": doc.name,
			"attached_to_field": "ecr_file",
		}
	).insert(ignore_permissions=True)
	doc.db_set("ecr_file", file_doc.file_url)
	return file_doc.file_url


# ---------------------------------------------------------------------------
# Whitelisted entry point
# ---------------------------------------------------------------------------


def build_pf_ecr_rows(company, wage_month, settings=None, mapping=None):
	"""Compute the final per-employee PF ECR rows for a (Company x wage month)
	straight from *submitted* Salary Slips — the same logic the ECR file is built
	from. Shared by ``generate_pf_ecr`` (writes them into the filing) and the PF
	Contribution Register report (reads them live), so the two can never diverge.

	Returns ``(rows, exceptions, stats)`` where ``stats`` carries the skip counts
	the filing surfaces in its notes. Pure read — never writes a doc.
	"""
	if mapping is None:
		mapping = get_mapping_for_company(company)
	if settings is None:
		settings = pf_settings()

	exclude_no_uan = cint(settings.get("pf_ecr_exclude_employees_with_no_uan", 1))

	slips = _get_eligible_salary_slips(company, wage_month)
	exceptions = []
	rows = []
	skipped_no_uan = 0

	# EPFO requires ONE line per UAN per wage month. If an employee has more than
	# one slip in the month (e.g. a supplementary/arrear run), add them up and work
	# the contributions once, so the ceiling applies to the month's total.
	by_emp = {}
	no_pf = {}
	for slip_meta in slips:
		slip = _load_slip(slip_meta.name)
		row = _compute_pf_row(slip, mapping, settings)
		if not row:
			no_pf.setdefault(slip_meta.employee, slip)
			continue
		row["monthly_pf_wage"] = flt(row["wage_base"]) / _paid_fraction(slip)
		if slip_meta.employee in by_emp:
			base = by_emp[slip_meta.employee]
			for key in ("gross_wages", "wage_base", "pf_deducted", "employer_pf", "pf_due_floor", "ncp_days"):
				base[key] += row[key]
			base["monthly_pf_wage"] = max(base["monthly_pf_wage"], row["monthly_pf_wage"])
		else:
			by_emp[slip_meta.employee] = row
	no_pf = {emp: slip for emp, slip in no_pf.items() if emp not in by_emp}

	for row in by_emp.values():
		# Work the EPF/EPS/EDLI figures on the month's (possibly added-up) amounts.
		_finalise_pf_row(row, settings)

		if not row["uan"]:
			if exclude_no_uan:
				exceptions.append(
					f"- {row['employee']} ({row['employee_name']}): no UAN on Employee master — skipped."
				)
				skipped_no_uan += 1
				continue
			else:
				frappe.throw(
					_(
						"Employee {0} ({1}) has no UAN on the Employee master. Set HR "
						"Settings.pf_ecr_exclude_employees_with_no_uan = 1 to skip such "
						"employees, or capture UAN before generating."
					).format(row["employee"], row["employee_name"])
				)

		rows.append(row)

	exceptions += _pf_compliance_exceptions(by_emp, no_pf, mapping, wage_month)

	# Sort by UAN for stable output.
	rows.sort(key=lambda r: r["uan"])
	stats = {"skipped_not_pf_member": len(no_pf), "skipped_no_uan": skipped_no_uan}
	return rows, exceptions, stats


def _pf_compliance_exceptions(by_emp, no_pf, mapping, wage_month):
	"""Points HR should look at before filing: PF deducted below what the wages
	call for, people left out of PF who look coverable, and new joiners above the
	ceiling who are marked for pension."""
	month_end = get_last_day(getdate(wage_month))
	ceiling = pf_wage_ceiling_on(month_end)
	out = []

	short = [
		f"{r['employee']} (deducted {round_rupee(r['pf_deducted'])}, due at least {round_rupee(r['pf_due_floor'])})"
		for r in by_emp.values()
		if flt(r["pf_deducted"]) < flt(r["pf_due_floor"]) - 1
	]
	if short:
		out.append(
			"- PF deducted is less than 12% of Basic + DA within the ceiling: " + _name_list(short)
		)

	has_uan, within_ceiling = [], []
	for emp, slip in no_pf.items():
		if _employee_uan(emp):
			has_uan.append(emp)
		else:
			monthly = _slip_basic_plus_da(slip, mapping) / _paid_fraction(slip)
			if monthly and monthly <= ceiling:
				within_ceiling.append(emp)
	if has_uan:
		out.append(
			"- No PF deducted although the employee has a UAN (an existing member must continue): "
			+ _name_list(has_uan)
		)
	if within_ceiling:
		out.append(
			f"- No PF deducted although Basic + DA is within the {ceiling:,} ceiling "
			"(check coverage): " + _name_list(within_ceiling)
		)

	joined = {
		e.name: e.date_of_joining
		for e in frappe.get_all(
			"Employee",
			filters={
				"name": ("in", list(by_emp) or [""]),
				"date_of_joining": ("between", [get_first_day(month_end), month_end]),
			},
			fields=["name", "date_of_joining"],
		)
	}
	new_above_ceiling = [
		emp
		for emp, doj in joined.items()
		if by_emp[emp]["eps_eligible"] and by_emp[emp]["monthly_pf_wage"] > pf_wage_ceiling_on(doj)
	]
	if new_above_ceiling:
		out.append(
			"- Joined this month with Basic + DA above the ceiling and marked as EPS Member. Pension "
			"applies only to someone who was already an EPS member; otherwise untick EPS Member on "
			"the Employee so the whole employer share goes to EPF: " + _name_list(new_above_ceiling)
		)
	return out


def _name_list(names, limit=15):
	more = len(names) - limit
	return ", ".join(names[:limit]) + (f" and {more} more" if more > 0 else "") + "."


@frappe.whitelist()
def generate_pf_ecr(pf_ecr_filing_name):
	"""Generate the ECR for a PF ECR Filing draft.

	Idempotent — re-running on an already-Generated doc clears prior
	rows and regenerates from scratch (HR may have submitted a missed
	Salary Slip mid-cycle)."""
	doc = frappe.get_doc("PF ECR Filing", pf_ecr_filing_name)
	doc.check_permission("write")
	if doc.filing_status == "Filed":
		frappe.throw(
			_(
				"PF ECR Filing {0} is already Filed — cannot regenerate. Cancel it first if you need to refile."
			).format(doc.name)
		)
	if doc.filing_status == "Cancelled":
		frappe.throw(_("PF ECR Filing {0} is Cancelled.").format(doc.name))

	mapping = get_mapping_for_company(doc.company)
	settings = pf_settings()

	# Clear existing rows for idempotency.
	doc.set("rows", [])

	# Compute the rows straight from submitted slips (shared with the register).
	rows, exceptions, stats = build_pf_ecr_rows(doc.company, doc.wage_month, settings, mapping)
	skipped_not_pf_member = stats["skipped_not_pf_member"]
	skipped_no_uan = stats["skipped_no_uan"]

	# Append rows to the doc.
	for r in rows:
		doc.append("rows", r)

	# Totals: A/c 1 carries the employee share AND the employer's EPF share (12%
	# minus the EPS part); A/c 10 the pension; A/c 21 EDLI; A/c 2 the admin charge.
	totals = pf_challan_totals(rows, settings)
	doc.total_members = totals["members"]
	doc.total_gross_wages = sum(flt(r["gross_wages"]) for r in rows)
	doc.total_epf_wages = totals["epf_wages"]
	doc.total_eps_wages = totals["eps_wages"]
	doc.total_epf_contribution = totals["epf_contribution"]
	doc.total_eps_contribution = totals["eps_contribution"]
	doc.total_edli_contribution = totals["edli_contribution"]
	doc.total_admin_charges = totals["admin_charges"]
	doc.total_remittance = totals["remittance"]
	doc.challan_amount = doc.total_remittance
	doc.filing_status = "Generated"
	doc.generated_on = now()

	# Build exception list message.
	if not rows:
		exceptions.append(
			"- No PF member in the submitted Salary Slips of this Company × Wage Month. If that is "
			f"right, only the minimum administrative charge of {PF_ADMIN_MIN_NO_MEMBER} is payable; "
			"otherwise submit the slips and regenerate."
		)
	if skipped_not_pf_member:
		exceptions.append(
			f"- {skipped_not_pf_member} submitted slip(s) had no PF component — treated as non-PF employees."
		)
	if skipped_no_uan:
		exceptions.append(
			f"- {skipped_no_uan} employee(s) skipped due to missing UAN."
		)
	doc.exceptions = "\n".join(exceptions) if exceptions else ""

	# Save before attaching file (so attachment can reference doc.name).
	doc.save(ignore_permissions=True)

	# Build and attach the ECR text file.
	txt_content = _build_ecr_txt(rows)
	_attach_ecr_file(doc, txt_content)

	return {
		"name": doc.name,
		"total_members": doc.total_members,
		"total_remittance": doc.total_remittance,
		"ecr_file": doc.ecr_file,
		"exceptions_count": len([e for e in exceptions if e]),
	}


@frappe.whitelist()
def mark_pf_ecr_filed(pf_ecr_filing_name, challan_number=None):
	"""Flip filing_status to Filed and capture challan_number + filed_on."""
	doc = frappe.get_doc("PF ECR Filing", pf_ecr_filing_name)
	doc.check_permission("write")
	if doc.filing_status != "Generated":
		frappe.throw(
			_("Only Generated PF ECR Filings can be marked as Filed. Current status: {0}").format(
				doc.filing_status
			)
		)
	doc.filing_status = "Filed"
	doc.filed_on = nowdate()
	if challan_number:
		doc.challan_number = challan_number
	doc.save(ignore_permissions=True)
	return doc.name


# ---------------------------------------------------------------------------
# Daily scheduler — PF ECR due reminders
# ---------------------------------------------------------------------------


def send_pf_ecr_due_reminders():
	"""Daily scheduler — alert HR Managers when the prior wage month's
	ECR is due and no filing exists.

	Window: today ∈ [wage_month_end + 1, wage_month_end + pf_ecr_filing_window_days].
	"""
	window_days = int(_hr_setting("pf_ecr_filing_window_days", 15) or 15)
	td = getdate(today())

	# Determine the "prior wage month" — generally the month before today.
	# Example: today = 2026-06-05 → prior wage month start = 2026-05-01,
	# end = 2026-05-31; window = 06-01 .. 06-15.
	this_month_start = get_first_day(td)
	prior_month_start = get_first_day(add_months(this_month_start, -1))
	prior_month_end = get_last_day(prior_month_start)

	if td < add_days(prior_month_end, 1) or td > add_days(prior_month_end, window_days):
		return  # Not in the reminder window

	companies = frappe.get_all("Company", fields=["name"])
	for c in companies:
		# Only remind if this company has any PF-applicable Salary Slip in
		# the prior month (i.e., there's something to file).
		has_slips = frappe.db.exists(
			"Salary Slip",
			{
				"company": c.name,
				"docstatus": 1,
				"start_date": ("between", [prior_month_start, prior_month_end]),
			},
		)
		if not has_slips:
			continue
		# Has a filing already been raised for this period?
		existing = frappe.db.exists(
			"PF ECR Filing",
			{
				"company": c.name,
				"wage_month": prior_month_start,
				"filing_status": ("!=", "Cancelled"),
			},
		)
		if existing:
			# Even if exists, remind if still Draft within the window.
			status = frappe.db.get_value("PF ECR Filing", existing, "filing_status")
			if status in ("Generated", "Filed"):
				continue

		_notify_pf_ecr_due(c.name, prior_month_start, prior_month_end, existing)


def _notify_pf_ecr_due(company, wage_month_start, wage_month_end, existing_filing):
	"""Create ToDos for HR Manager users + PWA notify."""
	hr_users = frappe.get_all(
		"Has Role",
		filters={"role": "HR Manager", "parenttype": "User"},
		fields=["parent"],
		distinct=True,
	)
	subject = _("PF ECR due for {0} — Wage Month {1}").format(
		company, formatdate(wage_month_start, "MMMM yyyy")
	)
	description = _(
		"The Provident Fund ECR for {0} (wage month {1} to {2}) is due. "
		"{3} Generate and file it via the PF ECR Filing doctype."
	).format(
		company,
		formatdate(wage_month_start),
		formatdate(wage_month_end),
		(_("Existing draft: {0}.").format(existing_filing) if existing_filing else _("No filing exists yet.")),
	)
	for u in hr_users:
		user = u.parent
		if user in ("Administrator", "Guest"):
			continue
		# Idempotency: skip if a ToDo for this user / company / month
		# already exists and is Open.
		todo_exists = frappe.db.exists(
			"ToDo",
			{
				"allocated_to": user,
				"reference_type": "PF ECR Filing" if existing_filing else "Company",
				"reference_name": existing_filing or company,
				"description": ("like", f"%PF ECR due for {company} - {formatdate(wage_month_start, 'MMMM yyyy')}%"),
				"status": "Open",
			},
		)
		if todo_exists:
			continue
		try:
			frappe.get_doc(
				{
					"doctype": "ToDo",
					"allocated_to": user,
					"reference_type": "PF ECR Filing" if existing_filing else "Company",
					"reference_name": existing_filing or company,
					"description": f"PF ECR due for {company} - {formatdate(wage_month_start, 'MMMM yyyy')}: {description}",
					"priority": "High",
				}
			).insert(ignore_permissions=True)
		except Exception:
			frappe.log_error(
				title=f"PF ECR ToDo creation failed for {user}",
				message=frappe.get_traceback(),
			)
		_pwa_notify(user, subject, description, existing_filing, company)


def _pwa_notify(user, subject, description, existing_filing, company):
	"""Best-effort PWA Notification insert. PWA Notification doctype
	exists in this app; silently no-op if its schema changes."""
	if not frappe.db.exists("DocType", "PWA Notification"):
		return
	try:
		ref_doctype = "PF ECR Filing" if existing_filing else "Company"
		ref_name = existing_filing or company
		frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": user,
				"from_user": "Administrator",
				"message": f"{subject}: {description}",
				"reference_document_type": ref_doctype,
				"reference_document_name": ref_name,
				"category": "Compliance",
			}
		).insert(ignore_permissions=True)
	except Exception:
		# PWA Notification schema may differ across forks — log and move on.
		frappe.log_error(
			title=f"PWA notification failed for {user}",
			message=frappe.get_traceback(),
		)
