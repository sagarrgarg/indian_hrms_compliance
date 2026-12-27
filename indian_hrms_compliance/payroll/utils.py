import frappe
from frappe import _
from frappe.utils import cint, flt

# Salary Component.type -> the structure / slip table holding its rows.
COMPONENT_TYPE_TO_PARENTFIELD = {"Earning": "earnings", "Deduction": "deductions"}

# Statutory Component Mapping fields: what an arrear carries besides the components
# ticked as Arrear Component.
STATUTORY_DEDUCTION_FIELDS = ("pf_employee_component", "esi_employee_component")
STATUTORY_EMPLOYER_FIELDS = (
	"pf_employer_component",
	"eps_component",
	"edli_component",
	"pf_admin_charges_component",
	"esi_employer_component",
	"gratuity_component",
)


def statutory_arrear_components(company) -> tuple[set, set]:
	"""PF and ESI follow the wages they are worked on, so an arrear of wages carries
	them whether or not the components are ticked as Arrear Component. Returns the
	company's ``(deductions, employer contributions)`` as sets of component names."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	mapping = get_mapping_for_company(company)
	if not mapping:
		return set(), set()
	return (
		{mapping.get(f) for f in STATUTORY_DEDUCTION_FIELDS if mapping.get(f)},
		{mapping.get(f) for f in STATUTORY_EMPLOYER_FIELDS if mapping.get(f)},
	)


def statutory_amounts(slip, components=None) -> dict:
	"""PF / ESI on a slip's own rows, as ``{"deductions": {component: amount},
	"employer": {component: amount}}``. Rows an Additional Salary added are left
	out: they are another month's arrear, not this month's contribution."""
	deductions, employer = components or statutory_arrear_components(slip.company)
	out = {"deductions": {}, "employer": {}}
	for row in slip.get("deductions") or []:
		if row.salary_component in deductions and not row.get("additional_salary"):
			out["deductions"][row.salary_component] = out["deductions"].get(row.salary_component, 0) + flt(
				row.amount
			)
	for row in list(slip.get("earnings") or []) + list(slip.get("employer_provisions") or []):
		if (
			row.salary_component in employer
			and row.get("statistical_component")
			and not row.get("additional_salary")
		):
			out["employer"][row.salary_component] = out["employer"].get(row.salary_component, 0) + flt(
				row.amount
			)
	return out


def sanitize_expression(string: str | None = None) -> str | None:
	"""
	Removes leading and trailing whitespace and merges multiline strings into a single line.

	Args:
	    string (str, None): The string expression to be sanitized. Defaults to None.

	Returns:
	    str or None: The sanitized string expression or None if the input string is None.

	Example:
	    expression = "\r\n    gross_pay > 10000\n    "
	    sanitized_expr = sanitize_expression(expression)

	"""

	if not string:
		return None

	parts = string.strip().splitlines()
	string = " ".join(parts)

	return string


def take_from_component(doc, *fieldnames):
	"""What a row of a structure or a slip leaves unset is as on its component; an explicit 0 stays.
	For _set_defaults: Frappe gives an unset checkbox 0 there, so validate cannot tell the two apart."""
	for row in [*(doc.get("earnings") or []), *(doc.get("deductions") or [])]:
		unset = [fieldname for fieldname in fieldnames if row.get(fieldname) is None]
		component = unset and row.salary_component
		if component and frappe.db.exists("Salary Component", component, cache=True):
			of_component = frappe.get_cached_doc("Salary Component", component)
			row.update({fieldname: cint(of_component.get(fieldname)) for fieldname in unset})


def formula_functions() -> dict:
	"""What the formulas and conditions of a structure may call: on the payslip, in both
	previews and in the checks of the structure alike."""
	from datetime import date

	# ceil and floor of Frappe: a field left empty counts as 0
	from frappe.utils import ceil, floor, get_first_day, get_last_day, getdate, rounded

	return {
		"int": int,
		"float": float,
		"long": int,
		"round": round,
		"rounded": rounded,
		"date": date,
		"getdate": getdate,
		"get_first_day": get_first_day,
		"get_last_day": get_last_day,
		"ceil": ceil,
		"floor": floor,
		"min": min,
		"max": max,
	}


def preview_amount(row, functions: dict, data: dict) -> float | None:
	"""What a row of a structure gives with these figures; nothing when its condition does not
	hold. The rows after it can use it by its abbreviation."""
	from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import _safe_eval

	condition, formula = sanitize_expression(row.condition), sanitize_expression(row.formula)
	try:
		if condition and not _safe_eval(condition, functions, data):
			return None
		if row.amount_based_on_formula and formula:
			amount = flt(_safe_eval(formula, functions, data), row.precision("amount"))
		else:
			amount = flt(row.amount)
	except Exception as exc:
		frappe.throw(
			_("Could not evaluate component {0}: {1}").format(frappe.bold(row.salary_component), str(exc))
		)
	if row.abbr:
		data[row.abbr] = amount
	return amount


def outside_the_total(row) -> bool:
	"""Whether a row is shown on the payslip and not paid or deducted by it."""
	return bool(row.statistical_component or row.do_not_include_in_total)


def full_month_period() -> dict:
	"""Period fields for evaluating structure formulas outside a Salary Slip
	(CTC / payslip previews, the structure validator). They show a full month, so
	payment_days == total_working_days and any payment-days ratio in a formula is 1."""
	return {"payment_days": 30, "total_working_days": 30}


@frappe.whitelist()
def get_payroll_settings_for_payment_days() -> dict:
	return frappe.get_cached_value(
		"Payroll Settings",
		None,
		[
			"payroll_based_on",
			"consider_unmarked_attendance_as",
			"include_holidays_in_total_working_days",
			"consider_marked_attendance_on_holidays",
			"apply_sandwich_rule",
			"sandwich_rule_trigger",
			"sandwich_rule_flanks",
			"sandwich_rule_applies_to",
			"max_sandwiched_days",
			"sandwich_exempt_weekdays",
		],
		as_dict=True,
	)


def get_conditions(filters) -> list:
	"""Salary Slip filter clauses shared by the payment-mode / deduction reports."""
	from frappe.query_builder import DocType
	from frappe.query_builder.functions import Extract

	SalarySlip = DocType("Salary Slip")
	filter_clauses = []

	if filters.get("department"):
		filter_clauses.append(SalarySlip.department == filters["department"])
	if filters.get("branch"):
		filter_clauses.append(SalarySlip.branch == filters["branch"])
	if filters.get("company"):
		filter_clauses.append(SalarySlip.company == filters["company"])
	if filters.get("month"):
		filter_clauses.append(Extract("month", SalarySlip.start_date) == int(filters["month"]))
	if filters.get("year"):
		filter_clauses.append(Extract("year", SalarySlip.start_date) == int(filters["year"]))
	if filters.get("mode_of_payment"):
		filter_clauses.append(SalarySlip.mode_of_payment == filters["mode_of_payment"])

	return filter_clauses


@frappe.whitelist()
def get_years() -> str:
	from frappe.query_builder import DocType
	from frappe.query_builder.functions import Extract
	from frappe.utils import getdate

	SalarySlip = DocType("Salary Slip")
	year_list = (
		frappe.qb.from_(SalarySlip)
		.select(Extract("year", SalarySlip.end_date).as_("year"))
		.distinct()
		.orderby(Extract("year", SalarySlip.end_date), order=frappe.qb.desc)
		.run(pluck=True)
	)
	if not year_list:
		year_list = [getdate().year]

	return "\n".join(str(year) for year in year_list)


def cancel_linked_additional_salaries(ref_doctype: str, ref_docname: str) -> None:
	"""Cancel the Additional Salaries a document created (Arrear, Payroll Correction,
	Employee Benefit Claim). Refuses when a submitted Salary Slip already paid one:
	cancel that slip first, or the payment would stay without its source."""
	from frappe import _

	names = frappe.get_all(
		"Additional Salary",
		filters={"ref_doctype": ref_doctype, "ref_docname": ref_docname, "docstatus": 1},
		pluck="name",
	)
	for name in names:
		slip = frappe.db.get_value(
			"Salary Detail",
			{"additional_salary": name, "parenttype": "Salary Slip", "docstatus": 1},
			"parent",
		)
		if slip:
			frappe.throw(
				_("Additional Salary {0} was already paid in Salary Slip {1}. Cancel the salary slip first.").format(
					frappe.bold(name), frappe.bold(slip)
				),
				title=_("Already Paid"),
			)
		frappe.get_doc("Additional Salary", name).cancel()


# CTC solver (Frappe HR v16): find the base that yields a target annual CTC, for a
# Job Offer made out as a CTC figure. `assignment` is an unsaved Salary Structure
# Assignment; calculate_ctc_and_gross() is the single source of the CTC maths.
BASE_PRECISION = 2
CTC_SOLVER_TOLERANCE = 0.01
CTC_SOLVER_BRACKET_EXPANSIONS = 20
CTC_SOLVER_MAX_ITERATIONS = 60


def solve_base_for_ctc(
	assignment, target_ctc: float, tolerance: float = CTC_SOLVER_TOLERANCE
) -> tuple[float, float]:
	from frappe.utils import flt

	from indian_hrms_compliance.payroll.doctype.salary_structure_assignment.salary_structure_assignment import (
		PERIODS_PER_YEAR,
	)

	target_ctc = flt(target_ctc)
	if target_ctc <= 0:
		return 0.0, 0.0

	def ctc_at(base: float) -> float:
		assignment.base = flt(base, BASE_PRECISION)
		assignment.calculate_ctc_and_gross()
		return flt(assignment.ctc)

	frequency = frappe.get_cached_value("Salary Structure", assignment.salary_structure, "payroll_frequency")
	scale = target_ctc / PERIODS_PER_YEAR.get(frequency, 12)

	low_probe, high_probe = scale / 2, scale
	low_ctc, high_ctc = ctc_at(low_probe), ctc_at(high_probe)
	if high_ctc > low_ctc:
		solved = _solve_on_line(ctc_at, target_ctc, (low_probe, low_ctc), (high_probe, high_ctc), tolerance)
		return solved or _bisect_base_for_ctc(ctc_at, target_ctc, scale, tolerance)

	base, achieved = _bisect_base_for_ctc(ctc_at, target_ctc, scale, tolerance)
	if abs(achieved - high_ctc) <= tolerance:
		base = flt(low_probe, BASE_PRECISION)
		return base, ctc_at(base)

	solved = _solve_on_line(ctc_at, target_ctc, (base / 2, ctc_at(base / 2)), (base, achieved), tolerance)
	return solved or (base, ctc_at(base))


def _solve_on_line(ctc_at, target_ctc: float, low: tuple, high: tuple, tolerance: float):
	from frappe.utils import flt

	(low_base, low_ctc), (high_base, high_ctc) = low, high
	slope = (high_ctc - low_ctc) / (high_base - low_base)
	if slope <= 0:
		return None

	candidate = flt(low_base + (target_ctc - low_ctc) / slope, BASE_PRECISION)
	if candidate < 0:
		return None

	achieved = ctc_at(candidate)
	if abs(achieved - target_ctc) <= tolerance:
		return candidate, achieved


def _bisect_base_for_ctc(ctc_at, target_ctc: float, scale: float, tolerance: float) -> tuple[float, float]:
	from frappe.utils import flt

	low, high = 0.0, scale or 1.0

	for _expansion in range(CTC_SOLVER_BRACKET_EXPANSIONS):
		if ctc_at(high) >= target_ctc:
			break
		low, high = high, high * 2
	else:
		base = flt(high, BASE_PRECISION)
		return base, ctc_at(base)

	for _iteration in range(CTC_SOLVER_MAX_ITERATIONS):
		if high - low <= tolerance:
			break
		mid = (low + high) / 2
		if ctc_at(mid) < target_ctc:
			low = mid
		else:
			high = mid

	base = flt(high, BASE_PRECISION)
	return base, ctc_at(base)


def pay_to(slip, employee) -> dict:
	"""The account a payslip is paid to: the one stored on the slip, whole, so an account never
	goes out with the IFSC of another. A slip submitted before the employee had an account takes
	the approved one from the Employee."""
	if slip.get("bank_account_no"):
		return {
			"bank_name": slip.get("bank_name") or "",
			"account_no": slip.get("bank_account_no"),
			"ifsc": slip.get("ifsc_code") or "",
		}
	employee = employee or {}
	return {
		"bank_name": employee.get("bank_name") or slip.get("bank_name") or "",
		"account_no": employee.get("bank_ac_no") or "",
		"ifsc": employee.get("ifsc_code") or "",
	}
