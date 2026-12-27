# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Pay where it went wrong without a word: the same days paid by two slips, tax of a half year
taken every month, a withheld salary in the bank file, one payment made twice.

Built on its own people, components and structure, so it runs on any site with a company.
Nothing here commits: what does is wrapped in ``no_commit``.
"""

import unittest
from unittest.mock import patch

import frappe
from frappe.utils import flt, getdate

from indian_hrms_compliance.overrides import form_24q_generator, pt_return_generator, state_statutory
from indian_hrms_compliance.overrides.salary_slips import TABLES, slips_with_rows
from indian_hrms_compliance.patches.v15_0 import state_rates_of_2026
from indian_hrms_compliance.patches.v15_0.seed_indian_states import STATES
from indian_hrms_compliance.payroll.doctype.additional_salary.additional_salary import (
	get_additional_salaries,
)
from indian_hrms_compliance.payroll.doctype.payroll_entry.payroll_entry import (
	get_salary_withholdings,
	remove_payrolled_employees,
	submit_salary_slips_for_employees,
)
from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import _refuse_more_than_the_run
from indian_hrms_compliance.payroll.doctype.salary_withholding.salary_withholding import (
	update_salary_withholding_payment_status,
)
from indian_hrms_compliance.payroll.report.salary_bank_statement.salary_bank_statement import get_rows
from indian_hrms_compliance.regional.india.utils import calculate_hra_exemption
from indian_hrms_compliance.tests.pay_fixture import active_structure
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HiringFixtures

TAX = "ZZ Professional Tax"
SHORT_TAX = "ZZ Income Tax"


def state(code):
	spec = next(s for s in STATES if s["state_code"] == code)
	return frappe._dict(spec, pt_slabs=[frappe._dict(slab) for slab in spec["pt_slabs"]])


def no_commit():
	return patch("frappe.db.commit")


class TestTheSlabs(unittest.TestCase):
	def tax(self, code, pay, gender="Male", month=5, on="2026-05-01"):
		return pt_return_generator._compute_expected_pt(state(code), pay, gender, month, on=on)

	def test_the_edges_of_a_slab(self):
		self.assertEqual(
			[self.tax("MH", pay) for pay in (0, 7500, 7501, 10000, 10001)], [0, 0, 175, 175, 200]
		)
		# between two slabs is no pay without tax: 10,000.40 is 10,000 and 10,000.60 is 10,001
		self.assertEqual([self.tax("MH", 10000.4), self.tax("MH", 10000.6)], [175, 200])

	def test_february_carries_the_rest_of_the_year(self):
		self.assertEqual(self.tax("MH", 30000, month=2), 300)
		self.assertEqual(self.tax("MH", 9000, month=2), 175)

	def test_women_have_their_own_slabs_and_others_the_general_ones(self):
		self.assertEqual([self.tax("MH", 25000, "Female"), self.tax("MH", 25001, "Female")], [0, 200])
		self.assertEqual(self.tax("MH", 25000, "Other"), 200)
		self.assertEqual(self.tax("KA", 25000, "Female"), 200)

	def test_a_revised_rate_counts_from_its_day(self):
		revised = state("KA")
		revised.pt_slabs.append(
			frappe._dict(gender="Any", from_amount=0, to_amount=0, amount=250, effective_from="2026-10-01")
		)

		def tax(on):
			return pt_return_generator._compute_expected_pt(revised, 30000, "Male", 9, on=on)

		self.assertEqual([tax("2026-09-30"), tax("2026-10-01")], [200, 250])

	def test_a_rate_revised_for_women_only_leaves_the_men_theirs(self):
		revised = state("MH")
		revised.pt_slabs.append(
			frappe._dict(gender="Female", from_amount=0, to_amount=0, amount=50, effective_from="2027-04-01")
		)

		def tax(gender, on):
			return pt_return_generator._compute_expected_pt(revised, 30000, gender, 5, on=on)

		self.assertEqual([tax("Male", "2027-05-01"), tax("Female", "2027-05-01")], [200, 50])
		self.assertEqual([tax("Male", "2026-05-01"), tax("Female", "2026-05-01")], [200, 200])

	def test_slabs_that_are_over_give_way(self):
		merged = state("MH")
		for slab in merged.pt_slabs:
			slab.effective_to = "2027-03-31"
		merged.pt_slabs.append(
			frappe._dict(gender="Any", from_amount=0, to_amount=0, amount=120, effective_from="2027-04-01")
		)
		taxes = [
			pt_return_generator._compute_expected_pt(merged, 30000, gender, 5, on="2027-05-01")
			for gender in ("Male", "Female")
		]
		self.assertEqual(taxes, [120, 120])

	def test_a_year_of_it(self):
		self.assertEqual(pt_return_generator.yearly_pt(state("KA"), 30000, "Male"), 2500)
		self.assertEqual(pt_return_generator.yearly_pt(state("KL"), 5000, "Male"), 2 * 600)

	def test_punjab_starts_at_the_income_tax_limit(self):
		self.assertEqual([self.tax("PB", 20833), self.tax("PB", 20834)], [0, 200])


class TestTheRatesInForce(unittest.TestCase):
	def shipped(self, code, **changed):
		old = {"KA": (40, 20), "MH": (6, 18)}.get(code, (0, 0))
		doc = frappe.new_doc("Indian State")
		doc.update({"state_code": code, "lwf_employee_amount": old[0], "lwf_employer_amount": old[1]})
		for gender, first, last, amount, special in state_rates_of_2026.SLABS.get(code, []):
			doc.append(
				"pt_slabs",
				{
					"gender": gender,
					"from_amount": first,
					"to_amount": last,
					"amount": amount,
					"special_month_amount": special,
				},
			)
		doc.update(changed)
		return doc

	def moved(self, doc):
		spec = next(s for s in STATES if s["state_code"] == doc.state_code)
		state_rates_of_2026.move(doc, spec)
		return (doc.lwf_employee_amount, doc.lwf_employer_amount), [flt(r.amount) for r in doc.pt_slabs]

	def test_the_figures_a_site_was_given_are_moved(self):
		self.assertEqual(self.moved(self.shipped("KA"))[0], (50, 100))
		self.assertEqual(self.moved(self.shipped("MH")), ((25, 75), [0, 200, 0, 175, 200]))
		self.assertEqual(self.moved(self.shipped("PB"))[1], [0, 200])
		self.assertEqual(self.moved(self.shipped("KL"))[1], [0, 320, 450, 600, 750, 1000, 1250])

	def test_what_hr_entered_is_left(self):
		own = self.shipped("KA", lwf_employee_amount=45)
		self.assertEqual(self.moved(own)[0], (45, 20))
		own = self.shipped("PB")
		own.pt_slabs[0].amount = 210
		self.assertEqual(self.moved(own)[1], [210])


class TestHouseRent(unittest.TestCase):
	def test_the_rent_of_the_months_there_was_pay_for(self):
		# six months at 20,000 basic and 8,000 HRA; rent 9,000: 54,000 less 12,000
		self.assertEqual(calculate_hra_exemption("x", 120000, 48000, 9000, 0, 6), 42000)
		self.assertEqual(calculate_hra_exemption("x", 240000, 96000, 9000, 0), 84000)
		self.assertEqual(calculate_hra_exemption("x", 240000, 150000, 30000, 1), 120000)


class TestSettingOffLowerPay(unittest.TestCase):
	def setUp(self):
		self.arrear = frappe.new_doc("Arrear")
		self.arrear.currency = "INR"

	def test_pay_moved_between_components_is_paid_once(self):
		more = {"Basic": 5000, "Bonus": 400}
		self.arrear.set_off_lower_earnings(more, {"Allowance": 3000})
		self.assertEqual(more, {"Basic": 2000, "Bonus": 400})

	def test_nothing_is_left_when_the_pay_is_the_same(self):
		more = {"Basic": 3000}
		self.arrear.set_off_lower_earnings(more, {"Allowance": 3000})
		self.assertEqual(more, {})

	def test_an_arrear_does_not_pay_less(self):
		with self.assertRaises(frappe.ValidationError):
			self.arrear.set_off_lower_earnings({"Basic": 1000}, {"Allowance": 3000})


class TestWithholdingCycles(unittest.TestCase):
	def cycles(self, frequency, from_date, number):
		doc = frappe.new_doc("Salary Withholding")
		doc.update(
			{
				"payroll_frequency": frequency,
				"from_date": getdate(from_date),
				"number_of_withholding_cycles": number,
			}
		)
		doc.set_withholding_cycles_and_to_date()
		return [(str(c.from_date), str(c.to_date)) for c in doc.cycles]

	def test_months(self):
		self.assertEqual(
			self.cycles("Monthly", "2026-11-01", 2),
			[("2026-11-01", "2026-11-30"), ("2026-12-01", "2026-12-31")],
		)

	def test_twice_a_month_is_not_every_two_months(self):
		self.assertEqual(
			self.cycles("Bimonthly", "2026-11-01", 3),
			[("2026-11-01", "2026-11-15"), ("2026-11-16", "2026-11-30"), ("2026-12-01", "2026-12-15")],
		)


class PayrollFixtures(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.structure = active_structure(cls.company)
		for component in (TAX, SHORT_TAX):
			if not frappe.db.exists("Salary Component", component):
				frappe.get_doc(
					{
						"doctype": "Salary Component",
						"salary_component": component,
						"salary_component_abbr": "".join(word[0] for word in component.split()),
						"type": "Deduction",
					}
				).insert(ignore_permissions=True)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("payroll_rules")
		self.anna = self.employee("ZZ Pay Anna", self.dept, self.op, gender="Male")
		self.bina = self.employee("ZZ Pay Bina", self.dept, self.op, gender="Male")

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="payroll_rules")
		frappe.clear_document_cache("Statutory Component Mapping")

	def raw(self, doctype, rows=None, **values):
		"""A document as another day has left it: written without its own checks."""
		doc = frappe.new_doc(doctype)
		doc.update({"company": self.company, "docstatus": 1, **values})
		doc.name = "ZZ-PAY-" + frappe.generate_hash(length=8)
		doc.db_insert()
		for table, children in (rows or {}).items():
			for child in children:
				row = doc.append(table, child)
				row.docstatus = doc.docstatus
				row.name = frappe.generate_hash(length=10)
				row.parent = doc.name
				row.db_insert()
		return doc

	def slip(self, employee, start, end, gross=20000, tax=0, status="Submitted", **values):
		return self.raw(
			"Salary Slip",
			rows={
				"earnings": [{"salary_component": "Basic", "amount": gross}],
				"deductions": [{"salary_component": TAX, "amount": tax}] if tax else [],
			},
			**{
				"employee": employee,
				"employee_name": frappe.db.get_value("Employee", employee, "employee_name"),
				"start_date": start,
				"end_date": end,
				"posting_date": end,
				"payroll_frequency": "Monthly",
				"gross_pay": gross,
				"net_pay": gross - tax,
				"base_net_pay": gross - tax,
				"status": status,
				"payment_days": 30,
				**values,
			},
		)

	def assign(self, employee, from_date, base=20000):
		slab = self.raw(
			"Income Tax Slab",
			effective_from="2020-04-01",
			standard_tax_exemption_amount=75000,
			currency="INR",
		)
		return self.raw(
			"Salary Structure Assignment",
			employee=employee,
			salary_structure=self.structure,
			from_date=from_date,
			base=base,
			currency=frappe.get_cached_value("Company", self.company, "default_currency"),
			payroll_payable_account=frappe.get_cached_value(
				"Company", self.company, "default_payroll_payable_account"
			),
			income_tax_slab=slab.name,
		)

	def new_slip(self, employee, start, end, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Salary Slip",
				"employee": employee,
				"company": self.company,
				"start_date": start,
				"end_date": end,
				"posting_date": end,
				"payroll_frequency": "Monthly",
				"exchange_rate": 1,
				**values,
			}
		)
		return doc.insert(ignore_permissions=True)


class TestTheTaxOfASlip(PayrollFixtures):
	def tax(self, code, start, end, gross, employee=None):
		slip = frappe.new_doc("Salary Slip")
		slip.update(
			{
				"employee": employee or self.anna,
				"start_date": getdate(start),
				"end_date": getdate(end),
				"gross_pay": gross,
			}
		)
		return state_statutory.professional_tax(slip, state(code), TAX)

	def test_two_slips_of_a_month_pay_the_tax_of_the_month(self):
		# 15,000 twice is a month of 30,000: 200 in all, and not twice nothing
		self.assertEqual(self.tax("KA", "2026-05-01", "2026-05-15", 15000), 0)
		self.slip(self.anna, "2026-05-01", "2026-05-15", gross=15000)
		self.assertEqual(self.tax("KA", "2026-05-16", "2026-05-31", 15000), 200)

	def test_the_second_slip_takes_only_the_rest(self):
		self.slip(self.anna, "2026-05-01", "2026-05-15", gross=30000, tax=200)
		self.assertEqual(self.tax("KA", "2026-05-16", "2026-05-31", 30000), 0)

	def test_a_half_year_is_taxed_once(self):
		# Kerala: 20,000 a month is 1,20,000 a half year, 1,000 in all, taken in August
		for month in (4, 5, 6, 7):
			self.assertEqual(self.tax("KL", f"2026-{month:02}-01", f"2026-{month:02}-28", 20000), 0)
			self.slip(self.anna, f"2026-{month:02}-01", f"2026-{month:02}-28", gross=20000)
		self.assertEqual(self.tax("KL", "2026-08-01", "2026-08-31", 20000), 1000)
		self.slip(self.anna, "2026-08-01", "2026-08-31", gross=20000, tax=1000)
		self.assertEqual(self.tax("KL", "2026-09-01", "2026-09-30", 20000), 0)
		# more pay in September than was thought: the half year is in the next slab
		self.assertEqual(self.tax("KL", "2026-09-01", "2026-09-30", 40000), 250)

	def test_the_second_half_is_taxed_in_january(self):
		for start, end in (
			("2026-10-01", "2026-10-31"),
			("2026-11-01", "2026-11-30"),
			("2026-12-01", "2026-12-31"),
		):
			self.assertEqual(self.tax("KL", start, end, 20000), 0)
			self.slip(self.anna, start, end, gross=20000)
		self.assertEqual(self.tax("KL", "2027-01-01", "2027-01-31", 20000), 1000)

	def test_the_months_before_january_wait_whatever_the_pay(self):
		# less pay in December than before must not start the tax
		for month in (10, 11):
			self.slip(self.anna, f"2026-{month}-01", f"2026-{month}-28", gross=30000)
		self.assertEqual(self.tax("KL", "2026-12-01", "2026-12-31", 2000), 0)

	def test_what_another_state_was_paid_is_no_part_of_it(self):
		here, there = (
			self.raw("Branch", branch=f"ZZ {name}", indian_state=name).name for name in ("KL", "KA")
		)
		for month in (4, 5, 6, 7):
			self.slip(self.anna, f"2026-{month:02}-01", f"2026-{month:02}-28", tax=200, branch=there)
		slip = frappe.new_doc("Salary Slip")
		slip.update(
			{
				"employee": self.anna,
				"branch": here,
				"start_date": getdate("2026-08-01"),
				"end_date": getdate("2026-08-31"),
				"gross_pay": 20000,
			}
		)
		# August and September are all of the half year in this state
		alone = pt_return_generator._compute_expected_pt(state("KL"), 40000, "Male", 8, on="2026-08-01")
		self.assertEqual(state_statutory.professional_tax(slip, state("KL"), TAX), alone)

	def test_who_leaves_pays_on_the_last_slip(self):
		self.slip(self.anna, "2026-04-01", "2026-04-30", gross=20000)
		frappe.db.set_value("Employee", self.anna, "relieving_date", "2026-05-31")
		# 40,000 in the half year they were here
		self.assertEqual(self.tax("KL", "2026-05-01", "2026-05-31", 20000), 600)

	def test_the_year_does_not_go_over_its_limit(self):
		for month in range(4, 13):
			self.slip(self.anna, f"2026-{month:02}-01", f"2026-{month:02}-28", gross=30000, tax=260)
		self.assertEqual(self.tax("MH", "2027-01-01", "2027-01-31", 30000), 160)

	def test_the_return_expects_what_the_slips_took(self):
		slips = [
			{"start_date": getdate(f"2026-{month:02}-01"), "gross": 20000, "pt": 1000 if month == 8 else 0}
			for month in range(4, 10)
		]
		expected = pt_return_generator.expected_for_slips
		self.assertEqual(expected(state("KL"), slips, "Male", getdate("2026-09-30")), 1000)
		self.assertEqual(
			expected(state("KA"), [{**s, "gross": 30000} for s in slips], "Male", getdate("2026-09-30")), 1200
		)

	def test_the_welfare_fund_of_a_month_with_two_slips(self):
		haryana = state("HR")
		mapping = frappe._dict(
			pt_component=None, lwf_employee_component="ZZ Income Tax", lwf_employer_component=None
		)
		self.raw(
			"Salary Slip",
			rows={"deductions": [{"salary_component": "ZZ Income Tax", "amount": 20}]},
			employee=self.anna,
			start_date="2026-05-01",
			end_date="2026-05-15",
			gross_pay=10000,
		)
		second = frappe.new_doc("Salary Slip")
		second.update(
			{"employee": self.anna, "start_date": "2026-05-16", "end_date": "2026-05-31", "gross_pay": 10000}
		)
		# 20,000 in the month: 0.2% is 40, no more than 35, and 20 is paid
		self.assertEqual(state_statutory.welfare_fund(second, haryana, mapping)[0], 15)


class TestOnePaymentForADay(PayrollFixtures):
	def test_a_second_slip_for_some_of_the_same_days_is_refused(self):
		self.assign(self.anna, "2026-04-01")
		first = self.slip(self.anna, "2026-05-01", "2026-05-30")
		with self.assertRaises(frappe.ValidationError) as refused:
			self.new_slip(self.anna, "2026-05-01", "2026-05-31")
		self.assertIn(first.name, str(refused.exception))
		self.new_slip(self.anna, "2026-06-01", "2026-06-30")

	def test_the_run_leaves_out_who_is_paid_for_some_of_the_days(self):
		self.slip(self.anna, "2026-05-01", "2026-05-30")
		people = {e: frappe._dict(employee=e) for e in (self.anna, self.bina)}
		left = remove_payrolled_employees(people, getdate("2026-05-01"), getdate("2026-05-31"), "Monthly")
		self.assertEqual([p.employee for p in left], [self.bina])
		# a weekly slip is another pay: the very same dates only
		left = remove_payrolled_employees(people, getdate("2026-05-25"), getdate("2026-05-31"), "Weekly")
		self.assertEqual(len(left), 2)

	def test_a_raise_in_the_middle_of_the_month_counts_from_the_next_slip(self):
		self.assign(self.anna, "2026-04-01", base=20000)
		self.assign(self.anna, "2026-05-16", base=30000)
		may = self.new_slip(self.anna, "2026-05-01", "2026-05-31")
		june = self.new_slip(self.anna, "2026-06-01", "2026-06-30")
		self.assertEqual((may.earnings[0].default_amount, june.earnings[0].default_amount), (20000, 30000))

	def test_a_salary_that_starts_after_the_month_makes_no_slip(self):
		self.assign(self.anna, "2026-05-16")
		slip = frappe.new_doc("Salary Slip")
		slip.update(
			{
				"employee": self.anna,
				"company": self.company,
				"start_date": getdate("2026-05-01"),
				"end_date": getdate("2026-05-31"),
				"payroll_frequency": "Monthly",
			}
		)
		self.assertFalse(slip.check_sal_struct())
		slip.start_date, slip.end_date = getdate("2026-06-01"), getdate("2026-06-30")
		self.assertEqual(slip.check_sal_struct(), self.structure)


class TestLeavePaidInPart(PayrollFixtures):
	def test_the_part_that_is_not_paid_is_taken_off(self):
		leave = self.raw("Leave Type", leave_type_name="ZZ Quarter Pay", is_ppl=1)
		slip = frappe.new_doc("Salary Slip")
		day = frappe._dict(leave_type=leave.name, half_day_status=None)
		days = [
			frappe._dict(day, attendance_date="2026-05-04", status="On Leave"),
			frappe._dict(day, attendance_date="2026-05-05", status="Half Day"),
		]
		types = {
			leave.name: frappe._dict(
				name=leave.name,
				is_lwp=0,
				is_ppl=1,
				fraction_of_daily_salary_per_leave=0.25,
				include_holiday=0,
			)
		}
		with (
			patch.object(type(slip), "get_leave_type_map", return_value=types),
			patch.object(type(slip), "get_employee_attendance", return_value=days),
		):
			slip.update({"start_date": getdate("2026-05-01"), "end_date": getdate("2026-05-31")})
			lwp, absent = slip.calculate_lwp_ppl_and_absent_days_based_on_attendance([], 0.5, 0)
		# a quarter is paid: three quarters of a day, and three quarters of a half day, are not
		self.assertEqual((lwp, absent), (0.75 + 0.375, 0))


class TestAdditionalSalaries(PayrollFixtures):
	def additional(self, employee, component="Basic", **values):
		return frappe.get_doc(
			{
				"doctype": "Additional Salary",
				"employee": employee,
				"company": self.company,
				"salary_component": component,
				"amount": 1000,
				"currency": "INR",
				**values,
			}
		)

	def test_two_overwrites_of_a_month_are_refused(self):
		self.assign(self.anna, "2026-04-01")
		first = self.additional(self.anna, payroll_date="2026-05-10", overwrite_salary_structure_amount=1)
		first.insert(ignore_permissions=True)
		first.db_set("docstatus", 1)
		second = self.additional(self.anna, payroll_date="2026-05-20", overwrite_salary_structure_amount=1)
		with self.assertRaises(frappe.ValidationError):
			second.insert(ignore_permissions=True)
		second.payroll_date = "2026-06-01"
		second.insert(ignore_permissions=True)

	def test_a_leaver_gets_the_recurring_amount_of_the_last_month(self):
		frappe.db.set_value("Employee", self.anna, "relieving_date", "2026-05-20")
		row = {
			"salary_component": "Basic",
			"type": "Earning",
			"amount": 500,
			"is_recurring": 1,
			"approval_status": "Approved",
		}
		ends = self.raw(
			"Additional Salary", employee=self.anna, from_date="2026-04-01", to_date="2026-05-20", **row
		)
		found = get_additional_salaries(self.anna, "2026-05-01", "2026-05-31", "earnings")
		self.assertEqual([r.name for r in found], [ends.name])
		# somebody who stays, with a row that ended on the 20th, does not
		self.raw("Additional Salary", employee=self.bina, from_date="2026-04-01", to_date="2026-05-20", **row)
		self.assertEqual(get_additional_salaries(self.bina, "2026-05-01", "2026-05-31", "earnings"), [])


class TestPaymentsOfARun(PayrollFixtures):
	def run_of(self, *employees, **values):
		run = self.raw(
			"Payroll Entry",
			rows={"employees": [{"employee": e, **values} for e in employees]},
			start_date="2026-05-01",
			end_date="2026-05-31",
			posting_date="2026-05-31",
			payroll_frequency="Monthly",
			currency="INR",
			exchange_rate=1,
		)
		return frappe.get_doc("Payroll Entry", run.name)

	def payment(self, run, amount, docstatus=0, voucher_type="Bank Entry"):
		return self.raw(
			"Journal Entry",
			rows={
				"accounts": [
					{
						"reference_type": "Payroll Entry",
						"reference_name": run.name,
						"debit": amount,
						"debit_in_account_currency": amount,
					}
				]
			},
			docstatus=docstatus,
			voucher_type=voucher_type,
			posting_date="2026-05-31",
		)

	def test_a_draft_payment_stops_the_next_one(self):
		run = self.run_of(self.anna)
		self.assertIsNone(run.unsubmitted_payment())
		self.payment(run, 100, voucher_type="Journal Entry")  # the accrual is no payment
		self.assertIsNone(run.unsubmitted_payment())
		draft = self.payment(run, 20000)
		self.assertEqual(run.unsubmitted_payment(), draft.name)
		self.assertIsNone(run.unsubmitted_payment(for_withheld_salaries=True))
		with self.assertRaises(frappe.ValidationError) as refused:
			run.make_bank_entry()
		self.assertIn(draft.name, str(refused.exception))

	def test_a_run_is_not_paid_more_than_its_slips(self):
		run = self.run_of(self.anna, self.bina)
		for employee in (self.anna, self.bina):
			self.slip(employee, "2026-05-01", "2026-05-31", gross=20000, payroll_entry=run.name)
		self.payment(run, 30000, docstatus=1)
		_refuse_more_than_the_run(self.payment(run, 10000))
		with self.assertRaises(frappe.ValidationError):
			_refuse_more_than_the_run(self.payment(run, 20000))

	def test_the_run_says_what_it_has(self):
		run = self.run_of(self.anna, self.bina)
		self.slip(self.anna, "2026-05-01", "2026-05-31", payroll_entry=run.name)
		run.run_method("onload")
		self.assertEqual((run.get_onload("submitted_ss"), run.get_onload("draft_ss")), (True, False))
		self.slip(self.bina, "2026-05-01", "2026-05-31", payroll_entry=run.name, docstatus=0, status="Draft")
		run.run_method("onload")
		self.assertEqual((run.get_onload("submitted_ss"), run.get_onload("draft_ss")), (True, True))

	def test_a_slip_that_fails_keeps_the_run_open_with_the_reason(self):
		run = self.run_of(self.anna)
		draft = self.slip(
			self.anna, "2026-05-01", "2026-05-31", payroll_entry=run.name, docstatus=0, status="Draft"
		)
		with (
			no_commit(),
			patch(
				"indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip.SalarySlip.submit",
				side_effect=frappe.ValidationError("<b>Payable account</b> missing"),
			),
		):
			submit_salary_slips_for_employees(run, [(draft.name,)], publish_progress=False)
		run.reload()
		self.assertEqual((run.status, run.salary_slips_submitted), ("Failed", 0))
		self.assertIn("Payable account missing", run.error_message)

	def test_a_mail_that_fails_undoes_no_slip_of_the_run(self):
		frappe.db.set_single_value("Payroll Settings", "email_salary_slip_to_employee", 1)
		run = self.run_of(self.anna, self.bina)
		drafts = [
			self.slip(who, "2026-05-01", "2026-05-31", payroll_entry=run.name, docstatus=0, status="Draft")
			for who in (self.anna, self.bina)
		]
		steps = []

		def mail(slip):
			steps.append(slip.employee)
			if slip.employee == self.anna:
				raise OSError("wkhtmltopdf reported an error")

		path = "indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip.SalarySlip."
		with (
			patch("frappe.db.commit", side_effect=lambda: steps.append("saved")),
			patch("frappe.db.rollback") as undone,
			patch(path + "submit", autospec=True, side_effect=lambda slip: slip.db_set("docstatus", 1)),
			patch(path + "email_salary_slip", autospec=True, side_effect=mail),
			patch.object(frappe, "log_error") as logged,
		):
			submit_salary_slips_for_employees(run, [(d.name,) for d in drafts], publish_progress=False)
		undone.assert_not_called()
		# the slips are saved before the first mail, and one that fails does not stop the others
		self.assertEqual(steps[:3], ["saved", self.anna, self.bina])
		self.assertIn(drafts[0].name, str(logged.call_args))
		run.reload()
		self.assertEqual((run.status, run.salary_slips_submitted), ("Submitted", 1))

	def test_slips_are_made_by_the_submitted_run_only(self):
		run = self.run_of(self.anna)
		run.docstatus = 0
		with self.assertRaises(frappe.ValidationError):
			run.create_salary_slips()

	def test_the_control_centre_submits_the_run_it_makes(self):
		from indian_hrms_compliance.api.payroll_desk import run_payroll

		self.assign(self.anna, "2026-04-01")
		others = frappe.get_all(
			"Salary Structure Assignment", {"company": self.company, "docstatus": 1}, pluck="employee"
		)
		self.assertIn(self.anna, others)
		with no_commit():
			made = run_payroll(self.company, "2026-05-01", "2026-05-31")
		run = frappe.db.get_value("Payroll Entry", made["payroll_entry"], ["docstatus", "error_message"])
		self.assertEqual((run[0], made["failed"]), (1, False), run[1])
		self.assertTrue(
			frappe.db.exists("Salary Slip", {"payroll_entry": made["payroll_entry"], "employee": self.anna})
		)


class TestWithheldSalaries(PayrollFixtures):
	def withheld(self, *cycles):
		doc = self.raw(
			"Salary Withholding",
			rows={"cycles": [{"from_date": a, "to_date": b} for a, b in cycles]},
			employee=self.anna,
			from_date=cycles[0][0],
			to_date=cycles[-1][1],
			payroll_frequency="Monthly",
		)
		return doc, [c.name for c in doc.cycles]

	def test_the_cycle_is_the_one_the_pay_falls_due_in(self):
		_doc, cycles = self.withheld(("2026-05-10", "2026-06-09"), ("2026-06-10", "2026-07-09"))

		def found(start, end):
			return [
				w.salary_withholding_cycle
				for w in get_salary_withholdings(getdate(start), getdate(end), self.anna)
			]

		self.assertEqual(found("2026-05-01", "2026-05-31"), cycles[:1])
		self.assertEqual(found("2026-06-01", "2026-06-30"), cycles[1:])
		self.assertEqual(found("2026-08-01", "2026-08-31"), [])

	def test_a_release_leaves_the_other_months_withheld(self):
		doc, cycles = self.withheld(("2026-05-01", "2026-05-31"), ("2026-06-01", "2026-06-30"))
		runs = []
		for cycle, (start, end) in zip(
			cycles, (("2026-05-01", "2026-05-31"), ("2026-06-01", "2026-06-30")), strict=True
		):
			run = self.raw(
				"Payroll Entry",
				rows={"employees": [{"employee": self.anna, "is_salary_withheld": 1}]},
				start_date=start,
				end_date=end,
			)
			self.slip(
				self.anna,
				start,
				end,
				status="Withheld",
				payroll_entry=run.name,
				salary_withholding=doc.name,
				salary_withholding_cycle=cycle,
			)
			runs.append(run.name)
		payment = self.raw("Journal Entry", voucher_type="Bank Entry", posting_date="2026-07-01")
		frappe.db.set_value("Salary Withholding Cycle", cycles[0], "journal_entry", payment.name)
		update_salary_withholding_payment_status(payment)
		withheld = [
			frappe.db.get_value("Payroll Employee Detail", {"parent": run}, "is_salary_withheld")
			for run in runs
		]
		self.assertEqual(withheld, [0, 1])


class TestReadingManySlips(PayrollFixtures):
	def test_they_read_as_one_by_one_in_few_queries(self):
		names = [
			self.slip(self.anna, f"2026-{month:02}-01", f"2026-{month:02}-28", tax=100 * month).name
			for month in (6, 4, 5)
		]
		found = list(slips_with_rows([*names, "ZZ not there"]))
		self.assertEqual([slip.name for slip in found], names)
		for slip in found:
			doc = frappe.get_doc("Salary Slip", slip.name)
			for table in TABLES:
				self.assertEqual(
					[(row.salary_component, row.amount) for row in slip[table]],
					[(row.salary_component, row.amount) for row in doc.get(table)],
				)
			self.assertEqual((slip.gross_pay, slip.start_date), (doc.gross_pay, doc.start_date))
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as asked:
			list(slips_with_rows(names))
		self.assertEqual(asked.call_count, 2)


class TestTheBankFile(PayrollFixtures):
	def names(self):
		filters = frappe._dict(company=self.company, from_date="2031-05-01", to_date="2031-05-31")
		return [
			(row["employee_name"], row["amount"]) for row in get_rows(filters) if row.get("employee_name")
		]

	def test_only_what_is_still_to_be_paid(self):
		for employee in (self.anna, self.bina):
			frappe.db.set_value("Employee", employee, {"bank_name": "ZZ Bank", "bank_ac_no": "0011"})
		self.slip(self.anna, "2031-05-01", "2031-05-31", status="Paid")
		other = self.slip(self.bina, "2031-05-01", "2031-05-31", status="Withheld")
		# the month is paid, but for a salary that is withheld: the file is the record of it
		self.assertEqual([n for n, _a in self.names()], ["ZZ Pay Anna"])
		other.db_set("status", "Submitted")
		self.assertEqual([n for n, _a in self.names()], ["ZZ Pay Bina"])


class TestTheYearsTax(PayrollFixtures):
	def setUp(self):
		super().setUp()
		self.year = (
			frappe.db.get_value("Fiscal Year", {"year_start_date": "2026-04-01"}, "name")
			or self.raw(
				"Fiscal Year", year="ZZ 2026-27", year_start_date="2026-04-01", year_end_date="2027-03-31"
			).name
		)

	def slab(self, allow_tax_exemption):
		return self.raw(
			"Income Tax Slab",
			effective_from="2026-04-01",
			allow_tax_exemption=allow_tax_exemption,
			standard_tax_exemption_amount=50000 if allow_tax_exemption else 75000,
		).name

	def taxed_slip(self, start, end, gross, *taxes, **values):
		return self.raw(
			"Salary Slip",
			rows={
				"earnings": [
					{"salary_component": "Basic", "amount": gross},
					{"salary_component": "Employer ESI", "amount": 999, "statistical_component": 1},
				],
				"deductions": [{"salary_component": SHORT_TAX, "amount": tax} for tax in taxes]
				+ [{"salary_component": TAX, "amount": 200}],
			},
			**{
				"employee": self.anna,
				"start_date": start,
				"end_date": end,
				"posting_date": end,
				"gross_pay": gross,
				**values,
			},
		)

	def figures(self, allow_tax_exemption):
		from indian_hrms_compliance.hr.doctype.form_16.form_16 import _aggregate_salary_slips

		assignment = self.assign(self.anna, "2026-04-01")
		assignment.db_set("income_tax_slab", self.slab(allow_tax_exemption))
		self.taxed_slip("2026-05-01", "2026-05-31", 50000, 3000, 500)
		self.taxed_slip("2026-06-01", "2026-06-30", 50000, 3000)
		# another employer's, and one of the year before
		self.taxed_slip("2026-07-01", "2026-07-31", 70000, 9000, company="ZZ Another")
		self.taxed_slip("2026-03-01", "2026-03-31", 70000, 9000)
		period = self.raw("Payroll Period", start_date="2026-04-01", end_date="2027-03-31")
		self.raw(
			"Employee Tax Exemption Declaration",
			employee=self.anna,
			payroll_period=period.name,
			total_declared_amount=400000,
			total_exemption_amount=190000,
			annual_hra_exemption=40000,
		)
		return _aggregate_salary_slips(self.anna, self.company, getdate("2026-04-01"), getdate("2027-03-31"))

	def test_form_16_of_the_old_regime(self):
		# what may be set off, not what was declared; the house rent once
		self.assertEqual(self.figures(1), (100000, 6500, 40000, 50400, 150000))

	def test_form_16_of_the_new_regime(self):
		self.assertEqual(self.figures(0), (100000, 6500, 0, 75000, 0))

	def test_the_section_of_a_private_employer(self):
		self.assertEqual(form_24q_generator.salary_section_code(frappe._dict(form_name="Form 24Q")), "92B")
		self.assertEqual(form_24q_generator.salary_section_code(frappe._dict(form_name="Form 138")), "1002")

	def test_a_challan_is_for_the_tax_not_deposited_yet(self):
		from indian_hrms_compliance.payroll.doctype.tds_challan import tds_challan

		with patch.object(tds_challan, "_quarter_tds", return_value=9000):
			first = tds_challan.generate_tds_challan(self.company, self.year, "Q1")
			self.assertEqual(first["tds_amount"], 9000)
			frappe.db.set_value("TDS Challan", first["name"], {"status": "Deposited", "tds_amount": 3000})
			second = tds_challan.generate_tds_challan(self.company, self.year, "Q1")
			self.assertEqual(second["tds_amount"], 6000)
			frappe.db.set_value("TDS Challan", second["name"], "status", "Deposited")
			with self.assertRaises(frappe.ValidationError):
				tds_challan.generate_tds_challan(self.company, self.year, "Q1")


class TestTheWageOfAnAssignment(PayrollFixtures):
	def setUp(self):
		super().setUp()
		from indian_hrms_compliance.overrides import salary_structure_validator

		self.checks = salary_structure_validator

	def assignment(self, base):
		return frappe._dict(
			employee=self.anna, salary_structure=self.structure, company=self.company, base=base
		)

	def test_pay_below_the_minimum_wage_is_seen_when_it_is_assigned(self):
		notified = frappe._dict(effective_from="2026-04-01")
		with (
			patch.object(self.checks, "_resolve_designation_category", return_value="Skilled"),
			patch.object(self.checks, "_state_for_employee", return_value="KA"),
			patch.object(self.checks, "get_effective_minimum_wage", return_value=notified),
			patch.object(self.checks, "derive_effective_monthly_floor", return_value=15000),
			patch.object(self.checks, "_hr_setting", side_effect=lambda key, default=None: default),
		):
			low = self.checks.check_minimum_wage_of_assignment(self.assignment(14000))
			self.assertEqual(low[:2], ("HARD", "MIN_WAGE_VIOLATION"))
			self.assertIsNone(self.checks.check_minimum_wage_of_assignment(self.assignment(15000)))

	def test_esi_goes_by_the_pay_and_not_by_a_notional_base(self):
		mapping = frappe._dict(esi_employee_component="ZZ Not On It")
		with (
			patch.object(self.checks, "get_mapping_for_company", return_value=mapping),
			patch.object(self.checks, "_hr_setting", side_effect=lambda key, default=None: default),
		):
			self.assertEqual(
				self.checks.check_esi_of_assignment(self.assignment(15000))[1], "ESI_EMPLOYEE_MISSING"
			)
			self.assertIsNone(self.checks.check_esi_of_assignment(self.assignment(30000)))
			mapping.esi_employee_component = "Employee State Insurance"
			self.assertIsNone(self.checks.check_esi_of_assignment(self.assignment(15000)))


class TestTheDeclarationInTheApp(PayrollFixtures):
	def setUp(self):
		super().setUp()
		self.period = self.raw("Payroll Period", start_date="2026-04-01", end_date="2027-03-31").name
		mocks = (
			patch("indian_hrms_compliance.api.tax_declaration.get_current_employee", return_value=self.anna),
			patch("indian_hrms_compliance.api.tax_declaration._current_period", return_value=self.period),
		)
		for mock in mocks:
			mock.start()
			self.addCleanup(mock.stop)

	def test_a_cancelled_declaration_is_out_of_the_way(self):
		from indian_hrms_compliance.api.tax_declaration import get_my_tax_declaration

		self.raw(
			"Employee Tax Exemption Declaration", employee=self.anna, payroll_period=self.period, docstatus=2
		)
		mine = get_my_tax_declaration()
		self.assertIsNone(mine["declaration"])
		self.assertTrue(mine["editable"])

	def test_the_rent_is_declared_as_rent(self):
		from indian_hrms_compliance.api import tax_declaration

		if not frappe.get_meta("Employee Tax Exemption Declaration").has_field("monthly_house_rent"):
			self.skipTest("no house rent on this site")
		frappe.db.set_value("Company", self.company, {"basic_component": "Basic", "hra_component": "Basic"})
		exempt = frappe._dict(hra_amount=96000, annual_exemption=84000, monthly_exemption=7000)
		with patch(
			"indian_hrms_compliance.payroll.doctype.employee_tax_exemption_declaration."
			"employee_tax_exemption_declaration.calculate_annual_eligible_hra_exemption",
			return_value=exempt,
		):
			tax_declaration.save_my_tax_declaration([], monthly_house_rent=9000, rented_in_metro_city=1)
		rent = tax_declaration.get_my_tax_declaration()["house_rent"]
		self.assertEqual(rent, {"monthly_house_rent": 9000, "rented_in_metro_city": 1, "exempt": 84000})

	def test_a_proof_is_the_callers_own_file(self):
		from indian_hrms_compliance.api.tax_declaration import _own_file

		mine = frappe.get_doc(
			{"doctype": "File", "file_name": "zz-proof.txt", "content": "rent", "is_private": 1}
		).insert(ignore_permissions=True)
		self.assertEqual(_own_file(mine.file_url), mine.file_url)
		self.assertIsNone(_own_file(None))
		frappe.set_user(HR_EXEC)
		with self.assertRaises(frappe.ValidationError):
			_own_file(mine.file_url)


class TestDaysWithoutPay(unittest.TestCase):
	def test_half_days_and_the_holidays_between_count_together(self):
		from indian_hrms_compliance.overrides.pf_ecr_generator import _slip_ncp_days

		slip = frappe._dict(leave_without_pay=1.5, absent_days=0.5, sandwich_days=2)
		self.assertEqual(_slip_ncp_days(slip), 4)


class TestWhatARowLeavesUnset(PayrollFixtures):
	"""A structure or a slip that does not come from the desk form, which copies these boxes when
	the component is chosen."""

	def setUp(self):
		super().setUp()
		for name, abbr, kind, in_total in (("ZZ Pay", "ZZP", "Earning", 1), ("ZZ Share", "ZZS", "Deduction", 0)):
			frappe.get_doc(
				{
					"doctype": "Salary Component",
					"salary_component": name,
					"salary_component_abbr": abbr,
					"type": kind,
					"depends_on_payment_days": 1,
					"do_not_include_in_total": 1 - in_total,
					"do_not_include_in_accounts": 1 - in_total,
				}
			).insert(ignore_permissions=True)

	def with_rows(self, **row):
		doc = frappe.new_doc("Salary Structure")
		doc.update({"company": self.company, "currency": "INR", "payroll_frequency": "Monthly"})
		doc.append("earnings", {"salary_component": "ZZ Pay", "amount": 1000, **row})
		doc.append("deductions", {"salary_component": "ZZ Share", "amount": 100, **row})
		return doc

	@staticmethod
	def boxes(row):
		return row.depends_on_payment_days, row.do_not_include_in_total, row.do_not_include_in_accounts

	def test_a_row_is_as_its_component(self):
		doc = self.with_rows()
		doc._set_defaults()
		self.assertEqual(self.boxes(doc.earnings[0]), (1, 0, 0))
		self.assertEqual(self.boxes(doc.deductions[0]), (1, 1, 1))

	def test_what_the_row_says_itself_stays(self):
		doc = self.with_rows(
			depends_on_payment_days=0, do_not_include_in_total=0, do_not_include_in_accounts=0
		)
		doc._set_defaults()
		self.assertEqual(self.boxes(doc.earnings[0]), (0, 0, 0))
		self.assertEqual(self.boxes(doc.deductions[0]), (0, 0, 0))

	def test_a_row_worked_out_on_one_that_follows_the_days(self):
		"""Its component says "follows the days", which would take the day off twice."""
		doc = self.with_rows()
		for formula, more in (
			("ZZP * 0.5", {}),
			("500", {}),
			("ZZP * 0.5", {"depends_on_payment_days": 1}),
		):
			row = {"salary_component": "ZZ Pay", "amount_based_on_formula": 1, "formula": formula, **more}
			doc.append("earnings", row)
		doc._set_defaults()
		self.assertEqual([row.depends_on_payment_days for row in doc.earnings], [1, 0, 1, 1])
		doc.earnings.pop()
		doc.validate_payment_days_based_dependent_component()

	def test_an_empty_field_in_a_formula_counts_as_nothing(self):
		from indian_hrms_compliance.payroll.utils import formula_functions

		functions = formula_functions()
		self.assertEqual((functions["ceil"](None), functions["floor"]("")), (0, 0))

	def test_the_structure_saved_through_the_api_has_them(self):
		doc = self.with_rows()
		doc.flags.ignore_validate = True
		doc.insert(ignore_permissions=True, set_name="ZZ Structure of the API")
		self.assertEqual(
			frappe.get_all(
				"Salary Detail", {"parent": doc.name}, pluck="depends_on_payment_days", order_by="idx"
			),
			[1, 1],
		)

	def test_a_row_of_a_slip_too(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "ZZ Pay", "amount": 1000})
		slip.append("earnings", {"salary_component": "ZZ Pay", "amount": 1000, "depends_on_payment_days": 0})
		slip._set_defaults()
		self.assertEqual([row.depends_on_payment_days for row in slip.earnings], [1, 0])

	def test_the_previews_count_as_the_payslip_does(self):
		from indian_hrms_compliance.overrides.salary_structure_validator import _row_monthly_amount
		from indian_hrms_compliance.payroll.doctype.salary_structure_assignment.salary_structure_assignment import (
			salary_preview,
		)

		doc = frappe.new_doc("Salary Structure")
		doc.update({"company": self.company, "currency": "INR", "payroll_frequency": "Monthly"})
		# on two lines, as the box of a formula invites to
		formula = {"amount_based_on_formula": 1, "abbr": "ZZP", "formula": "base\n* 0.5", "condition": "\nbase > 1\n"}
		doc.append("earnings", {"salary_component": "ZZ Pay", **formula})
		formula = {"amount_based_on_formula": 1, "abbr": "ZZS", "formula": "min(ZZP, 15000) * 0.12"}
		doc.append("deductions", {"salary_component": "ZZ Share", **formula})
		doc._set_defaults()
		self.assertEqual(_row_monthly_amount(doc.earnings[0], 40000), 20000)
		with patch(
			"indian_hrms_compliance.payroll.doctype.salary_structure_assignment."
			"salary_structure_assignment.frappe.get_doc",
			return_value=doc,
		):
			salary = salary_preview("ZZ Structure", base=40000)
		for preview in (salary, doc.preview_ctc(base=40000)):
			self.assertEqual(preview["earnings"][0]["amount"], 20000)
			self.assertEqual((preview["deductions"][0]["amount"], preview["deductions"][0]["statistical"]), (1800, 1))
			self.assertEqual((preview["gross"], preview["total_deduction"], preview["net"]), (20000, 0, 20000))
			self.assertEqual(preview["ctc"], 20000)

	def test_a_formula_that_cannot_be_worked_out_is_named(self):
		from indian_hrms_compliance.payroll.utils import formula_functions, preview_amount

		row = frappe.new_doc("Salary Detail")
		row.update({"salary_component": "ZZ Pay", "amount_based_on_formula": 1, "formula": "base * zz_unknown"})
		with self.assertRaisesRegex(frappe.ValidationError, "ZZ Pay"):
			preview_amount(row, formula_functions(), {"base": 1})


class TestGivingBackAnUnpaidDay(PayrollFixtures):
	def setUp(self):
		super().setUp()
		for name, abbr, rounded in (("ZZ Pay", "ZZP", 0), ("ZZ Follows Pay", "ZZF", 0), ("ZZ Fixed", "ZZX", 1)):
			frappe.get_doc(
				{
					"doctype": "Salary Component",
					"salary_component": name,
					"salary_component_abbr": abbr,
					"type": "Earning",
					"arrear_component": 1,
					"round_to_the_nearest_integer": rounded,
				}
			).insert(ignore_permissions=True)

	def test_what_came_down_with_basic_is_given_back_too(self):
		# 30 days, two of them unpaid; the allowance is half of Basic and has its own box off
		slip = self.raw(
			"Salary Slip",
			rows={
				"earnings": [
					{"salary_component": name, "default_amount": full, "amount": paid, "depends_on_payment_days": box}
					for name, full, paid, box in (
						("ZZ Pay", 30000, 28000, 1),
						("ZZ Follows Pay", 15000, 14000, 0),
						("ZZ Fixed", 1000.4, 1000, 0),
					)
				]
			},
			employee=self.anna,
			start_date="2026-06-01",
			end_date="2026-06-30",
			posting_date="2026-06-30",
			total_working_days=30,
			payment_days=28,
			leave_without_pay=2,
		)
		correction = frappe.new_doc("Payroll Correction")
		correction.update(
			{
				"employee": self.anna,
				"company": self.company,
				"salary_slip_reference": slip.name,
				"days_to_reverse": 1,
			}
		)
		correction.populate_breakup_table()
		self.assertEqual(
			{row.salary_component: row.amount for row in correction.earning_arrears},
			{"ZZ Pay": 1000, "ZZ Follows Pay": 500},
		)


class TestTheCountryOfTheSite(PayrollFixtures):
	"""The country in the System Settings may be another one than that of the company."""

	def setUp(self):
		super().setUp()
		frappe.db.set_single_value("System Settings", "country", "United States")
		frappe.clear_cache(doctype="System Settings")
		self.addCleanup(frappe.clear_cache, doctype="System Settings")

	def test_tax_just_over_the_rebate_is_what_is_over_it(self):
		from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import calculate_tax_by_tax_slab

		slab = frappe._dict(
			tax_relief_limit=1200000,
			marginal_relief_limit=1275000,
			slabs=[frappe._dict(from_amount=400000, to_amount=0, percent_deduction=10, condition=None)],
			other_taxes_and_charges=[],
		)
		self.assertEqual(calculate_tax_by_tax_slab(1206000, slab, None, {})[0], 6000)
		self.assertGreater(calculate_tax_by_tax_slab(1300000, slab, None, {})[0], 90000)

	def test_rent_goes_by_the_country_of_the_company(self):
		from indian_hrms_compliance.hr import utils

		doc = frappe._dict(company=self.company)
		with patch.object(utils.erpnext, "get_region", side_effect=lambda company=None: company and "India"), patch(
			"indian_hrms_compliance.regional.india.utils.calculate_annual_eligible_hra_exemption",
			return_value={"annual_exemption": 1},
		):
			self.assertEqual(utils.calculate_annual_eligible_hra_exemption(doc), {"annual_exemption": 1})
			with patch.object(utils.erpnext, "get_region", return_value="Nepal"):
				self.assertEqual(utils.calculate_annual_eligible_hra_exemption(doc), {})
