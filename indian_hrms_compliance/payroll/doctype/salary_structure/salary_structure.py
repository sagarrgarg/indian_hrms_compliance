# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.utils import cint, cstr, flt

import erpnext

from indian_hrms_compliance.hr import salary_approval
from indian_hrms_compliance.payroll.utils import (
	formula_functions,
	full_month_period,
	outside_the_total,
	preview_amount,
	sanitize_expression,
	take_from_component,
)


class SalaryStructure(Document):
	def before_validate(self):
		self.sanitize_condition_and_formula_fields()

	def before_update_after_submit(self):
		self.sanitize_condition_and_formula_fields()

	def validate(self):
		self.set_missing_values()
		self.validate_amount()
		validate_max_benefit_for_flexible_benefit(self.employee_benefits, self.max_benefits)
		self.validate_flexible_benefit_rows()
		self.validate_component_based_on_tax_slab()
		self.validate_payment_days_based_dependent_component()
		self.validate_timesheet_component()
		self.validate_formula_setup()

	def on_update(self):
		self.reset_condition_and_formula_fields()

	def on_update_after_submit(self):
		self.reset_condition_and_formula_fields()

	def validate_formula_setup(self):
		for table in ["earnings", "deductions"]:
			for row in self.get(table):
				if not row.amount_based_on_formula and row.formula:
					frappe.msgprint(
						_(
							"{0} Row #{1}: Formula is set but {2} is disabled for the Salary Component {3}."
						).format(
							table.capitalize(),
							row.idx,
							frappe.bold(_("Amount Based on Formula")),
							frappe.bold(row.salary_component),
						),
						title=_("Warning"),
						indicator="orange",
					)

	def _set_defaults(self):
		# as the form does on choosing a component; a structure made through the API paid the days
		# of absence in full, and counted what the employer contributes
		rows = [*(self.get("earnings") or []), *(self.get("deductions") or [])]
		unset = [row for row in rows if row.get("depends_on_payment_days") is None]
		take_from_component(
			self, "depends_on_payment_days", "do_not_include_in_total", "do_not_include_in_accounts"
		)
		# a row worked out on one that follows the days follows them already
		for row in [row for row in unset if self.follows_payment_days_twice(row)]:
			row.depends_on_payment_days = 0
		super()._set_defaults()

	def set_missing_values(self):
		overwritten_fields = [
			"variable_based_on_taxable_salary",
			"is_tax_applicable",
			"is_flexible_benefit",
		]
		overwritten_fields_if_missing = ["amount_based_on_formula", "formula", "amount"]
		# depends_on_payment_days is a per-row choice: the component's value is only
		# the default. A formula that already works on earned (pro-rated) amounts
		# must be able to switch it off, or the amount gets pro-rated twice.
		previous_components = self.get_previous_row_components()
		for table in ["earnings", "deductions"]:
			for d in self.get(table):
				component_default_value = frappe.db.get_value(
					"Salary Component",
					cstr(d.salary_component),
					[*overwritten_fields, "depends_on_payment_days", *overwritten_fields_if_missing],
					as_dict=1,
				)
				if component_default_value:
					for fieldname in overwritten_fields:
						value = component_default_value.get(fieldname)
						if d.get(fieldname) != value:
							d.set(fieldname, value)

					component_changed = previous_components.get(d.name) not in (None, d.salary_component)
					if component_changed:
						d.depends_on_payment_days = component_default_value.depends_on_payment_days

					if not (d.get("amount") or d.get("formula")):
						for fieldname in overwritten_fields_if_missing:
							d.set(fieldname, component_default_value.get(fieldname))

	def get_previous_row_components(self):
		"""Row name → salary component as last saved, to detect a component swap."""
		previous = self.get_doc_before_save()
		if not previous:
			return {}
		return {
			d.name: d.salary_component for table in ("earnings", "deductions") for d in previous.get(table)
		}

	def validate_component_based_on_tax_slab(self):
		taxes = [row.salary_component for row in self.deductions if row.variable_based_on_taxable_salary]
		if len(taxes) > 1:
			frappe.throw(
				_("Keep only one of {0}: each of them would deduct the whole income tax.").format(
					", ".join(frappe.bold(tax) for tax in taxes)
				),
				title=_("Income tax twice"),
			)
		for row in self.deductions:
			if row.variable_based_on_taxable_salary and (row.amount or row.formula):
				frappe.throw(
					_(
						"Row #{0}: Cannot set amount or formula for Salary Component {1} with Variable Based On Taxable Salary"
					).format(row.idx, row.salary_component)
				)

	def validate_amount(self):
		if flt(self.net_pay) < 0 and self.salary_slip_based_on_timesheet:
			frappe.throw(_("Net pay cannot be negative"))

	def follows_payment_days_twice(self, row) -> bool:
		"""By itself, and by a component its formula contains."""
		return bool(
			row.formula
			and row.depends_on_payment_days
			and any(
				re.search(r"\b" + abbr + r"\b", row.formula) for abbr in self.get_component_abbreviations()
			)
		)

	def validate_payment_days_based_dependent_component(self):
		for component_type in ("earnings", "deductions"):
			for row in self.get(component_type):
				if self.follows_payment_days_twice(row):
					message = _("Row #{0}: The {1} Component has the options {2} and {3} enabled.").format(
						row.idx,
						frappe.bold(row.salary_component),
						frappe.bold(_("Amount based on formula")),
						frappe.bold(_("Depends On Payment Days")),
					)
					message += "<br><br>" + _(
						"Disable {0} for the {1} component, to prevent the amount from being deducted twice, as its formula already uses a payment-days-based component."
					).format(frappe.bold(_("Depends On Payment Days")), frappe.bold(row.salary_component))
					frappe.throw(message, title=_("Payment Days Dependency"))

	def get_component_abbreviations(self):
		# before the first save a row has no abbreviation yet
		abbreviations = [
			d.abbr or frappe.get_cached_value("Salary Component", d.salary_component, "salary_component_abbr")
			for d in [*self.earnings, *self.deductions]
			if d.depends_on_payment_days
		]
		return [abbr for abbr in abbreviations if abbr]

	def validate_timesheet_component(self):
		if not self.salary_slip_based_on_timesheet:
			return

		for component in self.earnings:
			if component.salary_component == self.salary_component:
				frappe.msgprint(
					_(
						"Row #{0}: Timesheet amount will overwrite the Earning component amount for the Salary Component {1}"
					).format(self.idx, frappe.bold(self.salary_component)),
					title=_("Warning"),
					indicator="orange",
				)
				break

	def sanitize_condition_and_formula_fields(self):
		for table in ("earnings", "deductions"):
			for row in self.get(table):
				row.condition = row.condition.strip() if row.condition else ""
				row.formula = row.formula.strip() if row.formula else ""
				row._condition, row.condition = row.condition, sanitize_expression(row.condition)
				row._formula, row.formula = row.formula, sanitize_expression(row.formula)

	def reset_condition_and_formula_fields(self):
		# set old values (allowing multiline strings for better readability in the doctype form)
		for table in ("earnings", "deductions"):
			for row in self.get(table):
				row.condition = row._condition
				row.formula = row._formula

		self.db_update_all()

	def validate_flexible_benefit_rows(self):
		"""Flexible benefits are allocated in the Flexible Benefits table (yearly
		amounts), not as earning rows."""
		for row in self.earnings:
			if frappe.get_cached_value("Salary Component", row.salary_component, "is_flexible_benefit"):
				frappe.throw(
					_(
						"Row {0}: {1} is a flexible benefit. Add it to the Flexible Benefits table with its yearly amount instead of Earnings."
					).format(row.idx, frappe.bold(row.salary_component)),
					title=_("Flexible Benefit in Earnings"),
				)
		for row in self.employee_benefits:
			if not frappe.get_cached_value("Salary Component", row.salary_component, "is_flexible_benefit"):
				frappe.throw(
					_("Row {0}: {1} is not a flexible benefit component.").format(
						row.idx, frappe.bold(row.salary_component)
					)
				)

	def get_employees(self, **kwargs):
		conditions, values = [], []
		for field, value in kwargs.items():
			if value:
				conditions.append(f"{field}=%s")
				values.append(value)

		condition_str = " and " + " and ".join(conditions) if conditions else ""

		# nosemgrep: frappe-semgrep-rules.rules.frappe-using-db-sql
		employees = frappe.db.sql_list(
			f"select name from tabEmployee where status='Active' {condition_str}",
			tuple(values),
		)

		return employees

	@frappe.whitelist()
	def assign_salary_structure(
		self,
		branch=None,
		grade=None,
		department=None,
		designation=None,
		employee=None,
		payroll_payable_account=None,
		from_date=None,
		base=None,
		variable=None,
		income_tax_slab=None,
	):
		employees = self.get_employees(
			company=self.company,
			grade=grade,
			department=department,
			designation=designation,
			name=employee,
			branch=branch,
		)

		if employees:
			if len(employees) > 20:
				frappe.enqueue(
					assign_salary_structure_for_employees,
					timeout=3000,
					employees=employees,
					salary_structure=self,
					payroll_payable_account=payroll_payable_account,
					from_date=from_date,
					base=base,
					variable=variable,
					income_tax_slab=income_tax_slab,
				)
			else:
				assign_salary_structure_for_employees(
					employees,
					self,
					payroll_payable_account=payroll_payable_account,
					from_date=from_date,
					base=base,
					variable=variable,
					income_tax_slab=income_tax_slab,
				)
		else:
			frappe.msgprint(_("No Employee Found"))

	@frappe.whitelist()
	def preview_ctc(self, base=0, uan_number=0, variable=0):
		"""Employee-free CTC preview.

		Evaluate this structure's earnings/deductions against a hypothetical
		``base`` (plus UAN / variable) and return each component amount with
		gross, employer contributions, total deduction, net and CTC — so HR can
		sanity-check a draft structure, and see how toggling PF (via UAN) shifts
		the CTC, without creating a Salary Structure Assignment or an Employee.

		Called with the live (possibly unsaved) form doc, so it works on drafts.
		"""
		base = flt(base)
		variable = flt(variable)
		uan = 1 if cint(uan_number) else 0

		functions = formula_functions()
		# seed every component abbr to 0 so cross-references never NameError
		data = {
			abbr: 0
			for abbr in frappe.get_all("Salary Component", pluck="salary_component_abbr")
			if abbr
		}
		data.update({"base": base, "variable": variable, "uan_number": uan, **full_month_period()})

		earnings, deductions = [], []
		for row in self.earnings:
			earnings.append(
				{
					"component": row.salary_component,
					"abbr": row.abbr,
					"amount": flt(preview_amount(row, functions, data)),
					"statistical": cint(outside_the_total(row)),
					"exclude_from_ctc": cint(
						frappe.get_cached_value(
							"Salary Component", row.salary_component, "exclude_from_ctc"
						)
					),
					"exclude_from_gross_wages": cint(
						frappe.get_cached_value(
							"Salary Component", row.salary_component, "exclude_from_gross_wages"
						)
					),
				}
			)
		for row in self.deductions:
			deductions.append(
				{
					"component": row.salary_component,
					"abbr": row.abbr,
					"amount": flt(preview_amount(row, functions, data)),
					"statistical": cint(outside_the_total(row)),
				}
			)

		# All paid (non-statistical) earnings; then split out heads paid as an
		# advance / bonus (Statutory Bonus), which stay in Net and CTC but are kept
		# out of Gross Wages under the Payment of Bonus Act.
		paid_earnings = sum(r["amount"] for r in earnings if not r["statistical"])
		bonus_advance = sum(
			r["amount"] for r in earnings if not r["statistical"] and r["exclude_from_gross_wages"]
		)
		gross = paid_earnings - bonus_advance
		# Current-period employer contributions (PF / ESI / EDLI / EPS ...) count
		# toward CTC; long-term / exit provisions flagged exclude_from_ctc
		# (Gratuity, leave-encashment provision) are surfaced as a separate layer.
		# Driven entirely by component flags, so any newly-added component
		# classifies itself — no hard-coded component names.
		employer_ctc = sum(
			r["amount"] for r in earnings if r["statistical"] and not r["exclude_from_ctc"]
		)
		provisions = sum(
			r["amount"] for r in earnings if r["statistical"] and r["exclude_from_ctc"]
		)
		total_deduction = sum(r["amount"] for r in deductions if not r["statistical"])
		# CTC and Net keep the bonus advance (it is a real cost and is paid); only
		# the Gross figure excludes it.
		ctc = paid_earnings + employer_ctc
		return {
			"base": base,
			"uan_number": uan,
			"variable": variable,
			"currency": self.currency,
			"earnings": earnings,
			"deductions": deductions,
			"gross": gross,
			"bonus_advance": bonus_advance,
			"employer_ctc": employer_ctc,
			"provisions": provisions,
			# retained for backward compatibility (all employer-side statistical)
			"employer_contributions": employer_ctc + provisions,
			"total_deduction": total_deduction,
			"net": paid_earnings - total_deduction,
			"ctc": ctc,
			"total_cost": ctc + provisions,
		}


@frappe.whitelist()
def get_ctc_preview(salary_structure, base=0, uan_number=0, variable=0):
	"""CTC preview for a *saved* structure referenced by name — so the same
	ladder can be shown from a Salary Structure Assignment or the bulk-assign
	tool (where the structure is chosen by link, not edited inline)."""
	frappe.has_permission("Salary Structure", doc=salary_structure, throw=True)
	doc = frappe.get_cached_doc("Salary Structure", salary_structure)
	return doc.preview_ctc(base=base, uan_number=uan_number, variable=variable)


def assign_salary_structure_for_employees(
	employees,
	salary_structure,
	payroll_payable_account=None,
	from_date=None,
	base=None,
	variable=None,
	income_tax_slab=None,
):
	assignments = []
	existing_assignments_for = get_existing_assignments(employees, salary_structure, from_date)
	count = 0
	savepoint = "before_assignment_submission"

	for employee in employees:
		try:
			frappe.db.savepoint(savepoint)
			if employee in existing_assignments_for:
				continue

			count += 1

			assignment = create_salary_structure_assignment(
				employee,
				salary_structure.name,
				salary_structure.company,
				salary_structure.currency,
				from_date,
				payroll_payable_account,
				base,
				variable,
				income_tax_slab,
			)
			assignments.append(assignment)
			frappe.publish_progress(
				count * 100 / len(set(employees) - set(existing_assignments_for)),
				title=_("Assigning Structures..."),
			)
		except Exception:
			frappe.db.rollback(save_point=savepoint)
			frappe.log_error(
				f"Salary Structure Assignment failed for employee {employee}",
				reference_doctype="Salary Structure Assignment",
			)

	if assignments:
		salary_approval.tell_made(assignments)


def create_salary_structure_assignment(
	employee,
	salary_structure,
	company,
	currency,
	from_date,
	payroll_payable_account=None,
	base=None,
	variable=None,
	income_tax_slab=None,
):
	# A company-independent (template) structure has no company of its own;
	# the assignment belongs to the employee's company.
	if not company:
		company = frappe.db.get_value("Employee", employee, "company")

	assignment = frappe.new_doc("Salary Structure Assignment")

	if not payroll_payable_account:
		payroll_payable_account = frappe.db.get_value("Company", company, "default_payroll_payable_account")
		if not payroll_payable_account:
			frappe.throw(_('Please set "Default Payroll Payable Account" in Company Defaults'))

	payroll_payable_account_currency = frappe.db.get_value(
		"Account", payroll_payable_account, "account_currency"
	)
	company_curency = erpnext.get_company_currency(company)
	if payroll_payable_account_currency != currency and payroll_payable_account_currency != company_curency:
		frappe.throw(
			_("Invalid Payroll Payable Account. The account currency must be {0} or {1}").format(
				currency, company_curency
			)
		)

	assignment.employee = employee
	assignment.salary_structure = salary_structure
	assignment.company = company
	assignment.currency = currency
	assignment.payroll_payable_account = payroll_payable_account
	assignment.from_date = from_date
	assignment.base = base
	assignment.variable = variable
	assignment.income_tax_slab = income_tax_slab
	assignment.save(ignore_permissions=True)
	# waits for approval, unless whoever runs this may approve it alone
	salary_approval.submit_or_send(assignment)

	return assignment


def get_existing_assignments(employees, salary_structure, from_date):
	filters = {
		"salary_structure": salary_structure.name,
		"employee": ["in", employees],
		"from_date": from_date,
		"docstatus": 1,
	}
	# Only scope by company for company-specific structures. A company-independent
	# (template) structure has a blank company but its assignments carry the
	# employees' real companies, so keying on company here would never match and
	# would let duplicates through — the (structure, employee, from_date) triple
	# already uniquely identifies an existing assignment.
	if salary_structure.company:
		filters["company"] = salary_structure.company
	salary_structures_assignments = frappe.get_all(
		"Salary Structure Assignment", filters=filters, pluck="employee", distinct=True
	)
	if salary_structures_assignments:
		frappe.msgprint(
			_(
				"Skipping Salary Structure Assignment for the following employees, as Salary Structure Assignment records already exists against them. {0}"
			).format("\n".join(salary_structures_assignments))
		)
	return salary_structures_assignments


@frappe.whitelist()
def make_salary_slip(
	source_name,
	target_doc=None,
	employee=None,
	posting_date=None,
	as_print=False,
	print_format=None,
	for_preview=0,
	lwp_days_corrected=None,
):
	"""For the browser: only for whoever may open the structure and make payslips."""
	frappe.has_permission("Salary Slip", "create", throw=True)
	return build_salary_slip(
		source_name,
		target_doc,
		employee,
		posting_date,
		as_print,
		print_format,
		for_preview,
		lwp_days_corrected=lwp_days_corrected,
	)


def build_salary_slip(
	source_name,
	target_doc=None,
	employee=None,
	posting_date=None,
	as_print=False,
	print_format=None,
	for_preview=0,
	ignore_permissions=False,
	lwp_days_corrected=None,
):
	def postprocess(source, target):
		if employee:
			target.employee = employee
			if posting_date:
				target.posting_date = posting_date

		target.run_method(
			"process_salary_structure", for_preview=for_preview, lwp_days_corrected=lwp_days_corrected
		)

	doc = get_mapped_doc(
		"Salary Structure",
		source_name,
		{
			"Salary Structure": {
				"doctype": "Salary Slip",
				"field_map": {
					"total_earning": "gross_pay",
					"name": "salary_structure",
					"currency": "currency",
				},
			}
		},
		target_doc,
		postprocess,
		ignore_child_tables=True,
		ignore_permissions=ignore_permissions,
		cached=True,
	)

	if cint(as_print):
		doc.name = f"Preview for {employee}"
		return frappe.get_print(doc.doctype, doc.name, doc=doc, print_format=print_format)
	else:
		return doc


@frappe.whitelist()
def get_employees(salary_structure):
	employees = frappe.get_list(
		"Salary Structure Assignment",
		filters={"salary_structure": salary_structure, "docstatus": 1},
		pluck="employee",
	)

	if not employees:
		frappe.throw(
			_(
				"There's no Employee with Salary Structure: {0}. Assign {1} to an Employee to preview Salary Slip"
			).format(salary_structure, salary_structure)
		)

	return list(set(employees))


def structure_allowed_for_branch(salary_structure, branch):
	"""A structure with no Applicable Branches is valid everywhere; otherwise the
	employee's branch must be one of them."""
	branches = frappe.get_all(
		"Salary Structure Branch",
		filters={"parent": salary_structure, "parenttype": "Salary Structure"},
		pluck="branch",
	)
	return not branches or branch in branches


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def salary_structure_query(doctype, txt, searchfield, start, page_len, filters):
	"""Salary Structure link search for assignments: submitted, active, this
	company's or company-independent, and valid for the employee's branch
	(structures with no Applicable Branches, or ones listing that branch)."""
	filters = frappe._dict(filters or {})
	branch = filters.get("branch")
	if not branch and filters.get("employee"):
		branch = frappe.db.get_value("Employee", filters.employee, "branch")

	ss = frappe.qb.DocType("Salary Structure")
	sb = frappe.qb.DocType("Salary Structure Branch")
	has_branches = (
		frappe.qb.from_(sb).select(sb.parent).where(sb.parenttype == "Salary Structure").distinct()
	)
	for_branch = (
		frappe.qb.from_(sb)
		.select(sb.parent)
		.where((sb.parenttype == "Salary Structure") & (sb.branch == (branch or "")))
	)
	query = (
		frappe.qb.from_(ss)
		.select(ss.name, ss.min_base, ss.max_base)
		.where(
			(ss.docstatus == 1)
			& (ss.is_active == "Yes")
			& (ss.name.like(f"%{txt}%"))
			& (ss.name.notin(has_branches) | ss.name.isin(for_branch))
		)
		.orderby(ss.name)
		.limit(page_len)
		.offset(start)
	)
	if filters.get("company"):
		query = query.where((ss.company == filters.company) | ss.company.isnull() | (ss.company == ""))
	return query.run()


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_salary_component(doctype, txt, searchfield, start, page_len, filters):
	"""Salary Component picker: active components of the type, one row each, with
	this company's account when set. The company is matched in the join: limiting
	component x company account rows first and filtering in Python left a page of
	other companies' rows, so with several companies the picker came up nearly empty."""
	filters = frappe._dict(filters or {})
	sc = frappe.qb.DocType("Salary Component")
	sca = frappe.qb.DocType("Salary Component Account")

	join_on = sca.parent == sc.name
	if filters.company:
		join_on &= sca.company == filters.company
	else:
		join_on &= sca.company.isnull()  # no company: just the components

	query = (
		frappe.qb.from_(sc)
		.left_join(sca)
		.on(join_on)
		.select(sc.name, sca.account, sca.company)
		.where((sc.disabled == 0) & (sc[searchfield].like(f"%{txt}%") | sc.name.like(f"%{txt}%")))
		.orderby(sc.name)
		.limit(page_len)
		.offset(start)
	)
	if filters.component_type:
		query = query.where(sc.type == filters.component_type)
	return query.run()


def validate_max_benefit_for_flexible_benefit(employee_benefits, max_benefits=None):
	"""Each component at most once, within its own yearly cap, and in total within
	the structure's / assignment's Max Benefits."""
	from frappe.utils import get_link_to_form

	if not employee_benefits:
		return

	benefit_total = 0
	benefit_components = []
	for benefit in employee_benefits:
		if benefit.salary_component in benefit_components:
			frappe.throw(
				_("Salary Component {0} cannot be selected more than once in Employee Benefits").format(
					benefit.salary_component
				)
			)

		benefit_total += flt(benefit.amount)
		max_of_component = frappe.db.get_value("Salary Component", benefit.salary_component, "max_benefit_amount")
		if max_of_component and max_of_component > 0 and flt(benefit.amount) > max_of_component:
			frappe.throw(
				_(
					"Benefit amount {0} for Salary Component {1} should not be greater than maximum benefit amount {2} set in {3}"
				).format(
					benefit.amount,
					benefit.salary_component,
					max_of_component,
					get_link_to_form("Salary Component", benefit.salary_component),
				)
			)
		benefit_components.append(benefit.salary_component)

	if max_benefits and benefit_total > flt(max_benefits):
		frappe.throw(
			_("Total of all employee benefits cannot be greater that Max Benefits Amount {0}").format(max_benefits),
			title=_("Invalid Benefit Amounts"),
		)
