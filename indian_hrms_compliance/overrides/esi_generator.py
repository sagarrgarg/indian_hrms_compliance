"""ESI monthly contribution: the return, straight from the salary slips.

The return follows what payroll did. Each insured person's employee share is the
ESI deducted on their slips of the month, the employer share is the slip's own
employer row (or 3.25% of the wages when the structure has none), and the wages
are the base those amounts were worked on. So the return, the register and the
slips can never disagree.

Rules (Code on Social Security 2020 and its Central Rules 2026):
  Rates    employer 3.25% and employee 0.75% of the wages, each rounded to the
           next higher rupee (rule 19).
  Ceiling  wages up to 21,000 a month; 25,000 for a person with disability,
           marked on the Employee (S.O. 6339(E) of 20 November 2026; rule 50 of
           the 1950 Rules before).
  Exempt   no employee's share on an average daily wage up to 176; the employer's
           share stays payable (S.O. 6338(E) of 20 November 2026, by reference
           to rule 52 of the 1950 Rules). A monthly rate is divided by 26
           (rule 2(1)(h)).
  Relief   no employer's share for a person with disability for three years from
           the start of the contribution period; the Central Government pays
           the Corporation (rule 19(2) and (3)). The rule does not say which
           period: the one the employee joined in is taken.
  Periods  contribution periods run 1 April - 30 September and 1 October -
           31 March (ESI Regulations 2026, reg. 5). An employee whose wages go
           over the ceiling after a period has begun stays covered until it ends
           (S.O. 2351(E), 8 May 2026): see ``stays_covered``, which the Salary
           Slip uses so the deduction does not stop with the raise.

The Salary Slip asks ``share_not_due`` before it works out an ESI component, so
the two shares that are not payable are neither deducted nor booked.

Whitelisted entry point: ``generate_esi_monthly(esi_monthly_name)``.
Due-date reminders come from the Compliance Calendar.
"""

import io
import math
import re
from datetime import date

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_months,
	add_years,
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

ESI_SETTINGS = (
	"esi_wage_ceiling",
	"esi_wage_ceiling_disabled",
	"esi_employee_rate_pct",
	"esi_employer_rate_pct",
)
# no employee's share on an average daily wage up to this (S.O. 6338(E), rule 52)
ESI_EXEMPT_DAILY_WAGE = 176
# a monthly rate is this many days' wages (Central Rules 2026, rule 2(1)(h))
ESI_DAYS_IN_A_MONTH = 26
# a person with disability: years without an employer's share (rule 19(2))
ESI_DISABILITY_RELIEF_YEARS = 3


# ---------------------------------------------------------------------------
# Period helpers — Apr-Sep / Oct-Mar
# ---------------------------------------------------------------------------


def _esi_contribution_period(wage_month):
	"""Return (period_label, period_start, period_end) for the given
	wage month under ESI Regulations. Apr-Sep or Oct-Mar."""
	wm = getdate(wage_month)
	if wm.month >= 4 and wm.month <= 9:
		# Apr-Sep of same year
		return ("Apr-Sep", date(wm.year, 4, 1), date(wm.year, 9, 30))
	# Oct-Mar — straddles year boundary
	if wm.month >= 10:
		return ("Oct-Mar", date(wm.year, 10, 1), date(wm.year + 1, 3, 31))
	# Jan-Mar — Oct-Mar period started prior year
	return ("Oct-Mar", date(wm.year - 1, 10, 1), date(wm.year, 3, 31))


def esi_settings():
	return {k: _hr_setting(k) for k in ESI_SETTINGS}


def round_up(amount):
	"""A contribution is rounded to the next higher rupee (Central Rules 2026, r.19)."""
	return math.ceil(flt(amount) - 1e-6)


def _is_employee_esi(component, mapping):
	mapped = mapping.get("esi_employee_component") if mapping else None
	if mapped:
		return component == mapped
	low = (component or "").lower()
	return "employer" not in low and ("state insurance" in low or low == "esi" or "employee esi" in low)


def _is_employer_esi(component, mapping):
	mapped = mapping.get("esi_employer_component") if mapping else None
	if mapped:
		return component == mapped
	low = (component or "").lower()
	return "employer" in low and ("state insurance" in low or "esi" in low.split())


def covered_earlier_in_period(company, wage_month, mapping=None, employee=None):
	"""Employees with ESI deducted on a submitted slip of an earlier month of the
	same contribution period. They stay covered for the rest of it, whatever
	their wages are now."""
	_label, period_start, _period_end = _esi_contribution_period(wage_month)
	month_start = get_first_day(wage_month)
	if month_start <= period_start:
		return set()
	if mapping is None:
		mapping = get_mapping_for_company(company)
	slip = frappe.qb.DocType("Salary Slip")
	detail = frappe.qb.DocType("Salary Detail")
	query = (
		frappe.qb.from_(detail)
		.join(slip)
		.on(slip.name == detail.parent)
		.select(slip.employee, detail.salary_component)
		.distinct()
		.where(
			(detail.parenttype == "Salary Slip")
			& (detail.parentfield == "deductions")
			& (detail.amount > 0)
			& (slip.docstatus == 1)
			& (slip.company == company)
			& (slip.start_date >= period_start)
			& (slip.start_date < month_start)
		)
	)
	if employee:
		query = query.where(slip.employee == employee)
	if mapping and mapping.get("esi_employee_component"):
		query = query.where(detail.salary_component == mapping.get("esi_employee_component"))
	return {emp for emp, component in query.run() if _is_employee_esi(component, mapping)}


def stays_covered(slip, salary_component):
	"""For the Salary Slip: True when ``salary_component`` is the company's ESI
	employee or employer component and the employee had ESI deducted earlier in
	this contribution period. The structure's condition (wages within the ceiling)
	no longer decides: the contribution is due until the period ends. Nor does it
	decide for a person with disability, whose ceiling is the higher one."""
	mapping = get_mapping_for_company(slip.company)
	if not mapping or not slip.get("start_date") or not slip.get("employee"):
		return False
	if salary_component not in (
		mapping.get("esi_employee_component"),
		mapping.get("esi_employer_component"),
	):
		return False
	if getattr(slip, "_esi_stays_covered", None) is None:
		slip._esi_stays_covered = bool(
			covered_earlier_in_period(slip.company, slip.start_date, mapping, employee=slip.employee)
		) or _within_disability_ceiling(slip, mapping)
	return slip._esi_stays_covered


def _within_disability_ceiling(slip, mapping):
	"""A person with disability is covered on wages up to the higher ceiling, which a
	structure's condition, written for everyone, does not know."""
	if not _with_disability(slip.employee):
		return False
	ceiling = flt(_hr_setting("esi_wage_ceiling_disabled"))
	return 0 < _slip_esi(slip, mapping)["basic_da_rate"] <= ceiling


def employee_share_exempt(monthly_wages) -> bool:
	"""No employee's share is taken when the average daily wage is within the exempt
	amount. ``monthly_wages`` is the rate for a full month, not what a short month
	paid. Wages not known decide nothing."""
	return 0 < flt(monthly_wages) <= ESI_EXEMPT_DAILY_WAGE * ESI_DAYS_IN_A_MONTH


def employer_share_relieved_until(employee):
	"""The day from which the employer's share is payable again for a person with
	disability: three years after the start of the contribution period they joined
	in. None for anyone else."""
	if not _with_disability(employee):
		return None
	joined = fact(employee, "date_of_joining")
	if not joined:
		return None
	_label, period_start, _period_end = _esi_contribution_period(joined)
	return getdate(add_years(period_start, ESI_DISABILITY_RELIEF_YEARS))


def employer_share_relieved(employee, wage_month) -> bool:
	until = employer_share_relieved_until(employee)
	return bool(until and getdate(wage_month) < until)


def share_not_due(slip, salary_component):
	"""For the Salary Slip: True when ``salary_component`` is the company's ESI
	employee component and the wages are within the exempt amount, or its ESI
	employer component and the employee is a person with disability still within
	the three years of relief."""
	if not slip.get("start_date") or not slip.get("employee"):
		return False
	# asked for every component of the slip: the company's ESI components are read once
	mapping = getattr(slip, "_esi_mapping", None)
	if mapping is None:
		mapping = slip._esi_mapping = get_mapping_for_company(slip.company) or {}
	if not mapping or not salary_component:
		return False
	if salary_component == mapping.get("esi_employee_component"):
		return employee_share_exempt(_slip_esi(slip, mapping)["basic_da_rate"])
	if salary_component == mapping.get("esi_employer_component"):
		if getattr(slip, "_esi_employer_relieved", None) is None:
			slip._esi_employer_relieved = employer_share_relieved(slip.employee, slip.start_date)
		return slip._esi_employer_relieved
	return False


# ---------------------------------------------------------------------------
# Salary slip loaders
# ---------------------------------------------------------------------------


def _get_eligible_salary_slips(company, wage_month):
	wm = getdate(wage_month)
	month_start = get_first_day(wm)
	month_end = get_last_day(wm)
	return frappe.get_all(
		"Salary Slip",
		filters=[
			["company", "=", company],
			["docstatus", "=", 1],
			["start_date", "between", [month_start, month_end]],
		],
		fields=["name", "employee", "employee_name"],
		order_by="employee",
	)


# ---------------------------------------------------------------------------
# Per-row computation
# ---------------------------------------------------------------------------


def _slip_esi(slip, mapping):
	"""ESI figures of one slip: the employee share deducted, the employer's own
	row, and the two wage bases the structure can have worked them on."""
	basic = mapping.get("basic_component") if mapping else None
	da = mapping.get("da_component") if mapping else None
	wage_rows = [r for r in slip.earnings or [] if r.salary_component in (basic, da) and r.salary_component]
	employer_rows = (
		list(slip.earnings or []) + list(slip.deductions or []) + list(slip.get("employer_provisions") or [])
	)
	return {
		"employee": sum(
			flt(r.amount) for r in slip.deductions or [] if _is_employee_esi(r.salary_component, mapping)
		),
		"employer": sum(
			flt(r.amount) for r in employer_rows if _is_employer_esi(r.salary_component, mapping)
		),
		"basic_da": sum(flt(r.amount) for r in wage_rows),
		# the monthly rate: what the same rows pay for a full month
		"basic_da_rate": sum(
			flt(r.default_amount) or flt(r.amount) for r in wage_rows if not r.get("additional_salary")
		),
		"gross": flt(slip.get("gross_wages")) or flt(slip.get("gross_pay")),
		"days": flt(slip.payment_days),
	}


def esi_wages(employee_share, figures, employee_rate):
	"""The wages an employee share was worked on: Basic + DA (wages as the Code
	defines them) or the gross, whichever gives that share; failing both, the share
	divided by the rate. Returns ``(wages, matched)``."""
	for base in (figures["basic_da"], figures["gross"]):
		if base and abs(round_up(base * employee_rate) - employee_share) <= 1:
			return base, True
	return (flt(employee_share / employee_rate, 2) if employee_rate else 0), False


def _with_disability(employee):
	return bool(fact(employee, "differently_abled"))


def _wage_ceiling(employee, settings):
	return flt(settings["esi_wage_ceiling_disabled" if _with_disability(employee) else "esi_wage_ceiling"])


# ESIC's own codes, from the instruction sheet of its monthly contribution template.
# These are the ones this app can tell; the form offers them all.
ON_LEAVE = "1 - On Leave"
LEFT = "2 - Left Service"
RETIRED = "3 - Retired"
EXPIRED = "5 - Expired"
RETRENCHED = "10 - Retrenchment"


def left_as(request_type=None, reason_category=None):
	"""ESIC's reason for someone whose last day is in the month, from their Exit Request."""
	if request_type == "Retirement":
		return RETIRED
	if request_type == "Death":
		return EXPIRED
	if reason_category == "Redundancy (Termination)":
		return RETRENCHED
	return LEFT


def reason_for(wages, leaving=None):
	"""What the return says of a month without wages: how the person left, or leave.
	Of a month with wages it says nothing, not even of the month someone leaves in:
	ESIC takes the last working day only on a row without paid days."""
	if wages:
		return ""
	return leaving or ON_LEAVE


def days_paid(days):
	"""ESIC takes whole days: a fraction of a day counts as the next one."""
	return math.ceil(flt(days))


def exit_row(employee, employee_name, ip_number, relieved, request_type=None, reason_category=None):
	"""The row that tells ESIC someone has left: no days, no wages, the reason and the
	last working day. ESIC then drops them from the employer's list."""
	return {
		"employee": employee,
		"employee_name": employee_name,
		"ip_number": ip_number or "",
		"salary_slip": None,
		"no_of_days": 0,
		"total_wages": 0,
		"employee_contribution": 0,
		"employer_contribution": 0,
		"reason_code_for_zero": left_as(request_type, reason_category),
		"last_working_day": relieved,
	}


def _how_they_left(employee):
	return frappe.db.get_value(
		"Exit Request",
		{"employee": employee, "status": ("in", ("Approved", "Completed"))},
		["request_type", "reason_category"],
		order_by="creation desc",
	) or (None, None)


EXIT_REASONS = (LEFT, RETIRED, EXPIRED, RETRENCHED)
# How far back the returns made here are read for people they carried: a last day
# typed late is still told, and a contribution period is six months.
MONTHS_BACK = 6


def _tells_an_exit(row):
	"""A row of a return that says the insured person has left."""
	return bool(row.get("last_working_day") or row.get("reason_code_for_zero") in EXIT_REASONS)


def _returns_made(company, month_start, month_end):
	"""Rows of the returns made here for the months around this one (not this month's own)."""
	parent = frappe.qb.DocType("ESI Monthly Contribution")
	row = frappe.qb.DocType("ESI Monthly Row")
	return (
		frappe.qb.from_(row)
		.join(parent)
		.on(parent.name == row.parent)
		.select(
			row.employee,
			row.employee_name,
			row.ip_number,
			row.total_wages,
			row.reason_code_for_zero,
			row.last_working_day,
			parent.wage_month,
		)
		.where(
			(row.parenttype == "ESI Monthly Contribution")
			& (parent.company == company)
			& (parent.filing_status.isin(["Generated", "Filed"]))
			& (parent.wage_month >= add_months(month_start, -MONTHS_BACK))
			& ((parent.wage_month < month_start) | (parent.wage_month > month_end))
		)
		.orderby(parent.wage_month)
		.run(as_dict=True)
	)


def _exits_to_say(company, month_start, month_end, paid, mapping):
	"""Insured persons whose exit this return has to say, and what is to be said of
	those it does not.

	Someone paid in the month they left has wages on that month's row, so it cannot
	carry the last day: they are told the month after. They are found on last month's
	slips (ESI on them, or still covered then), and on the returns made here in the
	last six months, so a last day typed late is still told. Someone who left last
	month without a slip of it is found on the slips of the month before.

	Not told: someone on this month's return; an insured person (the IP number) still
	in service or paid this month under another Employee record (a transfer to a new
	Employee ID, someone taken on again), which is named in case the two are not one
	person; someone a return made here has told already, which is a return of the
	month they left in or a later one (an earlier one told an exit before they were
	taken on again).
	Held back, and named: an insured person with a Salary Slip still in draft under
	any of their Employee records, as ESIC drops them once told, and those wages are
	not on a return yet.
	Waiting, and named: someone who left in this very month and has no submitted
	slip of it. Days of the month may still be paid, and a return that told the exit
	would have ESIC drop them before those wages come. The next month's return tells
	it, with or without that slip. The insured person waits under every record.

	Returns ``(exit rows, notes)``; the notes are lists of labels: ``held``,
	``same_ip`` and ``no_slip``."""
	already = {row["employee"] for row in paid}
	paid_ips = {row["ip_number"]: row["employee"] for row in paid if row["ip_number"]}
	last_month, month_before = add_months(month_start, -1), add_months(month_start, -2)
	made = _returns_made(company, month_start, month_end)
	# the latest wage month whose return told an exit, by Employee and by IP number
	told, told_ips = {}, {}
	for r in made:
		if _tells_an_exit(r):
			month = getdate(r.wage_month)
			told[r.employee] = max(told.get(r.employee, month), month)
			if r.ip_number:
				told_ips[r.ip_number] = max(told_ips.get(r.ip_number, month), month)
	made_last_month = any(last_month <= getdate(r.wage_month) < month_start for r in made)

	# who may have left: on a slip of last month or of the one before it (``before``),
	# or carried with wages by a return made here
	candidates = {}

	def candidate(employee, employee_name):
		return candidates.setdefault(
			employee, frappe._dict(employee_name=employee_name, slips=[], before=[], carried=False)
		)

	for meta in frappe.get_all(
		"Salary Slip",
		filters={
			"company": company,
			"docstatus": 1,
			"start_date": ("between", [month_before, add_days(month_start, -1)]),
		},
		fields=["name", "employee", "employee_name", "start_date"],
		order_by="employee",
	):
		seen = candidate(meta.employee, meta.employee_name)
		(seen.slips if getdate(meta.start_date) >= last_month else seen.before).append(meta.name)
	for r in made:
		if flt(r.total_wages) and getdate(r.wage_month) < month_start:
			candidate(r.employee, r.employee_name).carried = True

	in_service, covered, exits, waiting = None, {}, {}, set()
	notes = frappe._dict(held=[], same_ip=[], no_slip=[])
	people = {
		row.name: row
		for row in frappe.get_all(
			"Employee",
			filters={"name": ("in", list(set(candidates) - already) or [""])},
			fields=["name", "esic_ip_number", "relieving_date"],
		)
	}
	for employee, seen in candidates.items():
		if employee in already:
			continue
		emp = people.get(employee) or {}
		if not emp.get("relieving_date") or getdate(emp.relieving_date) > month_end:
			continue
		ip, relieved = emp.get("esic_ip_number"), getdate(emp.relieving_date)
		said = max(filter(None, (told.get(employee), told_ips.get(ip))), default=None)
		if said and said >= get_first_day(relieved):
			continue
		# Their last slips: last month's. Someone who left last month without a slip of
		# it waited on that month's return, and is told now from the slips before it.
		slips, paid_in = seen.slips, last_month
		if not slips and last_month <= relieved < month_start:
			slips, paid_in = seen.before, month_before
		if not slips and not seen.carried:
			continue
		if slips:
			# every slip of the month: two part-month slips, a timesheet slip beside the salary
			figures = [_slip_esi(slip, mapping) for slip in slips_with_rows(slips)]
			if not any(f["employee"] or f["employer"] for f in figures):
				# no ESI that month: ESIC has them all the same when they were covered
				# earlier in the period, or a return made here carried their wages
				if not seen.carried:
					if paid_in not in covered:
						covered[paid_in] = covered_earlier_in_period(company, paid_in, mapping)
					if employee not in covered[paid_in]:
						continue
				# Without wages last month and gone by then: that month's own row told it.
				# Had a return been made here for that month, it would be among the told
				# above; it is not, so that return said "on leave" and the day came later.
				unpaid = not any(f["basic_da"] or f["gross"] for f in figures)
				if seen.slips and unpaid and relieved < month_start and not made_last_month:
					continue
		label = f"{employee} ({seen.employee_name})"
		if ip:
			other = paid_ips.get(ip)
			if not other:
				if in_service is None:
					in_service = _ips_in_service(company, month_end)
				other = min(in_service.get(ip, set()) - {employee}, default=None)
			if other:
				# said once, in the month after they left: one person under two records
				# needs no more, and two people under one IP number need it put right
				if seen.slips:
					notes.same_ip.append(f"{label}: IP {ip} is with {other}")
				continue
		# their own record whatever company it is of now, and the others of the IP number
		records = [employee, *(r for r in (_records_of_ip(company, ip) if ip else []) if r != employee)]
		if frappe.db.exists("Salary Slip", {"employee": ("in", records), "company": company, "docstatus": 0}):
			notes.held.append(label)
			continue
		# two Employee records of one insured person that have both left: one row, the later day
		key = ip or employee
		if relieved >= month_start and not frappe.db.exists(
			"Salary Slip",
			{
				"employee": ("in", records),
				"company": company,
				"docstatus": 1,
				"start_date": ("between", [month_start, month_end]),
			},
		):
			# what the month they left in pays is not known until a slip of it is submitted
			notes.no_slip.append(label)
			waiting.add(key)
			continue
		row = exit_row(employee, seen.employee_name, ip, relieved, *_how_they_left(employee))
		if key not in exits or exits[key]["last_working_day"] < relieved:
			exits[key] = row
	return [row for key, row in exits.items() if key not in waiting], notes


def _records_of_ip(company, ip_number):
	"""The company's Employee records that carry this IP number."""
	return frappe.get_all("Employee", filters={"company": company, "esic_ip_number": ip_number}, pluck="name")


def _ips_in_service(company, month_end):
	"""IP number -> the Employee records of the company in service at the month's end:
	joined by then, and not relieved by then. A record made in advance for someone who
	joins later (taken on again under the same IP number) is not in service yet, and
	one put out of use (Inactive: nothing can be paid under it) is not at all."""
	out = {}
	for emp in frappe.get_all(
		"Employee",
		filters={"company": company, "esic_ip_number": ("is", "set")},
		fields=["name", "esic_ip_number", "date_of_joining", "relieving_date", "status"],
	):
		if emp.status == "Inactive":
			continue
		joined = not emp.date_of_joining or getdate(emp.date_of_joining) <= month_end
		if joined and (not emp.relieving_date or getdate(emp.relieving_date) > month_end):
			out.setdefault(emp.esic_ip_number, set()).add(emp.name)
	return out


def ips_on_two_rows(rows):
	"""The IP numbers more than one row of a return carries, with their Employee
	records: two records of one insured person paid in one month."""
	by_ip = {}
	for row in rows:
		if row["ip_number"]:
			by_ip.setdefault(row["ip_number"], []).append(row["employee"])
	return [f"IP {ip}: {', '.join(employees)}" for ip, employees in by_ip.items() if len(employees) > 1]


def build_esi_rows(company, wage_month, settings=None, mapping=None):
	"""The month's ESI rows, one per insured person, from *submitted* Salary Slips.
	Shared by ``generate_esi_monthly`` (writes them into the filing), the ESI
	Contribution Register and the Compliance Calendar, so they cannot diverge.
	Returns ``(rows, exceptions, stats)``. Pure read: never writes.

	An employee is in the return when ESI was deducted on a slip of the month, when
	the slip carries the employer's share alone (wages within the exempt amount: no
	employee's share is due), or when they were covered earlier in the contribution
	period (then they are still covered: with no pay as a zero row, with pay but no
	deduction as a row the employer has to bear, and both are raised as points to
	check).
	"""
	if mapping is None:
		mapping = get_mapping_for_company(company)
	if settings is None:
		settings = esi_settings()
	slips = _get_eligible_salary_slips(company, wage_month)
	with read_once({slip.employee for slip in slips}):
		return _esi_rows(company, wage_month, slips, settings, mapping)


def _esi_rows(company, wage_month, slips, settings, mapping):
	employee_rate = flt(settings["esi_employee_rate_pct"]) / 100.0
	employer_rate = flt(settings["esi_employer_rate_pct"]) / 100.0
	month_start = get_first_day(getdate(wage_month))
	month_end = get_last_day(month_start)
	_label, _period_start, period_end = _esi_contribution_period(month_start)
	earlier = covered_earlier_in_period(company, month_start, mapping)

	by_employee = {}
	for slip in slips_with_rows(row.name for row in slips):
		figures = _slip_esi(slip, mapping)
		agg = by_employee.setdefault(
			slip.employee,
			{"employee": slip.employee, "employee_name": slip.employee_name, "salary_slip": slip.name}
			| dict.fromkeys(figures, 0),
		)
		for key, value in figures.items():
			# the monthly rate is not additive over two slips of one month
			agg[key] = max(agg[key], value) if key == "basic_da_rate" else agg[key] + value

	rows, exceptions, excluded = [], [], 0
	not_deducted, wrongly_deducted, unmatched, no_ip, employer_differs = [], [], [], [], []
	no_employer_share, left_out, exempt, exempt_deducted, employer_alone = [], [], [], [], []
	for employee, agg in by_employee.items():
		continues = employee in earlier
		if not agg["employee"] and not agg["employer"] and not continues:
			excluded += 1
			if 0 < agg["basic_da_rate"] <= _wage_ceiling(employee, settings):
				left_out.append(
					f"{employee} ({agg['employee_name']}): monthly wages {agg['basic_da_rate']:,.0f}"
				)
			continue
		ip_number, relieved = fact(employee, "esic_ip_number"), fact(employee, "relieving_date")
		label = f"{employee} ({agg['employee_name']})"
		if agg["employee"]:
			wages, matched = esi_wages(agg["employee"], agg, employee_rate)
			employee_share = agg["employee"]
			if not matched:
				unmatched.append(label)
			ceiling = _wage_ceiling(employee, settings)
			if agg["basic_da_rate"] > ceiling and not continues:
				wrongly_deducted.append(f"{label}: monthly wages {agg['basic_da_rate']:,.0f}")
			if employee_share_exempt(agg["basic_da_rate"]):
				exempt_deducted.append(f"{label}: {employee_share:,.0f}")
		else:
			# covered, and nothing deducted this month
			wages = agg["basic_da"] or agg["gross"]
			if agg["employer"]:
				base, matched = esi_wages(agg["employer"], agg, employer_rate)
				wages = base if matched else wages
			if employee_share_exempt(agg["basic_da_rate"]):
				employee_share = 0
				exempt.append(label)
			else:
				employee_share = round_up(wages * employee_rate)
				if wages:
					(not_deducted if continues else employer_alone).append(
						f"{label}: wages {wages:,.0f}, employee share {employee_share:,.0f}"
					)
		# what the portal charges on these wages; the slip's own row is bookkeeping
		employer_share = round_up(wages * employer_rate)
		until = employer_share_relieved_until(employee)
		if until and month_start < until:
			employer_share = 0
			no_employer_share.append(f"{label}: until {add_days(until, -1).strftime('%d %b %Y')}")
		if agg["employer"] and abs(agg["employer"] - employer_share) > 1:
			employer_differs.append(f"{label}: booked {agg['employer']:,.0f}, payable {employer_share:,.0f}")
		if not ip_number:
			no_ip.append(label)
		relieved = getdate(relieved) if relieved else None
		gone = bool(relieved and relieved <= month_end and not wages)
		rows.append(
			{
				"employee": employee,
				"employee_name": agg["employee_name"],
				"ip_number": ip_number or "",
				"salary_slip": agg["salary_slip"],
				"no_of_days": days_paid(agg["days"]),
				"total_wages": wages,
				"employee_contribution": employee_share,
				"employer_contribution": employer_share,
				"reason_code_for_zero": reason_for(
					wages, left_as(*_how_they_left(employee)) if gone else None
				),
				"last_working_day": relieved if gone else None,
			}
		)

	exits, said = _exits_to_say(company, month_start, month_end, rows, mapping)
	rows += exits

	from indian_hrms_compliance.overrides.statutory_dues import drafts_note

	drafts = drafts_note(company, month_start, month_end)
	if drafts:
		exceptions.insert(0, drafts)
	if said.held:
		exceptions.append(
			"- Left, but a Salary Slip of theirs is still a draft, so neither those wages nor the exit "
			"are on this return (ESIC drops an insured person once the exit is told). Submit the slip, "
			"or delete it if it is not to be paid, and make the return again: " + _name_list(said.held)
		)
	if said.no_slip:
		exceptions.append(
			"- Left in this month, with no Salary Slip of it yet: not told to ESIC on this return, as "
			"days of the month may still be paid and ESIC drops an insured person once the exit is "
			"told. If they are to be paid, submit the slip and make the return again. The exit is "
			"told on next month's return either way: " + _name_list(said.no_slip)
		)
	if said.same_ip:
		exceptions.append(
			"- Left, and not told: the IP number is in service or paid this month under another Employee "
			"record. For one person under two records that is right; for two people, one of the IP "
			"numbers is wrong: " + _name_list(said.same_ip)
		)
	if exits:
		exceptions.append(
			"- Left, and told to ESIC on this return (a row without days or wages, with the reason "
			"and the last working day; ESIC then drops them from the list): "
			+ _name_list(
				[
					f"{row['employee']} ({row['employee_name']}), {row['last_working_day'].strftime('%d %b %Y')}"
					for row in exits
				]
			)
		)
		no_ip += [f"{row['employee']} ({row['employee_name']})" for row in exits if not row["ip_number"]]
	twice = ips_on_two_rows(rows)
	if twice:
		exceptions.append(
			"- One IP number on two rows: the portal takes one row for an insured person. For one "
			"person under two Employee records, put the days and wages on one row before uploading; "
			"for two people, one of the IP numbers is wrong: " + _name_list(twice)
		)
	if not_deducted:
		exceptions.append(
			f"- Still covered until {period_end.strftime('%d %b %Y')} (ESI was deducted earlier in this "
			"contribution period) but nothing was deducted this month, so the employer bears both "
			"shares: " + _name_list(not_deducted)
		)
	if employer_alone:
		exceptions.append(
			"- The slip carries the employer's ESI share but no employee's share was deducted, and "
			"the wages are above the exempt amount, so the employer bears both shares. Check the "
			"structure's ESI formula: " + _name_list(employer_alone)
		)
	if exempt:
		exceptions.append(
			f"- Average daily wage within {ESI_EXEMPT_DAILY_WAGE}: no employee's share is due, the "
			"employer's share is (S.O. 6338(E) of 20 November 2026): " + _name_list(exempt)
		)
	if exempt_deducted:
		exceptions.append(
			f"- ESI deducted although the average daily wage is within {ESI_EXEMPT_DAILY_WAGE}, where "
			"no employee's share is due. Refund it: " + _name_list(exempt_deducted)
		)
	if left_out and rows:
		exceptions.append(
			"- No ESI deducted although the monthly wages are within the ceiling (21,000; 25,000 for a "
			"person with disability). Check coverage: " + _name_list(left_out)
		)
	if wrongly_deducted:
		exceptions.append(
			"- ESI deducted although the monthly wages are above the ceiling and the employee was not "
			"covered earlier in this contribution period. Check, and refund if it was a mistake: "
			+ _name_list(wrongly_deducted)
		)
	if unmatched:
		exceptions.append(
			"- The ESI deducted is not the employee rate on Basic + DA nor on the gross wages, so the "
			"wages shown are the deduction divided by the rate. Check the structure's ESI formula: "
			+ _name_list(unmatched)
		)
	if employer_differs:
		exceptions.append(
			"- The employer's share payroll booked differs from what is payable on the wages in the "
			"return: " + _name_list(employer_differs)
		)
	if no_employer_share:
		exceptions.append(
			"- Person with disability: no employer's share is payable for three years from the start "
			"of the contribution period they joined in (Central Rules 2026, rule 19(2)), so none is "
			"shown. The ESIC portal leaves it out only for an insured person registered there as a "
			"person with disability. Check: " + _name_list(no_employer_share)
		)
	if no_ip:
		exceptions.append(
			"- No ESIC IP number on the Employee, so the portal will reject the row: " + _name_list(no_ip)
		)

	rows.sort(key=lambda r: (r["ip_number"] or "", r["employee"]))
	return rows, exceptions, {"excluded_count": excluded}


def _name_list(names, limit=15):
	shown = "; ".join(names[:limit])
	return shown + (f"; and {len(names) - limit} more" if len(names) > limit else "")


# ---------------------------------------------------------------------------
# Excel file
# ---------------------------------------------------------------------------


# word for word the first row of ESIC's "Sample MC Excel Template"
ESIC_TEMPLATE_HEADINGS = (
	"IP Number \n(10 Digits)",
	"IP Name\n( Only alphabets and space )",
	"No of Days for which wages paid/payable during the month",
	"Total Monthly Wages",
	" Reason Code for Zero workings days(numeric only; provide 0 for all other reasons- Click on the link for reference)",
	" Last Working Day\n( Format DD/MM/YYYY  or DD-MM-YYYY)",
)


def _esic_fields(r) -> list:
	"""The six columns of one insured person, as text."""
	return [
		(r.get("ip_number") or "").strip(),
		# the portal takes letters and spaces only
		" ".join(re.sub(r"[^A-Za-z ]", " ", r.get("employee_name") or "").split()),
		str(int(r.get("no_of_days") or 0)),
		str(round(flt(r.get("total_wages")))),
		# the code alone, and 0 where there is nothing to say
		(r.get("reason_code_for_zero") or "0").split(" ")[0],
		r["last_working_day"].strftime("%d/%m/%Y") if r.get("last_working_day") else "",
	]


def _build_esi_xls(rows) -> bytes:
	"""ESIC's monthly contribution template, filled in: Excel 97-2003, every cell as text.
	The portal refuses .xlsx and CSV, which is why this is not made with openpyxl."""
	try:
		import xlwt
	except ImportError:
		frappe.throw(
			_("The Excel writer is not installed on the server. Run: {0}").format("bench setup requirements")
		)

	book = xlwt.Workbook(encoding="utf-8")
	sheet = book.add_sheet("Sheet1")
	text = xlwt.easyxf("alignment: wrap on, vertical top", num_format_str="@")
	for line, fields in enumerate([ESIC_TEMPLATE_HEADINGS, *map(_esic_fields, rows)]):
		for column, value in enumerate(fields):
			sheet.write(line, column, value, text)
	for column, width in enumerate((16, 34, 20, 16, 30, 22)):
		sheet.col(column).width = width * 256
	out = io.BytesIO()
	book.save(out)
	return out.getvalue()


def _attach_contribution_file(doc, content):
	filename = f"{doc.name}.xls"
	if doc.contribution_file:
		try:
			existing_file = frappe.db.get_value("File", {"file_url": doc.contribution_file}, "name")
			if existing_file:
				frappe.delete_doc("File", existing_file, ignore_permissions=True)
		except Exception:
			frappe.log_error(
				title=f"Old ESI file cleanup failed for {doc.name}",
				message=frappe.get_traceback(),
			)
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": filename,
			"content": content,
			"is_private": 1,
			"attached_to_doctype": doc.doctype,
			"attached_to_name": doc.name,
			"attached_to_field": "contribution_file",
		}
	).insert(ignore_permissions=True)
	doc.db_set("contribution_file", file_doc.file_url)
	return file_doc.file_url


# ---------------------------------------------------------------------------
# Whitelisted entry point
# ---------------------------------------------------------------------------


ESI_ROW_AMOUNTS = ("total_wages", "employee_contribution", "employer_contribution")


def _supplementary(doc, rows, exceptions):
	"""Rows of a supplementary return: the month as payroll shows it now, less what
	the filed returns of the month carried."""
	from indian_hrms_compliance.overrides.statutory_dues import less_filed

	filed = frappe.get_all(
		"ESI Monthly Contribution",
		filters={
			"company": doc.company,
			"wage_month": doc.wage_month,
			"filing_status": "Filed",
			"name": ("!=", doc.name),
		},
		pluck="name",
	)
	filed_rows = frappe.get_all(
		"ESI Monthly Row",
		filters={"parenttype": "ESI Monthly Contribution", "parent": ("in", filed or [""])},
		fields=[
			"employee",
			"ip_number",
			"no_of_days",
			"reason_code_for_zero",
			"last_working_day",
			*ESI_ROW_AMOUNTS,
		],
	)
	rest, already = less_filed(rows, filed_rows, ESI_ROW_AMOUNTS)
	days_filed = {}
	for r in filed_rows:
		days_filed[r.employee] = days_filed.get(r.employee, 0) + flt(r.no_of_days)
	for r in rest:
		if r["employee"] in already:
			# the days the filed returns carried are not said twice; those paid since are
			r["no_of_days"] = max(days_paid(flt(r["no_of_days"]) - days_filed[r["employee"]]), 0)
	exceptions.insert(0, f"- Supplementary return: it carries only what {', '.join(filed)} did not.")

	# Wages that came after a return told ESIC the insured person had left: a filed
	# return of this month, or one made here for a later month.
	month_start = get_first_day(getdate(doc.wage_month))
	month_end = get_last_day(month_start)
	told = [r for r in filed_rows if _tells_an_exit(r)]
	told += [
		r
		for r in _returns_made(doc.company, month_start, month_end)
		if getdate(r.wage_month) > month_end and _tells_an_exit(r)
	]
	gone = {r.employee for r in told}
	gone_ips = {r.ip_number for r in told if r.ip_number}
	paid_since = [
		f"{r['employee']} ({r['employee_name']})"
		for r in rest
		if flt(r["total_wages"]) and (r["employee"] in gone or r["ip_number"] in gone_ips)
	]
	if paid_since:
		exceptions.append(
			"- Wages of this month for someone a return has already told ESIC had left, and ESIC "
			"drops an insured person once told. If the portal does not take the row, take them on "
			"again there under the same IP number, upload these wages, and tell the exit again on "
			"the portal: " + _name_list(paid_since)
		)
	return rest


@frappe.whitelist()
def generate_esi_monthly(esi_monthly_name):
	"""Fill in the rows and totals, and attach ESIC's Excel file."""
	doc = frappe.get_doc("ESI Monthly Contribution", esi_monthly_name)
	doc.check_permission("write")
	if doc.filing_status == "Filed":
		frappe.throw(
			_(
				"ESI Monthly Contribution {0} is already filed. For wages added since, make a new one for the month: it carries only what this one did not."
			).format(doc.name)
		)
	if doc.filing_status == "Cancelled":
		frappe.throw(_("ESI Monthly Contribution {0} is Cancelled.").format(doc.name))

	mapping = get_mapping_for_company(doc.company)
	settings = esi_settings()

	# Reset rows.
	doc.set("rows", [])

	# Compute the rows straight from submitted slips (shared with the register).
	rows, exceptions, stats = build_esi_rows(doc.company, doc.wage_month, settings, mapping)
	excluded_count = stats["excluded_count"]
	if frappe.utils.cint(doc.get("supplementary")):
		rows = _supplementary(doc, rows, exceptions)

	for r in rows:
		doc.append("rows", r)

	# Totals.
	doc.total_ips = len(rows)
	doc.total_wages = sum(flt(r["total_wages"]) for r in rows)
	doc.total_employee_contribution = sum(flt(r["employee_contribution"]) for r in rows)
	doc.total_employer_contribution = sum(flt(r["employer_contribution"]) for r in rows)
	doc.total_contribution = doc.total_employee_contribution + doc.total_employer_contribution
	doc.members_excluded_count = excluded_count
	doc.filing_status = "Generated"
	doc.generated_on = now()

	if not rows and doc.get("supplementary"):
		exceptions.append("- Nothing more to file: payroll shows no more than the filed return carried.")
	elif not rows:
		exceptions.append("- No ESI was deducted on any submitted Salary Slip of this month.")
	if excluded_count and not doc.get("supplementary"):
		exceptions.append(
			f"- {excluded_count} employee(s) paid this month are not in ESI (nothing deducted)."
		)
	doc.exceptions = "\n".join(exceptions) if exceptions else ""

	save_step(doc)

	_attach_contribution_file(doc, _build_esi_xls(rows))

	return {
		"name": doc.name,
		"total_ips": doc.total_ips,
		"total_contribution": doc.total_contribution,
		"contribution_file": doc.contribution_file,
		"exceptions_count": len([e for e in exceptions if e]),
	}


@frappe.whitelist()
def mark_esi_filed(esi_monthly_name, challan_number=None):
	doc = frappe.get_doc("ESI Monthly Contribution", esi_monthly_name)
	doc.check_permission("write")
	if doc.filing_status != "Generated":
		frappe.throw(
			_("Only Generated ESI Monthly Contributions can be marked as Filed. Current status: {0}").format(
				doc.filing_status
			)
		)
	doc.filing_status = "Filed"
	doc.filed_on = nowdate()
	if challan_number:
		doc.challan_number = challan_number
	save_step(doc)
	return doc.name
