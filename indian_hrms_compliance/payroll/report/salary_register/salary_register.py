# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import json
import os

import frappe
from frappe import _
from frappe.utils import flt, formatdate, get_first_day, getdate

import erpnext

from indian_hrms_compliance.hr.employee_access import people_of_hr, with_own_company, within_companies
from indian_hrms_compliance.hr.employee_facts import read_once

salary_slip = frappe.qb.DocType("Salary Slip")
salary_detail = frappe.qb.DocType("Salary Detail")
salary_component = frappe.qb.DocType("Salary Component")


@within_companies
def execute(filters=None):
	if not filters:
		filters = {}

	currency = None
	if filters.get("currency"):
		currency = filters.get("currency")
	company_currency = erpnext.get_company_currency(filters.get("company"))

	salary_slips = get_salary_slips(filters, company_currency)
	if not salary_slips:
		return [], []

	earning_types, ded_types = get_earning_and_deduction_types(salary_slips)
	groups = _group_earnings(earning_types)
	columns = get_columns(groups["wages"], ded_types, groups)

	ss_earning_map = get_salary_slip_details(salary_slips, currency, company_currency, "earnings")
	ss_ded_map = get_salary_slip_details(salary_slips, currency, company_currency, "deductions")
	# Employer PF admin, EDLI, Gratuity... kept on the slip's hidden provisions table.
	ss_provision_map = get_salary_slip_details(
		salary_slips, currency, company_currency, "employer_provisions"
	)
	ss_accrued_map = _accrued_benefits_map(salary_slips, currency, company_currency)
	if any(ss_accrued_map.values()):
		groups["accrued"] = True
		columns = get_columns(groups["wages"], ded_types, groups)

	doj_map = get_employee_doj_map()
	paid_leave = _paid_leave_days(salary_slips, _get_lwp_leave_types())

	# Optional Bank include / Exclude filters (matches the Bank Statement download).
	only_bank = (filters.get("bank") or "").strip()
	exclude_bank = (filters.get("exclude_bank") or "").strip()
	emp_bank = _employee_bank_map(salary_slips) if (only_bank or exclude_bank) else {}
	emp_branch = _employee_branch_map(salary_slips)

	data = []
	for ss in salary_slips:
		if only_bank or exclude_bank:
			row_bank = ss.bank_name or emp_bank.get(ss.employee) or ""
			if only_bank and row_bank != only_bank:
				continue
			if exclude_bank and row_bank == exclude_bank:
				continue
		row = {
			"salary_slip_id": ss.name,
			"employee": ss.employee,
			"employee_name": ss.employee_name,
			"data_of_joining": doj_map.get(ss.employee),
			"branch": ss.branch or emp_branch.get(ss.employee),
			"department": ss.department,
			"designation": ss.designation,
			"company": ss.company,
			"start_date": ss.start_date,
			"end_date": ss.end_date,
			# Attendance split, shown separately: paid earned/other leave (EL),
			# unpaid leave (LWP) and unauthorised absence (Absent) are distinct.
			"earned_leave": paid_leave[ss.name],
			"leave_without_pay": ss.leave_without_pay,
			"absent_days": ss.absent_days,
			"payment_days": ss.payment_days,
			"currency": currency or company_currency,
			"total_loan_repayment": ss.total_loan_repayment,
		}

		update_column_width(row, columns)

		earned = ss_earning_map.get(ss.name, {})
		provided = ss_provision_map.get(ss.name, {})
		for e in earning_types:
			amount = flt(earned.get(e)) + flt(provided.get(e))
			row.update({frappe.scrub(e): amount or None})

		for d in ded_types:
			row.update({frappe.scrub(d): ss_ded_map.get(ss.name, {}).get(d)})

		# Gross column shows Gross Wages (excludes paid-but-not-wages heads such as
		# the Statutory Bonus advance, which still appear in their own earning
		# column and in Net Pay). Fall back to gross_pay on pre-back-fill slips.
		gw = flt(ss.gross_wages) if ss.get("gross_wages") is not None else flt(ss.gross_pay)

		rate = flt(ss.exchange_rate) if currency == company_currency else 1
		row.update(
			{
				"gross_pay": gw * rate,
				"gross_pay_total": flt(ss.gross_pay) * rate,
				"total_deduction": (flt(ss.total_deduction) + flt(ss.total_loan_repayment)) * rate,
				"net_pay": flt(ss.net_pay) * rate,
			}
		)
		# Cost to company, same blocks as the Employee CTC Break-up report:
		# Gross Pay + employer contributions + flexible benefits accrued = CTC;
		# + provisions (Gratuity) = Total Cost. The slip's GL expenses all of it
		# except accrued benefits, which are booked when they are paid out.
		employer = sum(flt(row.get(frappe.scrub(e))) for e in groups["employer"])
		provisions = sum(flt(row.get(frappe.scrub(e))) for e in groups["provisions"])
		accrued = flt(ss_accrued_map.get(ss.name))
		row.update(
			{
				"employer_contributions": employer,
				"benefits_accrued": accrued or None,
				"ctc": row["gross_pay_total"] + employer + accrued,
				"total_cost": row["gross_pay_total"] + employer + accrued + provisions,
			}
		)

		data.append(row)

	return columns, data


def _employee_bank_map(salary_slips):
	"""employee -> bank_name, used to resolve the bank when the slip didn't cache it."""
	emps = list({ss.employee for ss in salary_slips if ss.employee})
	if not emps:
		return {}
	return {
		r.name: r.bank_name
		for r in frappe.get_all("Employee", filters={"name": ["in", emps]}, fields=["name", "bank_name"])
	}


def _employee_branch_map(salary_slips):
	"""employee -> branch, used when the slip itself has no branch (e.g. the branch
	was set on the Employee after the slip was made)."""
	emps = list({ss.employee for ss in salary_slips if ss.employee and not ss.branch})
	if not emps:
		return {}
	return {
		r.name: r.branch
		for r in frappe.get_all("Employee", filters={"name": ["in", emps]}, fields=["name", "branch"])
	}


def get_earning_and_deduction_types(salary_slips):
	salary_component_and_type = {_("Earning"): [], _("Deduction"): []}

	for salary_component in get_salary_components(salary_slips):
		component_type = get_salary_component_type(salary_component)
		salary_component_and_type[_(component_type)].append(salary_component)

	return sorted(salary_component_and_type[_("Earning")]), sorted(salary_component_and_type[_("Deduction")])


def _accrued_benefits_map(salary_slips, currency, company_currency):
	"""slip -> flexible benefits accrued this cycle (paid later on claim or at year
	end): part of CTC, not of this slip's pay."""
	rows = frappe.get_all(
		"Employee Benefit Detail",
		filters={
			"parenttype": "Salary Slip",
			"parentfield": "accrued_benefits",
			"parent": ["in", [ss.name for ss in salary_slips]],
		},
		fields=["parent", "amount"],
	)
	rate = {}
	if currency == company_currency:
		rate = {ss.name: flt(ss.exchange_rate) or 1 for ss in salary_slips}
	out = {}
	for r in rows:
		out[r.parent] = flt(out.get(r.parent)) + flt(r.amount) * rate.get(r.parent, 1)
	return out


def _group_earnings(earning_types):
	"""Split earning components into the blocks the CTC report uses:
	wages, bonus (Exclude from Gross Wages), employer contributions (statistical)
	and provisions (statistical and Exclude from CTC, e.g. Gratuity)."""
	meta = frappe.get_meta("Salary Component")
	fields = ["name", "statistical_component"]
	fields += [f for f in ("exclude_from_ctc", "exclude_from_gross_wages") if meta.has_field(f)]
	flags = {
		c.name: c
		for c in frappe.get_all(
			"Salary Component", filters={"name": ["in", earning_types or [""]]}, fields=fields
		)
	}
	groups = {"wages": [], "bonus": [], "employer": [], "provisions": []}
	for e in earning_types:
		f = flags.get(e) or frappe._dict()
		if f.statistical_component:
			groups["provisions" if f.get("exclude_from_ctc") else "employer"].append(e)
		elif f.get("exclude_from_gross_wages"):
			groups["bonus"].append(e)
		else:
			groups["wages"].append(e)
	return groups


def update_column_width(row, columns):
	# Widen a column once any row has a value for it. Looked up by fieldname,
	# not position, so adding a column doesn't shift which one gets widened.
	for col in columns:
		if col.get("fieldname") in ("branch", "department", "designation") and row.get(col["fieldname"]):
			col["width"] = 120


def get_columns(earning_types, ded_types, groups=None):
	"""earning_types are the wage earnings; groups (from _group_earnings) adds the
	bonus, employer-contribution and provision blocks and the cost columns."""
	groups = groups or {}

	def money(label, fieldname, width=120):
		return {
			"label": label,
			"fieldname": fieldname,
			"fieldtype": "Currency",
			"options": "currency",
			"width": width,
		}

	columns = [
		{
			"label": _("Salary Slip ID"),
			"fieldname": "salary_slip_id",
			"fieldtype": "Link",
			"options": "Salary Slip",
			"width": 150,
		},
		{
			"label": _("Employee"),
			"fieldname": "employee",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 120,
		},
		{
			"label": _("Employee Name"),
			"fieldname": "employee_name",
			"fieldtype": "Data",
			"width": 140,
		},
		{
			"label": _("Date of Joining"),
			"fieldname": "data_of_joining",
			"fieldtype": "Date",
			"width": 80,
		},
		{
			"label": _("Branch"),
			"fieldname": "branch",
			"fieldtype": "Link",
			"options": "Branch",
			"width": -1,
		},
		{
			"label": _("Department"),
			"fieldname": "department",
			"fieldtype": "Link",
			"options": "Department",
			"width": -1,
		},
		{
			"label": _("Designation"),
			"fieldname": "designation",
			"fieldtype": "Link",
			"options": "Designation",
			"width": 120,
		},
		{
			"label": _("Company"),
			"fieldname": "company",
			"fieldtype": "Link",
			"options": "Company",
			"width": 120,
		},
		{
			"label": _("Start Date"),
			"fieldname": "start_date",
			"fieldtype": "Data",
			"width": 80,
		},
		{
			"label": _("End Date"),
			"fieldname": "end_date",
			"fieldtype": "Data",
			"width": 80,
		},
		{
			"label": _("Earned/Paid Leave"),
			"fieldname": "earned_leave",
			"fieldtype": "Float",
			"width": 50,
		},
		{
			"label": _("Leave Without Pay"),
			"fieldname": "leave_without_pay",
			"fieldtype": "Float",
			"width": 50,
		},
		{
			"label": _("Absent Days"),
			"fieldname": "absent_days",
			"fieldtype": "Float",
			"width": 50,
		},
		{
			"label": _("Payment Days"),
			"fieldname": "payment_days",
			"fieldtype": "Float",
			"width": 120,
		},
	]

	for earning in earning_types:
		columns.append(
			{
				"label": earning,
				"fieldname": frappe.scrub(earning),
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			}
		)

	columns.append(money(_("Gross Wages"), "gross_pay"))
	for bonus in groups.get("bonus") or []:
		columns.append(money(bonus, frappe.scrub(bonus)))
	columns.append(money(_("Gross Pay"), "gross_pay_total"))

	for deduction in ded_types:
		columns.append(
			{
				"label": deduction,
				"fieldname": frappe.scrub(deduction),
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			}
		)

	if "lending" in frappe.get_installed_apps():
		columns.append(
			{
				"label": _("Loan Repayment"),
				"fieldname": "total_loan_repayment",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			}
		)

	columns.extend(
		[
			{
				"label": _("Total Deduction"),
				"fieldname": "total_deduction",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
			{
				"label": _("Net Pay"),
				"fieldname": "net_pay",
				"fieldtype": "Currency",
				"options": "currency",
				"width": 120,
			},
			*[money(e, frappe.scrub(e)) for e in groups.get("employer") or []],
			money(_("Employer Contributions"), "employer_contributions", 140),
			*([money(_("Benefits Accrued"), "benefits_accrued")] if groups.get("accrued") else []),
			money(_("CTC"), "ctc"),
			*[money(e, frappe.scrub(e)) for e in groups.get("provisions") or []],
			money(_("Total Cost"), "total_cost"),
			{
				"label": _("Currency"),
				"fieldtype": "Data",
				"fieldname": "currency",
				"options": "Currency",
				"hidden": 1,
			},
		]
	)
	return columns


def get_salary_components(salary_slips):
	return (
		frappe.qb.from_(salary_detail)
		.where((salary_detail.amount != 0) & (salary_detail.parent.isin([d.name for d in salary_slips])))
		.select(salary_detail.salary_component)
		.distinct()
	).run(pluck=True)


def get_salary_component_type(salary_component):
	return frappe.db.get_value("Salary Component", salary_component, "type", cache=True)


def get_salary_slips(filters, company_currency):
	doc_status = {"Draft": 0, "Submitted": 1, "Cancelled": 2}

	query = frappe.qb.from_(salary_slip).select(salary_slip.star)

	readable = people_of_hr(frappe.session.user)
	if readable is not None:
		query = query.where(salary_slip.employee.isin(list(readable) or [""]))

	if filters.get("docstatus"):
		query = query.where(salary_slip.docstatus == doc_status[filters.get("docstatus")])

	if filters.get("from_date"):
		query = query.where(salary_slip.start_date >= filters.get("from_date"))

	if filters.get("to_date"):
		query = query.where(salary_slip.end_date <= filters.get("to_date"))

	if filters.get("company"):
		query = query.where(salary_slip.company == filters.get("company"))

	if filters.get("employee"):
		query = query.where(salary_slip.employee == filters.get("employee"))

	if filters.get("currency") and filters.get("currency") != company_currency:
		query = query.where(salary_slip.currency == filters.get("currency"))

	if filters.get("department"):
		query = query.where(salary_slip.department == filters["department"])

	if filters.get("designation"):
		query = query.where(salary_slip.designation == filters["designation"])

	if filters.get("branch"):
		# Slips without a saved branch fall back to the employee's branch,
		# same as the Branch column shows.
		branch_emps = frappe.get_all("Employee", filters={"branch": filters["branch"]}, pluck="name")
		cond = salary_slip.branch == filters["branch"]
		if branch_emps:
			cond = cond | (
				(salary_slip.branch.isnull() | (salary_slip.branch == ""))
				& salary_slip.employee.isin(branch_emps)
			)
		query = query.where(cond)

	salary_slips = query.run(as_dict=1)

	return salary_slips or []


def get_employee_doj_map():
	employee = frappe.qb.DocType("Employee")

	result = (frappe.qb.from_(employee).select(employee.name, employee.date_of_joining)).run()

	return frappe._dict(result)


def get_salary_slip_details(salary_slips, currency, company_currency, component_type):
	salary_slips = [ss.name for ss in salary_slips]

	result = (
		frappe.qb.from_(salary_slip)
		.join(salary_detail)
		.on(salary_slip.name == salary_detail.parent)
		.where((salary_detail.parent.isin(salary_slips)) & (salary_detail.parentfield == component_type))
		.select(
			salary_detail.parent,
			salary_detail.salary_component,
			salary_detail.amount,
			salary_slip.exchange_rate,
		)
	).run(as_dict=1)

	ss_map = {}

	for d in result:
		ss_map.setdefault(d.parent, frappe._dict()).setdefault(d.salary_component, 0.0)
		if currency == company_currency:
			ss_map[d.parent][d.salary_component] += flt(d.amount) * flt(
				d.exchange_rate if d.exchange_rate else 1
			)
		else:
			ss_map[d.parent][d.salary_component] += flt(d.amount)

	return ss_map


# ---------------------------------------------------------------------------
# Statutory Salary / Wages Register  (landscape PDF, employee-wise)
# ---------------------------------------------------------------------------

# Employer-contribution component classification (name-based, case-insensitive).
_EMPLOYER_PF_HINTS = ("employer provident", "employer pf", "employer's provident", "employer p f")
_EMPLOYER_ESI_HINTS = ("employer esi", "employer state insurance", "employer's esi", "employer e s i")
_EMPLOYER_LWF_HINTS = ("employer lwf", "employer labour welfare", "labour welfare fund - employer")

def _eps_share(employer_pf, employee, wage_month_start):
	"""Pension (EPS) part of the employer PF, worked the way the PF ECR works it:
	8.33% of the wages up to the ceiling in force that month, and nil when the
	member is outside EPS (excluded or 58+)."""
	from indian_hrms_compliance.overrides import pf_ecr_generator as pfg

	return pfg.split_pf(
		0,
		0,
		pfg.pf_wage_ceiling_for_month(wage_month_start),
		pfg.pf_settings(),
		eps_member=pfg.eps_eligible(employee, wage_month_start),
		employer_pf=employer_pf,
	)["eps_contribution"]


def _employer_kind(name):
	n = (name or "").lower()
	if any(h in n for h in _EMPLOYER_PF_HINTS):
		return "pf"
	if any(h in n for h in _EMPLOYER_ESI_HINTS):
		return "esi"
	if any(h in n for h in _EMPLOYER_LWF_HINTS):
		return "lwf"
	return None


def _get_lwp_leave_types():
	return set(frappe.get_all("Leave Type", filters={"is_lwp": 1}, pluck="name"))


def _paid_leave_days(slips, lwp_types) -> dict:
	"""{slip: days of approved paid leave (non-LWP) within its period}, one query for all slips."""
	if not slips:
		return {}
	applications = {}
	for a in frappe.get_all(
		"Leave Application",
		filters={
			"employee": ["in", list({s.employee for s in slips})],
			"status": "Approved",
			"docstatus": 1,
			"from_date": ["<=", max(getdate(s.end_date) for s in slips)],
			"to_date": [">=", min(getdate(s.start_date) for s in slips)],
		},
		fields=["employee", "from_date", "to_date", "total_leave_days", "leave_type"],
	):
		if a.leave_type not in lwp_types:
			applications.setdefault(a.employee, []).append(a)

	out = {}
	for s in slips:
		total = 0.0
		for a in applications.get(s.employee, ()):
			a_fd, a_td = getdate(a.from_date), getdate(a.to_date)
			# clip the application to the slip's period, then scale total_leave_days
			clipped = (min(a_td, getdate(s.end_date)) - max(a_fd, getdate(s.start_date))).days + 1
			if clipped > 0:
				total += flt(a.total_leave_days) * (clipped / ((a_td - a_fd).days + 1))
		out[s.name] = round(total, 2)
	return out


def _get_company_header(company):
	c = frappe.db.get_value(
		"Company",
		company,
		[
			"company_name",
			"pan",
			"pf_establishment_code",
			"esic_establishment_code",
			"lwf_establishment_code",
		],
		as_dict=True,
	) or frappe._dict()
	addr_name = frappe.db.get_value(
		"Dynamic Link",
		{"link_doctype": "Company", "link_name": company, "parenttype": "Address"},
		"parent",
	)
	address = ""
	if addr_name:
		a = frappe.db.get_value(
			"Address", addr_name, ["address_line1", "city", "state", "pincode"], as_dict=True
		)
		if a:
			parts = [a.address_line1, a.city, a.state, a.pincode]
			address = ", ".join(p for p in parts if p)
	c["address"] = address
	c["name"] = company
	return c


def _period_label(from_date):
	d = getdate(from_date)
	return d.strftime("%B, %Y")


def _inr(v):
	"""Indian-grouped number, 2 decimals, no currency symbol. Blank for zero."""
	v = flt(v)
	if v == 0:
		return ""
	neg = v < 0
	s = "{:.2f}".format(abs(v))
	intp, dec = s.split(".")
	if len(intp) > 3:
		last3 = intp[-3:]
		rest = intp[:-3]
		import re

		rest = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", rest)
		intp = rest + "," + last3
	out = intp + "." + dec
	return ("-" + out) if neg else out


def _gross_wages_excluded_components():
	"""Salary Components that are PAID but excluded from Gross Wages (e.g. the
	monthly Statutory Bonus, an advance against annual bonus under the Payment of
	Bonus Act). Returns an empty set if the flag field isn't installed yet, so
	callers degrade to the old behaviour on an un-migrated site."""
	if not frappe.get_meta("Salary Component").has_field("exclude_from_gross_wages"):
		return set()
	return set(
		frappe.get_all("Salary Component", filters={"exclude_from_gross_wages": 1}, pluck="name")
	)


@frappe.whitelist()
def get_wages_register_html(filters=None):
	"""Render the employee-wise statutory Salary / Wages Register as a
	standalone, print-ready (landscape) HTML document."""
	context = _wages_register_context(filters)
	template = _read_template("wages_register.html")
	return frappe.render_template(template, context)


def _parse_filters(filters):
	if isinstance(filters, str):
		filters = json.loads(filters)
	return frappe._dict(filters or {})


def _check_may_see_pay():
	"""The register and the summary carry everybody's pay: for whoever may run the report."""
	if not frappe.has_permission("Salary Slip", "report") or not frappe.get_doc(
		"Report", "Salary Register"
	).is_permitted():
		frappe.throw(_("You are not allowed to see the salary register."), frappe.PermissionError)


def _wages_register_context(filters):
	_check_may_see_pay()
	filters = with_own_company(_parse_filters(filters))

	company = filters.get("company")
	company_currency = erpnext.get_company_currency(company) if company else None

	slips = get_salary_slips(filters, company_currency)
	if not slips:
		frappe.throw(_("No salary slips found for the selected filters."))
	with read_once({s.employee for s in slips}):
		return _wages_register_of(slips, filters, company, company_currency)


def _wages_register_of(slips, filters, company, company_currency):
	# full component rows (incl. statistical) per slip, in idx order
	slip_names = [s.name for s in slips]
	detail_rows = frappe.get_all(
		"Salary Detail",
		filters={"parent": ["in", slip_names]},
		fields=[
			"parent",
			"parentfield",
			"salary_component",
			"amount",
			"default_amount",
			"statistical_component",
			"do_not_include_in_total",
			"idx",
		],
		order_by="parentfield, idx asc",
	)

	details = {}  # slip -> {"earn":[rows], "ded":[rows]}
	for r in detail_rows:
		bucket = details.setdefault(r.parent, {"earn": [], "ded": []})
		key = "earn" if r.parentfield == "earnings" else "ded"
		bucket[key].append(r)

	# Paid-but-not-wages heads (e.g. Statutory Bonus advance): kept out of the
	# wage columns and the Gross, shown in a separate "Bonus (Advance)" column.
	excluded = _gross_wages_excluded_components()

	# discover ordered, dynamic column sets
	earn_cols, ded_cols = [], []
	has_employer = {"pf": False, "esi": False, "lwf": False}
	for s in slips:
		d = details.get(s.name, {"earn": [], "ded": []})
		for r in d["earn"]:
			kind = _employer_kind(r.salary_component)
			if kind:
				has_employer[kind] = True
				continue
			if r.statistical_component or r.do_not_include_in_total:
				continue
			if r.salary_component in excluded:
				continue
			if r.salary_component not in earn_cols:
				earn_cols.append(r.salary_component)
		for r in d["ded"]:
			if r.statistical_component or r.do_not_include_in_total:
				continue
			if r.salary_component not in ded_cols:
				ded_cols.append(r.salary_component)

	emp_cols = []
	if has_employer["pf"]:
		emp_cols += ["Pension (EPS)", "EPF Difference"]
	if has_employer["esi"]:
		emp_cols += ["ESI (Employer)"]
	if has_employer["lwf"]:
		emp_cols += ["LWF (Employer)"]

	emp_fields = [
		"employee_name",
		"father_or_husband_name",
		"designation",
		"branch",
		"provident_fund_account",
		"uan_number",
		"esic_ip_number",
		"date_of_joining",
	]

	rows = []
	totals = frappe._dict(
		rate={c: 0.0 for c in earn_cols},
		rate_total=0.0,
		earn={c: 0.0 for c in earn_cols},
		gross=0.0,
		bonus=0.0,
		ded={c: 0.0 for c in ded_cols},
		ded_total=0.0,
		emp={c: 0.0 for c in emp_cols},
		emp_total=0.0,
		net=0.0,
	)

	paid_leave = _paid_leave_days(slips, _get_lwp_leave_types())
	employees = {
		row.name: row
		for row in frappe.get_all(
			"Employee",
			filters={"name": ["in", list({s.employee for s in slips})]},
			fields=["name", *emp_fields],
		)
	}

	for i, s in enumerate(slips, start=1):
		d = details.get(s.name, {"earn": [], "ded": []})
		emp = employees.get(s.employee) or frappe._dict()

		rate = {c: 0.0 for c in earn_cols}
		earn = {c: 0.0 for c in earn_cols}
		empl = {c: 0.0 for c in emp_cols}
		employer_pf_amt = 0.0
		bonus = 0.0

		for r in d["earn"]:
			kind = _employer_kind(r.salary_component)
			if kind == "pf":
				employer_pf_amt += flt(r.amount)
				continue
			if kind == "esi":
				if "ESI (Employer)" in empl:
					empl["ESI (Employer)"] += flt(r.amount)
				continue
			if kind == "lwf":
				if "LWF (Employer)" in empl:
					empl["LWF (Employer)"] += flt(r.amount)
				continue
			if r.statistical_component or r.do_not_include_in_total:
				continue
			if r.salary_component in excluded:
				# Paid, but a bonus advance — segregated from wages/gross.
				bonus += flt(r.amount)
				continue
			if r.salary_component in rate:
				rate[r.salary_component] += flt(r.default_amount)
				earn[r.salary_component] += flt(r.amount)

		if employer_pf_amt and "Pension (EPS)" in empl:
			pension = _eps_share(employer_pf_amt, s.employee, s.start_date)
			empl["Pension (EPS)"] += pension
			empl["EPF Difference"] += employer_pf_amt - pension

		ded = {c: 0.0 for c in ded_cols}
		for r in d["ded"]:
			if r.statistical_component or r.do_not_include_in_total:
				continue
			if r.salary_component in ded:
				ded[r.salary_component] += flt(r.amount)

		rate_total = sum(rate.values())
		emp_total = sum(empl.values())
		ded_total = flt(s.total_deduction) + flt(s.total_loan_repayment)
		# Gross Wages excludes the bonus advance; fall back to gross_pay-bonus on a
		# slip that predates the derived field (before the back-fill patch ran).
		gross = flt(s.gross_wages) if s.get("gross_wages") is not None else (flt(s.gross_pay) - bonus)
		net = flt(s.net_pay)

		row = frappe._dict(
			sno=i,
			salary_slip=s.name,
			employee=s.employee,
			employee_name=emp.employee_name or s.employee_name,
			father_or_husband_name=emp.father_or_husband_name or "",
			designation=emp.designation or s.designation or "",
			branch=s.branch or emp.branch or "",
			pf_no=emp.provident_fund_account or "",
			esic_no=emp.esic_ip_number or "",
			uan=emp.uan_number or "",
			doj=formatdate(emp.date_of_joining) if emp.date_of_joining else "",
			doj_date=getdate(emp.date_of_joining) if emp.date_of_joining else None,
			wd=flt(s.total_working_days),
			el=paid_leave[s.name],
			lwp=flt(s.leave_without_pay),
			absent=flt(s.absent_days),
			pd=flt(s.payment_days),
			rate=rate,
			rate_total=rate_total,
			earn=earn,
			gross=gross,
			bonus=bonus,
			ded=ded,
			ded_total=ded_total,
			emp=empl,
			emp_total=emp_total,
			net=net,
		)
		rows.append(row)

		for c in earn_cols:
			totals.rate[c] += rate[c]
			totals.earn[c] += earn[c]
		for c in ded_cols:
			totals.ded[c] += ded[c]
		for c in emp_cols:
			totals.emp[c] += empl[c]
		totals.rate_total += rate_total
		totals.gross += gross
		totals.bonus += bonus
		totals.ded_total += ded_total
		totals.emp_total += emp_total
		totals.net += net

	# drop all-zero component columns (e.g. a TDS row that is 0 for everyone)
	earn_cols = [c for c in earn_cols if totals.rate[c] or totals.earn[c]]
	ded_cols = [c for c in ded_cols if totals.ded[c]]
	emp_cols = [c for c in emp_cols if totals.emp[c]]

	return {
		"company": _get_company_header(company),
		"period_label": _period_label(filters.get("from_date")),
		"branch": filters.get("branch") or "",
		"from_date": formatdate(filters.get("from_date")),
		"to_date": formatdate(filters.get("to_date")),
		"earn_cols": earn_cols,
		"ded_cols": ded_cols,
		"emp_cols": emp_cols,
		# Only show the "Bonus (Advance)" column when some slip actually has one.
		"has_bonus": bool(totals.bonus),
		"rows": rows,
		"totals": totals,
		"currency": company_currency,
		"printed_on": formatdate(frappe.utils.nowdate()),
		"inr": _inr,
	}


def _read_template(name):
	path = os.path.join(os.path.dirname(__file__), name)
	with open(path, encoding="utf-8") as f:
		return f.read()


# ---------------------------------------------------------------------------
# Consolidated "Grand Total of Salary / Wages" summary  (company + period)
# ---------------------------------------------------------------------------


def _is_vpf(component_name):
	n = (component_name or "").lower()
	return "voluntary" in n or n == "vpf" or "vpf" in n


def _is_pf_employee(component_name):
	n = (component_name or "").lower()
	return (
		("provident fund" in n or n == "pf" or "epf" in n)
		and "employer" not in n
		and "voluntary" not in n
		and "loan" not in n
	)


def _is_esi_employee(component_name):
	n = (component_name or "").lower()
	return ("state insurance" in n or "esi" in n) and "employer" not in n


@frappe.whitelist()
def get_payroll_summary_html(filters=None):
	"""Render the company-wise, period-wise consolidated payroll grand-total
	summary (earnings, deductions, employer contributions, PF challan heads,
	ESIC challan) as a print-ready HTML document.

	All figures are derived from the ACTUAL Salary Slip component amounts so
	the sheet is internally consistent (Employer Contributions == the PF/ESIC
	detail boxes) and matches the money actually deducted/contributed. PF/ESI
	statutory RATES (EPS, EDLI, admin, ESI %) are read from HR Settings via
	the ECR/ESI generators; only the wage bases come from the slips (which
	auto-respects the PF ceiling when the structure restricts PF to it)."""
	context = _payroll_summary_context(filters)
	template = _read_template("payroll_summary.html")
	return frappe.render_template(template, context)


def _with_components(slips):
	"""The slips with their earnings and deductions, read in one query: loading every slip as a
	document took a dozen queries each."""
	rows = {}
	for row in frappe.get_all(
		"Salary Detail",
		filters={"parent": ["in", [s.name for s in slips]], "parenttype": "Salary Slip"},
		fields=["*"],
		order_by="idx asc",
	):
		rows.setdefault((row.parent, row.parentfield), []).append(row)
	for s in slips:
		s.earnings = rows.get((s.name, "earnings"), [])
		s.deductions = rows.get((s.name, "deductions"), [])
	return slips


def _payroll_summary_context(filters):
	_check_may_see_pay()
	filters = with_own_company(_parse_filters(filters))

	company = filters.get("company")
	company_currency = erpnext.get_company_currency(company) if company else None

	slips_meta = get_salary_slips(filters, company_currency)
	if not slips_meta:
		frappe.throw(_("No salary slips found for the selected filters."))
	with read_once({s.employee for s in slips_meta}):
		return _payroll_summary_of(slips_meta, filters, company)


def _payroll_summary_of(slips_meta, filters, company):
	slip_docs = _with_components(slips_meta)

	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)
	from indian_hrms_compliance.overrides import esi_generator as esig
	from indian_hrms_compliance.overrides import pf_ecr_generator as pfg

	mapping = get_mapping_for_company(company)
	pf_emp_comp = mapping.pf_employee_component if mapping else None
	esi_emp_comp = mapping.esi_employee_component if mapping else None

	# --- pass over slips: earnings/deductions totals + actual statutory amts
	excluded = _gross_wages_excluded_components()
	earn_tot, ded_tot = {}, {}
	gross = ded_total = net = bonus_tot = 0.0
	lwf_employer_total = 0.0
	per_pf = {}  # (employee, wage month) -> PF amounts, added up across that month's slips
	per_esi = []  # (employee, employee share, employer share, wage bases) per slip with ESI

	for d in slip_docs:
		slip_pf_emp = slip_vpf = slip_er_pf = 0.0
		slip_esi_emp = slip_er_esi = slip_lwf_er = 0.0

		for r in d.earnings:
			kind = _employer_kind(r.salary_component)
			if kind == "pf":
				slip_er_pf += flt(r.amount)
				continue
			if kind == "esi":
				slip_er_esi += flt(r.amount)
				continue
			if kind == "lwf":
				slip_lwf_er += flt(r.amount)
				continue
			if r.statistical_component or r.do_not_include_in_total:
				continue
			if r.salary_component in excluded:
				# Paid advance bonus — shown as its own line, out of wage earnings.
				bonus_tot += flt(r.amount)
				continue
			earn_tot[r.salary_component] = earn_tot.get(r.salary_component, 0.0) + flt(r.amount)

		for r in d.deductions:
			kind = _employer_kind(r.salary_component)
			if kind == "pf":
				slip_er_pf += flt(r.amount)
				continue
			if kind == "esi":
				slip_er_esi += flt(r.amount)
				continue
			if kind == "lwf":
				slip_lwf_er += flt(r.amount)
				continue
			if r.statistical_component or r.do_not_include_in_total:
				continue
			name = r.salary_component
			ded_tot[name] = ded_tot.get(name, 0.0) + flt(r.amount)
			if _is_vpf(name):
				slip_vpf += flt(r.amount)
			elif (pf_emp_comp and name == pf_emp_comp) or (not pf_emp_comp and _is_pf_employee(name)):
				slip_pf_emp += flt(r.amount)
			elif (esi_emp_comp and name == esi_emp_comp) or (not esi_emp_comp and _is_esi_employee(name)):
				slip_esi_emp += flt(r.amount)

		gross += flt(d.gross_wages) if d.get("gross_wages") is not None else flt(d.gross_pay)
		ded_total += flt(d.total_deduction) + flt(d.get("total_loan_repayment"))
		net += flt(d.net_pay)
		lwf_employer_total += slip_lwf_er
		if slip_pf_emp or slip_er_pf:
			month = get_first_day(d.start_date)
			member = per_pf.setdefault(
				(d.employee, month),
				{
					"deducted": 0.0,
					"vpf": 0.0,
					"employer_pf": 0.0,
					"wage_base": 0.0,
					"ceiling": pfg.pf_wage_ceiling_for_month(month),
					"eps_member": pfg.eps_eligible(d.employee, month),
				},
			)
			member["deducted"] += slip_pf_emp
			member["vpf"] += slip_vpf
			member["employer_pf"] += slip_er_pf
			member["wage_base"] += pfg._slip_basic_plus_da(d, mapping)
		if slip_esi_emp or slip_er_esi:
			per_esi.append((d.employee, slip_esi_emp, slip_er_esi, esig._slip_esi(d, mapping)))

	total_earning = sum(earn_tot.values())

	# --- PF challan heads: the same split and totals the PF ECR uses --------
	pf = None
	if per_pf:
		settings = pfg.pf_settings()
		members = [
			pfg.split_pf(
				m["deducted"],
				m["wage_base"],
				m["ceiling"],
				settings,
				eps_member=m["eps_member"],
				employer_pf=m["employer_pf"],
			)
			for m in per_pf.values()
		]
		heads = pfg.pf_challan_totals(members, settings)
		epf_ac01 = heads["epf_contribution"] + sum(m["vpf"] for m in per_pf.values())
		pf = {
			"count": heads["members"],
			"count_10": sum(1 for m in members if m["eps_wages"]),
			"wages_01": heads["epf_wages"],
			"wages_10": heads["eps_wages"],
			"wages_21": heads["edli_wages"],
			"epf_ac01": epf_ac01,
			"pension_ac10": heads["eps_contribution"],
			"diff_ac01": heads["epf_eps_diff"],
			"admin_ac02": heads["admin_charges"],
			"edli_ac21": heads["edli_contribution"],
			"edli_admin_ac22": 0.0,  # A/c 22 abolished (rate 0) — kept for form parity
			"total": epf_ac01
			+ heads["eps_contribution"]
			+ heads["epf_eps_diff"]
			+ heads["admin_charges"]
			+ heads["edli_contribution"],
		}

	# --- ESIC challan (actual amounts + HR-Settings rates) ------------------
	esi = None
	if per_esi:
		emp_esi_rate = flt(esig._hr_setting("esi_employee_rate_pct")) / 100.0
		er_esi_rate = flt(esig._hr_setting("esi_employer_rate_pct")) / 100.0
		employee = employer = wages = 0.0
		for _employee, ee, eer, figures in per_esi:
			# the wages themselves, as in the ESI return: a share is rounded up to the rupee, and
			# divided by its rate it gives wages nobody was paid
			wage, _matched = (
				esig.esi_wages(ee, figures, emp_esi_rate) if ee else esig.esi_wages(eer, figures, er_esi_rate)
			)
			employee += ee
			employer += eer or esig.round_up(wage * er_esi_rate)
			wages += wage
		esi = {
			"count": len({row[0] for row in per_esi}),
			"wages": wages,
			"employee": employee,
			"employer": employer,
			"total": employee + employer,
		}

	# --- Employer Contributions box — sourced from the SAME PF/ESI figures --
	employer = {
		"Pension": pf["pension_ac10"] if pf else 0.0,
		"Difference": pf["diff_ac01"] if pf else 0.0,
		"ESIC": esi["employer"] if esi else 0.0,
		"LWFER": lwf_employer_total,
	}

	return {
		"company": _get_company_header(company),
		"period_label": _period_label(filters.get("from_date")),
		"branch": filters.get("branch") or "",
		"earn_tot": earn_tot,
		"total_earning": total_earning,
		"bonus_advance": bonus_tot,
		"ded_tot": ded_tot,
		"ded_total": ded_total,
		"employer": employer,
		"employer_total": sum(employer.values()),
		"net": net,
		"total_employee": len(slip_docs),
		"pf": pf,
		"esi": esi,
		"printed_on": formatdate(frappe.utils.nowdate()),
		"inr": _inr,
	}


# ---------------------------------------------------------------------------
# Excel versions of the two PDFs — same figures, one value per cell so the
# sheet can be filtered and sorted (Emp Code, UAN, PF No. get their own columns).
# ---------------------------------------------------------------------------


def _xlsx_header(ws, ctx, title):
	from openpyxl.styles import Font

	co = ctx["company"]
	ws.append([co.company_name or co.name])
	ws["A1"].font = Font(bold=True, size=13)
	meta = []
	if co.pan:
		meta.append(f"PAN: {co.pan}")
	meta.append(f"Firm PF No.: {co.pf_establishment_code or '-'}")
	meta.append(f"Firm ESIC No.: {co.esic_establishment_code or '-'}")
	if co.lwf_establishment_code:
		meta.append(f"LWF No.: {co.lwf_establishment_code}")
	ws.append(["   ·   ".join(meta)])
	branch = f"  (Branch: {ctx['branch']})" if ctx.get("branch") else ""
	ws.append([f"{title} for the month of {ctx['period_label']}{branch}"])
	ws["A3"].font = Font(bold=True)
	ws.append([])


def _send_xlsx(wb, name, ctx):
	from io import BytesIO

	buf = BytesIO()
	wb.save(buf)
	co = (ctx["company"].company_name or ctx["company"].name or "").replace(" ", "_")
	frappe.response["filename"] = f"{name}_{co}_{ctx['period_label'].replace(' ', '_')}.xlsx"
	frappe.response["filecontent"] = buf.getvalue()
	frappe.response["type"] = "binary"


@frappe.whitelist()
def download_wages_register_xlsx(filters=None):
	"""The Salary / Wages Register as a flat, filterable .xlsx."""
	from openpyxl import Workbook
	from openpyxl.styles import Alignment, Font, PatternFill
	from openpyxl.utils import get_column_letter

	ctx = _wages_register_context(filters)
	earn_cols, ded_cols, emp_cols = ctx["earn_cols"], ctx["ded_cols"], ctx["emp_cols"]
	has_bonus = ctx["has_bonus"]

	wb = Workbook()
	ws = wb.active
	ws.title = "Wages Register"
	_xlsx_header(ws, ctx, "Salary / Wages Register")

	# (label, getter, kind) — kind: text | date | num | days
	cols = [
		("S.No.", lambda r: r.sno, "days"),
		("Emp Code", lambda r: r.employee, "text"),
		("Employee Name", lambda r: r.employee_name, "text"),
		("Father / Husband Name", lambda r: r.father_or_husband_name, "text"),
		("Designation", lambda r: r.designation, "text"),
		("Branch", lambda r: r.branch, "text"),
		("UAN", lambda r: r.uan, "text"),
		("PF Number", lambda r: r.pf_no, "text"),
		("ESIC IP Number", lambda r: r.esic_no, "text"),
		("Date of Joining", lambda r: r.doj_date, "date"),
	]
	cols += [(f"Rate - {c}", lambda r, c=c: r.rate[c], "num") for c in earn_cols]
	cols += [("Rate - Total", lambda r: r.rate_total, "num")]
	cols += [
		("W.D.", lambda r: r.wd, "days"),
		("E.L.", lambda r: r.el, "days"),
		("LWP", lambda r: r.lwp, "days"),
		("ABS", lambda r: r.absent, "days"),
		("P.D.", lambda r: r.pd, "days"),
	]
	cols += [(f"Earned - {c}", lambda r, c=c: r.earn[c], "num") for c in earn_cols]
	cols += [("Gross", lambda r: r.gross, "num")]
	if has_bonus:
		cols += [("Bonus (Advance)", lambda r: r.bonus, "num")]
	cols += [(f"Ded - {c}", lambda r, c=c: r.ded[c], "num") for c in ded_cols]
	cols += [("Ded - Total", lambda r: r.ded_total, "num")]
	if emp_cols:
		cols += [(f"Employer - {c}", lambda r, c=c: r.emp[c], "num") for c in emp_cols]
		cols += [("Employer - Total", lambda r: r.emp_total, "num")]
	cols += [("Net Payment", lambda r: r.net, "num")]

	head_row = ws.max_row + 1
	ws.append([c[0] for c in cols])
	fill = PatternFill("solid", fgColor="E5E7EB")
	for cell in ws[head_row]:
		cell.font = Font(bold=True)
		cell.fill = fill
		cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")

	for r in ctx["rows"]:
		ws.append([flt(get(r)) if kind in ("num", "days") else (get(r) or None) for _l, get, kind in cols])
	last_row = ws.max_row

	# totals sit one row below the data so filtering never hides or sorts them
	totals = ctx["totals"]
	tot = {f"Rate - {c}": totals.rate[c] for c in earn_cols}
	tot.update({f"Earned - {c}": totals.earn[c] for c in earn_cols})
	tot.update({f"Ded - {c}": totals.ded[c] for c in ded_cols})
	tot.update({f"Employer - {c}": totals.emp[c] for c in emp_cols})
	tot.update(
		{
			"Rate - Total": totals.rate_total,
			"Gross": totals.gross,
			"Bonus (Advance)": totals.bonus,
			"Ded - Total": totals.ded_total,
			"Employer - Total": totals.emp_total,
			"Net Payment": totals.net,
		}
	)
	ws.append([])
	ws.append([f"TOTAL ({len(ctx['rows'])} employees)" if i == 1 else tot.get(c[0]) for i, c in enumerate(cols)])
	for cell in ws[ws.max_row]:
		cell.font = Font(bold=True)

	for idx, (label, _get, kind) in enumerate(cols, start=1):
		letter = get_column_letter(idx)
		fmt = {"num": "#,##0.00", "days": "General", "date": "DD-MM-YYYY", "text": "@"}[kind]
		for row in ws.iter_rows(min_row=head_row + 1, min_col=idx, max_col=idx):
			row[0].number_format = fmt
		width = {"text": 18, "date": 12, "num": 12, "days": 7}[kind]
		if label in ("Employee Name", "Father / Husband Name"):
			width = 24
		ws.column_dimensions[letter].width = width

	ws.row_dimensions[head_row].height = 30
	ws.freeze_panes = ws.cell(row=head_row + 1, column=4)
	ws.auto_filter.ref = f"A{head_row}:{get_column_letter(len(cols))}{last_row}"

	_send_xlsx(wb, "Wages_Register", ctx)


@frappe.whitelist()
def download_payroll_summary_xlsx(filters=None):
	"""The Grand Total of Salary / Wages summary as a 3-column .xlsx
	(Section | Particulars | Amount)."""
	from openpyxl import Workbook
	from openpyxl.styles import Font, PatternFill

	ctx = _payroll_summary_context(filters)
	wb = Workbook()
	ws = wb.active
	ws.title = "Grand Total Summary"
	_xlsx_header(ws, ctx, "Grand Total of Salary / Wages")

	head_row = ws.max_row + 1
	ws.append(["Section", "Particulars", "Amount"])
	for cell in ws[head_row]:
		cell.font = Font(bold=True)
		cell.fill = PatternFill("solid", fgColor="E5E7EB")

	bold_rows = []

	def add(section, label, amount, total=False):
		ws.append([section, label, flt(amount)])
		if total:
			bold_rows.append(ws.max_row)

	for comp, amt in ctx["earn_tot"].items():
		add("Earnings", comp, amt)
	add("Earnings", "Total Earning (Gross Wages)", ctx["total_earning"], True)
	if ctx["bonus_advance"]:
		add("Earnings", "Add: Statutory Bonus (Advance)", ctx["bonus_advance"])

	for comp, amt in ctx["ded_tot"].items():
		add("Deductions", comp, amt)
	add("Deductions", "Total Deduction", ctx["ded_total"], True)

	er = ctx["employer"]
	add("Employer Contributions", "Pension", er["Pension"])
	add("Employer Contributions", "Difference", er["Difference"])
	add("Employer Contributions", "E.S.I.C.", er["ESIC"])
	add("Employer Contributions", "LWFER", er["LWFER"])
	add("Employer Contributions", "Total", ctx["employer_total"], True)

	add("Net", "Net Payment", ctx["net"], True)
	add("Net", "Total Employee", ctx["total_employee"])

	pf = ctx["pf"]
	if pf:
		for ac in ("01", "10", "21"):
			add("P.F.", f"Total Employee A/c - {ac}", pf["count"])
		add("P.F.", "Salary / Wages A/c - 01", pf["wages_01"])
		add("P.F.", "Salary / Wages A/c - 10", pf["wages_10"])
		add("P.F.", "Salary / Wages A/c - 21", pf["wages_21"])
		add("P.F.", "E.P.F. A/c - 01", pf["epf_ac01"])
		add("P.F.", "Pension A/c - 10", pf["pension_ac10"])
		add("P.F.", "Difference A/c - 01", pf["diff_ac01"])
		add("P.F.", "Administration A/c - 02", pf["admin_ac02"])
		add("P.F.", "E.D.L.I. A/c - 21", pf["edli_ac21"])
		add("P.F.", "Admn. EDLI A/c - 22", pf["edli_admin_ac22"])
		add("P.F.", "Total Amount", pf["total"], True)

	esi = ctx["esi"]
	if esi:
		add("E.S.I.C.", "Total Employee", esi["count"])
		add("E.S.I.C.", "ESIC Wages", esi["wages"])
		add("E.S.I.C.", "ESIC Employee Share", esi["employee"])
		add("E.S.I.C.", "ESIC Employer Share", esi["employer"])
		add("E.S.I.C.", "Total Amount", esi["total"], True)

	for r in bold_rows:
		for cell in ws[r]:
			cell.font = Font(bold=True)
	for row in ws.iter_rows(min_row=head_row + 1, min_col=2, max_col=3):
		label, amount = row
		amount.number_format = "0" if label.value.startswith("Total Employee") else "#,##0.00"
	ws.column_dimensions["A"].width = 24
	ws.column_dimensions["B"].width = 36
	ws.column_dimensions["C"].width = 16
	ws.freeze_panes = ws.cell(row=head_row + 1, column=1)
	ws.auto_filter.ref = f"A{head_row}:C{ws.max_row}"

	_send_xlsx(wb, "Payroll_Summary", ctx)
