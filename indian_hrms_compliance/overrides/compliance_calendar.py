# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Compliance Calendar engine — Phase 6C.

Three responsibilities:

1. AUTO-POPULATE Compliance Filing rows for a Company x FY from active
   Compliance Return Definitions. Period_start / period_end / due_date
   are derived per frequency + due_offset_from anchor.

2. AUTO-LINK existing filing docs (PF ECR / ESI / 24Q / PT / LWF /
   Form 16 / POSH Annual Report) back to their Compliance Filing row
   whenever they save — via doc_event handlers wired in hooks.py. When a
   filing flips to Generated / Filed we update the Compliance Filing's
   linked_filing_*, filed_on, filing_status (Filed or Late Filed), and
   penalty fields.

3. UNIFIED REMINDER scheduler — daily — that walks every Pending /
   In Progress Compliance Filing and notifies the right people at the
   right cadence (Upcoming / Due Today / Overdue / Escalation). Each
   reminder is logged to Compliance Filing Reminder Log; HR Digest
   summarises per Company.

Also exposes `seed_compliance_return_definitions(company)` — wired as
a Company on_update doc_event — that creates the 6 federal default CRD
rows on first save.

All HR Settings reads go through _hr_setting() so the file is safe to
ship before its companion patches run.
"""

from collections import defaultdict
from datetime import date as date_cls

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_months,
	cint,
	flt,
	fmt_money,
	formatdate,
	get_first_day,
	get_last_day,
	getdate,
	now,
	today,
)
from indian_hrms_compliance.utils.jobs import on_its_own
from indian_hrms_compliance.utils.settings import hr_alerts_role
from indian_hrms_compliance.utils.settings import hr_setting as _hr_setting

# Maps Compliance Filing.return_type -> (filing doctype, period field
# name) on the underlying filing doctype. The period field is the
# canonical 'when was this filing for?' key used by
# _detect_existing_filing_for. Special values:
#   "fiscal_year"   -> Link Fiscal Year; we resolve year_start_date /
#                       year_end_date and match by fiscal_year name.
#   "fiscal_year+quarter" -> TDS Form 24Q quarterly: derive quarter
#                       string from the period.
#   "fiscal_year+halfyear" -> ESI Half Yearly: derive 'Apr-Sep' /
#                       'Oct-Mar' from period.
COMPANY_DOCUMENT = "Company Document"
# tax deducted, from salary or from vendors: the dates for March and for the last quarter differ
TDS_DEPOSITS = ("TDS Deposit", "TDS Deposit on Vendors")
TDS_STATEMENTS = ("TDS Form 24Q", "TDS Form 138", "TDS Statement on Vendors")

RETURN_TYPE_TO_FILING_DOCTYPE = {
	"PF ECR": ("PF ECR Filing", "wage_month"),
	"ESI Monthly": ("ESI Monthly Contribution", "wage_month"),
	"ESI Half-Yearly": ("ESI Half Yearly Return", "fiscal_year+halfyear"),
	"TDS Form 24Q": ("TDS Return Form 24Q", "fiscal_year+quarter"),
	"TDS Deposit": ("TDS Challan", "period_from"),
	"Professional Tax": ("Professional Tax Return", "period_start"),
	"LWF": ("LWF Return", "period_start"),
	"Form 16": ("Form 16", "fiscal_year"),
	# one report for each calendar year (POSH Act, s.21)
	"POSH Annual Report": ("POSH Annual Report", "calendar_year"),
}

# Reverse: filing doctype -> return_type. Used by the doc_event.
FILING_DOCTYPE_TO_RETURN_TYPE = {v[0]: k for k, v in RETURN_TYPE_TO_FILING_DOCTYPE.items()}

# Field on each filing doctype that holds the amount paid with it.
FILING_AMOUNT_FIELD = {
	"PF ECR Filing": "challan_amount",
	"ESI Monthly Contribution": "total_contribution",
	"TDS Challan": "tds_amount",
	"TDS Return Form 24Q": "total_tax_deducted",
	"Professional Tax Return": "total_pt_collected",
	"LWF Return": "total_contribution",
}

# Once a company's calendar is running, the daily job still creates a filing it
# missed (scheduler down, definition added late) if it fell due within these days.
BACKFILL_DAYS = 30
# How far back a filed payment is checked against payroll for a difference.
SUPPLEMENTARY_LOOKBACK_MONTHS = 12
# What the daily job writes on a payment it closes, and how it knows the row again.
NOTHING_DEDUCTED = "Nothing deducted for this in the period's payroll."
OPEN_STATUSES = ("Pending", "In Progress")
FILED_STATUSES = ("Filed", "Late Filed")


# ---------------------------------------------------------------------------
# Period generation helpers
# ---------------------------------------------------------------------------


def _months_between(start, end):
	"""Yield (month_start, month_end) for every month in [start, end]."""
	cur = get_first_day(start)
	end = getdate(end)
	while cur <= end:
		yield (cur, get_last_day(cur))
		cur = get_first_day(add_months(cur, 1))


def _quarters_for_fy(fy_start):
	"""TDS quarters by fiscal year (Apr-Mar) — Q1 Apr-Jun, Q2 Jul-Sep,
	Q3 Oct-Dec, Q4 Jan-Mar. Yields (label, start, end)."""
	fy_start = getdate(fy_start)
	fy_year = fy_start.year
	# fy_label e.g. "FY 2026-27"
	fy_label = f"FY {fy_year}-{str(fy_year + 1)[-2:]}"
	specs = [
		("Q1", date_cls(fy_year, 4, 1), date_cls(fy_year, 6, 30)),
		("Q2", date_cls(fy_year, 7, 1), date_cls(fy_year, 9, 30)),
		("Q3", date_cls(fy_year, 10, 1), date_cls(fy_year, 12, 31)),
		("Q4", date_cls(fy_year + 1, 1, 1), date_cls(fy_year + 1, 3, 31)),
	]
	for q, s, e in specs:
		yield (f"{q} {fy_label}", s, e)


def _half_years_for_fy(fy_start):
	"""ESI half-years: Apr-Sep (H1) and Oct-Mar (H2)."""
	fy_start = getdate(fy_start)
	fy_year = fy_start.year
	yield (
		f"Apr-Sep {fy_year}",
		date_cls(fy_year, 4, 1),
		date_cls(fy_year, 9, 30),
	)
	yield (
		f"Oct-Mar {fy_year}-{str(fy_year + 1)[-2:]}",
		date_cls(fy_year, 10, 1),
		date_cls(fy_year + 1, 3, 31),
	)


def _fy_window(fy_start):
	"""Returns (FY start, FY end, label) tuple for the FY anchored at fy_start."""
	fy_start = getdate(fy_start)
	fy_end = date_cls(fy_start.year + 1, 3, 31)
	label = f"FY {fy_start.year}-{str(fy_start.year + 1)[-2:]}"
	return (fy_start, fy_end, label)


def _due_date(period_start, period_end, definition):
	"""Apply due_offset_days from the configured anchor."""
	anchor = definition.due_offset_from or "Period End"
	if anchor == "Period End":
		base = getdate(period_end)
	elif anchor == "Period Start":
		base = getdate(period_start)
	elif anchor == "Fiscal Year End":
		# Indian FY ends 31 Mar of period_end's FY.
		pe = getdate(period_end)
		fy_year = pe.year if pe.month >= 4 else pe.year - 1
		base = date_cls(fy_year + 1, 3, 31)
	elif anchor == "Calendar Year End":
		base = date_cls(getdate(period_end).year, 12, 31)
	else:
		base = getdate(period_end)
	return add_days(base, int(definition.due_offset_days or 0))


def _tds_deposit_due_date(period_end):
	"""Tax deducted: by the 7th of the next month, 30 April for March."""
	pe = getdate(period_end)
	if pe.month == 3:
		return date_cls(pe.year, 4, 30)
	nxt = add_months(get_first_day(pe), 1)
	return date_cls(nxt.year, nxt.month, 7)


def _tds_statement_due_date(period_end):
	"""Quarterly TDS statement: 31 July, 31 October, 31 January and 31 May."""
	pe = getdate(period_end)
	if pe.month == 12:
		return date_cls(pe.year + 1, 1, 31)
	return {6: date_cls(pe.year, 7, 31), 9: date_cls(pe.year, 10, 31), 3: date_cls(pe.year, 5, 31)}.get(pe.month)


def _half_year_due_date(period_end):
	"""ESI Half-Yearly statutory dues: 11 Nov (Apr-Sep) / 11 May (Oct-Mar).
	Overrides the generic offset for accuracy."""
	pe = getdate(period_end)
	if pe.month == 9:  # Apr-Sep
		return date_cls(pe.year, 11, 11)
	# Oct-Mar half closes 31 Mar -> due 11 May (same calendar year as period_end).
	return date_cls(pe.year, 5, 11)


# ---------------------------------------------------------------------------
# Auto-populate
# ---------------------------------------------------------------------------


def _spec_for_definition(definition, fy_start_date):
	"""Yield (period_label, period_start, period_end, due_date) for a given
	definition over the supplied FY window. fy_start_date is the FY's
	April 1.

	If the definition carries an explicit Cadence Schedule (and it's enabled),
	that wins: each active row resolves to exact dates for this FY via the pure
	`utils.cadence` engine. Otherwise we fall back to the classic frequency +
	due_offset derivation, so every pre-existing definition behaves unchanged.
	"""
	fy_start_d = getdate(fy_start_date)
	fy_end_d = date_cls(fy_start_d.year + 1, 3, 31)

	schedule = getattr(definition, "cadence_schedule", None)
	if getattr(definition, "use_cadence_schedule", 0) and schedule:
		from indian_hrms_compliance.utils import cadence as _cadence

		fy_suffix = _cadence.fy_label(fy_start_d.year)
		for occ in _cadence.resolve_schedule(schedule, fy_start_d.year):
			# Labour Welfare Fund runs on the calendar year, not the fiscal year.
			suffix = occ["period_end"].year if definition.return_type == "LWF" else fy_suffix
			yield (
				f"{occ['label']} {suffix}",
				occ["period_start"],
				occ["period_end"],
				occ["due_date"],
			)
		return

	frequency = (definition.frequency or "").strip()

	if frequency == "Monthly":
		for (ms, me) in _months_between(fy_start_d, fy_end_d):
			label = ms.strftime("%b %Y")
			if definition.return_type in TDS_DEPOSITS:
				due = _tds_deposit_due_date(me)
			else:
				due = _due_date(ms, me, definition)
			yield (label, ms, me, due)

	elif frequency == "Quarterly":
		for label, qs, qe in _quarters_for_fy(fy_start_d):
			due = None
			if definition.return_type in TDS_STATEMENTS:
				due = _tds_statement_due_date(qe)
			yield (label, qs, qe, due or _due_date(qs, qe, definition))

	elif frequency == "Half-yearly":
		for label, hs, he in _half_years_for_fy(fy_start_d):
			# ESI override
			if definition.return_type == "ESI Half-Yearly":
				due = _half_year_due_date(he)
			else:
				due = _due_date(hs, he, definition)
			yield (label, hs, he, due)

	elif frequency == "Annual":
		if definition.due_offset_from == "Calendar Year End":
			# a return counted from the end of the calendar year reports that year:
			# January to December of the year this fiscal year begins in
			s, e = date_cls(fy_start_d.year, 1, 1), date_cls(fy_start_d.year, 12, 31)
			label = str(fy_start_d.year)
		else:
			s, e, label = _fy_window(fy_start_d)
		yield (label, s, e, _due_date(s, e, definition))

	elif frequency == "One-time":
		# One-time: spawn a single row with the FY as the period.
		s, e, label = _fy_window(fy_start_d)
		yield (label, s, e, _due_date(s, e, definition))


def _get_fy_start_for(from_date):
	"""Returns the April 1 of the FY containing from_date."""
	d = getdate(from_date)
	year = d.year if d.month >= 4 else d.year - 1
	return date_cls(year, 4, 1)


def first_open_period(definition):
	"""The first day of the earliest period whose due date has not passed."""
	td = getdate(today())
	starts = [
		period_start
		for fy_start in (_get_fy_start_for(add_months(td, -12)), _get_fy_start_for(td))
		for _label, period_start, _period_end, due in _spec_for_definition(definition, fy_start)
		if getdate(due) >= td
	]
	return min(starts) if starts else td


def _existing_compliance_filing_name(company, return_type, state, period_start, period_end):
	filters = {
		"company": company,
		"return_type": return_type,
		"period_start": period_start,
		"period_end": period_end,
		"supplementary": 0,
	}
	if state:
		filters["state"] = state
	return frappe.db.exists("Compliance Filing", filters)


def _detect_existing_filing_for(return_type, company, state, period_start, period_end):
	"""Find a pre-existing underlying filing doc (PF ECR / ESI / ...) that
	covers this exact period. Returns (doctype, name) or (None, None)."""
	spec = RETURN_TYPE_TO_FILING_DOCTYPE.get(return_type)
	if not spec:
		return (None, None)
	dt, period_field = spec

	if not frappe.db.exists("DocType", dt):
		return (None, None)

	# Resolve FY (used by fiscal_year-keyed filings).
	def _resolve_fy_name():
		return frappe.db.get_value(
			"Fiscal Year",
			{"year_start_date": ("<=", period_start), "year_end_date": (">=", period_end)},
			"name",
		)

	if period_field == "fiscal_year":
		fy_meta = _resolve_fy_name()
		if not fy_meta:
			return (None, None)
		hits = frappe.get_all(
			dt,
			filters={"company": company, "fiscal_year": fy_meta},
			fields=["name", "docstatus"],
			limit=1,
		)
	elif period_field == "calendar_year":
		hits = frappe.get_all(
			dt,
			filters={"company": company, "calendar_year": str(getdate(period_end).year)},
			fields=["name", "docstatus"],
			limit=1,
		)
	elif period_field == "fiscal_year+quarter":
		fy_meta = _resolve_fy_name()
		if not fy_meta:
			return (None, None)
		# Derive quarter from period_start month: Apr=Q1 Jul=Q2 Oct=Q3 Jan=Q4
		ps = getdate(period_start)
		q_map = {4: "Q1", 7: "Q2", 10: "Q3", 1: "Q4"}
		q = q_map.get(ps.month)
		if not q:
			return (None, None)
		hits = frappe.get_all(
			dt,
			filters={"company": company, "fiscal_year": fy_meta, "quarter": q},
			fields=["name", "docstatus"],
			limit=1,
		)
	elif period_field == "fiscal_year+halfyear":
		fy_meta = _resolve_fy_name()
		if not fy_meta:
			return (None, None)
		ps = getdate(period_start)
		hy = "Apr-Sep" if ps.month == 4 else ("Oct-Mar" if ps.month == 10 else None)
		if not hy:
			return (None, None)
		hits = frappe.get_all(
			dt,
			filters={"company": company, "fiscal_year": fy_meta, "period": hy},
			fields=["name", "docstatus"],
			limit=1,
		)
	else:
		# Try matching by period_start (most filings store first-of-month or
		# first-of-period). PF ECR uses wage_month which is the first day of
		# the wage month -> matches period_start.
		filters = {"company": company, period_field: period_start}
		if dt == "TDS Challan":
			filters[period_field] = ("between", [period_start, period_end])
		if state and frappe.get_meta(dt).get_field("state"):
			filters["state"] = state
		if frappe.get_meta(dt).get_field("supplementary"):
			filters["supplementary"] = 0
		hits = frappe.get_all(
			dt, filters=filters, fields=["name", "docstatus"], order_by="creation asc", limit=1
		)
	if hits:
		return (dt, hits[0].name)
	return (None, None)


def _status_in_calendar(dt, doc):
	"""The calendar's word for the status a return, a challan or a report has itself."""
	if dt == "TDS Challan":
		return "Filed" if doc.get("status") == "Deposited" else "In Progress"
	# The POSH report is never submitted: its own status says when it has reached
	# the District Officer.
	if dt == "POSH Annual Report":
		return "Filed" if doc.get("status") == "Filed with District Officer" else "In Progress"
	if dt == "Form 16":
		return "Filed" if doc.get("issue_status") == "Issued" else "In Progress"
	return {"Filed": "Filed", "Cancelled": "Pending"}.get(doc.get("filing_status"), "In Progress")


def _state_of(dt, name):
	"""(status in the calendar, day it was filed) of the document a row is done by."""
	if dt == "Form 16":
		return _state_of_form_16s(*frappe.db.get_value(dt, name, ["company", "fiscal_year"]))
	status, filed_on = {
		"TDS Challan": ("status", "challan_date"),
		"POSH Annual Report": ("status", "filed_with_district_officer_on"),
	}.get(dt, ("filing_status", "filed_on"))
	doc = frappe.db.get_value(dt, name, [status, filed_on], as_dict=True) or {}
	return _status_in_calendar(dt, doc), doc.get(filed_on)


def _state_of_form_16s(company, fiscal_year):
	"""One row stands for the Form 16 of everybody. It is done when each person tax was
	deducted from in the year has theirs, all of them issued: on the day the last one was."""
	from indian_hrms_compliance.overrides.statutory_dues import tax_components

	forms = frappe.get_all(
		"Form 16",
		filters={"company": company, "fiscal_year": fiscal_year},
		fields=["employee", "issue_status", "issued_on"],
	)
	if not forms or any(_status_in_calendar("Form 16", form) != "Filed" for form in forms):
		return "In Progress", None
	year = frappe.db.get_value("Fiscal Year", fiscal_year, ["year_start_date", "year_end_date"])
	slip, row = frappe.qb.DocType("Salary Slip"), frappe.qb.DocType("Salary Detail")
	taxed = (
		frappe.qb.from_(slip)
		.join(row)
		.on((row.parent == slip.name) & (row.parenttype == "Salary Slip"))
		.select(slip.employee)
		.distinct()
		.where(
			(slip.company == company)
			& (slip.docstatus == 1)
			& (slip.start_date[year[0] : year[1]])
			& (row.amount > 0)
			& row.salary_component.isin(list(tax_components(company)) or [""])
		)
	).run(pluck=True)
	if set(taxed) - {form.employee for form in forms}:
		return "In Progress", None
	return "Filed", max((getdate(form.issued_on) for form in forms if form.issued_on), default=None)


@frappe.whitelist()
def populate_compliance_filings_for_period(company, from_date, to_date, due_on_or_after=None, kinds=None):
	"""HR's button for ``fill_calendar``, in the companies they look after."""
	from indian_hrms_compliance.api.governance import _assert_company_in_scope

	frappe.has_permission("Compliance Filing", "create", throw=True)
	_assert_company_in_scope(company)
	return fill_calendar(company, from_date, to_date, due_on_or_after, kinds)


def fill_calendar(company, from_date, to_date, due_on_or_after=None, kinds=None):
	"""Generate Compliance Filing rows for every Compliance Return Definition
	belonging to `company` that's active in [from_date, to_date].

	Idempotent: skips periods that already have a row. Returns counts.
	``due_on_or_after`` leaves out periods that fell due before that date; ``kinds`` takes
	these Compliance Types only. Who looks after a row is worked out by compliance_owner."""
	from_d = getdate(from_date)
	to_d = getdate(to_date)
	if to_d < from_d:
		frappe.throw(_("to_date must be >= from_date."))

	created = []
	skipped_existing = 0

	# Build list of FY starts that overlap [from_d, to_d]; usually 1 or 2.
	fy_starts = {_get_fy_start_for(to_d)}
	cursor = from_d
	while cursor <= to_d:
		fy_starts.add(_get_fy_start_for(cursor))
		cursor = add_months(cursor, 1)

	definitions = frappe.get_all(
		"Compliance Return Definition",
		filters={
			"company": company,
			"applicable": 1,
			**({"return_type": ("in", list(frappe.parse_json(kinds)))} if kinds else {}),
		},
		fields=[
			"name",
			"company",
			"return_type",
			"state",
			"frequency",
			"due_offset_days",
			"due_offset_from",
			"use_cadence_schedule",
			"linked_filing_doctype",
			"effective_from",
			"effective_to",
		],
	)

	for d in definitions:
		# Effective_from / effective_to bounds.
		ef = getdate(d.effective_from) if d.effective_from else None
		et = getdate(d.effective_to) if d.effective_to else None

		# Child rows aren't returned by get_all — fetch the explicit schedule
		# (if any) so _spec_for_definition can resolve exact dates.
		d.cadence_schedule = (
			frappe.get_all(
				"Cadence Schedule",
				filters={"parent": d.name, "parenttype": "Compliance Return Definition"},
				fields=[
					"occurrence_label",
					"active",
					"period_start_month",
					"period_start_year_index",
					"period_end_month",
					"period_end_year_index",
					"due_month",
					"due_day",
					"due_year_index",
				],
				order_by="idx asc",
			)
			if d.get("use_cadence_schedule")
			else []
		)

		for fy_start in sorted(fy_starts):
			for label, ps, pe, due in _spec_for_definition(d, fy_start):
				# Clip to (from_d, to_d) window: include if period overlaps.
				if pe < from_d or ps > to_d:
					continue
				if ef and pe < ef:
					continue
				if et and ps > et:
					continue
				if due_on_or_after and getdate(due) < getdate(due_on_or_after):
					continue
				if d.state:
					# Two states can share a period; the label is part of the name.
					label = f"{label} {d.state}"

				existing_cf = _existing_compliance_filing_name(
					d.company, d.return_type, d.state, ps, pe
				)
				if existing_cf:
					skipped_existing += 1
					# Refresh linked filing if missing.
					_maybe_relink(existing_cf, d, ps, pe)
					continue

				# Create.
				dt, dname = _detect_existing_filing_for(d.return_type, d.company, d.state, ps, pe)
				try:
					cf = frappe.get_doc(
						{
							"doctype": "Compliance Filing",
							"company": d.company,
							"return_type": d.return_type,
							"state": d.state or None,
							"period_label": label,
							"period_start": ps,
							"period_end": pe,
							"due_date": due,
							"filing_status": "Pending",
						}
					).insert(ignore_permissions=True)
					created.append(cf.name)
					if dt:
						_follow(cf, dt, dname)
						cf.save(ignore_permissions=True)
				except frappe.DuplicateEntryError:
					skipped_existing += 1
				except Exception:
					frappe.log_error(
						title=f"Compliance Filing create failed: {d.return_type}/{label}",
						message=frappe.get_traceback(),
					)

	return {
		"created_count": len(created),
		"skipped_existing": skipped_existing,
		"created": created[:50],
	}


def _maybe_relink(compliance_filing_name, definition, period_start, period_end):
	"""An open row nothing is linked to: link the return made for it meanwhile."""
	row = frappe.db.get_value(
		"Compliance Filing", compliance_filing_name, ["linked_filing_name", "filing_status"], as_dict=True
	)
	if not row or row.linked_filing_name or row.filing_status not in OPEN_STATUSES:
		return
	dt, dname = _detect_existing_filing_for(
		definition.return_type, definition.company, definition.state, period_start, period_end
	)
	if dt and dname:
		cf = frappe.get_doc("Compliance Filing", compliance_filing_name)
		_follow(cf, dt, dname)
		cf.save(ignore_permissions=True)


@frappe.whitelist()
def auto_populate_current_year(company):
	"""Auto-populate Compliance Filings for the current FY (April -> March)."""
	td = getdate(today())
	fy_start = _get_fy_start_for(td)
	fy_end = date_cls(fy_start.year + 1, 3, 31)
	return populate_compliance_filings_for_period(company, fy_start, fy_end)


# ---------------------------------------------------------------------------
# Auto-link on save (doc_event for each filing doctype)
# ---------------------------------------------------------------------------


def auto_link_filing_on_save(doc, method=None):
	"""doc_event: when a filing doctype saves, find its Compliance Filing
	row (Company x Return Type x matching period) and back-link.

	HR Settings-gated by auto_link_filings_to_calendar (default on)."""
	if not int(_hr_setting("auto_link_filings_to_calendar", 1) or 0):
		return

	return_type = FILING_DOCTYPE_TO_RETURN_TYPE.get(doc.doctype)
	if not return_type:
		return

	# Resolve the matching period.
	period_start = None
	period_end = None

	if doc.doctype == "PF ECR Filing":
		# wage_month is first-of-month.
		if not doc.wage_month:
			return
		period_start = get_first_day(doc.wage_month)
		period_end = get_last_day(period_start)
	elif doc.doctype == "ESI Monthly Contribution":
		# wage_month is first-of-month (matches PF ECR convention).
		field = doc.get("wage_month") or doc.get("period_start")
		if not field:
			return
		period_start = get_first_day(field)
		period_end = get_last_day(period_start)
	elif doc.doctype == "TDS Challan":
		if not doc.get("period_from"):
			return
		period_start = get_first_day(doc.period_from)
		period_end = get_last_day(period_start)
	elif doc.doctype == "TDS Return Form 24Q":
		# fiscal_year + quarter -> derive period_start / period_end.
		fy = doc.get("fiscal_year")
		q = doc.get("quarter")
		if not (fy and q):
			return
		fy_row = frappe.db.get_value(
			"Fiscal Year", fy, ["year_start_date", "year_end_date"], as_dict=True
		)
		if not fy_row:
			return
		fy_year = fy_row.year_start_date.year
		q_map = {
			"Q1": (date_cls(fy_year, 4, 1), date_cls(fy_year, 6, 30)),
			"Q2": (date_cls(fy_year, 7, 1), date_cls(fy_year, 9, 30)),
			"Q3": (date_cls(fy_year, 10, 1), date_cls(fy_year, 12, 31)),
			"Q4": (date_cls(fy_year + 1, 1, 1), date_cls(fy_year + 1, 3, 31)),
		}
		if q not in q_map:
			return
		period_start, period_end = q_map[q]
	elif doc.doctype == "ESI Half Yearly Return":
		fy = doc.get("fiscal_year")
		period = doc.get("period")
		if not (fy and period):
			return
		fy_row = frappe.db.get_value(
			"Fiscal Year", fy, ["year_start_date", "year_end_date"], as_dict=True
		)
		if not fy_row:
			return
		fy_year = fy_row.year_start_date.year
		if period == "Apr-Sep":
			period_start = date_cls(fy_year, 4, 1)
			period_end = date_cls(fy_year, 9, 30)
		else:  # Oct-Mar
			period_start = date_cls(fy_year, 10, 1)
			period_end = date_cls(fy_year + 1, 3, 31)
	elif doc.doctype in ("Professional Tax Return", "LWF Return"):
		if not (doc.get("period_start") and doc.get("period_end")):
			return
		period_start = getdate(doc.period_start)
		period_end = getdate(doc.period_end)
	elif doc.doctype == "Form 16":
		# fiscal_year -> resolve to start/end.
		fy = doc.get("fiscal_year")
		if not fy:
			return
		fy_row = frappe.db.get_value(
			"Fiscal Year", fy, ["year_start_date", "year_end_date"], as_dict=True
		)
		if not fy_row:
			return
		period_start = fy_row.year_start_date
		period_end = fy_row.year_end_date
	elif doc.doctype == "POSH Annual Report":
		year = cint(doc.get("calendar_year"))
		if not year:
			return
		period_start, period_end = date_cls(year, 1, 1), date_cls(year, 12, 31)

	if not (period_start and period_end):
		return

	state = doc.get("state") if frappe.get_meta(doc.doctype).get_field("state") else None

	# Find matching Compliance Filing.
	filters = {
		"company": doc.company,
		"return_type": return_type,
		"period_start": period_start,
		"period_end": period_end,
	}
	if state:
		filters["state"] = state

	cf_name = _calendar_row_for(doc, filters)
	if not cf_name:
		# Try a looser match — period contains period_start (helpful when the
		# CF was generated with slightly different period_end like '30' vs
		# '31' due to month length quirks).
		looser = {"company": doc.company, "return_type": return_type, "period_start": period_start}
		if state:
			looser["state"] = state
		cf_name = _calendar_row_for(doc, looser)

	if not cf_name:
		return

	before = doc.get_doc_before_save()
	reopened = bool(
		before
		and _status_in_calendar(doc.doctype, before) == "Filed"
		and _status_in_calendar(doc.doctype, doc) != "Filed"
	)
	cf = frappe.get_doc("Compliance Filing", cf_name)
	_follow(cf, doc.doctype, doc.name, reopened)
	try:
		cf.save(ignore_permissions=True)
	except Exception:
		frappe.log_error(
			title=f"auto_link_filing_on_save failed for {doc.doctype}/{doc.name}",
			message=frappe.get_traceback(),
		)


def _follow(cf, doctype, name, reopened=False):
	"""Bring a calendar row in line with the document it is done by: its status, the day, the
	amount, and what being late costs. A row that is filed stays so while another return of the
	period is prepared, unless a document it was filed by was ``reopened``: the linked one, or
	any Form 16, as the row is that of all."""
	status, filed_on = _state_of(doctype, name)
	filed_before = cf.filing_status in FILED_STATUSES
	filed_by_it = doctype == "Form 16" or cf.linked_filing_name == name
	if filed_before and status != "Filed" and not (reopened and filed_by_it):
		if not cf.linked_filing_name:
			cf.update({"linked_filing_doctype": doctype, "linked_filing_name": name})
		elif reopened and doctype == "TDS Challan" and not cf.get("supplementary"):
			# one of the challans of the month is not deposited after all
			cf.amount_filed = _tds_deposited(cf)
		return
	cf.update({"linked_filing_doctype": doctype, "linked_filing_name": name})

	field = FILING_AMOUNT_FIELD.get(doctype)
	amount = flt(frappe.db.get_value(doctype, name, field)) if field else 0
	if cf.filing_status == "Not Applicable" and amount:
		# closed because payroll showed nothing to pay, yet here is a payment for it
		cf.filing_status = "Pending"
	# Don't clobber Waived / Not Applicable.
	if cf.filing_status in ("Waived", "Not Applicable"):
		return
	if doctype == "TDS Challan" and not cf.get("supplementary"):
		# a month can be deposited in more than one challan
		amount = _tds_deposited(cf)
	if amount:
		cf.amount_filed = amount  # first: what being late costs is worked out on it

	on_time = {"days_late": 0, "penalty_amount": 0, "penalty_basis": ""}
	if status != "Filed":
		cf.filing_status = status
		if filed_before:
			cf.update({"filed_on": None, **on_time})
		return
	if filed_on:
		cf.filed_on = filed_on
	if cf.filed_on and cf.due_date and getdate(cf.filed_on) > getdate(cf.due_date):
		cf.filing_status = "Late Filed"
		cf.days_late = (getdate(cf.filed_on) - getdate(cf.due_date)).days
		cf.penalty_amount, cf.penalty_basis = _compute_penalty(cf)
	else:
		cf.update({"filing_status": "Filed", **on_time})


def _calendar_row_for(doc, filters):
	"""The calendar row a filing document belongs to. One already linked keeps its
	row. A supplementary return, or a further challan once the period's own row is
	filed, goes to the open supplementary row; anything else to the period's row."""
	rows = frappe.get_all(
		"Compliance Filing",
		filters=filters,
		fields=["name", "supplementary", "filing_status", "linked_filing_name"],
		order_by="supplementary asc, creation asc",
	)
	for row in rows:
		if row.linked_filing_name == doc.name:
			return row.name
	main = next((r for r in rows if not r.supplementary), None)
	open_supplementary = next(
		(
			r
			for r in rows
			if r.supplementary and r.filing_status in OPEN_STATUSES and not r.linked_filing_name
		),
		None,
	)
	if doc.get("supplementary"):
		return open_supplementary.name if open_supplementary else None
	if (
		open_supplementary
		and main
		and main.filing_status in FILED_STATUSES
		and main.linked_filing_name
		and main.linked_filing_name != doc.name
	):
		return open_supplementary.name
	return main.name if main else None


def _tds_deposited(cf):
	"""Tax deposited for a calendar row's month, over all its challans (those a
	supplementary row carries are left to that row)."""
	elsewhere = frappe.get_all(
		"Compliance Filing",
		filters={
			"company": cf.company,
			"return_type": cf.return_type,
			"period_start": cf.period_start,
			"linked_filing_doctype": "TDS Challan",
			"name": ("!=", cf.name),
		},
		pluck="linked_filing_name",
	)
	challans = frappe.get_all(
		"TDS Challan",
		filters={
			"company": cf.company,
			"period_from": ("between", [cf.period_start, cf.period_end]),
			"status": "Deposited",
			"name": ("not in", elsewhere or [""]),
		},
		pluck="tds_amount",
	)
	return sum(flt(a) for a in challans)


def _period_filters(row, **extra):
	filters = {
		"company": row.company,
		"return_type": row.return_type,
		"period_start": row.period_start,
		"period_end": row.period_end,
		**extra,
	}
	if row.get("state"):
		filters["state"] = row.state
	return filters


def raise_supplementary_dues(td=None):
	"""Payroll that changes after a payment was filed leaves the period short: a
	late joiner's slip, a slip amended upwards. The difference goes on the calendar
	as a row of its own, due on the original date, so it gets paid and the interest
	and damages it is running up show."""
	from indian_hrms_compliance.overrides import statutory_dues

	td = getdate(td or today())
	rows = frappe.get_all(
		"Compliance Filing",
		filters={
			"filing_status": ("in", FILED_STATUSES),
			"return_type": ("in", statutory_dues.PAYMENT_RETURN_TYPES),
			"supplementary": 0,
			"amount_filed": (">", 0),
			"filed_on": ("is", "set"),
			"period_end": (">=", add_months(td, -SUPPLEMENTARY_LOOKBACK_MONTHS)),
		},
		fields=[
			"name",
			"company",
			"return_type",
			"state",
			"period_label",
			"period_start",
			"period_end",
			"due_date",
			"filed_on",
			"amount_filed",
			"responsible_person",
			"named_by_hand",
		],
	)
	for row in rows:
		try:
			# cheap test first: a slip of the period touched after the filing
			late_slips = frappe.db.count(
				"Salary Slip",
				{
					"company": row.company,
					"docstatus": 1,
					"start_date": ("between", [row.period_start, row.period_end]),
					"modified": (">", f"{row.filed_on} 23:59:59"),
				},
			)
			if not late_slips:
				continue
			siblings = frappe.get_all(
				"Compliance Filing",
				filters=_period_filters(row, supplementary=1),
				fields=["name", "filing_status", "amount_filed"],
			)
			if any(s.filing_status in OPEN_STATUSES for s in siblings):
				continue  # the open one is kept current by refresh_statutory_dues
			due, has_payroll = statutory_dues.payroll_dues(
				row.return_type, row.company, row.period_start, row.period_end, row.state
			)
			if due is None or not has_payroll:
				continue
			paid = flt(row.amount_filed) + sum(
				flt(s.amount_filed) for s in siblings if s.filing_status in FILED_STATUSES
			)
			shortfall = flt(flt(due) - paid, 2)
			if shortfall >= 1:
				_raise_supplementary(row, shortfall, len(siblings))
		except Exception:
			frappe.log_error(
				title=f"Supplementary dues could not be checked for {row.name}",
				message=frappe.get_traceback(),
			)


def reopen_closed_for_nothing(td=None):
	"""A payment the daily job closed, as the period's payroll showed nothing to pay,
	comes back when a slip submitted since shows one. One closed by hand stays closed."""
	from indian_hrms_compliance.overrides import statutory_dues

	td = getdate(td or today())
	rows = frappe.get_all(
		"Compliance Filing",
		filters={
			"filing_status": "Not Applicable",
			"return_type": ("in", statutory_dues.PAYMENT_RETURN_TYPES),
			"supplementary": 0,
			"notes": ("like", f"%{NOTHING_DEDUCTED}%"),
			"period_end": (">=", add_months(td, -SUPPLEMENTARY_LOOKBACK_MONTHS)),
		},
		fields=["name", "company", "return_type", "state", "period_start", "period_end", "notes"],
	)
	for row in rows:
		try:
			due, _has_payroll = statutory_dues.payroll_dues(
				row.return_type, row.company, row.period_start, row.period_end, row.state
			)
			if flt(due) >= 1:
				# the amount and what the delay has cost are put on it with the open rows
				frappe.db.set_value(
					"Compliance Filing",
					row.name,
					{"filing_status": "Pending", "notes": row.notes.replace(NOTHING_DEDUCTED, "").strip()},
					update_modified=False,
				)
		except Exception:
			frappe.log_error(
				title=f"Statutory dues could not be checked again for {row.name}",
				message=frappe.get_traceback(),
			)


def _raise_supplementary(row, shortfall, earlier):
	label = f"{row.period_label} (supplementary{f' {earlier + 1}' if earlier else ''})"
	frappe.get_doc(
		{
			"doctype": "Compliance Filing",
			"company": row.company,
			"return_type": row.return_type,
			"state": row.state,
			"period_label": label,
			"period_start": row.period_start,
			"period_end": row.period_end,
			"due_date": row.due_date,
			"filing_status": "Pending",
			"supplementary": 1,
			"amount_filed": shortfall,
			# otherwise whoever looks after the kind now
			"responsible_person": row.responsible_person if row.named_by_hand else None,
			"notes": (
				f"Payroll for this period now shows more than was filed in {row.name} on "
				f"{formatdate(row.filed_on)}: salary slips were submitted or changed after that. "
				"This row is the difference still to be paid, with a supplementary return."
			),
		}
	).insert(ignore_permissions=True)
	# a supplementary return made before this row existed
	doctype = (RETURN_TYPE_TO_FILING_DOCTYPE.get(row.return_type) or (None,))[0]
	if doctype and frappe.get_meta(doctype).get_field("supplementary"):
		for name in frappe.get_all(
			doctype,
			filters={
				"company": row.company,
				"wage_month": row.period_start,
				"supplementary": 1,
				"filing_status": ("!=", "Cancelled"),
			},
			pluck="name",
		):
			if not frappe.db.exists(
				"Compliance Filing", {"linked_filing_doctype": doctype, "linked_filing_name": name}
			):
				auto_link_filing_on_save(frappe.get_doc(doctype, name))


def _filed_for_period(row):
	"""What the other rows of the same period have already paid."""
	return sum(
		flt(a)
		for a in frappe.get_all(
			"Compliance Filing",
			filters=_period_filters(row, filing_status=("in", FILED_STATUSES), name=("!=", row.name)),
			pluck="amount_filed",
		)
	)


# ---------------------------------------------------------------------------
# Penalty computation
# ---------------------------------------------------------------------------


def _compute_penalty(compliance_filing, definition=None, as_on=None):
	"""Returns (amount, basis_description): what being late costs.

	PF, ESI and TDS follow the statute (``statutory_dues.late_cost``): interest,
	damages and late fee on the amount, from the due date to the day it was paid,
	or to ``as_on`` while it is still unpaid. The others use the yearly rate and the
	fee for each day on the Compliance Return Definition.
	"""
	from indian_hrms_compliance.overrides import statutory_dues

	cf = compliance_filing
	if not cf.due_date or cf.get("linked_filing_doctype") == COMPANY_DOCUMENT:
		return (0, "")
	paid_on = cf.filed_on or as_on or add_days(cf.due_date, int(cf.days_late or 0))
	days = (getdate(paid_on) - getdate(cf.due_date)).days
	if days <= 0:
		return (0, "")

	if cf.return_type in ("PF ECR", "ESI Monthly", "TDS Deposit", "TDS Form 24Q", "TDS Form 138"):
		admin_charges = 0
		if cf.return_type == "PF ECR":
			# The late-return fee stops at the month's administrative charges.
			if cf.linked_filing_doctype == "PF ECR Filing" and cf.linked_filing_name:
				admin_charges = flt(
					frappe.db.get_value("PF ECR Filing", cf.linked_filing_name, "total_admin_charges")
				)
			if not admin_charges:
				totals = statutory_dues.pf_totals(cf.company, cf.period_start)
				admin_charges = totals["admin_charges"] if totals else 0
		cost = statutory_dues.late_cost(
			cf.return_type, cf.amount_filed, cf.due_date, paid_on, cf.period_end, admin_charges
		)
		return (cost["total"], cost["basis"])

	if not definition:
		filters = {"company": cf.company, "return_type": cf.return_type, "applicable": 1}
		if cf.state:
			filters["state"] = cf.state
		crd_name = frappe.db.exists("Compliance Return Definition", filters)
		definition = frappe.get_doc("Compliance Return Definition", crd_name) if crd_name else None
	rate_pa = flt(definition.penalty_rate_pct) if definition else 0
	basis_desc = (definition.penalty_basis_description if definition else "") or ""

	if cf.return_type in ("Professional Tax", "LWF"):
		base = flt(cf.amount_filed)
		if not rate_pa:
			return (0, basis_desc or "Depends on the state: set the yearly rate on the Compliance Return Definition.")
		amount = round(base * (rate_pa / 100.0) * (days / 365.0), 2)
		return (amount, f"{cf.return_type}: {rate_pa:g}% a year on {int(base):,} for {days} day(s).")
	if cf.return_type == "POSH Annual Report":
		# A ceiling set by the Act, not an amount that builds up: say so, charge nothing.
		return (0, "POSH Act s.26: a penalty of up to Rs 50,000 for not filing.")
	per_day = flt(definition.get("penalty_per_day")) if definition else 0
	if rate_pa or per_day:
		amount = round(flt(cf.amount_filed) * (rate_pa / 100.0) * (days / 365.0) + per_day * days, 2)
		return (amount, basis_desc or f"{rate_pa:g}% a year and {per_day:g} a day for {days} day(s).")
	return (0, basis_desc or f"No penalty rule for {cf.return_type}: set one on the Compliance Return Definition.")


# ---------------------------------------------------------------------------
# Seed defaults on Company creation
# ---------------------------------------------------------------------------


# Federal-default Compliance Return Definitions seeded on Company.on_update.
# State-specific (PT / LWF / S&E) are NOT auto-seeded — HR adds per their
# state registrations.
POSH_REPORT_DAYS_AFTER_YEAR_END = 31
POSH_REPORT_NOTE = (
	"The Internal Committee's report for the calendar year, to the employer and the District "
	"Officer. The Act names no date: 31 January is customary. Change Due Offset Days if your "
	"District Officer has fixed another."
)

SEED_DEFINITIONS = [
	{
		"return_type": "PF ECR",
		"frequency": "Monthly",
		"due_offset_days": 15,
		"due_offset_from": "Period End",
		"linked_filing_doctype": "PF ECR Filing",
		"penalty_rate_pct": 12,
		"penalty_basis_description": "Interest 12% a year plus damages of 0.25% to 1% of the arrears a month; late return 500 a day up to the month's administrative charges.",
	},
	{
		"return_type": "ESI Monthly",
		"frequency": "Monthly",
		"due_offset_days": 15,
		"due_offset_from": "Period End",
		"linked_filing_doctype": "ESI Monthly Contribution",
		"penalty_rate_pct": 12,
		"penalty_basis_description": "Interest 12% a year plus damages of 1% of the arrears a month, up to the contribution.",
	},
	{
		"return_type": "ESI Half-Yearly",
		"frequency": "Half-yearly",
		"due_offset_days": 42,  # Sept 30 + 42 = Nov 11; Mar 31 + 41 = May 11. Half-year handler overrides.
		"due_offset_from": "Period End",
		"linked_filing_doctype": "ESI Half Yearly Return",
		"penalty_rate_pct": 12,
	},
	{
		"return_type": "TDS Deposit",
		"frequency": "Monthly",
		"due_offset_days": 7,  # the 7th of the next month; 30 April for March (see _tds_deposit_due_date)
		"due_offset_from": "Period End",
		"linked_filing_doctype": "TDS Challan",
		"penalty_basis_description": "Interest 1.5% for every month or part of a month from the month of deduction.",
	},
	{
		"return_type": "TDS Form 24Q",
		"frequency": "Quarterly",
		"due_offset_days": 31,
		"due_offset_from": "Period End",
		"linked_filing_doctype": "TDS Return Form 24Q",
		"penalty_per_day": 200,
		"penalty_basis_description": "S.234E: Rs 200/day late filing fee, capped at TDS amount.",
	},
	{
		"return_type": "Form 16",
		"frequency": "Annual",
		"due_offset_days": 76,  # 31 Mar (FY end) + 76 days = 15 Jun
		"due_offset_from": "Period End",
		"linked_filing_doctype": "Form 16",
	},
	{
		"return_type": "POSH Annual Report",
		"frequency": "Annual",
		# The report is for the calendar year (POSH Act, s.21). Neither the Act nor
		# its Rules name a date; 31 January is the customary one.
		"due_offset_days": POSH_REPORT_DAYS_AFTER_YEAR_END,
		"due_offset_from": "Calendar Year End",
		"linked_filing_doctype": "POSH Annual Report",
		"penalty_basis_description": "POSH Sec 26: up to Rs 50,000.",
		"notes": POSH_REPORT_NOTE,
	},
]


# Labour Welfare Fund payment dates by state (Indian State code). Listed only where
# the state Act was read: Haryana pays the year's contributions before 31 December
# (Punjab Labour Welfare Fund Act 1965, s.9A as amended for Haryana in 2021); Delhi
# pays each half-year's before 15 July and 15 January (Bombay Labour Welfare Fund
# Act 1953 as extended to Delhi, s.6BB).
LWF_SCHEDULES = {
	"HR": {
		"frequency": "Annual",
		"note": (
			"The year's employee and employer contributions are payable before 31 December. The cap on "
			"the employee's share (35 a month in 2026) is revised every January by the Haryana Labour "
			"Welfare Board, in some years with effect back to January: change the amounts on the "
			"Indian State when it is notified."
		),
		"rows": [("Jan-Dec", "January", 0, "December", 0, "December", 30, 0)],
	},
	"DL": {
		"frequency": "Half-yearly",
		"note": "Each half-year's contributions are payable before 15 July and 15 January.",
		"rows": [
			("Jan-Jun", "January", 0, "June", 0, "July", 14, 0),
			("Jul-Dec", "July", 0, "December", 0, "January", 14, 1),
		],
	},
}


def seed_compliance_return_definitions(doc=None, method=None, company_name=None):
	"""Company on_update: seed the 6 federal-default Compliance Return
	Definitions if none exist for this Company.

	Idempotent. Can be called from a patch passing company_name explicitly."""
	company = company_name or (doc.name if doc else None)
	if not company:
		return

	# Skip if HR Settings has not yet been migrated to include the feature
	# (graceful before-patch behavior).
	if not frappe.db.exists("DocType", "Compliance Return Definition"):
		return

	# Skip if any CRD already exists for the Company.
	existing = frappe.db.count("Compliance Return Definition", {"company": company})
	if existing:
		return

	_make_sure_of_kinds()

	# Anchor effective_from to the start of the current Indian FY so newly-
	# created Companies pick up the full FY (Apr -> Mar) when HR clicks
	# 'auto-populate', not just the months remaining after today.
	td = getdate(today())
	fy_anchor_year = td.year if td.month >= 4 else td.year - 1
	fy_anchor = date_cls(fy_anchor_year, 4, 1)

	for spec in SEED_DEFINITIONS:
		try:
			frappe.get_doc(
				{
					"doctype": "Compliance Return Definition",
					"company": company,
					"applicable": 1,
					"effective_from": fy_anchor,
					**spec,
				}
			).insert(ignore_permissions=True)
		except Exception:
			frappe.log_error(
				title=f"Compliance Return Definition seed failed: {company}/{spec.get('return_type')}",
				message=frappe.get_traceback(),
			)


def _make_sure_of_kinds():
	"""The kinds are records: on a new site the first company may come before them."""
	from indian_hrms_compliance.hr.doctype.compliance_type import compliance_type

	if not frappe.db.exists("Compliance Type", "PF ECR"):
		compliance_type.seed()


def start_returns(company, kinds):
	"""A KRA takes these kinds of return on: each gets its due dates, the usual ones where HR
	has entered none, and a row for every period still to be filed. A kind without a usual date
	waits for HR to enter one."""
	td = getdate(today())
	kinds = [kind for kind in kinds if _definitions_of(company, kind) or _define_as_usual(company, kind)]
	if kinds:
		fill_calendar(
			company, _get_fy_start_for(add_months(td, -12)), td, due_on_or_after=td, kinds=kinds
		)


def _definitions_of(company, kind):
	return frappe.get_all(
		"Compliance Return Definition", filters={"company": company, "return_type": kind}, pluck="name"
	)


def _define_as_usual(company, kind):
	usual = frappe.db.get_value(
		"Compliance Type", kind, ["frequency", "due_offset_days", "state_needed"], as_dict=True
	)
	if not usual.frequency or not usual.due_offset_days or usual.state_needed:
		return None
	spec = next((dict(d) for d in SEED_DEFINITIONS if d["return_type"] == kind), {"return_type": kind})
	return (
		frappe.get_doc({"doctype": "Compliance Return Definition", "company": company, "applicable": 1, **spec})
		.insert(ignore_permissions=True)
		.name
	)


def ensure_compliance_calendar():
	"""Daily, before the reminders: every company that runs payroll has its
	definitions and the filings of the periods now open, with nothing to press. Any
	other company has the returns a KRA handles and those that do not come from payroll.

	The calendar starts from today: what fell due before a company's first filing
	was handled outside it, and nobody recorded when. Once it is running, a period
	the daily job missed is still picked up for BACKFILL_DAYS, but never one that
	fell due before the earliest filing already on the calendar.
	"""
	td = getdate(today())
	with_payroll = set(
		frappe.get_all(
			"Salary Slip",
			filters={"docstatus": 1, "start_date": (">=", add_months(td, -12))},
			pluck="company",
			distinct=True,
		)
	)
	others = _returns_without_payroll(with_payroll)
	for company in [*sorted(with_payroll), *sorted(others)]:
		try:
			first_due = frappe.db.get_value(
				"Compliance Filing",
				{"company": company, "linked_filing_doctype": ("!=", COMPANY_DOCUMENT)},
				"due_date",
				order_by="due_date asc",
			)
			floor = max(add_days(td, -BACKFILL_DAYS), min(getdate(first_due), td)) if first_due else td
			if company in with_payroll:
				seed_compliance_return_definitions(company_name=company)
				_seed_missing_definitions(company, td)
			# a year back: an annual return can fall due that long after its period
			fill_calendar(
				company,
				_get_fy_start_for(add_months(td, -12)),
				td,
				due_on_or_after=floor,
				kinds=others.get(company),
			)
		except Exception:
			frappe.log_error(
				title=f"Compliance calendar could not be prepared for {company}",
				message=frappe.get_traceback(),
			)


def _returns_without_payroll(with_payroll):
	"""{company: kinds} for the companies whose payroll is not here. Their PF or ESI rows would
	only say that nothing is known, unless a KRA handles them."""
	from indian_hrms_compliance.hr import compliance_owner

	kinds = defaultdict(list)
	for row in frappe.get_all(
		"Compliance Return Definition",
		filters={"applicable": 1, "company": ("not in", list(with_payroll) or [""])},
		fields=["company", "return_type"],
	):
		if row.return_type not in RETURN_TYPE_TO_FILING_DOCTYPE or compliance_owner.kra_for(
			row.company, row.return_type
		):
			kinds[row.company].append(row.return_type)
	return kinds


def _seed_missing_definitions(company, td):
	"""Definitions added after a company was first seeded: the monthly TDS deposit,
	and Professional Tax / Labour Welfare Fund for each state the company pays
	people in (the state must levy it, per the Indian State master)."""
	from indian_hrms_compliance.overrides.statutory_dues import slips_by_state

	fy_anchor = _get_fy_start_for(td)

	def add(spec):
		frappe.get_doc(
			{
				"doctype": "Compliance Return Definition",
				"company": company,
				"applicable": 1,
				"effective_from": fy_anchor,
				**spec,
			}
		).insert(ignore_permissions=True)

	def missing(return_type, state=None):
		filters = {"company": company, "return_type": return_type}
		if state:
			filters["state"] = state
		return not frappe.db.exists("Compliance Return Definition", filters)

	if missing("TDS Deposit"):
		add(next(d for d in SEED_DEFINITIONS if d["return_type"] == "TDS Deposit"))

	for state in slips_by_state(company, add_months(td, -3), td):
		if not state or not frappe.db.exists("Indian State", state):
			continue
		levies = frappe.db.get_value(
			"Indian State",
			state,
			["pt_applicable", "pt_filing_frequency", "lwf_applicable", "lwf_filing_frequency"],
			as_dict=True,
		)
		if levies.pt_applicable and missing("Professional Tax", state):
			add(
				{
					"return_type": "Professional Tax",
					"state": state,
					"frequency": levies.pt_filing_frequency or "Monthly",
					"due_offset_days": 10,
					"due_offset_from": "Period End",
					"linked_filing_doctype": "Professional Tax Return",
					"notes": "The due date is a default. Check the state's rule and correct it here.",
				}
			)
		if levies.lwf_applicable and missing("LWF", state):
			schedule = LWF_SCHEDULES.get(state)
			spec = {
				"return_type": "LWF",
				"state": state,
				"frequency": levies.lwf_filing_frequency or "Annual",
				"due_offset_days": 15,
				"due_offset_from": "Period End",
				"linked_filing_doctype": "LWF Return",
				"notes": "The due date is a default. Check the state's rule and correct it here.",
			}
			if schedule:
				keys = (
					"occurrence_label",
					"period_start_month",
					"period_start_year_index",
					"period_end_month",
					"period_end_year_index",
					"due_month",
					"due_day",
					"due_year_index",
				)
				spec.update(
					frequency=schedule["frequency"],
					effective_from=date_cls(fy_anchor.year, 1, 1),
					use_cadence_schedule=1,
					notes=schedule["note"],
					cadence_schedule=[dict(zip(keys, row, strict=True), active=1) for row in schedule["rows"]],
				)
			add(spec)


def refresh_statutory_dues():
	"""Daily, before the reminders: put the amount on every open filing whose period
	has started, close the payments payroll shows nothing for, and work out what an
	overdue one has cost so far."""
	from indian_hrms_compliance.overrides import statutory_dues

	td = getdate(today())
	raise_supplementary_dues(td)
	reopen_closed_for_nothing(td)
	rows = frappe.get_all(
		"Compliance Filing",
		filters={"filing_status": ("in", ["Pending", "In Progress"]), "period_start": ("<=", td)},
		fields=[
			"name",
			"supplementary",
			"company",
			"return_type",
			"state",
			"period_start",
			"period_end",
			"due_date",
			"amount_filed",
			"days_late",
			"penalty_amount",
			"linked_filing_doctype",
			"linked_filing_name",
			"notes",
		],
	)
	for row in rows:
		try:
			values = {}
			amount = flt(row.amount_filed)
			due, has_payroll = _amount_due(row)
			if due is not None:
				nothing_to_pay = (
					row.return_type in statutory_dues.PAYMENT_RETURN_TYPES
					and not row.linked_filing_name
					and has_payroll
					and not due
					and getdate(row.period_end) < td
					# payroll of the period is not finished while a slip of it is a draft
					and not statutory_dues.slips_in_draft(
						row.company, row.period_start, row.period_end, row.state
					)
				)
				if nothing_to_pay:
					values["filing_status"] = "Not Applicable"
					if row.supplementary:
						values["notes"] = "Payroll no longer shows a difference for this period."
					elif NOTHING_DEDUCTED not in (row.notes or ""):
						# beside a note of HR's own too: it is what lets the row come back
						values["notes"] = "\n".join(filter(None, [row.notes, NOTHING_DEDUCTED]))
				elif has_payroll and flt(due) != amount:
					# With no payroll for the period, an amount typed by hand stays.
					values["amount_filed"] = amount = flt(due)
			if "filing_status" not in values and getdate(row.due_date) < td:
				row.amount_filed = amount
				row.filed_on = None
				penalty, basis = _compute_penalty(row, as_on=td)
				days_late = (td - getdate(row.due_date)).days
				if days_late != int(row.days_late or 0) or flt(penalty) != flt(row.penalty_amount):
					values.update(
						days_late=days_late,
						penalty_amount=penalty,
						penalty_basis=("So far. " + basis) if basis else "",
					)
			if values:
				frappe.db.set_value("Compliance Filing", row.name, values, update_modified=False)
				if values.get("filing_status"):
					close_filing_todos(row.name)
		except Exception:
			frappe.log_error(
				title=f"Statutory dues could not be worked out for {row.name}",
				message=frappe.get_traceback(),
			)


def _amount_due(row):
	"""``(amount, has_payroll)`` for an open filing: the linked filing's own figure
	when it has one, otherwise what the period's payroll shows. ``amount`` is None
	for a return that carries no amount."""
	from indian_hrms_compliance.overrides import statutory_dues

	field = FILING_AMOUNT_FIELD.get(row.linked_filing_doctype) if row.linked_filing_name else None
	if field:
		linked = flt(frappe.db.get_value(row.linked_filing_doctype, row.linked_filing_name, field))
		if linked:
			return linked, True
	due, has_payroll = statutory_dues.payroll_dues(
		row.return_type, row.company, row.period_start, row.period_end, row.state
	)
	if row.get("supplementary") and due is not None:
		# only what the period's filed rows have not paid
		due = max(flt(flt(due) - _filed_for_period(row), 2), 0)
	return due, has_payroll


def close_filing_todos(compliance_filing):
	"""Nothing is left to do on a filing that is filed, waived or not applicable."""
	for todo in frappe.get_all(
		"ToDo",
		filters={"reference_type": "Compliance Filing", "reference_name": compliance_filing, "status": "Open"},
		pluck="name",
	):
		frappe.db.set_value("ToDo", todo, "status", "Closed")


def _reminder_stage(days_to_due, upcoming_days=7, renewal=False):
	"""A number that goes up each time a filing reaches a point worth a reminder:
	entering the window, 3 days and 1 day before, the due day, then 1, 2, 3, 7, 14
	and 21 days late and every 30 days after that. The renewal of a document takes
	longer: it is also announced when it starts, and 60, 30 and 15 days before. A
	filing is announced once per stage, not every day."""
	if days_to_due > upcoming_days:
		return 0.1 + sum(days_to_due <= days for days in (60, 30, 15)) / 10 if renewal else 0
	if days_to_due > 3:
		return 1
	if days_to_due > 1:
		return 2
	if days_to_due == 1:
		return 3
	if days_to_due == 0:
		return 4
	late = -days_to_due
	for stage, last_day in enumerate((1, 2, 6, 13, 20, 29), start=5):
		if late <= last_day:
			return stage
	return 10 + late // 30


# ---------------------------------------------------------------------------
# Unified daily reminder scheduler
# ---------------------------------------------------------------------------


def send_compliance_calendar_reminders():
	"""Daily scheduler. Prepares the calendar, then for every Pending / In Progress
	Compliance Filing due within the upcoming window (or already past due):

	  - Upcoming: at 7, 3 and 1 day(s) before the due date; for a company document
	    also when its renewal should start, and 60, 30 and 15 days before it expires
	  - Due Today
	  - Overdue: 1, 2, 3, 7, 14 and 21 days late, then every 30 days

	One reminder per stage (see ``_reminder_stage``); a day the scheduler missed is
	caught up on the next run. Each goes to the responsible person, or to the HR
	role when nobody is named, and is logged in Compliance Filing Reminder Log. On a
	day any reminder went out, HR also gets one digest of everything still open.
	"""
	from indian_hrms_compliance.hr import compliance_owner
	from indian_hrms_compliance.hr.doctype.company_document import company_document

	ensure_compliance_calendar()
	company_document.follow_expiry()
	compliance_owner.refresh()
	refresh_statutory_dues()

	upcoming_days = int(_hr_setting("compliance_calendar_upcoming_days", 7) or 7)
	escalation_days = int(_hr_setting("compliance_calendar_escalation_days_after_due", 3) or 3)
	digest = int(_hr_setting("send_compliance_calendar_daily_digest", 1) or 0)

	td = getdate(today())
	rows = frappe.get_all(
		"Compliance Filing",
		filters={"filing_status": ("in", ["Pending", "In Progress"])},
		or_filters={
			"due_date": ("<=", add_days(td, upcoming_days)),
			# a renewal is on the calendar from the day it should start
			"linked_filing_doctype": COMPANY_DOCUMENT,
		},
		fields=[
			"name",
			"company",
			"return_type",
			"period_label",
			"period_start",
			"period_end",
			"due_date",
			"filing_status",
			"responsible_person",
			"escalated",
			"state",
			"last_reminder_sent_on",
			"amount_filed",
			"days_late",
			"penalty_amount",
			"linked_filing_doctype",
			"linked_filing_name",
		],
		order_by="due_date asc",
	)

	for_digest = []
	reminded = 0
	for r in rows:
		due = getdate(r.due_date)
		if due < td:
			reminder_type = "Overdue"
		elif due == td:
			reminder_type = "Due Today"
		else:
			reminder_type = "Upcoming"
		renewal = r.linked_filing_doctype == COMPANY_DOCUMENT
		if (due - td).days <= upcoming_days:
			for_digest.append({**dict(r), "reminder_type": reminder_type})

		stage = _reminder_stage((due - td).days, upcoming_days, renewal)
		if r.last_reminder_sent_on:
			last_stage = _reminder_stage(
				(due - getdate(r.last_reminder_sent_on)).days, upcoming_days, renewal
			)
			if last_stage >= stage:
				continue

		# Escalation: past due + escalation_days, not yet escalated. A document must not
		# lapse at all: HR hears of it in the last week.
		late_enough = -upcoming_days if renewal else max(escalation_days, 1)
		with on_its_own(f"Reminder of {r.name}"):
			_notify_compliance_filing(r, reminder_type, email_unassigned=not digest)
			reminded += 1
			if (td - due).days >= late_enough and not int(r.escalated or 0):
				_escalate_compliance_filing(r)
			frappe.db.set_value(
				"Compliance Filing",
				r.name,
				"last_reminder_sent_on",
				td,
				update_modified=False,
			)

	if reminded and digest and for_digest:
		_send_hr_compliance_digest(for_digest, td)


def _hr_role_users(company):
	from indian_hrms_compliance.hr.utils import hr_of_company

	return hr_of_company(company, hr_alerts_role())


def _money(value):
	return fmt_money(value, precision=0, currency="INR")


def _reminder_text(row, reminder_type):
	"""One line that says what is due, how much, when, and what being late has cost."""
	from indian_hrms_compliance.overrides import statutory_dues

	if row.get("linked_filing_doctype") == COMPANY_DOCUMENT:
		return _renewal_text(row, reminder_type)
	text = f"[{reminder_type}] {row.return_type} ({row.period_label}) for {row.company}"
	if flt(row.get("amount_filed")):
		text += f": {_money(row.amount_filed)}"
		if row.get("period_end") and getdate(row.period_end) >= getdate(today()):
			text += " in payroll so far"
	text += f", due {formatdate(row.due_date)}."
	if not row.get("linked_filing_name") and row.return_type in statutory_dues.PAYMENT_RETURN_TYPES:
		# the amount is what submitted slips say: without them it is not known, and
		# with some of the period's slips still drafts it is short by their share
		if not frappe.db.exists(
			"Salary Slip",
			{
				"company": row.company,
				"docstatus": 1,
				"start_date": ("between", [row.period_start, row.period_end]),
			},
		):
			if not flt(row.get("amount_filed")):
				text += " Payroll for the period is not submitted yet, so the amount is not known."
		else:
			drafts = statutory_dues.slips_in_draft(
				row.company, row.period_start, row.period_end, row.get("state")
			)
			if drafts:
				text += f" {len(drafts)} Salary Slip(s) of the period are still drafts, so the amount is not final."
	if reminder_type == "Overdue":
		text += f" Late by {int(row.get('days_late') or 0)} day(s)."
		if flt(row.get("penalty_amount")):
			text += f" Interest, damages and fees so far: about {_money(row.penalty_amount)}."
		text += " If it is already paid, mark it Filed with the payment date."
	return text


def _renewal_text(row, reminder_type):
	title = frappe.db.get_value(COMPANY_DOCUMENT, row.linked_filing_name, "title") or row.return_type
	days = (getdate(row.due_date) - getdate(today())).days
	if days < 0:
		when = f"expired on {formatdate(row.due_date)}, {-days} day(s) ago"
	elif days:
		when = f"expires on {formatdate(row.due_date)}, in {days} day(s)"
	else:
		when = "expires today"
	return (
		f"[{reminder_type}] {title} of {row.company} {when}. Renew it, then press Renewed on "
		f"{row.linked_filing_name} with the new copy."
	)


def _notify_compliance_filing(row, reminder_type, email_unassigned=False):
	"""One reminder for one filing. A named responsible person gets a notification,
	a ToDo while it is upcoming and an email when it is due or overdue. When nobody
	is named, the HR role gets the notification; their email is the daily digest,
	unless the digest is switched off (``email_unassigned``)."""
	named = bool(row.responsible_person and row.responsible_person not in ("Administrator", "Guest"))
	users = [row.responsible_person] if named else _hr_role_users(row.company)
	text = _reminder_text(row, reminder_type)
	channels_attempted = []
	for user in users:
		ok = _safe_pwa_notification(to_user=user, message=text, ref_type="Compliance Filing", ref_name=row.name)
		channels_attempted.append(("PWA Notification", user, ok))

		if reminder_type in ("Due Today", "Overdue") and (named or email_unassigned):
			try:
				frappe.sendmail(
					recipients=[user],
					subject=f"[Compliance] {reminder_type}: {row.return_type} for {row.company}",
					message=(
						f"<p>{frappe.utils.escape_html(text)}</p>"
						f"<p><a href='/app/compliance-filing/{row.name}'>Open Compliance Filing</a></p>"
					),
					now=False,
				)
				channels_attempted.append(("Email", user, True))
			except Exception:
				channels_attempted.append(("Email", user, False))
				frappe.log_error(
					title=f"Compliance email failed: {row.name}/{user}",
					message=frappe.get_traceback(),
				)

		if reminder_type == "Upcoming" and named:
			_upsert_compliance_todo(row, user)
			channels_attempted.append(("ToDo", user, True))

	if not channels_attempted:
		_log_reminder(row.name, reminder_type, "PWA Notification", "(unassigned)", "Nobody to notify.")
	else:
		for ch, recipient, ok in channels_attempted:
			_log_reminder(row.name, reminder_type, ch, recipient, "OK" if ok else "FAILED")


def _upsert_compliance_todo(row, user):
	existing = frappe.db.exists(
		"ToDo",
		{
			"reference_type": "Compliance Filing",
			"reference_name": row.name,
			"allocated_to": user,
			"status": "Open",
		},
	)
	if existing:
		return
	try:
		frappe.get_doc(
			{
				"doctype": "ToDo",
				"allocated_to": user,
				"reference_type": "Compliance Filing",
				"reference_name": row.name,
				"description": (
					f"Upcoming compliance filing: {row.return_type} for {row.company} "
					f"({row.period_label}) due {formatdate(row.due_date)}."
				),
				"date": row.due_date,
				"priority": "High",
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(
			title=f"Compliance ToDo failed: {row.name}/{user}",
			message=frappe.get_traceback(),
		)


def _escalate_compliance_filing(row):
	"""Escalation -> notify the HR role + flag escalated=1. When nobody is named on
	the filing the HR role already had every reminder, so only the flag is set."""
	hr_users = _hr_role_users(row.company) if row.responsible_person else []
	for u in hr_users:
		_safe_pwa_notification(
			to_user=u,
			message=_renewal_text(row, "Escalation")
			if row.get("linked_filing_doctype") == COMPANY_DOCUMENT
			else (
				f"[Escalation] {row.return_type} for {row.company} ({row.period_label}) "
				f"is overdue (was due {formatdate(row.due_date)})."
			),
			ref_type="Compliance Filing",
			ref_name=row.name,
		)
		_log_reminder(row.name, "Escalation", "PWA Notification", u, "Escalated to HR Manager.")
	frappe.db.set_value("Compliance Filing", row.name, "escalated", 1, update_modified=False)


def _send_hr_compliance_digest(filings, today_d):
	from indian_hrms_compliance.hr.utils import rows_for_hr

	for users, rows in rows_for_hr(filings, hr_alerts_role()):
		per_company = defaultdict(list)
		for row in rows:
			per_company[row["company"]].append(row)
		_mail_hr_compliance_digest(users, per_company, today_d)


def _mail_hr_compliance_digest(hr_users, per_company, today_d):
	sections = []
	for company, items in per_company.items():
		sections.append(
			f"<h4 style='margin-top:16px'>{frappe.utils.escape_html(company or '(no company)')}</h4>"
		)
		sections.append(
			"<table border='1' cellpadding='6' cellspacing='0' "
			"style='border-collapse:collapse;font-size:13px'>"
			"<tr><th>Return</th><th>Period</th><th>Amount</th><th>Due</th><th>Status</th>"
			"<th>Reminder</th><th>Late cost so far</th></tr>"
		)
		for it in sorted(items, key=lambda a: a["due_date"]):
			color = (
				"#c0392b"
				if it["reminder_type"] == "Overdue"
				else ("#e67e22" if it["reminder_type"] == "Due Today" else "#2980b9")
			)
			sections.append(
				"<tr>"
				f"<td>{frappe.utils.escape_html(it['return_type'])}</td>"
				f"<td>{frappe.utils.escape_html(it['period_label'] or '')}</td>"
				f"<td style='text-align:right'>{_money(it['amount_filed']) if flt(it.get('amount_filed')) else ''}</td>"
				f"<td>{formatdate(it['due_date'])}</td>"
				f"<td>{frappe.utils.escape_html(it['filing_status'])}</td>"
				f"<td style='color:{color}'><strong>{it['reminder_type']}</strong></td>"
				f"<td style='text-align:right'>{_money(it['penalty_amount']) if flt(it.get('penalty_amount')) else ''}</td>"
				"</tr>"
			)
		sections.append("</table>")

	body = (
		f"<p>Compliance Calendar digest for {today_d}. "
		f"{sum(len(v) for v in per_company.values())} filing(s) need attention across "
		f"{len(per_company)} company(ies).</p>"
		+ "".join(sections)
		+ "<p style='margin-top:16px;font-size:12px;color:#777'>"
		"Daily compliance digest from indian_hrms_compliance.</p>"
	)
	try:
		frappe.sendmail(
			recipients=hr_users,
			subject=f"[HRMS] Compliance Calendar Digest — {today_d}",
			message=body,
			now=False,
		)
	except Exception:
		frappe.log_error(
			title="Compliance digest email failed",
			message=frappe.get_traceback(),
		)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _safe_pwa_notification(to_user, message, ref_type, ref_name):
	if not frappe.db.exists("DocType", "PWA Notification"):
		return False
	try:
		frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": to_user,
				"from_user": frappe.session.user or "Administrator",
				"message": message,
				"reference_document_type": ref_type,
				"reference_document_name": ref_name,
				"category": "Compliance",
			}
		).insert(ignore_permissions=True)
		return True
	except Exception:
		frappe.log_error(title="Compliance PWA notification failed", message=frappe.get_traceback())
		return False


def _log_reminder(compliance_filing, reminder_type, channel, recipient, message):
	try:
		frappe.get_doc(
			{
				"doctype": "Compliance Filing Reminder Log",
				"compliance_filing": compliance_filing,
				"sent_on": now(),
				"reminder_type": reminder_type,
				"channel": channel,
				"recipient": recipient,
				"message": message,
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(
			title=f"Compliance Reminder Log insert failed: {compliance_filing}",
			message=frappe.get_traceback(),
		)
