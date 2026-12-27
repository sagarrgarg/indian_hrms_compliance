# Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import re
from collections import defaultdict

import frappe
from frappe import _, scrub
from frappe.model.base_document import get_controller
from frappe.query_builder.functions import Sum
from frappe.utils import add_days, date_diff, escape_html, flt, formatdate, getdate, rounded, strip_html

from indian_hrms_compliance.compat import agg
from indian_hrms_compliance.hr.employee_access import within_companies
from indian_hrms_compliance.hr.employee_facts import read_once
from indian_hrms_compliance.overrides.state_statutory import slips_with_tax
from indian_hrms_compliance.payroll.doctype.payroll_entry.payroll_entry import get_start_end_dates
from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import (
	READS_NET_TOTALS,
	calculate_tax_by_tax_slab,
)


@within_companies
def execute(filters=None):
	return IncomeTaxComputationReport(filters).run()


def _projected_slip():
	"""The class of a slip that is never saved, for a month not paid yet. What it reads of the
	months before it are the submitted slips and, in ``flags.ahead``, the projected ones."""

	class ProjectedSlip(get_controller("Salary Slip")):
		def set_salary_structure_assignment(self):
			self._salary_structure_assignment = self.flags.assignment

		def set_bank_account(self):
			pass

		def get_working_days_details(self, *args, **kwargs):
			super().get_working_days_details(*args, **kwargs)
			first, last = self.actual_start_date, self.actual_end_date
			if (getdate(first), getdate(last)) == (getdate(self.start_date), getdate(self.end_date)):
				return
			# the month the person joins or leaves in, on the days a slip counts
			self.payment_days = date_diff(last, first) + 1
			if not frappe.db.get_single_value("Payroll Settings", "include_holidays_in_total_working_days"):
				self.total_working_days -= len(self.get_holidays_for_employee(self.start_date, self.end_date))
				self.payment_days -= len(self.get_holidays_for_employee(first, last))

		def get_yearly_benefits(self):
			return [frappe._dict(row) for row in self.once("benefits", super().get_yearly_benefits)]

		def once(self, what, read):
			"""The same in every month of an assignment."""
			key = (what, self.flags.assignment.name)
			if key not in self.flags.known:
				self.flags.known[key] = read()
			return self.flags.known[key]

		def _get_benefit_ledger_entries(self, employee_benefits):
			read = super()._get_benefit_ledger_entries
			submitted = self.once("ledger", lambda: read(employee_benefits))
			entries = defaultdict(lambda: defaultdict(float))
			for component, amounts in submitted.items():
				entries[component].update(amounts)
			for slip in self.flags.ahead:
				for row in slip.benefits:
					entries[row["salary_component"]][row["transaction_type"]] += flt(row["amount"])
			return entries

		def paid_earlier_in_the_year(self):
			net, gross = super().paid_earlier_in_the_year()
			ahead = self.flags.ahead
			return net + sum(slip.net_pay for slip in ahead), gross + sum(slip.gross_pay for slip in ahead)

		def paid_earlier_in_the_month(self):
			month = getdate(self.start_date).replace(day=1)
			ahead = sum(slip.net_pay for slip in self.flags.ahead if slip.start_date >= month)
			return super().paid_earlier_in_the_month() + ahead

		def add_additional_salary_components(self, component_type):
			if self.flags.has_additions:
				super().add_additional_salary_components(component_type)

		def add_employee_benefits(self):
			if self.flags.has_benefits:
				super().add_employee_benefits()

		def add_tax_components(self):
			# the report works the tax out itself, on the whole year. The tax of one month matters
			# only to a row that is worked out from the net pay.
			if self.structure_reads(READS_NET_TOTALS, "earnings", "deductions"):
				super().add_tax_components()

		def calculate_net_pay(self, skip_tax_breakup_computation: bool = True):
			super().calculate_net_pay(skip_tax_breakup_computation=True)

	return ProjectedSlip


class IncomeTaxComputationReport:
	def __init__(self, filters=None):
		self.filters = frappe._dict(filters or {})
		self.columns = []
		self.data = []
		self.not_projected = []
		self.employees = frappe._dict()
		self.payroll_period_start_date = None
		self.payroll_period_end_date = None
		if self.filters.payroll_period:
			self.payroll_period_start_date, self.payroll_period_end_date = frappe.db.get_value(
				"Payroll Period", self.filters.payroll_period, ["start_date", "end_date"]
			)

	def run(self):
		self.get_fixed_columns()
		self.get_data()
		return self.columns, self.data, self.get_message()

	def get_data(self):
		self.get_employee_details()
		with read_once(self.employees):
			self.get_future_salary_slips()
		self.get_gross_earnings()
		self.get_income_from_other_sources()
		self.get_tax_exempted_earnings_and_deductions()
		self.get_employee_tax_exemptions()
		self.get_hra()
		self.get_standard_tax_exemption()
		self.get_total_taxable_amount()
		self.get_applicable_tax()
		self.get_total_deducted_tax()
		self.get_payable_tax()

		self.data = list(self.employees.values())

	def get_employee_details(self):
		filters = self.get_employee_filters()
		fields = [
			"name as employee",
			"employee_name",
			"department",
			"designation",
			"date_of_joining",
			"relieving_date",
		]

		employees = frappe.get_all("Employee", filters=filters, fields=fields, order_by="modified desc")
		ss_assignments = self.get_ss_assignments([d.employee for d in employees])

		for d in employees:
			if d.employee in list(ss_assignments.keys()):
				d.update(ss_assignments[d.employee])
				self.employees.setdefault(d.employee, d)

		if not self.employees:
			frappe.throw(_("No employees found with selected filters and active salary structure"))

	def get_employee_filters(self):
		filters = {"company": self.filters.company}
		if self.filters.employee:
			filters = {"name": self.filters.employee}
		elif self.filters.department:
			filters.update({"department": self.filters.department})
		elif self.filters.employee_status:
			filters["status"] = self.filters.employee_status

		return filters

	def get_ss_assignments(self, employees):
		"""Of each employee the assignment in force at the end of the period, with an income tax slab
		that is in use, and the opening figures of the year."""
		self.assignments = frappe._dict()  # of the period and before it, the newest first
		for row in frappe.get_all(
			"Salary Structure Assignment",
			filters={
				"employee": ["in", employees],
				"docstatus": 1,
				"salary_structure": ["is", "set"],
				"from_date": ["<=", self.payroll_period_end_date],
			},
			fields=["*"],
			order_by="from_date desc",
		):
			self.assignments.setdefault(row.employee, []).append(row)

		employee_ss_assignments = frappe._dict()
		for employee, rows in self.assignments.items():
			for d in rows:
				tax_slab = d.income_tax_slab and frappe.get_cached_value(
					"Income Tax Slab", d.income_tax_slab, ["allow_tax_exemption", "disabled"], as_dict=1
				)
				if tax_slab and not tax_slab.disabled:
					opening = self.get_opening_figures(d)
					employee_ss_assignments[employee] = {
						"salary_structure": d.salary_structure,
						"income_tax_slab": d.income_tax_slab,
						"allow_tax_exemption": tax_slab.allow_tax_exemption,
						"taxable_earnings_till_date": flt(opening.get("taxable_earnings_till_date")),
						"tax_deducted_till_date": flt(opening.get("tax_deducted_till_date")),
					}
					break
		return employee_ss_assignments

	def get_opening_figures(self, assignment):
		"""Earnings and tax of this year from before the system held the salary, as a slip reads them
		(SalarySlip._opening_figures): of this assignment, or of the latest earlier one of the year
		that has any."""
		if assignment.from_date < self.payroll_period_start_date:
			return {}
		for row in self.assignments[assignment.employee]:
			if self.payroll_period_start_date <= row.from_date <= assignment.from_date and (
				row.taxable_earnings_till_date or row.tax_deducted_till_date
			):
				return row
		return {}

	def get_future_salary_slips(self):
		"""The months not paid yet, each worked out as its slip would be, on the assignment in force
		then. Months before the person joined, or before the first assignment, have no slip."""
		self.future_salary_slips = frappe._dict()
		self.projected = {}  # the last month of each
		self.ahead = {}  # what a later month reads of the projected ones
		self.with_tax = {}
		self.read_for_projection()

		for employee, details in self.employees.items():
			last_ss = self.last_salary_slips.get(employee)
			start = getdate(add_days(last_ss.end_date, 1) if last_ss else self.payroll_period_start_date)
			joined = details.date_of_joining or start
			relieving_date = details.relieving_date

			while start < self.payroll_period_end_date and (not relieving_date or start <= relieving_date):
				assignment = self.get_assignment_on(employee, max(start, joined))
				frequency = assignment and self.structures[assignment.salary_structure].payroll_frequency
				end = self.get_end_date(frequency or "Monthly", start)
				if assignment and joined <= end:
					try:
						self.project(employee, assignment, frequency, start, end)
					except Exception as error:
						self.not_projected.append((details.employee_name or employee, start, str(error)))
						break
				start = getdate(add_days(end, 1))

	def read_for_projection(self):
		"""What every slip would ask for itself, read for all of them at once."""
		self.not_projected = []
		self.end_dates = {}
		employees = list(self.employees)

		self.last_salary_slips = {}
		for row in frappe.get_all(
			"Salary Slip",
			filters={
				"employee": ["in", employees],
				"docstatus": 1,
				"start_date": ["between", [self.payroll_period_start_date, self.payroll_period_end_date]],
			},
			fields=["employee", "name", "start_date", "end_date"],
			order_by="start_date desc",
		):
			self.last_salary_slips.setdefault(row.employee, row)

		names = {row.salary_structure for employee in employees for row in self.assignments[employee]}
		self.structures = {
			row.name: row
			for row in frappe.get_all(
				"Salary Structure",
				filters={"name": ["in", list(names)]},
				fields=["name", "payroll_frequency", "is_active", "docstatus"],
			)
		}

		# a month asks for its additional salaries only where there can be any
		self.additions = {}  # the days of each
		for row in frappe.get_all(
			"Additional Salary",
			filters={"employee": ["in", employees], "docstatus": 1, "disabled": 0},
			or_filters=[
				["to_date", ">=", self.payroll_period_start_date],
				["payroll_date", ">=", self.payroll_period_start_date],
			],
			fields=["employee", "is_recurring", "from_date", "to_date", "payroll_date"],
		):
			days = (row.from_date, row.to_date) if row.is_recurring else (row.payroll_date, row.payroll_date)
			self.additions.setdefault(row.employee, []).append(days)
		self.known = {}
		assignments = {row.name: employee for employee in employees for row in self.assignments[employee]}
		self.with_benefits = {
			assignments[parent]
			for parent in frappe.get_all(
				"Employee Benefit Detail",
				filters={"parent": ["in", list(assignments)], "parenttype": "Salary Structure Assignment"},
				pluck="parent",
			)
		} | set(
			frappe.get_all(
				"Employee Benefit Application",
				filters={"employee": ["in", employees], "docstatus": 1},
				pluck="employee",
			)
		)
		self.slip_class = _projected_slip()
		self.kept_out_of_gross_wages = frappe.new_doc("Salary Slip")._get_gross_wages_excluded_components()

	def get_assignment_on(self, employee, day):
		"""The one a slip of that day takes (SalarySlip.check_sal_struct): the latest on a structure in
		use. Without any on one in use, the latest."""
		rows = [row for row in self.assignments[employee] if row.from_date <= day]
		in_use = (
			row
			for row in rows
			if (structure := self.structures[row.salary_structure]).docstatus == 1
			and structure.is_active == "Yes"
		)
		return next(in_use, None) or (rows[0] if rows else None)

	def get_end_date(self, frequency, start):
		if (frequency, start) not in self.end_dates:
			self.end_dates[frequency, start] = getdate(get_start_end_dates(frequency, start).end_date)
		return self.end_dates[frequency, start]

	def project(self, employee, assignment, frequency, start, end):
		messages = len(frappe.local.message_log)
		ss = self.slip_class(frappe.new_doc("Salary Slip").as_dict())
		ss.update(
			{
				"employee": employee,
				"start_date": start,
				"end_date": end,
				"salary_structure": assignment.salary_structure,
				"payroll_frequency": frequency,
				"company": self.filters.company,
			}
		)
		ahead = self.ahead.setdefault(employee, [])
		ss.flags.update(
			{
				"assignment": assignment,
				"has_additions": any(
					first <= end and last >= start for first, last in self.additions.get(employee, [])
				),
				"known": self.known,
				"has_benefits": employee in self.with_benefits,
				"ahead": ahead,
				"slips_before": lambda tax_component: self.get_slips_before(employee, tax_component),
			}
		)
		ss._earlier_opening = (assignment.name, self.get_opening_figures(assignment))
		ss._excl_gross_cache = self.kept_out_of_gross_wages
		try:
			ss.process_salary_structure(for_preview=1)
		except Exception:
			del frappe.local.message_log[messages:]  # said once, above the report
			raise
		ahead.append(
			frappe._dict(
				start_date=getdate(start),
				gross_pay=flt(ss.gross_pay),
				net_pay=flt(ss.net_pay),
				branch=ss.get("branch"),
				benefits=getattr(ss, "benefit_ledger_components", None) or [],
				slip=ss,
			)
		)
		self.projected[employee] = ss
		self.future_salary_slips.setdefault(employee, []).append(ss.as_dict())

	def get_slips_before(self, employee, tax_component):
		"""The months before, paid and projected, each with its professional tax."""
		if tax_component not in self.with_tax:
			paid = self.with_tax[tax_component] = {}
			begin = getdate(self.payroll_period_start_date)
			for row in slips_with_tax(list(self.employees), begin, tax_component, submitted=True):
				paid.setdefault(row.employee, []).append(row)
		ahead = []
		for row in self.ahead[employee]:
			tax = sum(flt(d.amount) for d in row.slip.deductions if d.salary_component == tax_component)
			ahead.append(frappe._dict(row, tax=tax))
		return self.with_tax[tax_component].get(employee, []) + ahead

	def get_message(self):
		"""Whose year is not complete, and why: their tax would look too low without a word."""
		if not self.not_projected:
			return None
		rows = "".join(
			"<li>{}</li>".format(
				_("{0}, from {1}: {2}").format(escape_html(name), formatdate(start), strip_html(error))
			)
			for name, start, error in self.not_projected[:20]
		)
		return "{}<ul>{}</ul>".format(
			_("The coming months of {0} employees could not be worked out, so their tax is too low here:").format(
				len(self.not_projected)
			),
			rows,
		)

	def get_gross_earnings(self):
		# Get total earnings from existing salary slip
		ss = frappe.qb.DocType("Salary Slip")
		existing_ss = frappe._dict(
			(
				frappe.qb.from_(ss)
				.select(ss.employee, Sum(ss.base_gross_pay).as_("amount"))
				.where(ss.docstatus == 1)
				.where(ss.employee.isin(list(self.employees.keys())))
				.where(ss.start_date >= self.payroll_period_start_date)
				.where(ss.end_date <= self.payroll_period_end_date)
				.groupby(ss.employee)
			).run()
		)

		for employee, employee_details in self.employees.items():
			opening_taxable_earnings = employee_details["taxable_earnings_till_date"]
			future_ss_earnings = self.get_future_earnings(employee)
			gross_earnings = (
				flt(opening_taxable_earnings) + flt(existing_ss.get(employee)) + future_ss_earnings
			)

			self.employees[employee].setdefault("gross_earnings", gross_earnings)

	def get_future_earnings(self, employee):
		future_earnings = 0.0
		for ss in self.future_salary_slips.get(employee, []):
			future_earnings += flt(ss.base_gross_pay)

		return future_earnings

	def get_tax_exempted_earnings_and_deductions(self):
		# Get component totals from existing salary slips, by what each row says: the component may
		# have been changed or disabled since, and a benefit paid without bills is taxed on its row
		ss = frappe.qb.DocType("Salary Slip")
		ss_comps = frappe.qb.DocType("Salary Detail")

		records = (
			frappe.qb.from_(ss)
			.inner_join(ss_comps)
			.on(ss.name == ss_comps.parent)
			.select(
				ss.employee,
				ss_comps.salary_component,
				ss_comps.parentfield,
				Sum(ss_comps.amount).as_("amount"),
			)
			.where(ss.docstatus == 1)
			.where(ss.employee.isin(list(self.employees.keys())))
			.where(ss_comps.do_not_include_in_total == 0)
			.where(
				((ss_comps.parentfield == "earnings") & (ss_comps.is_tax_applicable == 0))
				| ((ss_comps.parentfield == "deductions") & (ss_comps.exempted_from_income_tax == 1))
			)
			.where(ss.start_date >= self.payroll_period_start_date)
			.where(ss.end_date <= self.payroll_period_end_date)
			.groupby(ss.employee, ss_comps.salary_component, ss_comps.parentfield)
		).run(as_dict=True)

		exempted = {employee: {} for employee in self.employees}
		for d in records:
			self.add_exemption(exempted, d.employee, d.parentfield, d)
		for employee, slips in self.future_salary_slips.items():
			for slip in slips:
				for row in slip.earnings:
					if not row.is_tax_applicable and not row.do_not_include_in_total:
						self.add_exemption(exempted, employee, "earnings", row)
				for row in slip.deductions:
					if row.exempted_from_income_tax and not row.do_not_include_in_total:
						self.add_exemption(exempted, employee, "deductions", row)

		self.add_exemption_columns({component for amounts in exempted.values() for component in amounts})
		for employee, amounts in exempted.items():
			self.employees[employee].update({scrub(component): flt(amount) for component, amount in amounts.items()})
			self.employees[employee]["total_exemption"] = sum(amounts.values())

	def add_exemption(self, exempted, employee, table, row):
		"""Pay that is not taxed is out of the taxable amount under every slab; a deduction only where
		the slab allows exemptions."""
		if table == "deductions" and not self.employees[employee]["allow_tax_exemption"]:
			return
		component = row.salary_component
		exempted[employee][component] = flt(exempted[employee].get(component)) + flt(row.amount)

	def add_exemption_columns(self, components):
		"""A column for each component that is not taxed today, and for each other one that was not."""
		for kind, flag in (("Earning", {"is_tax_applicable": 0}), ("Deduction", {"exempted_from_income_tax": 1})):
			for name in frappe.get_all("Salary Component", {"type": kind, "disabled": 0, **flag}, pluck="name"):
				self.add_column(name)
				components.discard(name)
		for name in sorted(components):
			self.add_column(name)

	def get_employee_tax_exemptions(self):
		# add columns
		exemption_categories = frappe.get_all("Employee Tax Exemption Category", {"is_active": 1})
		for d in exemption_categories:
			self.add_column(d.name)

		self.employees_with_proofs = []
		self.get_tax_exemptions("Employee Tax Exemption Proof Submission")
		if self.filters.consider_tax_exemption_declaration:
			self.get_tax_exemptions("Employee Tax Exemption Declaration")

	def get_tax_exemptions(self, source):
		# Get category-wise exmeptions based on submitted proofs or declarations
		if source == "Employee Tax Exemption Proof Submission":
			child_doctype = "Employee Tax Exemption Proof Submission Detail"
		else:
			child_doctype = "Employee Tax Exemption Declaration Category"

		max_exemptions = self.get_max_exemptions_based_on_category()

		par = frappe.qb.DocType(source)
		child = frappe.qb.DocType(child_doctype)

		records = (
			frappe.qb.from_(par)
			.inner_join(child)
			.on(par.name == child.parent)
			.select(par.employee, child.exemption_category, Sum(child.amount).as_("amount"))
			.where(par.docstatus == 1)
			.where(par.employee.isin(list(self.employees.keys())))
			.where(par.payroll_period == self.filters.payroll_period)
			.groupby(par.employee, child.exemption_category)
		).run(as_dict=True)

		for d in records:
			if not self.employees[d.employee]["allow_tax_exemption"]:
				continue

			if source == "Employee Tax Exemption Declaration" and d.employee in self.employees_with_proofs:
				continue

			amount = flt(d.amount)
			max_eligible_amount = flt(max_exemptions.get(d.exemption_category))
			if max_eligible_amount and amount > max_eligible_amount:
				amount = max_eligible_amount

			self.employees[d.employee].setdefault(scrub(d.exemption_category), amount)
			self.employees[d.employee]["total_exemption"] += amount

			if (
				source == "Employee Tax Exemption Proof Submission"
				and d.employee not in self.employees_with_proofs
			):
				self.employees_with_proofs.append(d.employee)

	def get_max_exemptions_based_on_category(self):
		return dict(
			frappe.get_all(
				"Employee Tax Exemption Category",
				filters={"is_active": 1},
				fields=["name", "max_amount"],
				as_list=1,
			)
		)

	def get_hra(self):
		if not frappe.get_meta("Employee Tax Exemption Declaration").has_field("monthly_house_rent"):
			return

		self.add_column("HRA")

		self.employees_with_proofs = []
		self.get_eligible_hra("Employee Tax Exemption Proof Submission")
		if self.filters.consider_tax_exemption_declaration:
			self.get_eligible_hra("Employee Tax Exemption Declaration")

	def get_eligible_hra(self, source):
		if source == "Employee Tax Exemption Proof Submission":
			hra_amount_field = "total_eligible_hra_exemption"
		else:
			hra_amount_field = "annual_hra_exemption"

		records = frappe.get_all(
			source,
			filters={
				"docstatus": 1,
				"employee": ["in", list(self.employees.keys())],
				"payroll_period": self.filters.payroll_period,
			},
			fields=["employee", hra_amount_field],
			as_list=1,
		)

		for d in records:
			if not self.employees[d[0]]["allow_tax_exemption"]:
				continue

			if d[0] not in self.employees_with_proofs:
				self.employees[d[0]].setdefault("hra", flt(d[1]))

				self.employees[d[0]]["total_exemption"] += flt(d[1])
				self.employees_with_proofs.append(d[0])

	def get_standard_tax_exemption(self):
		self.add_column("Standard Tax Exemption")

		standard_exemptions_per_slab = dict(
			frappe.get_all(
				"Income Tax Slab",
				# by name: a slab for all companies has none, and one assigned earlier may be disabled
				filters={
					"name": ("in", [e.get("income_tax_slab") for e in self.employees.values()] or [""])
				},
				fields=["name", "standard_tax_exemption_amount"],
				as_list=1,
			)
		)

		for emp_details in self.employees.values():
			income_tax_slab = emp_details.get("income_tax_slab")
			standard_exemption = standard_exemptions_per_slab.get(income_tax_slab, 0)
			emp_details["standard_tax_exemption"] = standard_exemption
			emp_details.setdefault("total_exemption", 0)
			emp_details["total_exemption"] += standard_exemption

		self.add_column("Total Exemption")

	def get_income_from_other_sources(self):
		self.add_column("Other Income")

		incomes = {
			row.employee: row.total_amount
			for row in frappe.get_all(
				"Employee Other Income",
				filters={
					"employee": ["in", list(self.employees)],
					"payroll_period": self.filters.payroll_period,
					"company": self.filters.company,
					"docstatus": 1,
				},
				fields=["employee", agg("SUM", "amount", "total_amount")],
				group_by="employee",
			)
		}
		for employee, details in self.employees.items():
			details.setdefault("other_income", flt(incomes.get(employee)))

	def get_total_taxable_amount(self):
		"""What the columns before it add up to: a raise, a bonus or a leaver's last month still to come
		counts with its own amount."""
		self.add_column("Total Taxable Amount")

		for details in self.employees.values():
			details["total_taxable_amount"] = max(
				flt(details["gross_earnings"]) + flt(details["other_income"]) - flt(details["total_exemption"]), 0.0
			)

	def get_applicable_tax(self):
		self.add_column("Income Tax (Slab Based)", "income_tax_slab_based")
		self.add_column("Other Taxes and Charges")
		self.add_column("Total Applicable Tax", "applicable_tax")

		is_tax_rounded = frappe.db.get_value(
			"Salary Component",
			{"variable_based_on_taxable_salary": 1, "disabled": 0},
			"round_to_the_nearest_integer",
		)

		for emp, emp_details in self.employees.items():
			tax_slab = emp_details.get("income_tax_slab")
			if tax_slab:
				tax_slab = frappe.get_cached_doc("Income Tax Slab", tax_slab)
				eval_globals, eval_locals = (
					self.get_data_for_eval(emp) if self.reads_more_than_income(tax_slab) else (None, {})
				)
				tax_amount, other_taxes_and_charges = calculate_tax_by_tax_slab(
					emp_details["total_taxable_amount"],
					tax_slab,
					eval_globals=eval_globals,
					eval_locals=eval_locals,
				)
			else:
				tax_amount = 0.0
				other_taxes_and_charges = 0.0

			if is_tax_rounded:
				tax_amount = rounded(tax_amount)
				other_taxes_and_charges = rounded(other_taxes_and_charges)

			emp_details["income_tax_slab_based"] = tax_amount - other_taxes_and_charges
			emp_details["other_taxes_and_charges"] = other_taxes_and_charges
			emp_details["applicable_tax"] = tax_amount

	def get_data_for_eval(self, emp: str) -> tuple:
		salary_slip = self.projected.get(emp)
		if not salary_slip and (last_ss := self.last_salary_slips.get(emp)):
			salary_slip = frappe.get_cached_doc("Salary Slip", last_ss.name)
		if not salary_slip:
			return None, frappe._dict(frappe.get_cached_doc("Employee", emp).as_dict())

		return salary_slip.whitelisted_globals, salary_slip.get_data_for_eval()[0]

	@staticmethod
	def reads_more_than_income(tax_slab) -> bool:
		"""Whether a condition of the slab reads the employee or the slip, and not the income alone."""
		words = set(re.findall(r"[A-Za-z_]\w*", " ".join(row.condition or "" for row in tax_slab.slabs)))
		return not words <= {"annual_taxable_earning", "and", "or", "not"}

	def get_total_deducted_tax(self):
		SalaryComponent = frappe.qb.DocType("Salary Component")
		tax_components = (
			frappe.qb.from_(SalaryComponent)
			.select(SalaryComponent.name)
			.where(
				(SalaryComponent.is_income_tax_component == 1)
				| (SalaryComponent.variable_based_on_taxable_salary == 1)
			)
			.where(SalaryComponent.type == "Deduction")
			.where(SalaryComponent.disabled == 0)
		).run(pluck="name")
		if not tax_components:
			return []

		self.add_column("Total Tax Deducted")

		ss = frappe.qb.DocType("Salary Slip")
		ss_ded = frappe.qb.DocType("Salary Detail")

		records = (
			frappe.qb.from_(ss)
			.inner_join(ss_ded)
			.on(ss.name == ss_ded.parent)
			.select(ss.employee, Sum(ss_ded.amount).as_("amount"))
			.where(ss.docstatus == 1)
			.where(ss.employee.isin(list(self.employees.keys())))
			.where(ss_ded.salary_component.isin(tax_components))
			.where(ss_ded.parentfield == "deductions")
			.where(ss.start_date >= self.payroll_period_start_date)
			.where(ss.end_date <= self.payroll_period_end_date)
			.groupby(ss.employee)
		).run(as_dict=True)

		deducted = {d.employee: d.amount for d in records}
		for employee, details in self.employees.items():
			details["total_tax_deducted"] = flt(details.get("tax_deducted_till_date")) + flt(
				deducted.get(employee)
			)

	def get_payable_tax(self):
		self.add_column("Payable Tax")

		for __, emp_details in self.employees.items():
			payable_tax = flt(emp_details.get("applicable_tax")) - flt(emp_details.get("total_tax_deducted"))
			if payable_tax < 0:
				payable_tax = 0.0
			emp_details["payable_tax"] = payable_tax

	def add_column(self, label, fieldname=None, fieldtype=None, options=None, width=None):
		col = {
			"label": _(label),
			"fieldname": fieldname or scrub(label),
			"fieldtype": fieldtype or "Currency",
			"options": options,
			"width": width or "140px",
		}
		self.columns.append(col)

	def get_fixed_columns(self):
		self.columns = [
			{
				"label": _("Employee"),
				"fieldname": "employee",
				"fieldtype": "Link",
				"options": "Employee",
				"width": "140px",
			},
			{
				"label": _("Employee Name"),
				"fieldname": "employee_name",
				"fieldtype": "Data",
				"width": "160px",
			},
			{
				"label": _("Department"),
				"fieldname": "department",
				"fieldtype": "Link",
				"options": "Department",
				"width": "140px",
			},
			{
				"label": _("Designation"),
				"fieldname": "designation",
				"fieldtype": "Link",
				"options": "Designation",
				"width": "140px",
			},
			{"label": _("Date of Joining"), "fieldname": "date_of_joining", "fieldtype": "Date"},
			{
				"label": _("Income Tax Slab"),
				"fieldname": "income_tax_slab",
				"fieldtype": "Link",
				"options": "Income Tax Slab",
				"width": "140px",
			},
			{
				"label": _("Gross Earnings"),
				"fieldname": "gross_earnings",
				"fieldtype": "Currency",
				"width": "140px",
			},
		]
