# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Form 24Q / Form 138 Generator — Phase 6B-2.

Produces the quarterly TDS-on-salary statement file for a given
(Company × Fiscal Year × Quarter) from submitted Salary Slips.

The file we emit is a *working file*, not the statement itself: a caret-
delimited (^) text of the figures the statement needs, in five line types:

  FH  — File Header     (1 row, file metadata)
  BH  — Batch Header    (1 row per statement; here 1)
  CH  — Challan Header  (1 per challan)
  DD  — Deductee Detail (1 per Salary Slip TDS attribution)
  SD  — Salary Detail   (Annexure II; Q4 only, 1 per employee)

Each row is prefixed with a 2-char record type and a running line
number. Numeric amounts are rendered as integer rupees. It is NOT in the
department's notified file format (there every record starts with its line
number, challans are "CD" records, and each record carries many more fields
and hashes), so the validation utility (FVU) will not take it. HR prepares
the statement in the Return Preparation Utility or TDS software from these
figures.

The DEDUCTEE PAN column is mandatory; employees without PAN are
skipped and logged in exceptions (with the option to override via
the reason_for_lower_no_deduction code in a future iteration).

Tax computation for Annexure II:
  We pull each employee's Salary Slips for the *full FY* and aggregate:
    gross_salary = gross pay of the slips
    section_10_exemptions = the HRA exemption of the employee's proofs, or of the
                            declaration (OLD regime only)
    chapter_via_deductions = the rest of what they declared (OLD regime only)
    section_16_deductions = regime-aware standard deduction (₹50k old / ₹75k
                            new, from the assigned Income Tax Slab) + PT (Sec
                            16(iii), OLD regime only)
    tds_deducted = sum of Income Tax Component deductions
  This is intentionally approximate — the Income Tax Computation report
  in ERPNext does the exact math; we re-derive directly from slips so
  Q4 generation works even without that report enabled.
"""


import frappe
from frappe import _
from frappe.utils import (
	flt,
	now,
	nowdate,
)

from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
	get_mapping_for_company,
)
from indian_hrms_compliance.overrides.filed_returns import save_step
from indian_hrms_compliance.overrides.salary_slips import slips_with_rows
from indian_hrms_compliance.payroll.doctype.tds_return_form_24q.tds_return_form_24q import (
	get_quarter_dates,
)


# The working file's delimiter.
FIELD_SEP = "^"
LINE_SEP = "\n"


# ---------------------------------------------------------------------------
# Salary Slip + employee aggregations
# ---------------------------------------------------------------------------


def _get_submitted_slips_for_period(company, period_start, period_end):
	"""Return submitted Salary Slip names whose start_date falls inside
	[period_start, period_end]."""
	return frappe.get_all(
		"Salary Slip",
		filters={
			"company": company,
			"docstatus": 1,
			"start_date": ("between", [period_start, period_end]),
		},
		fields=["name", "employee", "employee_name", "start_date", "end_date", "gross_pay"],
		order_by="employee, start_date",
	)


def _income_tax_component_amount(slip, mapping):
	"""Pull the TDS / Income Tax deduction amount from the slip. Mapping-
	first, then substring fallback ('Income Tax' / 'TDS')."""
	return _deducted(slip, mapping and mapping.income_tax_component, lambda c: "income tax" in c or "tds" in c)


def _deducted(slip, component, by_name):
	"""Every row of the component on the slip (the structure's, and an Additional Salary next
	to it); without a mapped component, the rows whose name says so."""
	return sum(
		flt(r.amount)
		for r in slip.get("deductions") or []
		if (r.salary_component == component if component else by_name((r.salary_component or "").lower()))
	)


def _pt_component_amount(slip, mapping):
	return _deducted(slip, mapping and mapping.pt_component, lambda c: "professional tax" in c or c == "pt")


# ---------------------------------------------------------------------------
# Annexure I — quarterly deductee rows
# ---------------------------------------------------------------------------


def _build_annexure_i_rows(doc, mapping, slips_meta):
	"""One row per Salary Slip that has a non-zero TDS line. Employees
	without PAN are skipped and logged."""
	rows = []
	exceptions = []
	skipped_no_pan = 0
	skipped_zero_tds = 0
	# Resolve the default challan (first challan attached to the doc, if
	# any) so we can pre-populate the challan_serial_no — HR can re-attribute
	# manually in the grid post-generation.
	default_challan_serial = doc.challans[0].challan_serial_no if doc.challans else ""

	for slip in slips_with_rows(row.name for row in slips_meta):
		tds = _income_tax_component_amount(slip, mapping)
		if not tds:
			skipped_zero_tds += 1
			continue
		pan = frappe.db.get_value("Employee", slip.employee, "pan_number") or ""
		if not pan:
			exceptions.append(
				f"- {slip.employee} ({slip.employee_name}): no PAN on Employee master — skipped from Annexure I (TDS ₹{int(round(tds))} not declared)."
			)
			skipped_no_pan += 1
			continue
		rows.append(
			{
				"employee": slip.employee,
				"employee_pan": pan.upper(),
				"employee_name": slip.employee_name,
				"payment_date": slip.end_date or slip.start_date,
				"amount_paid": flt(slip.gross_pay),
				"tds_amount": tds,
				"challan_serial_no": default_challan_serial,
				"section_code": salary_section_code(doc),
				"reason_for_lower_no_deduction": "",
				"salary_slip": slip.name,
			}
		)
	return rows, exceptions, skipped_no_pan, skipped_zero_tds


# ---------------------------------------------------------------------------
# Annexure II — Q4 annual salary breakup
# ---------------------------------------------------------------------------


def _employee_fy_slips(company, employee, fy_start, fy_end):
	return frappe.get_all(
		"Salary Slip",
		filters={
			"company": company,
			"employee": employee,
			"docstatus": 1,
			"start_date": ("between", [fy_start, fy_end]),
		},
		fields=["name"],
		order_by="start_date",
	)


def salary_section_code(doc):
	"""Section of the deductee rows of a private employer: 92B in Form 24Q (92A and 92C are
	for government employees; 192A is a withdrawal from the provident fund, not salary).
	Form 138 has the codes of the Income Tax Act 2025: 1002 for salary from an employer other
	than the government."""
	return "1002" if doc.form_name == "Form 138" else "92B"


def declared_exemptions(employee, company, fy_start, fy_end):
	"""(section 10, chapter VI-A and the rest) of an employee under the old regime, as the
	salary slips count them: from the proofs submitted, else from the declaration."""
	periods = frappe.get_all(
		"Payroll Period",
		filters={"start_date": ("<=", fy_end), "end_date": (">=", fy_start)},
		pluck="name",
	)
	filters = {"employee": employee, "company": company, "docstatus": 1, "payroll_period": ("in", periods)}
	for doctype, total, hra in (
		("Employee Tax Exemption Proof Submission", "exemption_amount", "total_eligible_hra_exemption"),
		("Employee Tax Exemption Declaration", "total_exemption_amount", "annual_hra_exemption"),
	):
		# the HRA fields are only there for Indian companies
		fields = [total] + ([hra] if frappe.get_meta(doctype).has_field(hra) else [])
		found = periods and frappe.db.get_value(doctype, filters, fields, as_dict=True, order_by="modified desc")
		if found:
			section_10 = flt(found.get(hra))
			return section_10, max(flt(found[total]) - section_10, 0)
	return 0.0, 0.0


def _employee_regime(company, employee, on_date):
	"""(standard_deduction, is_old_regime) from the employee's assigned Income
	Tax Slab as of ``on_date``.

	The old regime allows HRA/LTA (Sec 10) exemptions and Professional Tax
	(Sec 16(iii)); the new regime allows neither (only the standard deduction).
	``allow_tax_exemption`` on the Income Tax Slab is the regime signal. Falls
	back to the new-regime default (₹75,000 std deduction) when no slab is
	assigned, since the new regime is the default."""
	slab_name = frappe.db.get_value(
		"Salary Structure Assignment",
		{
			"employee": employee,
			"company": company,
			"docstatus": 1,
			"from_date": ["<=", on_date],
		},
		"income_tax_slab",
		order_by="from_date desc",
	)
	if slab_name:
		s = frappe.db.get_value(
			"Income Tax Slab",
			slab_name,
			["standard_tax_exemption_amount", "allow_tax_exemption"],
			as_dict=True,
		)
		if s:
			return (flt(s.standard_tax_exemption_amount) or 75000.0, bool(s.allow_tax_exemption))
	return 75000.0, False


def _build_annexure_ii_rows(doc, mapping, fy_start, fy_end):
	"""For each distinct employee in the FY, compute aggregate salary +
	tax breakup. Skips employees with no PAN (consistent with Annex I)."""
	rows = []
	exceptions = []
	skipped_no_pan = 0

	# Distinct employees with at least one submitted slip in the FY.
	employees = frappe.db.sql(
		"""
		SELECT DISTINCT employee
		FROM `tabSalary Slip`
		WHERE company = %s
		  AND docstatus = 1
		  AND start_date >= %s
		  AND start_date <= %s
		""",
		(doc.company, fy_start, fy_end),
		as_dict=True,
	)

	for emp_row in employees:
		emp = emp_row.employee
		emp_doc = frappe.db.get_value(
			"Employee", emp, ["employee_name", "pan_number"], as_dict=True
		) or {}
		pan = (emp_doc.get("pan_number") or "").upper()
		if not pan:
			exceptions.append(
				f"- {emp} ({emp_doc.get('employee_name')}): no PAN — skipped from Annexure II."
			)
			skipped_no_pan += 1
			continue

		# Aggregate slips for the FY.
		slips = _employee_fy_slips(doc.company, emp, fy_start, fy_end)
		std_ded, old_regime = _employee_regime(doc.company, emp, fy_end)
		# Sec 10 and Chapter VI-A apply only under the old regime.
		section_10, chapter_via = (
			declared_exemptions(emp, doc.company, fy_start, fy_end) if old_regime else (0, 0)
		)
		gross_salary = 0
		pt_paid = 0
		tds = 0
		for slip in slips_with_rows(row.name for row in slips):
			gross_salary += flt(slip.gross_pay)
			pt_paid += _pt_component_amount(slip, mapping)
			tds += _income_tax_component_amount(slip, mapping)

		# Section 16 = regime-aware standard deduction (₹50k old / ₹75k new, read
		# from the employee's assigned Income Tax Slab) + Professional Tax, which
		# is deductible u/s 16(iii) under the OLD regime only.
		section_16 = std_ded + (pt_paid if old_regime else 0)
		income_under_salaries = max(gross_salary - section_10 - section_16, 0)
		gross_total_income = income_under_salaries  # other_income unknown at HR end
		taxable_income = max(gross_total_income - chapter_via, 0)
		# Tax computation: leave to HR — set tax_payable = tds (so liability ≈
		# deducted and tds_balance = 0). HR can refine via the grid.
		rows.append(
			{
				"employee": emp,
				"employee_pan": pan,
				"employee_name": emp_doc.get("employee_name"),
				"gross_salary": gross_salary,
				"section_10_exemptions": section_10,
				"section_16_deductions": section_16,
				"income_under_salaries": income_under_salaries,
				"other_income": 0,
				"gross_total_income": gross_total_income,
				"chapter_via_deductions": chapter_via,
				"taxable_income": taxable_income,
				"tax_payable": tds,
				"surcharge": 0,
				"health_education_cess": 0,
				"tax_liability": tds,
				"tds_deducted": tds,
				"tds_balance": 0,
			}
		)
	return rows, exceptions, skipped_no_pan


# ---------------------------------------------------------------------------
# RPU .txt file builder
# ---------------------------------------------------------------------------


def _rpu_int(amount):
	"""Render an amount as integer rupees per RPU spec (no decimals in
	most amount columns)."""
	return str(int(round(flt(amount))))


def _build_rpu_txt(doc):
	"""Build the working file. Each record is prefixed with a 2-char record
	type ('FH', 'BH', 'CH', 'DD', 'SD') and a sequential line number. All
	records are caret-separated.

	NOTE: this is not the notified statement format (see the module
	docstring): it holds the figures to prepare the statement from."""
	lines = []
	line_no = 1

	# --- File Header (FH) ---
	fh = [
		"FH",
		str(line_no),
		"24Q" if doc.form_name != "Form 138" else "138",
		doc.fiscal_year or "",
		doc.quarter or "",
		"R" if doc.filing_status == "Filed" else "O",  # R=Revised, O=Original
		doc.employer_tan or "",
		doc.employer_pan or "",
		doc.company or "",
		(doc.responsible_person_name or "").strip(),
		(doc.responsible_person_pan or "").strip(),
		(doc.responsible_person_designation or "").strip(),
		(doc.responsible_person_address or "").replace("\n", " ").strip(),
	]
	lines.append(FIELD_SEP.join(_sanitise(c) for c in fh))
	line_no += 1

	# --- Batch Header (BH) ---
	bh = [
		"BH",
		str(line_no),
		"1",  # batch number
		doc.name,
		str(len(doc.challans or [])),
		str(len(doc.annexure_i_rows or [])),
		_rpu_int(doc.total_tax_deducted),
		_rpu_int(doc.total_tax_deposited),
	]
	lines.append(FIELD_SEP.join(_sanitise(c) for c in bh))
	line_no += 1

	# --- Challan Headers (CH) ---
	# Map challan_serial_no → line_no so DD rows can backreference.
	challan_line_map = {}
	for idx, ch in enumerate(doc.challans or [], start=1):
		ch_row = [
			"CH",
			str(line_no),
			str(idx),
			(ch.challan_serial_no or "").strip(),
			(ch.bsr_code or "").strip(),
			(ch.challan_date.strftime("%d%m%Y") if ch.challan_date else ""),
			_rpu_int(ch.challan_amount),
			_rpu_int(ch.challan_total_tds),
			(ch.section_code or "192").strip(),
			(ch.bank_name or "").strip(),
		]
		lines.append(FIELD_SEP.join(_sanitise(c) for c in ch_row))
		challan_line_map[ch.challan_serial_no or ""] = idx
		line_no += 1

	# --- Deductee Details (DD) — Annexure I ---
	for idx, dd in enumerate(doc.annexure_i_rows or [], start=1):
		challan_no = challan_line_map.get(dd.challan_serial_no or "", "")
		dd_row = [
			"DD",
			str(line_no),
			str(idx),
			str(challan_no),
			(dd.employee_pan or "").upper().strip(),
			(dd.employee_name or "").strip()[:75],
			(dd.payment_date.strftime("%d%m%Y") if dd.payment_date else ""),
			_rpu_int(dd.amount_paid),
			_rpu_int(dd.tds_amount),
			(dd.section_code or salary_section_code(doc)).strip(),
			(dd.reason_for_lower_no_deduction or "").strip(),
			(dd.employee or "").strip(),
		]
		lines.append(FIELD_SEP.join(_sanitise(c) for c in dd_row))
		line_no += 1

	# --- Salary Details (SD) — Annexure II (Q4 only) ---
	if doc.quarter == "Q4" and (doc.annexure_ii_rows or []):
		for idx, sd in enumerate(doc.annexure_ii_rows or [], start=1):
			sd_row = [
				"SD",
				str(line_no),
				str(idx),
				(sd.employee_pan or "").upper().strip(),
				(sd.employee_name or "").strip()[:75],
				_rpu_int(sd.gross_salary),
				_rpu_int(sd.section_10_exemptions),
				_rpu_int(sd.section_16_deductions),
				_rpu_int(sd.income_under_salaries),
				_rpu_int(sd.other_income),
				_rpu_int(sd.gross_total_income),
				_rpu_int(sd.chapter_via_deductions),
				_rpu_int(sd.taxable_income),
				_rpu_int(sd.tax_payable),
				_rpu_int(sd.surcharge),
				_rpu_int(sd.health_education_cess),
				_rpu_int(sd.tax_liability),
				_rpu_int(sd.tds_deducted),
				_rpu_int(sd.tds_balance),
			]
			lines.append(FIELD_SEP.join(_sanitise(c) for c in sd_row))
			line_no += 1

	return LINE_SEP.join(lines) + LINE_SEP


def _sanitise(val):
	"""Strip embedded delimiters defensively: an unescaped ^ inside a name
	would shift the columns."""
	if val is None:
		return ""
	return str(val).replace(FIELD_SEP, " ").replace("\r", " ").replace("\n", " ").strip()


def _attach_txt_file(doc, txt_content):
	filename = f"{doc.name}.txt"
	if doc.txt_file:
		try:
			existing = frappe.db.get_value("File", {"file_url": doc.txt_file}, "name")
			if existing:
				frappe.delete_doc("File", existing, ignore_permissions=True)
		except Exception:
			frappe.log_error(
				title=f"Old 24Q txt cleanup failed for {doc.name}",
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
			"attached_to_field": "txt_file",
		}
	).insert(ignore_permissions=True)
	doc.db_set("txt_file", file_doc.file_url)
	return file_doc.file_url


# ---------------------------------------------------------------------------
# Whitelisted entry points
# ---------------------------------------------------------------------------


@frappe.whitelist()
def generate_form_24q(form_24q_name):
	"""Build Annexure I (and Annexure II for Q4), totals, and the working
	.txt file. Idempotent — reruns wipe Annexure rows and regenerate.

	Challans on the doc are PRESERVED across regeneration (HR enters them
	manually based on actual OLTAS/e-pay receipts; we never auto-create)."""
	doc = frappe.get_doc("TDS Return Form 24Q", form_24q_name)
	doc.check_permission("write")
	if doc.filing_status == "Filed":
		frappe.throw(
			_("TDS Return {0} is already filed. The HR Manager can reopen it.").format(doc.name)
		)
	if doc.filing_status == "Cancelled":
		frappe.throw(_("TDS Return {0} is Cancelled.").format(doc.name))

	mapping = get_mapping_for_company(doc.company)

	# Resolve quarter date range.
	q_start, q_end = get_quarter_dates(doc.fiscal_year, doc.quarter)

	# Reset Annexure tables (preserve challans).
	doc.set("annexure_i_rows", [])
	doc.set("annexure_ii_rows", [])

	slips = _get_submitted_slips_for_period(doc.company, q_start, q_end)
	rows_i, exc_i, skipped_no_pan_i, skipped_zero_tds = _build_annexure_i_rows(doc, mapping, slips)
	for r in rows_i:
		doc.append("annexure_i_rows", r)

	exc_ii = []
	skipped_no_pan_ii = 0
	if doc.quarter == "Q4":
		# FY start/end — use Fiscal Year master.
		fy_start = frappe.db.get_value("Fiscal Year", doc.fiscal_year, "year_start_date")
		fy_end = frappe.db.get_value("Fiscal Year", doc.fiscal_year, "year_end_date")
		rows_ii, exc_ii, skipped_no_pan_ii = _build_annexure_ii_rows(doc, mapping, fy_start, fy_end)
		for r in rows_ii:
			doc.append("annexure_ii_rows", r)

	# Totals.
	doc.total_tax_deducted = sum(flt(r.tds_amount) for r in doc.annexure_i_rows)
	doc.total_tax_deposited = sum(flt(r.challan_total_tds) for r in (doc.challans or []))
	doc.total_employees = len({r.employee for r in doc.annexure_i_rows})

	# Challan reconciliation — warn (don't block) when totals diverge.
	from indian_hrms_compliance.overrides.statutory_dues import drafts_note

	exceptions = list(filter(None, [drafts_note(doc.company, q_start, q_end)]))
	exceptions.extend(exc_i)
	exceptions.extend(exc_ii)
	if doc.challans and doc.total_tax_deposited != doc.total_tax_deducted:
		exceptions.append(
			f"- Challan reconciliation: tax_deducted (₹{int(round(doc.total_tax_deducted))}) ≠ "
			f"tax_deposited (₹{int(round(doc.total_tax_deposited))}). Add/adjust challan rows or check Annexure I attributions."
		)
	if not doc.challans:
		exceptions.append(
			"- No challan rows entered. A statement cannot be validated without its challans. "
			"Add a Form 24Q Challan row before filing."
		)
	if skipped_zero_tds:
		exceptions.append(
			f"- {skipped_zero_tds} salary slip(s) had zero TDS — excluded from Annexure I (normal for low-income employees)."
		)
	if skipped_no_pan_i:
		exceptions.append(
			f"- {skipped_no_pan_i} employee(s) skipped from Annexure I due to missing PAN."
		)
	if skipped_no_pan_ii:
		exceptions.append(
			f"- {skipped_no_pan_ii} employee(s) skipped from Annexure II due to missing PAN."
		)
	if not doc.annexure_i_rows:
		exceptions.append(
			"- Annexure I is empty — no submitted Salary Slips with TDS for this quarter."
		)
	doc.exceptions = "\n".join(exceptions) if exceptions else ""

	doc.filing_status = "Generated"
	doc.generated_on = now()
	save_step(doc)

	# Build + attach the RPU .txt.
	txt_content = _build_rpu_txt(doc)
	_attach_txt_file(doc, txt_content)

	return {
		"name": doc.name,
		"total_employees": doc.total_employees,
		"total_tax_deducted": doc.total_tax_deducted,
		"total_tax_deposited": doc.total_tax_deposited,
		"txt_file": doc.txt_file,
		"annexure_i_count": len(doc.annexure_i_rows),
		"annexure_ii_count": len(doc.annexure_ii_rows or []),
		"exceptions_count": len([e for e in exceptions if e]),
	}


@frappe.whitelist()
def mark_form_24q_filed(form_24q_name, ack_number):
	"""Capture acknowledgement number + flip to Filed."""
	doc = frappe.get_doc("TDS Return Form 24Q", form_24q_name)
	doc.check_permission("write")
	if doc.filing_status != "Generated":
		frappe.throw(
			_("Only Generated TDS Returns can be marked as Filed. Current status: {0}").format(
				doc.filing_status
			)
		)
	if not ack_number:
		frappe.throw(_("Acknowledgement number is required to mark as Filed."))
	doc.filing_status = "Filed"
	doc.filed_on = nowdate()
	doc.ack_number = ack_number
	save_step(doc)
	return doc.name
