# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, flt, formatdate, get_last_day, get_link_to_form, getdate

from indian_hrms_compliance.payroll.doctype.payroll_period.payroll_period import get_payroll_period
from indian_hrms_compliance.payroll.utils import full_month_period


PERIODS_PER_YEAR = {"Monthly": 12, "Fortnightly": 26, "Bimonthly": 24, "Weekly": 52, "Daily": 365}


class DuplicateAssignment(frappe.ValidationError):
	pass


class SalaryStructureAssignment(Document):
	def validate(self):
		self.validate_dates()
		self.validate_company()
		self.validate_branch()
		self.validate_income_tax_slab()
		self.set_payroll_payable_account()

		if not self.get("payroll_cost_centers"):
			self.set_payroll_cost_centers()

		self.validate_cost_centers()
		self.warn_about_missing_opening_entries()
		self.set_employee_benefits()
		from indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure import (
			validate_max_benefit_for_flexible_benefit,
		)

		validate_max_benefit_for_flexible_benefit(self.employee_benefits, self.max_benefits)
		self.calculate_ctc_and_gross()

	def set_employee_benefits(self):
		"""Start from the structure's flexible benefits; HR can then tailor them per employee."""
		if self.employee_benefits or not self.salary_structure:
			return
		structure = frappe.get_cached_doc("Salary Structure", self.salary_structure)
		if not self.max_benefits:
			self.max_benefits = structure.max_benefits
		for row in structure.get("employee_benefits") or []:
			self.append("employee_benefits", {"salary_component": row.salary_component, "amount": row.amount})

	def calculate_ctc_and_gross(self):
		"""Annual gross = payable earnings for a full cycle x cycles per year. CTC adds
		employer contributions (statistical earnings such as Employer PF / ESI, and the
		employer LWF of the employee's state), unless marked Exclude from CTC, and the
		yearly flexible benefits. Worked out by payroll.ctc, the same calculation the
		Employee CTC Break-up report shows."""
		from indian_hrms_compliance.payroll.ctc import get_ctc_breakup

		if not (self.salary_structure and (flt(self.base) or flt(self.variable))):
			self.annual_gross_earning = 0
			self.ctc = 0
			return

		try:
			breakup = get_ctc_breakup(self)
		except Exception:
			frappe.clear_last_message()
			frappe.msgprint(
				_("CTC could not be calculated: check the salary structure formulas with Preview Salary Slip."),
				indicator="orange",
				alert=True,
			)
			return

		self.annual_gross_earning = flt(breakup.gross_pay_annual, self.precision("annual_gross_earning"))
		self.ctc = flt(breakup.ctc_annual, self.precision("ctc"))

	def get_evaluated_components(self) -> frappe._dict:
		"""Full-cycle rows by type, in the shape Frappe HR v16 consumers expect
		(Job Offer CTC breakup): earnings, deductions and employer_contributions,
		each row carrying salary_component and default_amount. Built from
		salary_preview so it agrees with calculate_ctc_and_gross: employer
		contributions are the statistical earnings not excluded from CTC, plus the
		yearly flexible benefits spread over the payroll cycles."""
		rows = frappe._dict(earnings=[], deductions=[], employer_contributions=[])
		if not (self.salary_structure and (flt(self.base) or flt(self.variable))):
			return rows

		preview = salary_preview(
			self.salary_structure,
			base=self.base,
			variable=self.variable,
			employee=self.employee,
			income_tax_slab=self.income_tax_slab,
		)
		excluded_from_ctc = set()
		if frappe.get_meta("Salary Component").has_field("exclude_from_ctc"):
			excluded_from_ctc = set(frappe.get_all("Salary Component", {"exclude_from_ctc": 1}, pluck="name"))

		def row(component, amount):
			return frappe._dict(
				salary_component=component,
				default_amount=flt(amount),
				statistical_component=0,
				do_not_include_in_total=0,
			)

		for e in preview.get("earnings") or []:
			if not e.get("statistical"):
				rows.earnings.append(row(e["component"], e["amount"]))
			elif e["component"] not in excluded_from_ctc:
				rows.employer_contributions.append(row(e["component"], e["amount"]))
		for d in preview.get("deductions") or []:
			if not d.get("statistical"):
				rows.deductions.append(row(d["component"], d["amount"]))

		frequency = frappe.get_cached_value("Salary Structure", self.salary_structure, "payroll_frequency")
		periods = PERIODS_PER_YEAR.get(frequency, 12)
		for b in self.employee_benefits or []:
			if flt(b.amount):
				rows.employer_contributions.append(row(b.salary_component, flt(b.amount) / periods))

		return rows

	def validate_branch(self):
		"""The employee must have a branch, and a branch-specific structure must
		list it (branch-less structures are valid everywhere)."""
		from indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure import (
			structure_allowed_for_branch,
		)

		branch = frappe.db.get_value("Employee", self.employee, "branch")
		if not branch:
			frappe.throw(
				_("Set a Branch on Employee {0} before assigning a salary structure.").format(
					frappe.bold(self.employee)
				),
				title=_("Branch Required"),
			)
		if self.salary_structure and not structure_allowed_for_branch(self.salary_structure, branch):
			frappe.throw(
				_("Salary Structure {0} does not apply to branch {1} of Employee {2}.").format(
					frappe.bold(self.salary_structure), frappe.bold(branch), frappe.bold(self.employee)
				),
				title=_("Wrong Branch"),
			)

	def on_update_after_submit(self):
		self.validate_cost_centers()

	def validate_dates(self):
		joining_date, relieving_date = frappe.db.get_value(
			"Employee", self.employee, ["date_of_joining", "relieving_date"]
		)

		if self.from_date:
			if frappe.db.exists(
				"Salary Structure Assignment",
				{"employee": self.employee, "from_date": self.from_date, "docstatus": 1},
			):
				frappe.throw(
					_("Salary Structure Assignment for Employee already exists"), DuplicateAssignment
				)

			if joining_date and getdate(self.from_date) < joining_date:
				frappe.throw(
					_("From Date {0} cannot be before employee's joining Date {1}").format(
						self.from_date, joining_date
					)
				)

			# flag - old_employee is for migrating the old employees data via patch
			if relieving_date and getdate(self.from_date) > relieving_date and not self.flags.old_employee:
				frappe.throw(
					_("From Date {0} cannot be after employee's relieving Date {1}").format(
						self.from_date, relieving_date
					)
				)

	def validate_company(self):
		salary_structure_company = frappe.db.get_value(
			"Salary Structure", self.salary_structure, "company", cache=True
		)
		# A company-independent (template) Salary Structure has no company and
		# may be assigned to employees of any company. Only enforce the match
		# when the structure is actually scoped to a company.
		if salary_structure_company and self.company != salary_structure_company:
			frappe.throw(
				_("Salary Structure {0} does not belong to company {1}").format(
					frappe.bold(self.salary_structure), frappe.bold(self.company)
				)
			)

	def validate_income_tax_slab(self):
		tax_component = get_tax_component(self.salary_structure)
		if tax_component and not self.income_tax_slab:
			frappe.throw(
				_(
					"Income Tax Slab is mandatory since the Salary Structure {0} has a tax component {1}"
				).format(
					get_link_to_form("Salary Structure", self.salary_structure), frappe.bold(tax_component)
				),
				exc=frappe.MandatoryError,
				title=_("Missing Mandatory Field"),
			)

		if not self.income_tax_slab:
			return

		income_tax_slab_currency = frappe.db.get_value("Income Tax Slab", self.income_tax_slab, "currency")
		if self.currency != income_tax_slab_currency:
			frappe.throw(
				_("Currency of selected Income Tax Slab should be {0} instead of {1}").format(
					self.currency, income_tax_slab_currency
				)
			)

	def set_payroll_payable_account(self):
		if not self.payroll_payable_account:
			payroll_payable_account = frappe.db.get_value(
				"Company", self.company, "default_payroll_payable_account"
			)
			if not payroll_payable_account:
				payroll_payable_account = frappe.db.get_value(
					"Account",
					{
						"account_name": _("Payroll Payable"),
						"company": self.company,
						"account_currency": frappe.db.get_value("Company", self.company, "default_currency"),
						"is_group": 0,
					},
				)
			self.payroll_payable_account = payroll_payable_account

	@frappe.whitelist()
	def set_payroll_cost_centers(self):
		self.payroll_cost_centers = []
		default_payroll_cost_center = self.get_payroll_cost_center()
		if default_payroll_cost_center:
			self.append(
				"payroll_cost_centers", {"cost_center": default_payroll_cost_center, "percentage": 100}
			)

	def get_payroll_cost_center(self):
		payroll_cost_center = frappe.db.get_value("Employee", self.employee, "payroll_cost_center")
		if not payroll_cost_center and self.department:
			payroll_cost_center = frappe.db.get_value("Department", self.department, "payroll_cost_center")

		return payroll_cost_center

	def validate_cost_centers(self):
		if not self.get("payroll_cost_centers"):
			return

		total_percentage = 0
		for entry in self.payroll_cost_centers:
			company = frappe.db.get_value("Cost Center", entry.cost_center, "company")
			if company != self.company:
				frappe.throw(
					_("Row {0}: Cost Center {1} does not belong to Company {2}").format(
						entry.idx, frappe.bold(entry.cost_center), frappe.bold(self.company)
					),
					title=_("Invalid Cost Center"),
				)

			total_percentage += flt(entry.percentage)

		if total_percentage != 100:
			frappe.throw(_("Total percentage against cost centers should be 100"))

	def warn_about_missing_opening_entries(self):
		"""Say so when part of this tax year is not in the system: tax would then be worked
		out on the rest of the year only."""
		if self.taxable_earnings_till_date or self.tax_deducted_till_date:
			return
		if not self.are_opening_entries_required():
			return
		gap = year_not_held(self.employee, self.company, self.from_date, self.name)
		if not gap:
			return

		msg = _("No salary slip of {0} is held for {1} to {2}.").format(
			frappe.bold(self.employee_name or self.employee), formatdate(gap[0]), formatdate(gap[1])
		)
		msg += "<br><br>"
		msg += _(
			"If salary was paid for that time, by this company or by an earlier employer, enter it "
			"and the tax deducted on it as {0} and {1}. Without them, tax is worked out on the rest "
			"of the year only."
		).format(
			frappe.bold(_("Taxable Earnings Till Date")),
			frappe.bold(_("Tax Deducted Till Date")),
		)
		frappe.msgprint(msg, indicator="orange", title=_("Missing Opening Entries"))

	@frappe.whitelist()
	def are_opening_entries_required(self) -> bool:
		# a slip takes its tax component from the masters when the structure has none
		return bool(self.income_tax_slab or get_tax_component(self.salary_structure))


def year_not_held(employee, company, before, assignment=None):
	"""The part of the tax year earlier than `before` that the system holds no salary for, as
	(first day, last day): no salary slip covers it and no assignment of the year carries
	opening figures. None when the year is whole.
	"""
	period = get_payroll_period(before, before, company)
	if not period or getdate(before) <= getdate(period.start_date):
		return None

	if frappe.get_all(
		"Salary Structure Assignment",
		filters={
			"employee": employee,
			"company": company,
			"docstatus": 1,
			"name": ("!=", assignment or ""),
			"from_date": ("between", [period.start_date, before]),
		},
		or_filters={"taxable_earnings_till_date": (">", 0), "tax_deducted_till_date": (">", 0)},
		limit=1,
	):
		return None

	first = frappe.get_all(
		"Salary Slip",
		filters={
			"employee": employee,
			"docstatus": ("<", 2),
			"start_date": ("between", [period.start_date, add_days(before, -1)]),
		},
		fields=["start_date"],
		order_by="start_date asc",
		limit=1,
	)
	if not first:
		return getdate(period.start_date), add_days(getdate(before), -1)
	if getdate(first[0].start_date) > get_last_day(period.start_date):
		return getdate(period.start_date), add_days(getdate(first[0].start_date), -1)
	return None


def get_assigned_salary_structure(employee, on_date):
	if not employee or not on_date:
		return None
	salary_structure = frappe.db.sql(
		"""
		select salary_structure from `tabSalary Structure Assignment`
		where employee=%(employee)s
		and docstatus = 1
		and %(on_date)s >= from_date order by from_date desc limit 1""",
		{
			"employee": employee,
			"on_date": on_date,
		},
	)
	return salary_structure[0][0] if salary_structure else None


@frappe.whitelist()
def get_employee_currency(employee):
	employee_currency = frappe.db.get_value("Salary Structure Assignment", {"employee": employee}, "currency")
	if not employee_currency:
		frappe.throw(
			_("There is no Salary Structure assigned to {0}. First assign a Salary Structure.").format(
				employee
			)
		)
	return employee_currency


def get_tax_component(salary_structure: str) -> str | None:
	salary_structure = frappe.get_cached_doc("Salary Structure", salary_structure)
	for d in salary_structure.deductions:
		if cint(d.variable_based_on_taxable_salary) and not d.formula and not flt(d.amount):
			return d.salary_component
	return None


def _annual_income_tax(slab, taxable):
	tax = 0.0
	for s in slab.slabs:
		frm_a = flt(s.from_amount)
		to_a = flt(s.to_amount) or taxable  # 0 to_amount = no upper bound
		if taxable > frm_a:
			tax += (min(taxable, to_a) - frm_a) * flt(s.percent_deduction) / 100.0
	return tax


def _income_tax_breakup(slab_name, monthly_gross):
	"""Income-tax breakup for the preview. Annualises gross, applies the slab's
	standard deduction, 87A relief limit (nil up to that taxable) and cess.
	Estimate only — excludes surcharge / marginal relief / chapter VI-A."""
	slab = frappe.get_cached_doc("Income Tax Slab", slab_name)
	annual_gross = flt(monthly_gross) * 12
	std = flt(slab.standard_tax_exemption_amount)
	taxable = max(annual_gross - std, 0)
	rebate = bool(slab.tax_relief_limit and taxable <= flt(slab.tax_relief_limit))
	base_tax = 0.0 if rebate else _annual_income_tax(slab, taxable)

	# 87A marginal relief: just above the rebate limit, tax can't exceed the
	# income over that limit.
	marginal_relief = 0.0
	if not rebate and slab.tax_relief_limit:
		cap = taxable - flt(slab.tax_relief_limit)
		if base_tax > cap:
			marginal_relief = base_tax - cap
			base_tax = cap

	cess = sum(base_tax * flt(c.percent) / 100.0 for c in (slab.other_taxes_and_charges or []))
	annual_total = base_tax + cess
	return {
		"slab": slab_name,
		"annual_gross": flt(annual_gross, 2),
		"standard_deduction": flt(std, 2),
		"taxable_income": flt(taxable, 2),
		"rebate_applied": rebate,
		"relief_limit": flt(slab.tax_relief_limit),
		"marginal_relief": flt(marginal_relief, 2),
		"annual_tax": flt(base_tax, 2),
		"cess": flt(cess, 2),
		"annual_total": flt(annual_total, 2),
		"monthly_tds": flt(annual_total / 12, 2),
	}


@frappe.whitelist()
def preview_salary(salary_structure, base=0, variable=0, leave_encashment=0, employee=None, income_tax_slab=None):
	"""For the browser: whoever may open the structure."""
	frappe.has_permission("Salary Structure", doc=salary_structure, throw=True)
	return salary_preview(salary_structure, base, variable, leave_encashment, employee, income_tax_slab)


def salary_preview(salary_structure, base=0, variable=0, leave_encashment=0, employee=None, income_tax_slab=None):
	"""Interactive payslip preview — evaluates the Salary Structure's formulas
	against the supplied base / variable / leave-encashment.

	Employee-aware where context is given:
	  - The formulas alone decide on PF, as on the payslip and in Preview CTC; an employee
	    without a UAN is only pointed out.
	  - TDS is estimated from the linked Income Tax Slab (else shown as 0).
	Returns the same keys as SalaryStructure.preview_ctc, so both are drawn by one renderer.
	Earnings are evaluated first, then deductions with `gross_pay` available."""
	from datetime import date as _date
	from math import ceil, floor

	from frappe.utils import get_first_day, get_last_day, rounded

	from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import _safe_eval

	base, variable, le = flt(base), flt(variable), flt(leave_encashment)
	ss = frappe.get_doc("Salary Structure", salary_structure)

	g = {
		"int": int, "float": float, "long": int, "round": round, "rounded": rounded,
		"date": _date, "getdate": getdate, "get_first_day": get_first_day,
		"get_last_day": get_last_day, "ceil": ceil, "floor": floor,
	}
	# Mirror salary_slip.get_data_for_eval: Employee fields (uan_number, esic_ip_number, …)
	# must be in scope so structure formulas that reference them evaluate in preview too.
	data = {}
	if isinstance(employee, Document):
		# A prospective hire (Job Offer CTC): its fields feed the formulas, but it
		# has no UAN yet, so PF is assumed applicable rather than skipped.
		data.update(employee.as_dict())
		employee = None
	elif employee and frappe.db.exists("Employee", employee):
		data.update(frappe.get_cached_doc("Employee", employee).as_dict())
	# No employee picked yet: treat as no UAN so PF-gated conditions still evaluate.
	data.setdefault("uan_number", "")
	data.update({a: 0 for a in frappe.get_all("Salary Component", pluck="salary_component_abbr") if a})
	data.update(
		{"base": base, "variable": variable, "leave_encashment": le, "gross_pay": 0, **full_month_period()}
	)

	def row_amount(r):
		if r.condition and not _safe_eval(r.condition, g, data):
			return None
		amt = flt(_safe_eval(r.formula, g, data), 2) if (r.amount_based_on_formula and r.formula) else flt(r.amount)
		data[r.abbr] = amt
		return amt

	# Heads paid as advance / bonus (Statutory Bonus): stay in Net and the taxable
	# base, but excluded from the displayed Gross Wages.
	excluded = set()
	if frappe.get_meta("Salary Component").has_field("exclude_from_gross_wages"):
		excluded = set(
			frappe.get_all("Salary Component", filters={"exclude_from_gross_wages": 1}, pluck="name")
		)
	# Heads paid at exit only (Gratuity): above CTC, not in it.
	paid_at_exit = set(frappe.get_all("Salary Component", filters={"exclude_from_ctc": 1}, pluck="name"))

	earnings, gross, bonus_advance = [], 0.0, 0.0
	employer_ctc, provisions = 0.0, 0.0
	for r in ss.earnings:
		amt = row_amount(r)
		if amt is None:
			continue
		earnings.append(
			{
				"component": r.salary_component,
				"amount": amt,
				"statistical": bool(r.statistical_component),
				"exclude_from_ctc": r.salary_component in paid_at_exit,
				"exclude_from_gross_wages": r.salary_component in excluded,
			}
		)
		if not r.statistical_component:
			gross += amt
			if r.salary_component in excluded:
				bonus_advance += amt
		elif r.salary_component in paid_at_exit:
			provisions += amt
		else:
			employer_ctc += amt
	if le:
		earnings.append({"component": _("Leave Encashment"), "amount": le, "statistical": False})
		gross += le

	data["gross_pay"] = gross
	emp_uan = frappe.db.get_value("Employee", employee, "uan_number") if employee else None
	tax_detail = None

	deductions, total_ded = [], 0.0
	for r in ss.deductions:
		comp = r.salary_component or ""

		# TDS — estimate from the linked Income Tax Slab.
		if r.variable_based_on_taxable_salary:
			if income_tax_slab:
				tax_detail = _income_tax_breakup(income_tax_slab, gross)
				tds = tax_detail["monthly_tds"]
				note = (
					_("nil — taxable within rebate / standard deduction")
					if not tds
					else _("on taxable {0}/yr").format(tax_detail["taxable_income"])
				)
				deductions.append({"component": comp, "amount": tds, "note": note})
				total_ded += tds
			else:
				deductions.append({"component": comp, "amount": 0, "note": _("select an Income Tax Slab to estimate TDS")})
			continue

		is_pf = "provident" in comp.lower() or comp.lower() in ("pf", "pf employee", "employee pf")
		note = _("employee has no UAN yet") if is_pf and employee and not emp_uan else ""
		amt = row_amount(r)
		if amt is None:
			if note:
				deductions.append({"component": comp, "amount": 0, "note": note})
			continue
		deductions.append(
			{"component": comp, "amount": amt, "statistical": bool(r.statistical_component), "note": note}
		)
		if not r.statistical_component:
			total_ded += amt

	return {
		"currency": ss.currency,
		"earnings": earnings,
		"deductions": deductions,
		# Gross Wages excludes the advance bonus; Net keeps it (it is paid).
		"gross": flt(gross - bonus_advance, 2),
		"bonus_advance": flt(bonus_advance, 2),
		"employer_ctc": flt(employer_ctc, 2),
		"provisions": flt(provisions, 2),
		"total_deduction": flt(total_ded, 2),
		"net": flt(gross - total_ded, 2),
		"ctc": flt(gross + employer_ctc, 2),
		"total_cost": flt(gross + employer_ctc + provisions, 2),
		"tax": tax_detail,
	}
