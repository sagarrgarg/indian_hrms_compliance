import frappe

# Salary Component.type -> the structure / slip table holding its rows.
COMPONENT_TYPE_TO_PARENTFIELD = {"Earning": "earnings", "Deduction": "deductions"}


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
