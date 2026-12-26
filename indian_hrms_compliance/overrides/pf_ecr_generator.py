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

Due-date reminders come from the Compliance Calendar
(overrides/compliance_calendar.py), which links each filing to its period.
"""

import csv
import io
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_years,
	cint,
	flt,
	get_first_day,
	get_last_day,
	getdate,
	now,
	nowdate,
)

from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
	get_mapping_for_company,
)
from indian_hrms_compliance.hr.employee_facts import fact, read_once
from indian_hrms_compliance.overrides.filed_returns import save_step
from indian_hrms_compliance.overrides.salary_slips import slips_with_rows
from indian_hrms_compliance.utils.settings import hr_setting as _hr_setting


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

# The PF rates and filing switches the ECR reads from HR Settings.
PF_SETTINGS = (
	"pf_employee_rate_pct",
	"pf_employer_rate_pct",
	"pf_eps_rate_pct",
	"pf_edli_rate_pct",
	"pf_admin_charges_pct",
	"pf_admin_charges_min",
	"pf_ecr_exclude_employees_with_no_uan",
)

# EPFO ECR field separator — pipe wrapped in '#~#' per spec.
ECR_FIELD_SEP = "#~#"
# Line terminator — EPFO accepts both LF and CRLF; we use LF for
# consistency.
ECR_LINE_SEP = "\n"


def pf_settings():
	"""PF rates and filing switches from HR Settings, as one dict."""
	return {k: _hr_setting(k) for k in PF_SETTINGS}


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


# ---------------------------------------------------------------------------
# Per-row computation
# ---------------------------------------------------------------------------


def _component_amount(slip, component_name, parentfield):
	"""Total of a Salary Component on one of a slip's tables. A slip can carry it
	twice: the structure's row, and an arrear paid through Additional Salary."""
	if not component_name:
		return 0
	return sum(
		flt(row.amount) for row in slip.get(parentfield) or [] if row.salary_component == component_name
	)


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
	"""Non-Contributing Period = the days without pay: LOP, absent, and the holidays between
	them that the sandwich rule leaves unpaid. In whole days: half a day's pay is still pay
	for that day."""
	return int(flt(slip.leave_without_pay) + flt(slip.absent_days) + flt(slip.get("sandwich_days")))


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
	# The employer's share is a deduction, a statistical row shown on the slip, or a
	# hidden provision row, depending on how the component is set up.
	pf_employer_amount = (
		_deduction_amount(slip, pf_employer_comp)
		+ _earnings_amount(slip, pf_employer_comp)
		+ _component_amount(slip, pf_employer_comp, "employer_provisions")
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
		# PF deducted on arrears of earlier months, paid with this slip
		"pf_on_arrears": sum(
			flt(r.amount)
			for r in slip.deductions or []
			if r.salary_component == pf_employee_comp and r.get("additional_salary")
		)
		if pf_employee_comp
		else 0,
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
	member = fact(employee, "eps_member")
	if member is not None and not cint(member):
		return False
	dob = fact(employee, "date_of_birth")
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
	return fact(employee, "uan_number") or ""


# ---------------------------------------------------------------------------
# ECR text file builder
# ---------------------------------------------------------------------------


ECR_HEADINGS = (
	"UAN",
	"MEMBER NAME",
	"GROSS WAGES",
	"EPF WAGES",
	"EPS WAGES",
	"EDLI WAGES",
	"EPF CONTRI REMITTED",
	"EPS CONTRI REMITTED",
	"EPF EPS DIFF REMITTED",
	"NCP DAYS",
	"REFUND OF ADVANCES",
)


def _ecr_fields(r) -> list:
	"""The 11 fields of one member, as text. Amounts are whole rupees (EPFO rejects
	decimals in ECR 2.0). The name is cut to 85 characters (EPFO's cap) and never
	carries the separator."""
	return [
		(r.get("uan") or "").strip(),
		(r.get("employee_name") or "").replace(ECR_FIELD_SEP, " ").strip()[:85],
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


def _build_ecr_txt(rows):
	"""The file EPFO's upload page asks for: a .txt with '#~#' between the fields and no
	heading (User Manual, Re-Engineered ECRs, September 2025)."""
	return ECR_LINE_SEP.join(ECR_FIELD_SEP.join(_ecr_fields(r)) for r in rows) + ECR_LINE_SEP


def _build_ecr_csv(rows):
	"""The same rows with commas and a heading, to check in Excel."""
	buf = io.StringIO()
	writer = csv.writer(buf, lineterminator=ECR_LINE_SEP)
	writer.writerow(ECR_HEADINGS)
	writer.writerows(_ecr_fields(r) for r in rows)
	return buf.getvalue()


@frappe.whitelist()
def download_pf_ecr_csv(pf_ecr_filing_name):
	"""The rows of the filing as a CSV. Made on request from the rows it holds, so it
	never differs from the .txt."""
	doc = frappe.get_doc("PF ECR Filing", pf_ecr_filing_name)
	doc.check_permission("read")
	if not doc.rows:
		frappe.throw(_("Generate the ECR first."))
	frappe.response["filename"] = f"{doc.name}.csv"
	frappe.response["filecontent"] = _build_ecr_csv(doc.rows)
	frappe.response["type"] = "download"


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


def build_pf_ecr_rows(company, wage_month, settings=None, mapping=None, skip_no_uan=True):
	"""Compute the final per-employee PF ECR rows for a (Company x wage month)
	straight from *submitted* Salary Slips — the same logic the ECR file is built
	from. Shared by ``generate_pf_ecr`` (writes them into the filing) and the PF
	Contribution Register report (reads them live), so the two can never diverge.

	Returns ``(rows, exceptions, stats)`` where ``stats`` carries the skip counts
	the filing surfaces in its notes. Pure read — never writes a doc.

	``skip_no_uan=False`` keeps members without a UAN, for working out what the
	month owes rather than what can be uploaded.
	"""
	if mapping is None:
		mapping = get_mapping_for_company(company)
	if settings is None:
		settings = pf_settings()

	slips = _get_eligible_salary_slips(company, wage_month)
	with read_once({slip.employee for slip in slips}):
		return _pf_ecr_rows(company, wage_month, slips, settings, mapping, skip_no_uan)


def _pf_ecr_rows(company, wage_month, slips, settings, mapping, skip_no_uan):
	exclude_no_uan = cint(settings.get("pf_ecr_exclude_employees_with_no_uan", 1))
	exceptions = []
	rows = []
	skipped_no_uan = 0

	# EPFO requires ONE line per UAN per wage month. If an employee has more than
	# one slip in the month (e.g. a supplementary/arrear run), add them up and work
	# the contributions once, so the ceiling applies to the month's total.
	by_emp = {}
	no_pf = {}
	for slip in slips_with_rows(row.name for row in slips):
		row = _compute_pf_row(slip, mapping, settings)
		if not row:
			no_pf.setdefault(slip.employee, slip)
			continue
		row["monthly_pf_wage"] = flt(row["wage_base"]) / _paid_fraction(slip)
		if slip.employee in by_emp:
			base = by_emp[slip.employee]
			for key in (
				"gross_wages",
				"wage_base",
				"pf_deducted",
				"employer_pf",
				"pf_due_floor",
				"ncp_days",
				"pf_on_arrears",
			):
				base[key] += row[key]
			base["monthly_pf_wage"] = max(base["monthly_pf_wage"], row["monthly_pf_wage"])
		else:
			by_emp[slip.employee] = row
	no_pf = {emp: slip for emp, slip in no_pf.items() if emp not in by_emp}

	for row in by_emp.values():
		# Work the EPF/EPS/EDLI figures on the month's (possibly added-up) amounts.
		_finalise_pf_row(row, settings)

		if not row["uan"] and skip_no_uan:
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

	from indian_hrms_compliance.overrides.statutory_dues import drafts_note

	drafts = drafts_note(company, get_first_day(wage_month), get_last_day(wage_month))
	if drafts:
		exceptions.insert(0, drafts)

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

	over_ceiling_with_arrears = [
		r["employee"]
		for r in by_emp.values()
		if flt(r.get("pf_on_arrears")) and flt(r.get("epf_wages")) > flt(r.get("ceiling"))
	]
	if over_ceiling_with_arrears:
		out.append(
			"- Arrears of earlier months took the PF wages over this month's ceiling, where pension and "
			"EDLI wages stop. To credit pension on the arrears as well, report them through the "
			"portal's Arrear ECR: " + _name_list(over_ceiling_with_arrears)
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


PF_ROW_AMOUNTS = (
	"gross_wages",
	"epf_wages",
	"eps_wages",
	"edli_wages",
	"epf_contribution",
	"eps_contribution",
	"epf_eps_diff",
)


def _supplementary(doc, rows, totals, exceptions):
	"""Rows and challan heads of a supplementary return: the month as payroll shows
	it now, less what the filed returns of the month carried. EDLI and the
	administrative charge are worked on the whole month, so their minimum is not
	charged twice."""
	from indian_hrms_compliance.overrides.statutory_dues import less_filed

	filed = frappe.get_all(
		"PF ECR Filing",
		filters={
			"company": doc.company,
			"wage_month": doc.wage_month,
			"filing_status": "Filed",
			"name": ("!=", doc.name),
		},
		fields=["name", "total_edli_contribution", "total_admin_charges"],
	)
	filed_rows = frappe.get_all(
		"PF ECR Row",
		filters={"parenttype": "PF ECR Filing", "parent": ("in", [f.name for f in filed] or [""])},
		fields=["employee", *PF_ROW_AMOUNTS],
	)
	rest, already = less_filed(rows, filed_rows, PF_ROW_AMOUNTS)
	for r in rest:
		if r["employee"] in already:
			r["ncp_days"] = 0  # reported with the first return
	out = {"members": len(rest)}
	for head in ("epf_wages", "eps_wages", "edli_wages", "epf_contribution", "epf_eps_diff", "eps_contribution"):
		out[head] = sum(flt(r[head]) for r in rest)
	out["edli_contribution"] = max(
		totals["edli_contribution"] - sum(flt(f.total_edli_contribution) for f in filed), 0
	)
	out["admin_charges"] = max(totals["admin_charges"] - sum(flt(f.total_admin_charges) for f in filed), 0)
	out["remittance"] = (
		out["epf_contribution"]
		+ out["epf_eps_diff"]
		+ out["eps_contribution"]
		+ out["edli_contribution"]
		+ out["admin_charges"]
	)
	exceptions.insert(
		0, f"- Supplementary return: it carries only what {', '.join(f.name for f in filed)} did not."
	)
	return rest, out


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
				"PF ECR Filing {0} is already filed. For wages added since, make a new filing for the month: it carries only what this one did not."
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

	# Totals: A/c 1 carries the employee share AND the employer's EPF share (12%
	# minus the EPS part); A/c 10 the pension; A/c 21 EDLI; A/c 2 the admin charge.
	totals = pf_challan_totals(rows, settings)
	if cint(doc.get("supplementary")):
		rows, totals = _supplementary(doc, rows, totals, exceptions)

	# Append rows to the doc.
	for r in rows:
		doc.append("rows", r)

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
	if not rows and cint(doc.get("supplementary")):
		exceptions.append("- Nothing more to file: payroll shows no more than the filed return carried.")
	elif not rows:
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
	save_step(doc)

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
	save_step(doc)
	return doc.name
