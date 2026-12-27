# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Month by month for a year: what payroll deducted for PF, ESI, PT, LWF and TDS
(from submitted salary slips, through the company's Statutory Component Mapping)
against what the returns report (PF ECR, ESI monthly contribution, PT return,
LWF return, Form 24Q). A non-zero difference is a month to look into before the
annual returns are filed."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_months, flt, get_first_day, get_last_day, getdate

from indian_hrms_compliance.hr.employee_access import whole_company_only, within_companies
from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
	get_mapping_for_company,
)

# statute: (label, mapping fields whose slip amounts it sums)
STATUTES = {
	"pf": (
		"PF",
		(
			"pf_employee_component",
			"pf_employer_component",
			"eps_component",
			"edli_component",
			"pf_admin_charges_component",
		),
	),
	"esi": ("ESI", ("esi_employee_component", "esi_employer_component")),
	"pt": ("PT", ("pt_component",)),
	"lwf": ("LWF", ("lwf_employee_component", "lwf_employer_component")),
	"tds": ("TDS", ("income_tax_component",)),
}


@within_companies
def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.get("company"):
		frappe.throw(_("Select a Company."))
	whole_company_only()
	from_date = get_first_day(filters.get("from_date") or getdate())
	to_date = get_last_day(filters.get("to_date") or getdate())
	if from_date > to_date:
		frappe.throw(_("From Date must be before To Date."))

	months = []
	month = from_date
	while month <= to_date:
		months.append(month)
		month = add_months(month, 1)

	payroll, gross = get_payroll_amounts(filters.company, from_date, to_date)
	filed = get_filed_amounts(filters.company, from_date, to_date)

	data = []
	for month in months:
		row = frappe._dict({"month": month.strftime("%b %Y"), "gross_pay": flt(gross.get(month), 2)})
		for key in STATUTES:
			row[f"{key}_payroll"] = flt(payroll[key].get(month), 2)
			row[f"{key}_filed"] = flt(filed[key].get(month), 2)
			row[f"{key}_difference"] = flt(row[f"{key}_payroll"] - row[f"{key}_filed"], 2)
		data.append(row)
	return get_columns(), data, get_message(filters.company)


def get_payroll_amounts(company, from_date, to_date):
	"""({statute: {month: amount}}, {month: gross pay}) from submitted slips."""
	mapping = get_mapping_for_company(company)
	component_statute = {}
	if mapping:
		for key, (_label, fields) in STATUTES.items():
			for field in fields:
				if mapping.get(field):
					component_statute[mapping.get(field)] = key

	slips = frappe.get_all(
		"Salary Slip",
		filters={"company": company, "docstatus": 1, "start_date": ("between", [from_date, to_date])},
		fields=["name", "start_date", "gross_pay"],
	)
	gross = defaultdict(float)
	slip_month = {}
	for slip in slips:
		month = get_first_day(slip.start_date)
		slip_month[slip.name] = month
		gross[month] += flt(slip.gross_pay)

	amounts = {key: defaultdict(float) for key in STATUTES}
	if slips and component_statute:
		for row in frappe.get_all(
			"Salary Detail",
			filters={
				"parenttype": "Salary Slip",
				"parent": ("in", list(slip_month)),
				"salary_component": ("in", list(component_statute)),
			},
			fields=["parent", "salary_component", "amount"],
		):
			amounts[component_statute[row.salary_component]][slip_month[row.parent]] += flt(row.amount)
	return amounts, gross


def get_filed_amounts(company, from_date, to_date):
	"""{statute: {month: amount}} from returns that are not cancelled. A return
	covering several months counts in its last month."""
	filed = {key: defaultdict(float) for key in STATUTES}
	live = ("!=", "Cancelled")

	for doc in frappe.get_all(
		"PF ECR Filing",
		filters={"company": company, "filing_status": live, "wage_month": ("between", [from_date, to_date])},
		fields=["wage_month", "total_remittance"],
	):
		filed["pf"][get_first_day(doc.wage_month)] += flt(doc.total_remittance)

	for doc in frappe.get_all(
		"ESI Monthly Contribution",
		filters={"company": company, "filing_status": live, "wage_month": ("between", [from_date, to_date])},
		fields=["wage_month", "total_contribution"],
	):
		filed["esi"][get_first_day(doc.wage_month)] += flt(doc.total_contribution)

	for doctype, key, field in (
		("Professional Tax Return", "pt", "total_pt_collected"),
		("LWF Return", "lwf", "total_contribution"),
	):
		for doc in frappe.get_all(
			doctype,
			filters={"company": company, "filing_status": live, "period_end": ("between", [from_date, to_date])},
			fields=["period_end", field],
		):
			filed[key][get_first_day(doc.period_end)] += flt(doc.get(field))

	for doc in frappe.get_all(
		"TDS Return Form 24Q",
		filters={"company": company, "filing_status": live},
		fields=["fiscal_year", "quarter", "total_tax_deducted"],
	):
		month = quarter_last_month(doc.fiscal_year, doc.quarter)
		if month and from_date <= month <= to_date:
			filed["tds"][month] += flt(doc.total_tax_deducted)
	return filed


def quarter_last_month(fiscal_year, quarter):
	"""First day of the quarter's last month: Q1 June, Q2 September, Q3 December,
	Q4 March, counted from the fiscal year's start."""
	start = frappe.get_cached_value("Fiscal Year", fiscal_year, "year_start_date") if fiscal_year else None
	number = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4}.get((quarter or "").strip().upper()[:2])
	if not start or not number:
		return None
	return get_first_day(add_months(getdate(start), 3 * number - 1))


def get_columns():
	columns = [
		{"fieldname": "month", "label": _("Month"), "fieldtype": "Data", "width": 100},
		{"fieldname": "gross_pay", "label": _("Gross Pay"), "fieldtype": "Currency", "width": 130},
	]
	for key, (label, _fields) in STATUTES.items():
		columns += [
			{"fieldname": f"{key}_payroll", "label": _("{0} in Payroll").format(_(label)), "fieldtype": "Currency", "width": 120},
			{"fieldname": f"{key}_filed", "label": _("{0} in Return").format(_(label)), "fieldtype": "Currency", "width": 120},
			{"fieldname": f"{key}_difference", "label": _("{0} Difference").format(_(label)), "fieldtype": "Currency", "width": 120},
		]
	return columns


def get_message(company):
	if get_mapping_for_company(company):
		return None
	return _(
		"{0} has no Statutory Component Mapping, so payroll amounts are blank. Set one up to compare them with the returns."
	).format(frappe.bold(company))
