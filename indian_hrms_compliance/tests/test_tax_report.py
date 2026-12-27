# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Income Tax Computation: the pay of the year, paid and still to come, and the tax on it.

The structure of these tests pays the base as Basic and 500 a month that is not taxed, and takes
a tenth of Basic as an exempted deduction. The slab takes 10% from 1,000 on and allows 100 as
the standard exemption, so every figure can be checked by hand."""

from unittest.mock import patch

import frappe
from frappe.utils import add_months, flt, get_last_day, getdate

from indian_hrms_compliance.compat import agg
from indian_hrms_compliance.payroll.doctype.payroll_period.payroll_period import get_payroll_period
from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import SalarySlip
from indian_hrms_compliance.payroll.report.income_tax_computation.income_tax_computation import execute
from indian_hrms_compliance.tests.test_many_people import Counting, queries

PERIOD, SLAB, PAY, NEW_PAY = "ZZ Tax Year", "ZZ Tax Slab", "ZZ Tax Pay", "ZZ Tax New Pay"
BASIC, FREE, SAVING = "ZZ Tax Basic", "ZZ Tax Free", "ZZ Tax Saving"


def insert(doctype, name, **values):
	doc = frappe.new_doc(doctype)
	doc.update(values)
	doc.name = name
	doc.db_insert()
	for table in doc.meta.get_table_fields():
		for row in doc.get(table.fieldname):
			row.parent = name
			row.docstatus = doc.docstatus
			row.db_insert()
	return doc


class TestTaxReport(Counting):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		insert("Payroll Period", PERIOD, company=cls.company, start_date="2026-04-01", end_date="2027-03-31")
		for name, abbr, kind, flag in (
			(BASIC, "ZTB", "Earning", {"is_tax_applicable": 1}),
			(FREE, "ZTF", "Earning", {"is_tax_applicable": 0}),
			(SAVING, "ZTS", "Deduction", {"exempted_from_income_tax": 1}),
		):
			insert(
				"Salary Component", name, salary_component=name, salary_component_abbr=abbr, type=kind, **flag
			)
		insert(
			"Income Tax Slab",
			SLAB,
			docstatus=1,
			company=cls.company,
			currency="INR",
			effective_from="2026-04-01",
			allow_tax_exemption=1,
			standard_tax_exemption_amount=100,
			slabs=[{"from_amount": 1000, "to_amount": 0, "percent_deduction": 10}],
		)
		cls.structure(PAY, "base")
		cls.structure(NEW_PAY, "base * 2")
		get_payroll_period.clear_cache()
		cls.addClassCleanup(get_payroll_period.clear_cache)

	@classmethod
	def structure(cls, name, basic):
		row = {"amount_based_on_formula": 1, "depends_on_payment_days": 1}
		insert(
			"Salary Structure",
			name,
			docstatus=1,
			company=cls.company,
			is_active="Yes",
			currency="INR",
			payroll_frequency="Monthly",
			earnings=[
				{"salary_component": BASIC, "abbr": "ZTB", "formula": basic, "is_tax_applicable": 1, **row},
				{"salary_component": FREE, "abbr": "ZTF", "formula": "500", **row},
			],
			deductions=[
				{
					"salary_component": SAVING,
					"abbr": "ZTS",
					"formula": "ZTB * 0.1",
					"exempted_from_income_tax": 1,
					**row,
				}
			],
		)

	def setUp(self):
		super().setUp()
		frappe.db.delete("Salary Structure Assignment", {"company": self.company})
		frappe.db.set_single_value("Payroll Settings", "include_holidays_in_total_working_days", 1)
		frappe.db.set_value(
			"Employee",
			{"name": ("in", (self.anna, self.bina, self.carl))},
			{"date_of_joining": "2020-01-01", "relieving_date": None},
		)
		frappe.clear_cache()

	def pay(self, employee, base=3000, on="2026-01-01", structure=PAY, slab=SLAB, **opening):
		insert(
			"Salary Structure Assignment",
			f"ZZ-{employee}-{on}",
			docstatus=1,
			employee=employee,
			company=self.company,
			salary_structure=structure,
			from_date=on,
			base=base,
			currency="INR",
			income_tax_slab=slab,
			**opening,
		)

	def report(self):
		result = execute({"company": self.company, "payroll_period": PERIOD, "employee_status": "Active"})
		return {row.employee: row for row in result[1]}, result[2]

	def is_taxed_on(self, row, gross, exempt):
		self.assertEqual(flt(row.gross_earnings, 2), gross)
		self.assertEqual(flt(row.total_exemption, 2), exempt)
		self.assertEqual(flt(row.total_taxable_amount, 2), gross - exempt)
		self.assertEqual(flt(row.applicable_tax, 2), flt((gross - exempt - 1000 + 1) * 0.1, 2))

	def test_pay_that_is_not_taxed_is_taken_off_once(self):
		self.pay(self.anna)
		rows, message = self.report()
		# 12 x 3,500; off: 12 x 500, 12 x 300 and the standard 100
		self.is_taxed_on(rows[self.anna], 42000, 6000 + 3600 + 100)
		self.assertIsNone(message)

	def test_a_slab_without_exemptions_still_leaves_untaxed_pay_out(self):
		frappe.db.set_value("Income Tax Slab", SLAB, "allow_tax_exemption", 0)
		self.pay(self.anna)
		self.is_taxed_on(self.report()[0][self.anna], 42000, 6000 + 100)

	def test_a_raise_counts_from_its_month_on_the_same_structure_or_another(self):
		self.pay(self.anna)
		self.pay(self.anna, 9000, "2026-10-01")
		self.pay(self.bina)
		self.pay(self.bina, 4500, "2026-10-01", structure=NEW_PAY)
		self.pay(self.bina, 99000, "2027-04-01")  # of the next year
		rows = self.report()[0]
		for who in (self.anna, self.bina):
			self.is_taxed_on(rows[who], 6 * 3500 + 6 * 9500, 6000 + 6 * 300 + 6 * 900 + 100)

	def test_who_joins_later_does_not_stop_the_report_and_is_paid_from_that_day(self):
		"""It stopped for everybody at the first person whose assignment begins after 1 April."""
		frappe.db.set_value("Employee", self.carl, "date_of_joining", "2026-09-16")
		self.pay(self.carl, on="2026-09-16")
		self.pay(self.anna)
		rows, message = self.report()
		self.is_taxed_on(rows[self.carl], 6.5 * 3500, 6.5 * 800 + 100)
		self.is_taxed_on(rows[self.anna], 42000, 9700)
		self.assertIsNone(message)

	def rules_of_the_year(self):
		"""What a month takes from those before it: a benefit held back to the end of the year, a
		professional tax by the half year with a cap for the year, a row that reads the pay to date."""
		for name, abbr, kind, flags in (
			(
				"ZZ Tax Books",
				"ZTBK",
				"Earning",
				{"is_flexible_benefit": 1, "payout_method": "Accrue and payout at end of payroll period"},
			),
			("ZZ Tax Reward", "ZTR", "Earning", {"is_tax_applicable": 1}),
			("ZZ Tax PT", "ZTP", "Deduction", {"exempted_from_income_tax": 1}),
		):
			insert(
				"Salary Component",
				name,
				salary_component=name,
				salary_component_abbr=abbr,
				type=kind,
				**flags,
			)
		insert(
			"Indian State",
			"ZZ",
			state_code="ZZ",
			state_name="ZZ State",
			pt_applicable=1,
			pt_max_annual_cap=1500,
			pt_slabs=[
				{
					"gender": "Any",
					"period": "Half-yearly",
					"from_amount": 0,
					"to_amount": 99999,
					"amount": 200,
				},
				{"gender": "Any", "period": "Half-yearly", "from_amount": 100000, "amount": 1000},
			],
		)
		insert("Branch", "ZZ Tax Branch", branch="ZZ Tax Branch", indian_state="ZZ")
		frappe.db.delete("Statutory Component Mapping", {"company": self.company})
		insert("Statutory Component Mapping", self.company, company=self.company, pt_component="ZZ Tax PT")
		self.structure("ZZ Tax Rich Pay", "base")
		structure = frappe.get_doc("Salary Structure", "ZZ Tax Rich Pay")
		row = structure.append(
			"earnings",
			{
				"salary_component": "ZZ Tax Reward",
				"abbr": "ZTR",
				"amount_based_on_formula": 1,
				"formula": "700 if gross_year_to_date > 100000 else 0",
				"is_tax_applicable": 1,
			},
		)
		row.docstatus = 1
		row.db_insert()
		for setting, value in {
			"payroll_based_on": "Leave",
			"include_holidays_in_total_working_days": 0,
		}.items():
			frappe.db.set_single_value("Payroll Settings", setting, value)
		days = [getdate(f"2026-{month:02}-{day:02}") for month in range(4, 13) for day in (2, 9, 16, 23)]
		holidays = insert(
			"Holiday List",
			"ZZ Tax Holidays",
			from_date="2026-04-01",
			to_date="2027-03-31",
			holidays=[{"holiday_date": day, "description": "ZZ"} for day in days],
		)
		people = (self.anna, self.bina, self.carl)
		frappe.db.set_value(
			"Employee", {"name": ("in", people)}, {"branch": "ZZ Tax Branch", "holiday_list": holidays.name}
		)
		frappe.db.set_value("Employee", self.bina, "relieving_date", "2026-11-12")
		frappe.db.set_value("Employee", self.carl, "date_of_joining", "2026-09-16")
		for who in people:
			self.pay(who, 30000, "2026-04-01" if who != self.carl else "2026-09-16", "ZZ Tax Rich Pay")
			name = frappe.db.get_value("Salary Structure Assignment", {"employee": who})
			benefit = frappe.new_doc("Employee Benefit Detail")
			benefit.update({"parent": name, "parenttype": "Salary Structure Assignment"})
			benefit.update({"parentfield": "employee_benefits", "docstatus": 1})
			benefit.update({"salary_component": "ZZ Tax Books", "amount": 12000})
			benefit.db_insert()
		frappe.clear_cache()
		return people

	def pay_the_month(self, employee, start):
		"""The slip of the month, worked out and submitted (without the books)."""
		slip = frappe.new_doc("Salary Slip")
		slip.update({"employee": employee, "company": self.company, "payroll_frequency": "Monthly"})
		slip.update({"start_date": start, "end_date": get_last_day(start), "exchange_rate": 1})
		slip.update({"posting_date": get_last_day(start)})
		slip.insert(ignore_permissions=True)
		for table in ("earnings", "deductions"):
			for row in slip.get(table):
				row.db_set("docstatus", 1)
		slip.db_set({"docstatus": 1, "status": "Submitted"})
		slip.create_benefits_ledger_entry()

	def test_the_year_ahead_is_what_its_slips_will_come_to(self):
		people = self.rules_of_the_year()
		figures = ("gross_earnings", "total_exemption", "total_taxable_amount", "zz_tax_pt", "zz_tax_free")

		def year():
			rows, message = self.report()
			self.assertIsNone(message)
			return {who: {f: flt(rows[who].get(f), 2) for f in figures} for who in people}

		seen = {0: year()}
		# a draft is not paid: the month is projected, and counted once
		draft = {"employee": self.anna, "company": self.company, "start_date": "2026-05-01"}
		insert(
			"Salary Slip",
			"ZZ-TAX-DRAFT",
			**draft,
			end_date="2026-05-31",
			gross_pay=99999,
			deductions=[{"salary_component": "ZZ Tax PT", "amount": 900}],
		)
		self.assertEqual(year(), seen[0])
		frappe.db.delete("Salary Slip", {"name": "ZZ-TAX-DRAFT"})
		frappe.db.delete("Salary Detail", {"parent": "ZZ-TAX-DRAFT"})
		for months in range(1, 13):
			start = add_months(getdate("2026-04-01"), months - 1)
			for who in people:
				joined, left = frappe.db.get_value("Employee", who, ["date_of_joining", "relieving_date"])
				if joined <= get_last_day(start) and (not left or left >= start):
					self.pay_the_month(who, start)
			seen[months] = year()
		slips = dict(
			frappe.get_all(
				"Salary Slip",
				{"employee": ("in", people)},
				["employee", agg("SUM", "gross_pay", "paid")],
				group_by="employee",
				as_list=True,
			)
		)
		for who in people:
			paid = seen[12][who]
			self.assertEqual(paid["gross_earnings"], flt(slips[who], 2))
			self.assertGreater(paid["zz_tax_pt"], 0)
			for months in range(12):
				self.assertEqual(seen[months][who], paid, f"{who} after {months} months")
		self.assertEqual(seen[12][self.anna]["zz_tax_pt"], 1500)

	def test_untaxed_pay_stays_untaxed_when_its_component_changes(self):
		self.pay(self.anna)
		row = {"docstatus": 1}
		insert(
			"Salary Slip",
			"ZZ-TAX-SLIP",
			docstatus=1,
			employee=self.anna,
			company=self.company,
			start_date="2026-04-01",
			end_date="2027-03-31",
			payroll_frequency="Monthly",
			gross_pay=20000,
			base_gross_pay=20000,
			earnings=[
				{"salary_component": BASIC, "amount": 15000, "is_tax_applicable": 1, **row},
				{"salary_component": FREE, "amount": 2000, "is_tax_applicable": 0, **row},
				# a benefit without bills, paid as salary
				{"salary_component": FREE, "amount": 3000, "is_tax_applicable": 1, **row},
			],
		)
		self.is_taxed_on(self.report()[0][self.anna], 20000, 2000 + 100)
		frappe.db.set_value("Salary Component", FREE, "disabled", 1)
		self.is_taxed_on(self.report()[0][self.anna], 20000, 2000 + 100)
		result = execute({"company": self.company, "payroll_period": PERIOD, "employee_status": "Active"})
		self.assertEqual([c["label"] for c in result[0]].count(FREE), 1)

	def test_the_tax_is_taken_once_whatever_components_there_are(self):
		"""Every company has a row in every component, so each tax component of the site is one of
		the company; each one takes the whole tax."""
		frappe.db.set_value("Salary Component", {"variable_based_on_taxable_salary": 1}, "disabled", 1)
		for name in ("ZZ A Tax", "ZZ B Tax"):
			insert(
				"Salary Component",
				name,
				salary_component=name,
				salary_component_abbr=name.replace(" ", ""),
				type="Deduction",
				variable_based_on_taxable_salary=1,
				accounts=[{"company": self.company}],
			)
		self.addCleanup(frappe.cache().delete_value, "tax_components_by_company")
		frappe.cache().delete_value("tax_components_by_company")

		def taxed():
			slip = frappe.new_doc("Salary Slip")
			slip.update({"employee": self.anna, "company": self.company, "start_date": "2026-05-01"})
			return slip.get_tax_components()

		self.assertEqual(taxed(), ["ZZ A Tax"])
		# the one in use goes on: what was paid under another name is not counted
		insert(
			"Salary Slip",
			"ZZ-SLIP-TAX",
			docstatus=1,
			employee=self.anna,
			company=self.company,
			start_date="2026-04-01",
			end_date="2026-04-30",
			deductions=[
				{"salary_component": "ZZ B Tax", "amount": 50, "variable_based_on_taxable_salary": 1}
			],
		)
		self.assertEqual(taxed(), ["ZZ B Tax"])
		frappe.db.set_value("Salary Component", "ZZ B Tax", "disabled", 1)
		frappe.cache().delete_value("tax_components_by_company")
		self.assertEqual(taxed(), ["ZZ A Tax"])

	def test_a_structure_names_one_tax(self):
		doc = frappe.new_doc("Salary Structure")
		for name in ("ZZ A Tax", "ZZ B Tax"):
			doc.append("deductions", {"salary_component": name, "variable_based_on_taxable_salary": 1})
		with self.assertRaisesRegex(frappe.ValidationError, "whole income tax"):
			doc.validate_component_based_on_tax_slab()
		doc.deductions.pop()
		doc.validate_component_based_on_tax_slab()

	def test_who_leaves_is_paid_to_the_last_day(self):
		self.pay(self.anna)
		self.pay(self.bina)
		frappe.db.set_value("Employee", self.anna, "relieving_date", "2026-09-15")
		frappe.db.set_value("Employee", self.bina, "relieving_date", "2026-09-01")
		rows = self.report()[0]
		self.is_taxed_on(rows[self.anna], 5.5 * 3500, 5.5 * 800 + 100)
		self.assertEqual(flt(rows[self.bina].gross_earnings, 2), flt(5 * 3500 + 3500 / 30, 2))

	def test_months_paid_and_months_to_come_add_up(self):
		self.pay(self.anna)
		row = {"docstatus": 1}
		insert(
			"Salary Slip",
			"ZZ-TAX-SLIP",
			docstatus=1,
			employee=self.anna,
			company=self.company,
			start_date="2026-04-01",
			end_date="2026-08-31",
			salary_structure=PAY,
			payroll_frequency="Monthly",
			gross_pay=20000,
			base_gross_pay=20000,
			earnings=[
				{"salary_component": BASIC, "amount": 18000, "is_tax_applicable": 1, **row},
				{"salary_component": FREE, "amount": 2000, **row},
				# an employer's share, shown and not paid
				{"salary_component": FREE, "amount": 7777, "do_not_include_in_total": 1, **row},
			],
			deductions=[{"salary_component": SAVING, "amount": 1500, "exempted_from_income_tax": 1, **row}],
		)
		self.is_taxed_on(self.report()[0][self.anna], 20000 + 7 * 3500, 2000 + 1500 + 7 * 800 + 100)

	def test_the_opening_figures_of_the_year_survive_a_raise(self):
		self.pay(self.anna, on="2026-04-01", taxable_earnings_till_date=5000, tax_deducted_till_date=400)
		self.pay(self.anna, on="2026-10-01")
		self.pay(self.bina, on="2026-01-01", taxable_earnings_till_date=5000, tax_deducted_till_date=400)
		rows = self.report()[0]
		self.is_taxed_on(rows[self.anna], 5000 + 42000, 9700)
		# no slip was paid yet, and the tax taken before still counts
		self.assertEqual(rows[self.anna].total_tax_deducted, 400)
		self.assertEqual(rows[self.anna].payable_tax, rows[self.anna].applicable_tax - 400)
		# those of the year before are not of this one
		self.is_taxed_on(rows[self.bina], 42000, 9700)
		self.assertEqual(rows[self.bina].total_tax_deducted, 0)

	def test_a_year_that_cannot_be_worked_out_is_said(self):
		self.pay(self.anna)
		self.pay(self.bina)
		work_out = SalarySlip.process_salary_structure

		def stops_in_july(slip, *args, **kwargs):
			if slip.employee == self.bina and slip.start_date.month == 7:
				frappe.throw("ZZ the formula is wrong")
			return work_out(slip, *args, **kwargs)

		with patch.object(SalarySlip, "process_salary_structure", stops_in_july):
			rows, message = self.report()
		self.is_taxed_on(rows[self.anna], 42000, 9700)
		self.assertEqual(rows[self.bina].gross_earnings, 3 * 3500)
		self.assertIn("ZZ the formula is wrong", message)
		self.assertIn(rows[self.bina].employee_name, message)
		self.assertNotIn(rows[self.anna].employee_name, message)
		self.assertNotIn("ZZ the formula is wrong", str(frappe.local.message_log))

	def test_a_condition_on_the_person_is_read_from_the_person(self):
		insert(
			"Income Tax Slab",
			"ZZ Slab of women",
			docstatus=1,
			company=self.company,
			currency="INR",
			effective_from="2026-04-01",
			slabs=[
				{"from_amount": 1000, "percent_deduction": 10, "condition": "gender == 'Female'"},
				{"from_amount": 1000, "percent_deduction": 20, "condition": "gender != 'Female'"},
			],
		)
		frappe.db.set_value("Employee", self.anna, "gender", "Female")
		frappe.db.set_value("Employee", self.bina, "gender", "Male")
		for who in (self.anna, self.bina):
			self.pay(who, slab="ZZ Slab of women")
		rows = self.report()[0]
		self.assertGreater(rows[self.anna].applicable_tax, 0)
		self.assertEqual(rows[self.bina].applicable_tax, 2 * rows[self.anna].applicable_tax)

	def test_more_people_ask_no_more_queries(self):
		sent = []
		everybody = [self.anna, self.bina, self.carl]
		for people in (everybody, [self.anna], everybody):
			frappe.db.delete("Salary Structure Assignment", {"company": self.company})
			for who in people:
				self.pay(who)
			frappe.local.request_cache.clear()
			with queries() as asked:
				self.assertEqual(len(self.report()[0]), len(people))
			sent.append(len(asked))
		# the first run fills the cache of the Employee records
		self.assertEqual(sent[1], sent[2])

	def test_the_months_of_a_person_are_not_asked_for_one_by_one(self):
		people = self.rules_of_the_year()
		insert(
			"Additional Salary",
			"ZZ-TAX-MORE",
			docstatus=1,
			approval_status="Approved",
			employee=self.anna,
			company=self.company,
			salary_component="ZZ Tax Reward",
			type="Earning",
			amount=100,
			payroll_date="2026-08-10",
			overwrite_salary_structure_amount=0,
		)
		with_it = self.report()[0]
		frappe.local.request_cache.clear()
		with queries() as asked:
			self.report()
		of_each = {
			table: [query for query in asked if f"`tab{table}`" in query]
			for table in ("Employee Benefit Application", "Employee Benefit Ledger", "Additional Salary")
		}
		# one for all of them (who has any), one for each
		self.assertEqual(len(of_each["Employee Benefit Application"]), 1 + len(people))
		self.assertEqual(len(of_each["Employee Benefit Ledger"]), len(people))
		_who_has_any, *of_months = of_each["Additional Salary"]
		self.assertTrue(of_months)
		self.assertTrue(all("2026-08-31" in query for query in of_months))
		state = [query for query in asked if "`tabIndian State`" in query or "`tabBranch`" in query]
		self.assertEqual(state, [])
		frappe.db.delete("Additional Salary", {"name": "ZZ-TAX-MORE"})
		without = self.report()[0]
		self.assertEqual(flt(with_it[self.anna].gross_earnings - without[self.anna].gross_earnings, 2), 100)
