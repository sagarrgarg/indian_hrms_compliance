# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""An advance is recovered from salary once: not what was claimed, returned or deducted since."""

from unittest.mock import patch

import frappe
from frappe.utils import flt, get_last_day

from indian_hrms_compliance.hr.doctype.employee_advance.employee_advance import (
	create_return_through_additional_salary,
)
from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import SalarySlip
from indian_hrms_compliance.tests.test_many_people import Counting

PAY, BASIC, RECOVERY = "ZZ Recovery Pay", "ZZ Recovery Basic", "ZZ Recovery"
ADVANCE = "ZZ-RECOVERY-ADVANCE"


def insert(doctype, name, **values):
	doc = frappe.new_doc(doctype)
	doc.update(values)
	doc.name = name
	doc.db_insert()
	for table in doc.meta.get_table_fields():
		for row in doc.get(table.fieldname):
			row.update({"parent": name, "docstatus": doc.docstatus})
			row.db_insert()
	return doc


class TestAdvanceRecovery(Counting):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for name, abbr, kind in ((BASIC, "ZRB", "Earning"), (RECOVERY, "ZRR", "Deduction")):
			insert("Salary Component", name, salary_component=name, salary_component_abbr=abbr, type=kind)
		insert(
			"Income Tax Slab",
			"ZZ Recovery Slab",
			docstatus=1,
			company=cls.company,
			currency="INR",
			effective_from="2025-04-01",
			slabs=[{"from_amount": 9999999, "to_amount": 0, "percent_deduction": 10}],
		)
		insert(
			"Salary Structure",
			PAY,
			docstatus=1,
			company=cls.company,
			is_active="Yes",
			currency="INR",
			payroll_frequency="Monthly",
			earnings=[{"salary_component": BASIC, "abbr": "ZRB", "amount": 5000}],
		)

	def setUp(self):
		super().setUp()
		frappe.db.delete("Salary Structure Assignment", {"company": self.company})
		values = {"employee": self.anna, "company": self.company, "docstatus": 1, "currency": "INR"}
		insert(
			"Salary Structure Assignment",
			"ZZ-RECOVERY-PAY",
			salary_structure=PAY,
			from_date="2026-01-01",
			base=5000,
			income_tax_slab="ZZ Recovery Slab",
			**values,
		)
		insert("Employee Advance", ADVANCE, advance_amount=1000, paid_amount=1000, status="Paid", **values)
		frappe.db.set_value("Employee", self.anna, "date_of_joining", "2020-01-01")
		frappe.clear_cache()

	def plan(self, amount, day="2026-08-01", advance=ADVANCE):
		insert(
			"Additional Salary",
			f"ZZ-{day}-{amount}",
			docstatus=1,
			approval_status="Approved",
			employee=self.anna,
			company=self.company,
			currency="INR",
			salary_component=RECOVERY,
			type="Deduction",
			amount=amount,
			payroll_date=day,
			overwrite_salary_structure_amount=0,
			ref_doctype="Employee Advance",
			ref_docname=advance,
		)

	def slip(self, start="2026-08-01"):
		slip = frappe.new_doc("Salary Slip")
		slip.update({"employee": self.anna, "company": self.company, "payroll_frequency": "Monthly"})
		slip.update({"start_date": start, "end_date": get_last_day(start), "exchange_rate": 1})
		slip.update({"posting_date": get_last_day(start)})
		slip.insert(ignore_permissions=True)
		return slip

	def deducted(self, slip):
		return [flt(row.amount) for row in slip.deductions if row.salary_component == RECOVERY]

	def now(self, **figures):
		frappe.db.set_value("Employee Advance", ADVANCE, figures)

	def test_what_is_planned_is_deducted(self):
		self.plan(400)
		self.assertEqual(self.deducted(self.slip()), [400])

	def test_expenses_claimed_since_are_not_deducted(self):
		self.plan(1000)
		slip = self.slip()
		self.assertEqual(self.deducted(slip), [1000])
		self.now(claimed_amount=800)
		slip.save(ignore_permissions=True)
		self.assertEqual((self.deducted(slip), slip.net_pay), ([200], 4800))

	def test_an_advance_that_is_settled_is_not_deducted_at_all(self):
		self.plan(1000)
		slip = self.slip()
		self.now(claimed_amount=600, return_amount=400)
		slip.save(ignore_permissions=True)
		self.assertEqual((self.deducted(slip), slip.net_pay), ([], 5000))

	def test_two_plans_for_one_advance_stop_at_what_is_left(self):
		self.plan(700)
		self.plan(500)
		self.now(return_amount=100)
		self.assertEqual(sum(self.deducted(self.slip())), 900)

	def test_the_next_deduction_offered_is_what_nothing_covers_yet(self):
		def offered():
			return create_return_through_additional_salary(frappe.get_doc("Employee Advance", ADVANCE)).amount

		self.assertEqual(offered(), 1000)
		self.now(return_amount=100)
		self.plan(300, "2026-08-01")
		self.plan(200, "2026-09-01")
		self.assertEqual(offered(), 400)
		slip = self.slip()
		for row in slip.deductions:
			row.db_set("docstatus", 1)
		self.now(return_amount=400)
		self.assertEqual(offered(), 400)
		self.plan(900, "2026-10-01")
		self.assertEqual(offered(), 0)

	def test_a_claim_reads_the_money_returned_from_the_advance(self):
		"""The draft was made before the salary recovered a part of it."""
		claim = frappe.new_doc("Expense Claim")
		claim.update({"employee": self.anna, "company": self.company, "total_sanctioned_amount": 1000})
		claim.append("advances", {"employee_advance": ADVANCE, "allocated_amount": 1000, "return_amount": 0})
		claim.validate_advances()
		self.now(return_amount=400)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be greater than unclaimed amount"):
			claim.validate_advances()
		claim.advances[0].allocated_amount = 600
		claim.validate_advances()

	def test_the_recovery_is_booked_where_the_advance_was(self):
		"""Not to the account of the Salary Component, which leaves the advance open in the books."""
		own = frappe.get_cached_value("Company", self.company, "default_currency")
		accounts = {}
		for name in ("Advances", "Other", "Payable", "Pay"):
			accounts[name] = f"ZZ Recovery {name}"
			insert("Account", accounts[name], account_name=name, company=self.company, account_currency=own)
		frappe.db.set_value("Company", self.company, "default_payroll_payable_account", accounts["Payable"])
		for component, account in ((BASIC, "Pay"), (RECOVERY, "Other")):
			row = frappe.new_doc("Salary Component Account")
			row.update({"parent": component, "parenttype": "Salary Component", "parentfield": "accounts"})
			row.update({"company": self.company, "account": accounts[account]})
			row.db_insert()
		self.plan(400)

		def booked():
			rows = [row for row in self.slip().get_gl_entries() if row.credit and row.party]
			return [(row.account, row.party, row.credit, row.against_voucher) for row in rows]

		with patch.object(SalarySlip, "get_gl_dict", lambda slip, args, **kwargs: frappe._dict(args)):
			self.now(advance_account=accounts["Advances"])
			self.assertEqual(booked(), [(accounts["Advances"], self.anna, 400, ADVANCE)])
			frappe.db.delete("Salary Slip", {"employee": self.anna})
			frappe.db.set_value("Account", accounts["Advances"], "account_currency", "EUR")
			frappe.clear_cache()
			self.assertEqual(booked(), [(accounts["Other"], self.anna, 400, ADVANCE)])
