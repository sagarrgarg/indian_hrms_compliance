# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Professional Tax Return Generator — Phase 6B-2.

Produces a per-employee PT CSV for (Company × State × Period) by
aggregating Salary Slip PT deductions across the period. Compares
each deduction against the expected PT per Indian State.pt_slabs to
flag variance for audit.

Slab lookup honours:
  - Gender (MH has Male / Female slabs)
  - Period (Monthly / Half-yearly — TN/KL use Half-yearly slabs)
  - Special-month bump (KA / MH ₹300 in Feb)
  - 'to_amount = 0' meaning 'and above'
"""

import csv
import io

import frappe
from frappe import _
from frappe.utils import (
	flt,
	getdate,
	now,
	nowdate,
)

from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
	get_mapping_for_company,
)
from indian_hrms_compliance.overrides._state_resolver import resolve_slip_state
from indian_hrms_compliance.overrides.filed_returns import save_step
from indian_hrms_compliance.overrides.salary_slips import slips_with_rows


# ---------------------------------------------------------------------------
# Slab lookup
# ---------------------------------------------------------------------------


def _compute_expected_pt(state_doc, gross_wages, gender, period_month_int, on=None):
	"""Return the expected PT amount for one employee for one slip's worth
	of wages.

	Args:
	  state_doc: Indian State doc (with pt_slabs loaded).
	  gross_wages: employee gross for the period (monthly or half-yearly).
	  gender: 'Male' / 'Female' / 'Other' / None.
	  period_month_int: 1..12 — used to apply the 'special_month' bump in
	                    February for states like KA/MH.
	  on: the day the slabs have to be in force on (today when not given).

	Returns 0 if no slab matches (state has PT disabled OR wages below the
	first slab)."""
	if not state_doc or not state_doc.pt_applicable:
		return 0

	# The highest slab the wages reach. Slabs are in whole rupees (up to 25,000, from
	# 25,001), so the wages are too: 25,000.40 would otherwise be in neither.
	gross = flt(gross_wages, 0)
	reached = [s for s in _slabs_for(state_doc, gender, on) if gross >= flt(s.from_amount)]
	if not reached or gross <= 0:
		return 0
	slab = max(reached, key=lambda s: flt(s.from_amount))
	if flt(slab.to_amount) and gross > flt(slab.to_amount):
		return 0
	# Apply special-month bump (February for KA / MH).
	if period_month_int == 2 and flt(slab.special_month_amount) > 0:
		return flt(slab.special_month_amount)
	return flt(slab.amount)


def _slabs_for(state_doc, gender, on=None):
	"""The slabs of the employee's gender, else those for anybody. Where a state has slabs for
	men and for women only (Maharashtra), the women's are the exception: whoever is neither
	pays by the men's. A rate can be revised for one gender only, so the rows in force on the
	day are looked up for each; those with an Effective To before it are over. Before the first
	start there are no older rates to go by: the first ones count."""
	day = getdate(on)

	def start(slab):
		return getdate(slab.effective_from) if slab.effective_from else getdate("1900-01-01")

	slabs = [s for s in state_doc.pt_slabs or [] if not (s.effective_to and getdate(s.effective_to) < day)]
	for of_the_day, latest in (([s for s in slabs if start(s) <= day], max), (slabs, min)):
		for wanted in ((gender or "Any").title(), "Any", "Male"):
			of_gender = [s for s in of_the_day if (s.gender or "Any") == wanted]
			if of_gender:
				day_of_rates = latest(map(start, of_gender))
				return [s for s in of_gender if start(s) == day_of_rates]
	return []


def has_half_yearly_slabs(state_doc, gender=None, on=None):
	"""Tamil Nadu, Kerala: the slabs are for the pay of a half year, not of a month."""
	return any(slab.period == "Half-yearly" for slab in _slabs_for(state_doc, gender, on))


def half_year_of(day):
	"""1 for April to September, 2 for October to March."""
	return 1 if 4 <= getdate(day).month <= 9 else 2


def half_year_end(day):
	day = getdate(day)
	if half_year_of(day) == 1:
		return day.replace(month=9, day=30)
	return day.replace(year=day.year + (day.month > 9), month=3, day=31)


def yearly_pt(state_doc, monthly_gross, gender):
	"""The tax of a year of the same pay every month."""
	if has_half_yearly_slabs(state_doc, gender):
		return 2 * flt(_compute_expected_pt(state_doc, flt(monthly_gross) * 6, gender, 0))
	return sum(flt(_compute_expected_pt(state_doc, monthly_gross, gender, month)) for month in range(1, 13))


def expected_for_slips(state_doc, slips, gender, period_end):
	"""The tax the slabs give on ``slips`` ({start_date, gross, pt}), month by month, or for a
	half year at once. A half year that goes on after the return ends has no figure yet: what
	was deducted stands."""
	half_yearly = has_half_yearly_slabs(state_doc, gender, period_end)
	groups = {}
	for slip in slips:
		day = getdate(slip["start_date"])
		groups.setdefault(half_year_end(day) if half_yearly else day.replace(day=1), []).append(slip)
	expected = 0
	for day, group in groups.items():
		if half_yearly and day > getdate(period_end):
			expected += sum(flt(slip["pt"]) for slip in group)
		else:
			expected += flt(
				_compute_expected_pt(
					state_doc, sum(flt(slip["gross"]) for slip in group), gender, day.month, on=day
				)
			)
	return expected


# ---------------------------------------------------------------------------
# Salary Slip aggregation
# ---------------------------------------------------------------------------


def _slips_in_period(company, period_start, period_end):
	return frappe.get_all(
		"Salary Slip",
		filters={
			"company": company,
			"docstatus": 1,
			"start_date": ("between", [period_start, period_end]),
		},
		fields=["name", "employee", "employee_name", "start_date", "end_date", "branch"],
		order_by="employee, start_date",
	)


def _slip_pt_amount(slip, mapping):
	"""Every row of the tax: the state's, and an Additional Salary next to it."""

	def is_pt(component):
		if mapping and mapping.pt_component:
			return component == mapping.pt_component
		lower = (component or "").lower()
		return "professional tax" in lower or lower == "pt"

	return sum(flt(r.amount) for r in slip.get("deductions") or [] if is_pt(r.salary_component))


# ---------------------------------------------------------------------------
# CSV builder
# ---------------------------------------------------------------------------


PT_CSV_HEADERS = [
	"Employee Code",
	"Employee Name",
	"PAN",
	"Gender",
	"Gross Wages",
	"PT Deducted",
	"Expected PT",
	"Variance",
	"Salary Slip",
]


def _build_pt_csv(rows):
	buf = io.StringIO()
	writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL)
	writer.writerow(PT_CSV_HEADERS)
	for r in rows:
		writer.writerow(
			[
				(r.get("employee") or "").strip(),
				(r.get("employee_name") or "").strip(),
				(r.get("pan") or "").strip(),
				(r.get("gender") or "").strip(),
				int(round(flt(r.get("gross_wages")))),
				int(round(flt(r.get("pt_deducted")))),
				int(round(flt(r.get("expected_pt")))),
				int(round(flt(r.get("variance")))),
				(r.get("salary_slip") or "").strip(),
			]
		)
	return buf.getvalue()


def _attach_csv(doc, csv_content, fieldname="pt_csv"):
	filename = f"{doc.name}.csv"
	existing_url = doc.get(fieldname)
	if existing_url:
		try:
			existing = frappe.db.get_value("File", {"file_url": existing_url}, "name")
			if existing:
				frappe.delete_doc("File", existing, ignore_permissions=True)
		except Exception:
			frappe.log_error(
				title=f"Old PT CSV cleanup failed for {doc.name}",
				message=frappe.get_traceback(),
			)
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": filename,
			"content": csv_content,
			"is_private": 1,
			"attached_to_doctype": doc.doctype,
			"attached_to_name": doc.name,
			"attached_to_field": fieldname,
		}
	).insert(ignore_permissions=True)
	doc.db_set(fieldname, file_doc.file_url)
	return file_doc.file_url


# ---------------------------------------------------------------------------
# Whitelisted entry point
# ---------------------------------------------------------------------------


@frappe.whitelist()
def generate_pt_return(pt_return_name):
	"""Build per-employee PT rows + CSV. Idempotent."""
	doc = frappe.get_doc("Professional Tax Return", pt_return_name)
	doc.check_permission("write")
	if doc.filing_status == "Filed":
		frappe.throw(
			_("PT Return {0} is already filed. The HR Manager can reopen it.").format(doc.name)
		)
	if doc.filing_status == "Cancelled":
		frappe.throw(_("PT Return {0} is Cancelled.").format(doc.name))

	state_doc = frappe.get_doc("Indian State", doc.state)
	mapping = get_mapping_for_company(doc.company)

	# Reset rows.
	doc.set("rows", [])

	slips = _slips_in_period(doc.company, doc.period_start, doc.period_end)

	# Group by employee to roll up half-yearly periods (TN / KL).
	employee_aggregate = {}
	exceptions = []
	skipped_other_state = 0
	skipped_no_state = 0
	of_state = []

	for slip_meta in slips:
		emp_state = resolve_slip_state(slip_meta)
		if not emp_state:
			# We don't immediately fail — we add to exceptions and skip
			# (employee has no resolvable state at all). HR fixes data.
			exceptions.append(
				f"- {slip_meta.employee} ({slip_meta.employee_name}): no resolvable state. Set Address or HR Settings.default_pt_state."
			)
			skipped_no_state += 1
			continue
		if emp_state != doc.state:
			skipped_other_state += 1
			continue
		of_state.append(slip_meta.name)

	people = {
		row.name: row
		for row in frappe.get_all(
			"Employee",
			filters={"name": ("in", list({row.employee for row in slips}) or [""])},
			fields=["name", "pan_number", "gender"],
		)
	}
	for slip in slips_with_rows(of_state):
		pt = _slip_pt_amount(slip, mapping)
		# what the tax was worked out on: rows that are for information only are not in it
		gross = flt(slip.gross_pay)

		bucket = employee_aggregate.setdefault(
			slip.employee,
			{
				"employee": slip.employee,
				"employee_name": slip.employee_name,
				"pan": (people[slip.employee].pan_number or "").upper(),
				"gender": people[slip.employee].gender or "",
				"gross_wages": 0,
				"pt_deducted": 0,
				"slips": [],
				"salary_slip": slip.name,  # last slip in the period
			},
		)
		bucket["gross_wages"] += gross
		bucket["pt_deducted"] += pt
		bucket["slips"].append({"start_date": slip.start_date, "gross": gross, "pt": pt})
		bucket["salary_slip"] = slip.name

	# Compute expected_pt + variance per aggregated employee row.
	for bucket in employee_aggregate.values():
		expected = expected_for_slips(state_doc, bucket.pop("slips"), bucket["gender"], doc.period_end)
		bucket["expected_pt"] = expected
		bucket["variance"] = flt(bucket["pt_deducted"]) - flt(expected)

	rows = sorted(employee_aggregate.values(), key=lambda r: r["employee"])
	for r in rows:
		doc.append("rows", r)

	doc.total_employees_in_state = len(rows)
	doc.total_pt_collected = sum(flt(r["pt_deducted"]) for r in rows)
	doc.filing_status = "Generated"
	doc.generated_on = now()

	# Variance roll-up — log how many rows have nonzero variance.
	variance_rows = [r for r in rows if abs(flt(r["variance"])) > 0.5]
	if variance_rows:
		exceptions.append(
			f"- {len(variance_rows)} employee(s) have PT variance vs slab — review the rows table."
		)
	if not rows:
		exceptions.append(
			f"- No employees resolved to state {doc.state} for the given period."
		)
	if skipped_other_state:
		exceptions.append(
			f"- {skipped_other_state} salary slip(s) belonged to other states — not in this return."
		)
	if skipped_no_state:
		exceptions.append(
			f"- {skipped_no_state} salary slip(s) skipped — employee state could not be resolved."
		)
	from indian_hrms_compliance.overrides.statutory_dues import drafts_note

	drafts = drafts_note(doc.company, doc.period_start, doc.period_end, doc.state)
	if drafts:
		exceptions.insert(0, drafts)
	doc.exceptions = "\n".join(exceptions) if exceptions else ""

	save_step(doc)

	csv_content = _build_pt_csv(rows)
	_attach_csv(doc, csv_content, fieldname="pt_csv")

	return {
		"name": doc.name,
		"total_employees_in_state": doc.total_employees_in_state,
		"total_pt_collected": doc.total_pt_collected,
		"pt_csv": doc.pt_csv,
		"variance_rows": len(variance_rows),
		"exceptions_count": len([e for e in exceptions if e]),
	}


@frappe.whitelist()
def mark_pt_return_filed(pt_return_name, challan_number=None):
	doc = frappe.get_doc("Professional Tax Return", pt_return_name)
	doc.check_permission("write")
	if doc.filing_status != "Generated":
		frappe.throw(
			_("Only Generated PT Returns can be marked as Filed. Current status: {0}").format(
				doc.filing_status
			)
		)
	doc.filing_status = "Filed"
	doc.filed_on = nowdate()
	if challan_number:
		doc.challan_number = challan_number
	save_step(doc)
	return doc.name
