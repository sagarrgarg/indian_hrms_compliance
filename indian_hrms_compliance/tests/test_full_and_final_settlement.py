# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Rules behind the lines a Full and Final Statement works out by itself.

Gratuity is fifteen days' wages for every completed year of service, a part of a
year over six months counting as a year. It needs five years, the fifth complete
with 240 days (s.54, as the High Courts read it); none on death, where the exact
service counts, nor on disablement; and one year under the contract at the end of
a fixed term (Code on Social Security, 2020, s.53; Central Rules 2026, rule 33).
Absence does not shorten service (s.54). The daily rate is the full-month rate,
not what a short month paid. Tax is taken only on the lines that are income and
that no salary slip pays.
"""

import unittest
import unittest.mock
from unittest.mock import patch

import frappe

from indian_hrms_compliance.overrides import full_and_final_extension as ext
from indian_hrms_compliance.payroll.doctype.gratuity import gratuity as gratuity_module

MODULE = "indian_hrms_compliance.overrides.full_and_final_extension"


def earning(component, amount, rate=None, **flags):
	row = frappe._dict(
		salary_component=component,
		amount=amount,
		default_amount=rate if rate is not None else amount,
		statistical_component=0,
		do_not_include_in_total=0,
		additional_salary=None,
	)
	row.update(flags)
	return row


def slip(*earnings):
	return frappe._dict(earnings=list(earnings), company="_Test Company")


def account_types(types, asked=None):
	"""The database, answering for the type of an account from `types` alone."""
	real = frappe.db.get_value

	def looked_up(*args, **kwargs):
		if args and args[0] == "Account":
			name = args[1] if len(args) > 1 else kwargs.get("filters")
			if asked is not None:
				asked.append(name)
			return types.get(name)
		return real(*args, **kwargs)

	return patch.object(frappe.db, "get_value", side_effect=looked_up)


class TestDailyRate(unittest.TestCase):
	def test_a_short_month_does_not_lower_the_rate(self):
		# 15 of 31 days paid: 14,516 earned on a rate of 30,000
		short = slip(earning("Basic", 14516.13, rate=30000))
		self.assertEqual(ext._full_month_rate(short, "Basic Only"), 30000)

	def test_basic_is_the_companys_own_component(self):
		own = slip(earning("Base Pay", 20000), earning("Basic Allowance", 5000))
		mapping = frappe._dict(basic_component="Base Pay", da_component=None)
		self.assertEqual(ext._full_month_rate(own, "Basic Only", mapping), 20000)
		# without a mapping the name decides
		self.assertEqual(ext._full_month_rate(own, "Basic Only"), 5000)

	def test_basic_plus_da(self):
		both = slip(earning("Basic", 20000), earning("Dearness Allowance", 4000), earning("HRA", 8000))
		self.assertEqual(ext._full_month_rate(both, "Basic Only"), 20000)
		self.assertEqual(ext._full_month_rate(both, "Basic + DA"), 24000)

	def test_gross_leaves_out_what_is_not_pay(self):
		rows = slip(
			earning("Basic", 20000),
			earning("HRA", 8000),
			earning("Employer Provident Fund", 2400, do_not_include_in_total=1),
			earning("Notional", 1000, statistical_component=1),
			earning("Incentive", 5000, additional_salary="ADS-1"),
		)
		self.assertEqual(ext._full_month_rate(rows, "Gross"), 28000)

	def test_no_basic_is_zero_not_an_error(self):
		self.assertEqual(ext._full_month_rate(slip(earning("Stipend", 9000)), "Basic Only"), 0)


class TestTaxableLines(unittest.TestCase):
	def line(self, component, amount, **extra):
		row = frappe._dict(
			component=component,
			amount=amount,
			paid_via_salary_slip=0,
			reference_document_type=None,
			reference_document=None,
		)
		row.update(extra)
		return row

	def test_only_income_this_statement_pays_is_taxed(self):
		doc = frappe._dict(
			payables=[
				self.line("Gratuity", 100000),
				self.line("Leave Encashment", 12000),
				self.line("Expense Claim", 2500),
				self.line(ext.PAY_IN_LIEU_COMPONENT, 60000),
				self.line("Ex gratia", 5000),
			]
		)
		self.assertEqual(ext._taxable_lines(doc), 65000)

	def test_what_a_salary_slip_pays_is_taxed_by_the_slip(self):
		doc = frappe._dict(
			payables=[
				self.line("Salary Slip", 30000, paid_via_salary_slip=1),
				self.line(
					"Bonus", 8000, reference_document_type="Additional Salary", reference_document="ADS-1"
				),
				# a bonus typed in with no document is paid here, so taxed here
				self.line("Bonus", 4000, reference_document_type="Additional Salary"),
			]
		)
		self.assertEqual(ext._taxable_lines(doc), 4000)


class TestReferenceLines(unittest.TestCase):
	"""One line per open document; lines of settled documents go."""

	def setUp(self):
		self.doc = frappe.new_doc("Full and Final Statement")
		self.doc.company = "_Test Company"
		self.open = {}
		patcher = patch(
			f"{MODULE}._reference_state",
			side_effect=lambda ref_type, name, company, on_date=None: self.open.get(name),
		)
		patcher.start()
		self.addCleanup(patcher.stop)

	def state(self, name, amount, **extra):
		self.open[name] = frappe._dict(
			doctype="Employee Advance",
			name=name,
			account="Advances - X",
			amount=amount,
			via_slip=False,
			slip=None,
			draft=False,
			on_slips=0,
			recovering=[],
		)
		self.open[name].update(extra)

	def sync(self, names, notes=None):
		ext._sync_reference_lines(
			self.doc, "receivables", "Employee Advance", "Employee Advance", names, notes
		)
		return [(r.reference_document, r.amount) for r in self.doc.receivables]

	def test_one_line_per_open_document(self):
		self.state("ADV-1", 12000)
		self.state("ADV-2", 4000)
		self.assertEqual(self.sync(["ADV-1", "ADV-2", "ADV-GONE"]), [("ADV-1", 12000), ("ADV-2", 4000)])
		self.assertEqual({r.account for r in self.doc.receivables}, {"Advances - X"})
		self.assertEqual({r.reference_document_type for r in self.doc.receivables}, {"Employee Advance"})

	def test_blank_lines_go_and_typed_lines_stay(self):
		# the form cannot save a line that has a document type and no document
		self.doc.append("payables", {"component": "Gratuity", "reference_document_type": "Gratuity"})
		self.doc.append("payables", {"component": "Bonus", "reference_document_type": "Additional Salary"})
		self.doc.append("payables", {"component": "Ex gratia", "amount": 5000})
		self.doc.append("payables", {"component": "To be decided"})
		self.doc.append(
			"payables",
			{
				"component": "Gratuity",
				"reference_document_type": "Gratuity",
				"reference_document": "GRA-1",
				"amount": 9,
			},
		)
		self.doc.append(
			"receivables", {"component": "Employee Advance", "reference_document_type": "Employee Advance"}
		)
		ext._drop_blank_lines(self.doc)
		self.assertEqual(
			[(r.component, r.reference_document) for r in self.doc.payables],
			[("Ex gratia", None), ("To be decided", None), ("Gratuity", "GRA-1")],
		)
		self.assertEqual(self.doc.receivables, [])

	def test_a_new_statement_starts_without_blank_lines(self):
		self.doc.update({"employee": "EMP-X", "relieving_date": "2026-11-10"})
		with (
			patch.object(self.doc, "add_withheld_salary_slips"),
			patch.object(self.doc, "get_assets_statements"),
		):
			self.doc.get_outstanding_statements()
		self.assertEqual((self.doc.payables, self.doc.receivables), ([], []))

	def test_a_second_save_changes_nothing(self):
		self.state("ADV-1", 12000)
		self.sync(["ADV-1"])
		self.assertEqual(self.sync(["ADV-1"]), [("ADV-1", 12000)])

	def test_a_settled_document_leaves_the_statement(self):
		self.state("ADV-1", 12000)
		self.state("ADV-2", 4000)
		self.sync(["ADV-1", "ADV-2"])
		del self.open["ADV-2"]
		self.assertEqual(self.sync(["ADV-1"]), [("ADV-1", 12000)])

	def test_the_amount_follows_the_document(self):
		self.state("ADV-1", 12000)
		self.sync(["ADV-1"])
		self.state("ADV-1", 7000)
		self.assertEqual(self.sync(["ADV-1"]), [("ADV-1", 7000)])

	def test_an_advance_partly_on_a_draft_slip_says_so(self):
		self.state("ADV-1", 8000, on_slips=4000, recovering=["SLIP-NOV"])
		notes = []
		self.assertEqual(self.sync(["ADV-1"], notes), [("ADV-1", 8000)])
		self.assertIn("ADV-1", notes[0])
		self.assertIn("SLIP-NOV", notes[0])

	def test_a_line_typed_without_a_document_is_left_alone(self):
		self.doc.append("receivables", {"component": "Employee Advance", "amount": 900})
		self.state("ADV-1", 12000)
		self.assertEqual(self.sync(["ADV-1"]), [(None, 900), ("ADV-1", 12000)])

	def test_a_line_through_a_salary_slip_is_flagged_and_said(self):
		self.state("ENC-1", 5953, doctype="Leave Encashment", via_slip=True, slip="SLIP-NOV")
		self.state("ENC-2", 4000, doctype="Leave Encashment", via_slip=True)
		self.state("ENC-3", 3000, doctype="Leave Encashment", draft=True)
		notes = []
		self.sync(["ENC-1", "ENC-2", "ENC-3"], notes)
		self.assertEqual([r.paid_via_salary_slip for r in self.doc.receivables], [1, 1, 0])
		self.assertIn("ENC-1 is on draft salary slip SLIP-NOV", notes[0])
		self.assertIn("ENC-2 is to be paid through a salary slip, but no salary slip carries it", notes[1])
		self.assertIn("ENC-3 is a draft", notes[2])


class TestLoans(unittest.TestCase):
	"""A loan still open is settled on the statement, by someone who may post loan
	repayments. (With the real Lending app: the end-to-end loan check.)"""

	def setUp(self):
		self.doc = frappe.new_doc("Full and Final Statement")
		self.doc.update({"company": "_Test Company", "employee": "EMP-X", "transaction_date": "2026-12-16"})
		self.open, self.allowed, self.brought, self.asked_for = ["LOAN-1"], True, [], []

		def state(ref_type, name, company, on_date=None):
			self.asked_for.append((name, on_date))
			if name not in self.open:
				return None
			return frappe._dict(
				doctype="Loan",
				name=name,
				account="Loan Receipts - X",
				amount=125082.47,
				via_slip=False,
				slip=None,
				draft=False,
				on_slips=0,
				recovering=[],
			)

		for target, replacement in (
			("open_loans", lambda employee, company: list(self.open)),
			("may_settle_loans", lambda: self.allowed),
			("bring_up_to_date", lambda loans, on_date: self.brought.append((list(loans), on_date))),
			("_reference_state", state),
		):
			patcher = patch(f"{MODULE}.{target}", side_effect=replacement)
			patcher.start()
			self.addCleanup(patcher.stop)

	def lines(self):
		return [(r.component, r.reference_document, r.amount, r.account) for r in self.doc.receivables]

	def test_an_open_loan_is_a_receivable_at_what_closes_it_on_the_statements_day(self):
		notes = []
		with account_types({}):
			ext._apply_loan_lines(self.doc, notes)
		self.assertEqual(self.lines(), [("Loan", "LOAN-1", 125082.47, "Loan Receipts - X")])
		self.assertEqual(self.brought, [(["LOAN-1"], "2026-12-16")])
		self.assertEqual(self.asked_for, [("LOAN-1", "2026-12-16")])
		self.assertEqual(len(notes), 1)
		for part in ("LOAN-1", "125,082.47", "repaid when this statement is submitted", "Loan Receipts - X"):
			self.assertIn(part, notes[0])

	def test_a_second_save_changes_nothing(self):
		ext._apply_loan_lines(self.doc, [])
		notes = []
		ext._apply_loan_lines(self.doc, notes)
		self.assertEqual(len(self.lines()), 1)
		self.assertEqual(len(notes), 1)

	def test_a_loan_repaid_meanwhile_leaves_the_statement(self):
		ext._apply_loan_lines(self.doc, [])
		self.open = []
		notes = []
		ext._apply_loan_lines(self.doc, notes)
		self.assertEqual((self.lines(), notes), ([], []))

	def test_without_the_right_to_post_repayments_it_is_said_and_no_line_is_made(self):
		self.allowed = False
		notes = []
		ext._apply_loan_lines(self.doc, notes)
		self.assertEqual((self.lines(), self.brought), ([], []))
		self.assertIn("LOAN-1", notes[0])
		self.assertIn("Loan Manager", notes[0])

	def test_and_then_the_statement_cannot_be_submitted(self):
		self.allowed = False
		self.doc.docstatus = 1
		with self.assertRaises(frappe.ValidationError) as refused:
			ext._apply_loan_lines(self.doc, [])
		self.assertIn("LOAN-1", str(refused.exception))

	def test_no_loan_nothing_is_asked_or_said(self):
		self.open = []
		notes = []
		with patch(f"{MODULE}.may_settle_loans", side_effect=AssertionError("not asked")):
			ext._apply_loan_lines(self.doc, notes)
		self.assertEqual((self.lines(), notes, self.brought), ([], [], []))


class TestLoanPosting(unittest.TestCase):
	"""What the statement asks of the Lending app, on a site with or without it."""

	def setUp(self):
		from indian_hrms_compliance.hr.doctype.full_and_final_statement import (
			full_and_final_statement_loan_utils as loans,
		)

		self.loans = loans
		self.doc = frappe.new_doc("Full and Final Statement")
		self.doc.update({"company": "_Test Company", "employee": "EMP-X", "transaction_date": "2026-12-16"})
		self.doc.name = "HR-FNF-1"

	def with_lending(self, installed=True):
		apps = ["frappe", "erpnext", "indian_hrms_compliance", *(["lending"] if installed else [])]
		return patch.object(frappe, "get_installed_apps", return_value=apps)

	def test_without_the_lending_app_there_are_no_loans_and_nothing_is_posted(self):
		self.doc.append(
			"receivables",
			{
				"component": "Loan",
				"reference_document_type": "Loan",
				"reference_document": "L-1",
				"amount": 9,
			},
		)
		with self.with_lending(False), patch.object(frappe, "get_doc", side_effect=AssertionError("posted")):
			self.assertIsNone(self.loans.open_loans("EMP-X", "_Test Company"))
			self.assertIsNone(self.loans.loan_closing_amount("L-1"))
			self.loans.repay_loans(self.doc)
			self.loans.cancel_loan_repayments(self.doc)

	def test_only_loans_with_money_out_are_open(self):
		with self.with_lending(), patch.object(frappe, "get_all", return_value=["L-1"]) as asked:
			self.assertEqual(self.loans.open_loans("EMP-X", "_Test Company"), ["L-1"])
		filters = asked.call_args.kwargs["filters"]
		self.assertEqual(
			(filters["applicant_type"], filters["applicant"], filters["company"], filters["docstatus"]),
			("Employee", "EMP-X", "_Test Company", 1),
		)
		self.assertEqual(filters["status"], ("in", ("Partially Disbursed", "Disbursed", "Active")))

	def test_the_closing_amount_leaves_out_interest_lending_only_projects(self):
		import sys
		import types

		quoted = {"payable_amount": 125429.02, "unaccrued_interest": 346.55}
		fake = types.ModuleType("lending.loan_management.doctype.loan_repayment.loan_repayment")
		fake.calculate_amounts = lambda loan, on_date, kind: {**quoted, "asked": (loan, str(on_date), kind)}
		with self.with_lending(), patch.dict(sys.modules, {fake.__name__: fake}):
			self.assertEqual(self.loans.loan_closing_amount("L-1", "2026-12-16"), 125082.47)
			quoted.pop("unaccrued_interest")
			self.assertEqual(self.loans.loan_closing_amount("L-1", "2026-12-16"), 125429.02)

	def test_each_loan_line_is_repaid_as_a_closure_dated_the_statements_day(self):
		for row in (
			{
				"component": "Loan",
				"reference_document_type": "Loan",
				"reference_document": "L-1",
				"amount": 125082.47,
			},
			{
				"component": "Loan",
				"reference_document_type": "Loan",
				"reference_document": "L-0",
				"amount": 0,
			},
			{
				"component": "Employee Advance",
				"reference_document_type": "Employee Advance",
				"reference_document": "ADV-1",
				"amount": 500,
			},
			{"component": "Loan", "amount": 700},
		):
			self.doc.append("receivables", row)
		posted = []

		class Repayment:
			def __init__(self, values):
				posted.append(values)

			def insert(self):
				posted[-1]["inserted"] = True
				return self

			def submit(self):
				posted[-1]["submitted"] = True

		with self.with_lending(), patch.object(frappe, "get_doc", side_effect=Repayment):
			self.loans.repay_loans(self.doc)
		self.assertEqual(len(posted), 1)
		self.assertEqual(
			posted[0],
			{
				"doctype": "Loan Repayment",
				"against_loan": "L-1",
				"company": "_Test Company",
				"posting_date": "2026-12-16",
				"value_date": "2026-12-16",
				"amount_paid": 125082.47,
				"repayment_type": "Loan Closure",
				"reference_number": "HR-FNF-1",
				"reference_date": "2026-12-16",
				"inserted": True,
				"submitted": True,
			},
		)

	def test_cancelling_takes_back_the_repayments_that_carry_the_statements_name(self):
		cancelled = []

		class Repayment:
			def __init__(self, doctype, name):
				self.name = name

			def cancel(self):
				cancelled.append(self.name)

		with (
			self.with_lending(),
			patch.object(frappe, "get_all", return_value=["LM-REP-1", "LM-REP-2"]) as asked,
			patch.object(frappe, "get_doc", side_effect=Repayment),
		):
			self.loans.cancel_loan_repayments(self.doc)
		self.assertEqual(cancelled, ["LM-REP-1", "LM-REP-2"])
		self.assertEqual(asked.call_args.kwargs["filters"], {"reference_number": "HR-FNF-1", "docstatus": 1})

	def test_a_loan_line_is_worth_its_closing_amount_on_the_repayment_account(self):
		from indian_hrms_compliance.hr.doctype.full_and_final_statement import full_and_final_statement as fnf

		with (
			patch.object(fnf, "loan_closing_amount", return_value=125082.47) as asked,
			patch.object(frappe.db, "get_value", return_value="Loan Receipts - X"),
		):
			self.assertEqual(
				fnf.get_account_and_amount("Loan", "L-1", "_Test Company", "2026-12-16"),
				["Loan Receipts - X", 125082.47],
			)
		asked.assert_called_once_with("L-1", "2026-12-16")


def lending_on_this_bench():
	import importlib.util

	return importlib.util.find_spec("lending") is not None


@unittest.skipUnless(lending_on_this_bench(), "the Lending app is not on this bench")
class TestLendingContract(unittest.TestCase):
	"""The names this app uses in the Lending app still exist there. Lending changes them
	between versions (the loan code this replaced called a function that had been
	rewritten); what they do is checked by the end-to-end loan check."""

	def accepts(self, function, **keywords):
		import inspect

		inspect.signature(function).bind(**keywords)

	def fields(self, doctype):
		import json
		import os

		import lending

		folder = frappe.scrub(doctype)
		path = os.path.join(
			os.path.dirname(lending.__file__), "loan_management", "doctype", folder, f"{folder}.json"
		)
		with open(path) as source:
			return {field["fieldname"]: field for field in json.load(source)["fields"]}

	def test_the_functions_take_what_they_are_given(self):
		from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts
		from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
			process_daily_loan_demands,
		)
		from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
			process_loan_interest_accrual_for_loans,
		)

		import inspect

		inspect.signature(calculate_amounts).bind("L-1", "2026-12-16", "Loan Closure")
		self.accepts(
			process_loan_interest_accrual_for_loans, posting_date="2026-12-16", loan_product="P", loan="L-1"
		)
		self.accepts(
			process_daily_loan_demands,
			posting_date="2026-12-16",
			loan_product="P",
			loan="L-1",
			ignore_permissions=True,
		)

	def test_a_loan_has_the_fields_read(self):
		from indian_hrms_compliance.hr.doctype.full_and_final_statement.full_and_final_statement_loan_utils import (
			OPEN,
		)

		loan = self.fields("Loan")
		for name in ("applicant_type", "applicant", "company", "status", "loan_product", "is_term_loan"):
			self.assertIn(name, loan)
		self.assertIn("payment_account", loan)
		self.assertLessEqual(set(OPEN), set(loan["status"]["options"].split("\n")))

	def test_a_repayment_has_the_fields_set(self):
		repayment = self.fields("Loan Repayment")
		for name in (
			"against_loan",
			"company",
			"posting_date",
			"value_date",
			"amount_paid",
			"repayment_type",
			"reference_number",
			"reference_date",
		):
			self.assertIn(name, repayment)
		self.assertIn("Loan Closure", repayment["repayment_type"]["options"].split("\n"))

	def test_the_demand_run_is_found_by_loan_and_day(self):
		demand_run = self.fields("Process Loan Demand")
		self.assertIn("loan", demand_run)
		self.assertIn("posting_date", demand_run)


class TestStatutoryBonus(unittest.TestCase):
	"""The least bonus the Code on Wages gives (s.26): a twelfth of the wages earned in the
	accounting year, a month's wages counted up to 7,000 or the minimum wage if that is
	higher, for anyone on wages up to 21,000 who worked thirty days of the year."""

	YEAR = frappe._dict(label="2026-2027", end=frappe.utils.getdate("2027-03-31"))

	def test_the_least_is_a_twelfth_of_wages_counted_up_to_the_cap(self):
		# twelve full months on 12,000: 7,000 of each counts
		self.assertEqual(ext.minimum_bonus([(12000, 30, 30, 7000)] * 12), 7000)

	def test_a_minimum_wage_above_7000_is_the_cap(self):
		self.assertEqual(ext.minimum_bonus([(12000, 30, 30, 11000)] * 12), 11000)
		# and it is the wage in force that month
		self.assertEqual(ext.minimum_bonus([(12000, 30, 30, 7000), (12000, 30, 30, 9000)]), 1333.33)

	def test_wages_under_the_cap_count_as_earned(self):
		self.assertEqual(ext.minimum_bonus([(6000, 30, 30, 7000)] * 2), 1000)

	def test_a_short_month_counts_the_cap_for_the_days_paid(self):
		# fifteen of thirty days on 12,000: 6,000 earned, of which 3,500 counts
		self.assertEqual(ext.minimum_bonus([(12000, 30, 30, 7000), (6000, 15, 30, 7000)]), 875)

	def test_under_thirty_days_in_the_year_gives_none(self):
		self.assertEqual(ext.minimum_bonus([(6000, 15, 30, 7000), (5600, 14, 30, 7000)]), 0)

	def test_months_on_wages_above_the_limit_count_for_their_days_alone(self):
		# the reader passes no wages for such a month
		self.assertEqual(ext.minimum_bonus([(0, 30, 30, 7000)] * 12), 0)
		self.assertEqual(ext.minimum_bonus([(0, 30, 30, 7000), (6000, 15, 30, 7000)]), 291.67)

	def test_the_cap_is_7000_or_the_minimum_wage_in_force(self):
		wages = [(frappe.utils.getdate("2026-04-01"), 10000), (frappe.utils.getdate("2026-10-01"), 10500)]
		self.assertEqual(ext.bonus_cap(wages, "2026-05-01"), 10000)
		self.assertEqual(ext.bonus_cap(wages, "2026-11-01"), 10500)
		self.assertEqual(ext.bonus_cap(wages, "2026-03-01"), 7000)
		self.assertEqual(ext.bonus_cap([(frappe.utils.getdate("2026-04-01"), 6000)], "2026-05-01"), 7000)
		self.assertEqual(ext.bonus_cap([], "2026-05-01"), 7000)

	def test_the_accounting_year_starts_in_april(self):
		year = ext.accounting_year("2026-11-10")
		self.assertEqual(
			(year.label, str(year.start), str(year.end)), ("2026-2027", "2026-04-01", "2027-03-31")
		)
		self.assertEqual(ext.accounting_year("2026-03-31").label, "2025-2026")
		self.assertEqual(ext.accounting_year("2026-04-01").label, "2026-2027")

	def test_the_note_says_what_is_short_and_by_when(self):
		note = ext.bonus_note(self.YEAR, minimum=4081.7, paid=1500, cap=11000, currency="INR")
		for part in (
			"2026-2027",
			"1,500",
			"4,081.70",
			"2,581.70",
			"11,000",
			frappe.utils.formatdate("2027-11-30"),
		):
			self.assertIn(part, note)
		self.assertNotIn("No minimum wage is recorded", note)
		self.assertNotIn("dismissed", note)

	def test_paid_in_full_or_nothing_due_says_nothing(self):
		self.assertIsNone(ext.bonus_note(self.YEAR, minimum=4081.7, paid=4081.7, cap=7000, currency="INR"))
		self.assertIsNone(ext.bonus_note(self.YEAR, minimum=4081.7, paid=5000, cap=7000, currency="INR"))
		self.assertIsNone(ext.bonus_note(self.YEAR, minimum=0, paid=0, cap=7000, currency="INR"))

	def test_a_shortfall_of_rounding_is_not_worth_a_note(self):
		# 8.33% of 15,000 for twelve months is 6 short of a twelfth: under a rupee a month
		self.assertIsNone(
			ext.bonus_note(self.YEAR, minimum=15000, paid=14994, cap=15000, currency="INR", rounding=12)
		)
		self.assertIsNotNone(
			ext.bonus_note(self.YEAR, minimum=15000, paid=14980, cap=15000, currency="INR", rounding=12)
		)

	def test_nothing_paid_is_said_in_words(self):
		note = ext.bonus_note(self.YEAR, minimum=583.33, paid=0, cap=7000, currency="INR")
		self.assertIn("nothing was paid with the salary", note)

	def test_without_a_minimum_wage_on_record_it_says_the_figure_may_be_higher(self):
		note = ext.bonus_note(self.YEAR, minimum=583.33, paid=0, cap=7000, currency="INR")
		self.assertIn("No minimum wage is recorded", note)

	def test_a_dismissal_for_misconduct_is_told_who_gets_none(self):
		note = ext.bonus_note(self.YEAR, minimum=583.33, paid=0, cap=7000, currency="INR", dismissed=True)
		self.assertIn("dismissed for fraud", note)


class TestLineStatus(unittest.TestCase):
	"""A line is Unsettled until HR has seen its amount, and again when the amount changes."""

	def statement(self, before=None):
		doc = frappe.new_doc("Full and Final Statement")
		doc.get_doc_before_save = lambda: before
		return doc

	def test_a_new_line_starts_unsettled_and_says_so_when_it_was_marked_settled(self):
		# a line copied from an amended or duplicated statement arrives Settled with an
		# amount nobody has checked on this one
		doc = self.statement()
		doc.append("payables", {"component": "Ex Gratia", "amount": 900, "status": "Settled"})
		doc.append("receivables", {"component": "Shortage", "amount": 100})
		with patch.object(frappe, "msgprint") as told:
			ext._sync_line_status(doc)
		self.assertEqual([doc.payables[0].status, doc.receivables[0].status], ["Unsettled", "Unsettled"])
		told.assert_called_once()
		self.assertIn("starts as Unsettled", told.call_args.args[0])

	def test_new_lines_nobody_marked_are_not_announced(self):
		doc = self.statement()
		doc.append("payables", {"component": "Gratuity", "amount": 900, "status": "Unsettled"})
		with patch.object(frappe, "msgprint") as told:
			ext._sync_line_status(doc)
		told.assert_not_called()

	def test_a_saved_line_keeps_its_status_until_the_amount_changes(self):
		before = frappe.new_doc("Full and Final Statement")
		kept = before.append("payables", {"component": "Gratuity", "amount": 900, "status": "Settled"})
		moved = before.append("payables", {"component": "Bonus", "amount": 300, "status": "Settled"})
		kept.name, moved.name = "row-1", "row-2"
		doc = self.statement(before)
		doc.append("payables", {"component": "Gratuity", "amount": 900, "status": "Settled"}).name = "row-1"
		doc.append("payables", {"component": "Bonus", "amount": 350, "status": "Settled"}).name = "row-2"
		with patch.object(frappe, "msgprint") as told:
			ext._sync_line_status(doc)
		self.assertEqual([r.status for r in doc.payables], ["Settled", "Unsettled"])
		told.assert_not_called()

	def test_a_line_of_no_amount_has_nothing_to_settle(self):
		doc = self.statement()
		doc.append("payables", {"component": "Gratuity", "amount": 0, "status": "Unsettled"})
		ext._sync_line_status(doc)
		self.assertEqual(doc.payables[0].status, "Settled")


class TestTaxAdded(unittest.TestCase):
	"""Tax on 17,25,000 is 1,50,800 and on 15,25,000 it is 1,13,100: pay in lieu of
	2,00,000 adds 37,700."""

	def test_the_lines_own_tax_when_the_slips_took_the_salarys(self):
		self.assertEqual(ext._tax_added(150800, 113100, 113100), 37700)

	def test_a_shortfall_on_the_salary_is_left_to_payroll(self):
		self.assertEqual(ext._tax_added(150800, 113100, 58500), 37700)
		self.assertEqual(ext._tax_added(150800, 113100, 0), 37700)

	def test_what_the_slips_took_beyond_the_salarys_tax_is_not_taken_again(self):
		self.assertEqual(ext._tax_added(150800, 113100, 133100), 17700)
		self.assertEqual(ext._tax_added(150800, 113100, 308500), 0)

	def test_no_tax_within_the_rebate(self):
		self.assertEqual(ext._tax_added(0, 0, 0), 0)
		self.assertEqual(ext._tax_added(0, 0, 24000), 0)


class TestGratuityService(unittest.TestCase):
	def gratuity(
		self,
		days,
		exit_type=None,
		reason=None,
		method="Round off Work Experience",
		minimum=5,
		india=True,
	):
		doc = frappe.new_doc("Gratuity")
		doc._gratuity_settings = frappe._dict(
			method=method, total_working_days_per_year=365, minimum_year_for_gratuity=minimum
		)
		doc.get_total_working_days = lambda: days
		doc.exit_details = lambda: (exit_type, reason)
		doc.in_india = lambda: india
		return doc

	def test_over_six_months_counts_as_a_year(self):
		self.assertEqual(self.gratuity(5 * 365 + 200).service_years(), (6, True))
		self.assertEqual(self.gratuity(5 * 365 + 150).service_years(), (5, True))

	def test_under_the_minimum_is_not_due(self):
		years, due = self.gratuity(4 * 365 + 60).service_years()
		self.assertEqual((years, due), (4, False))

	def test_the_fifth_year_is_complete_with_240_days(self):
		self.assertEqual(self.gratuity(4 * 365 + 240).service_years(), (5, True))
		# over six months of the fifth year round the service up, and are still not enough
		self.assertEqual(self.gratuity(4 * 365 + 239).service_years(), (5, False))
		self.assertEqual(self.gratuity(4 * 365 + 200).service_years(), (5, False))

	def test_it_says_when_only_the_240_days_make_it_due(self):
		basis = self.gratuity(4 * 365 + 250).service_basis()
		self.assertIn("4 years and 250 days", basis)
		self.assertIn("240 days", basis)
		self.assertIsNone(self.gratuity(5 * 365 + 1).service_basis())
		self.assertIsNone(self.gratuity(4 * 365 + 100).service_basis())
		self.assertIsNone(self.gratuity(4 * 365 + 250, exit_type="Death").service_basis())

	def test_outside_india_the_rules_own_rounding_decides(self):
		self.assertEqual(self.gratuity(4 * 365 + 200, india=False).service_years(), (5, True))
		self.assertIsNone(self.gratuity(4 * 365 + 250, india=False).service_basis())

	def test_death_needs_no_minimum_and_is_pro_rata(self):
		years, due = self.gratuity(822, exit_type="Death").service_years()
		self.assertTrue(due)
		self.assertAlmostEqual(years, 2.25, places=2)

	def test_a_fixed_term_needs_one_year_and_then_counts_whole_years(self):
		# under the contract for less than a year: nothing
		self.assertEqual(self.gratuity(300, exit_type="End of Contract").service_years(), (1, False))
		# 1 January to 31 December is a year, though the dates are 364 days apart
		self.assertEqual(self.gratuity(364, exit_type="End of Contract").service_years(), (1, True))
		self.assertEqual(self.gratuity(400, exit_type="End of Contract").service_years(), (1, True))
		# a further part of a year over six months is one more year
		self.assertEqual(self.gratuity(365 + 195, exit_type="End of Contract").service_years(), (2, True))

	def test_disablement_needs_no_minimum_but_counts_whole_years(self):
		reason = gratuity_module.DISABLEMENT
		self.assertEqual(
			self.gratuity(822, exit_type="Termination", reason=reason).service_years(), (2, True)
		)
		self.assertEqual(
			self.gratuity(100, exit_type="Resignation", reason=reason).service_years(), (0, True)
		)
		self.assertEqual(
			self.gratuity(822, exit_type="Resignation", reason="Health").service_years(), (2, False)
		)

	def test_the_reason_is_one_the_exit_request_offers(self):
		options = frappe.get_meta("Exit Request").get_field("reason_category").options.split("\n")
		self.assertIn(gratuity_module.DISABLEMENT, options)

	def test_a_resignation_keeps_the_minimum(self):
		self.assertEqual(self.gratuity(822, exit_type="Resignation").service_years(), (2, False))

	def test_wage_base_without_listed_components_is_basic_and_da(self):
		last = slip(
			earning("Basic", 14516.13, rate=30000), earning("Dearness Allowance", 3000), earning("HRA", 9000)
		)
		with patch(
			"indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping.get_mapping_for_company",
			return_value=None,
		):
			self.assertEqual(gratuity_module.basic_and_da(last), 33000)
			self.assertIsNone(gratuity_module.basic_and_da(slip(earning("Stipend", 9000))))


class TestPaymentEntry(unittest.TestCase):
	def statement(self):
		doc = frappe.new_doc("Full and Final Statement")
		doc.update({"company": "_Test Company", "employee": "EMP-X", "name": "FNF-X"})
		return doc

	def test_the_bank_line_is_what_the_entry_itself_pays(self):
		doc = self.statement()
		doc.append("payables", {"component": "Leave Encashment", "amount": 5953, "paid_via_salary_slip": 1})
		doc.append("payables", {"component": "Gratuity", "amount": 100000, "account": "Payable - X"})
		doc.append("receivables", {"component": "Notice Period Shortfall", "amount": 20000})
		doc.total_payable_amount, doc.total_receivable_amount = 105953, 20000
		rows = doc.create_journal_entry().accounts
		debit = sum(r.debit_in_account_currency or 0 for r in rows)
		credit = sum(r.credit_in_account_currency or 0 for r in rows)
		self.assertEqual(debit, credit)
		bank = next(r for r in rows if r.reference_type == "Full and Final Statement")
		self.assertEqual(bank.credit_in_account_currency, 80000)

	def test_the_entry_names_the_statement_it_settles(self):
		doc = self.statement()
		doc.append("payables", {"component": "Gratuity", "amount": 100000, "account": "Payable - X"})
		doc.total_payable_amount, doc.total_receivable_amount = 100000, 0
		entry = doc.create_journal_entry()
		self.assertEqual(entry.full_and_final_statement, "FNF-X")
		self.assertEqual(entry.voucher_type, "Bank Entry")

	def test_equal_sides_need_no_bank_line(self):
		doc = self.statement()
		doc.append("payables", {"component": "Gratuity", "amount": 30000.1, "account": "Payable - X"})
		doc.append("payables", {"component": "Bonus", "amount": 20000.2, "account": "Payable - X"})
		doc.append("payables", {"component": "Leave Encashment", "amount": 900, "paid_via_salary_slip": 1})
		doc.append("receivables", {"component": "Notice Period Shortfall", "amount": 50000.3})
		doc.total_payable_amount, doc.total_receivable_amount = 50900.3, 50000.3
		self.assertEqual(doc.net_payable(), 0)
		entry = doc.create_journal_entry()
		rows = entry.accounts
		self.assertEqual(len(rows), 3)
		for row in rows:
			# ERPNext refuses a line with neither a debit nor a credit
			self.assertTrue(row.debit_in_account_currency or row.credit_in_account_currency)
			self.assertNotEqual(row.reference_type, "Full and Final Statement")
		self.assertAlmostEqual(
			sum(r.debit_in_account_currency or 0 for r in rows),
			sum(r.credit_in_account_currency or 0 for r in rows),
		)
		# nothing goes through the bank, so no bank reference is asked for
		self.assertEqual(entry.voucher_type, "Journal Entry")
		self.assertEqual(entry.full_and_final_statement, "FNF-X")

	def test_a_typed_line_on_a_party_account_names_the_employee(self):
		doc = self.statement()
		doc.append("payables", {"component": "Ex Gratia", "amount": 900, "account": "Expense - X"})
		doc.append("receivables", {"component": "Shortage", "amount": 400, "account": "Debtors - X"})
		doc.total_payable_amount, doc.total_receivable_amount = 900, 400

		with account_types({"Debtors - X": "Receivable"}):
			rows = {r.account: r for r in doc.create_journal_entry().accounts}
		self.assertEqual((rows["Debtors - X"].party_type, rows["Debtors - X"].party), ("Employee", "EMP-X"))
		self.assertFalse(rows["Expense - X"].party)

	def test_a_line_on_an_account_that_takes_no_party_names_none(self):
		# ERPNext refuses a party on an account of any type but receivable, payable or
		# equity: an entry carrying one could never be submitted
		doc = self.statement()
		doc.append(
			"payables",
			{
				"component": "Gratuity",
				"amount": 900,
				"account": "Provision - X",
				"reference_document_type": "Gratuity",
				"reference_document": "GRA-1",
			},
		)
		doc.append(
			"payables",
			{
				"component": "Leave Encashment",
				"amount": 300,
				"account": "Untyped - X",
				"reference_document_type": "Leave Encashment",
				"reference_document": "LE-1",
			},
		)
		doc.append(
			"assets_allocated",
			{"reference": "ASM-1", "action": "Recover Cost", "cost": 500, "account": "Asset - X"},
		)
		doc.total_payable_amount, doc.total_receivable_amount = 1200, 500
		types = {"Provision - X": "Current Liability", "Asset - X": "Fixed Asset", "Untyped - X": None}

		with account_types(types):
			rows = {r.account: r for r in doc.create_journal_entry().accounts}
		self.assertFalse(rows["Provision - X"].party_type or rows["Provision - X"].party)
		self.assertFalse(rows["Asset - X"].party_type or rows["Asset - X"].party)
		# an account of no type takes one: the line keeps the employee it is owed to
		self.assertEqual(rows["Untyped - X"].party, "EMP-X")

	def test_a_line_without_an_account_is_not_looked_up(self):
		doc = self.statement()
		doc.append("payables", {"component": "Ex Gratia", "amount": 900, "account": "Expense - X"})
		doc.total_payable_amount, doc.total_receivable_amount = 900, 0
		asked = []

		# with no name the database would answer for whichever account comes first
		with patch.object(doc, "bank_account", return_value=None), account_types({}, asked):
			rows = doc.create_journal_entry().accounts
		bank = next(r for r in rows if r.reference_type == "Full and Final Statement")
		self.assertFalse(bank.account)
		self.assertFalse(bank.party)
		self.assertEqual(asked, ["Expense - X"])

	def test_advances_and_claims_are_settled_by_the_entry(self):
		doc = self.statement()
		doc.append(
			"payables",
			{
				"component": "Expense Claim",
				"amount": 2500,
				"reference_document_type": "Expense Claim",
				"reference_document": "EXP-1",
			},
		)
		doc.append(
			"receivables",
			{
				"component": "Employee Advance",
				"amount": 12000,
				"reference_document_type": "Employee Advance",
				"reference_document": "ADV-1",
			},
		)
		doc.total_payable_amount, doc.total_receivable_amount = 2500, 12000
		rows = {(r.reference_type, r.reference_name): r for r in doc.create_journal_entry().accounts}
		self.assertEqual(rows[("Expense Claim", "EXP-1")].debit_in_account_currency, 2500)
		advance = rows[("Employee Advance", "ADV-1")]
		self.assertEqual((advance.credit_in_account_currency, advance.is_advance), (12000, "Yes"))
		# the employee owes the balance: the bank line is a receipt
		self.assertEqual(rows[("Full and Final Statement", "FNF-X")].debit_in_account_currency, 9500)

	def entry_rows(self, own_cost_center_of="_Test Company", mode_account="HDFC - X"):
		doc = self.statement()
		doc.append("payables", {"component": "Gratuity", "amount": 100000, "account": "Payable - X"})
		doc.append("receivables", {"component": "Notice Period Shortfall", "amount": 20000})
		doc.total_payable_amount, doc.total_receivable_amount = 100000, 20000
		employee = {"payroll_cost_center": "Own - X", "salary_mode": "Bank"}
		company = {"cost_center": "Main - X", "default_bank_account": "Bank - X"}

		def looked_up(doctype, name, field, *args, **kwargs):
			if doctype == "Employee":
				return employee[field]
			return own_cost_center_of if doctype == "Cost Center" else mode_account

		with (
			patch.object(frappe.db, "get_value", side_effect=looked_up),
			patch.object(frappe, "get_cached_value", side_effect=lambda doctype, name, field: company[field]),
		):
			return doc.create_journal_entry().accounts

	def test_every_line_carries_a_cost_centre_of_the_company(self):
		# left empty, the form puts in the cost centre of the user's own default company
		rows = self.entry_rows(own_cost_center_of="_Test Company")
		self.assertEqual({r.cost_center for r in rows}, {"Own - X"})
		rows = self.entry_rows(own_cost_center_of="Another Company")
		self.assertEqual({r.cost_center for r in rows}, {"Main - X"})

	def test_the_bank_line_starts_on_the_account_the_salary_is_paid_from(self):
		def bank(rows):
			return next(r for r in rows if r.reference_type == "Full and Final Statement").account

		self.assertEqual(bank(self.entry_rows()), "HDFC - X")
		# the mode has no account for this company: the company's own bank account
		self.assertEqual(bank(self.entry_rows(mode_account=None)), "Bank - X")

	def test_paying_a_statement_with_blank_lines_does_not_fail(self):
		doc = self.statement()
		doc.append("payables", {"component": "Gratuity", "reference_document_type": "Gratuity"})
		doc.append(
			"payables", {"component": "Leave Encashment", "reference_document_type": "Leave Encashment"}
		)
		doc.append(
			"payables",
			{
				"component": "Leave Encashment",
				"amount": 5953,
				"paid_via_salary_slip": 1,
				"reference_document_type": "Leave Encashment",
				"reference_document": "ENC-1",
			},
		)
		with patch.object(doc, "update_reference_document_payment_status") as update:
			doc.update_linked_payable_documents()
		update.assert_not_called()

	def test_a_draft_document_stops_the_submission(self):
		doc = self.statement()
		doc.append(
			"payables",
			{
				"component": "Gratuity",
				"amount": 100000,
				"reference_document_type": "Gratuity",
				"reference_document": "GRA-1",
			},
		)
		with patch("frappe.db.get_value", return_value=0):
			self.assertRaisesRegex(frappe.ValidationError, "GRA-1", doc.validate_drafts)
		with patch("frappe.db.get_value", return_value=1):
			doc.validate_drafts()

	def test_a_statement_with_nothing_to_pay(self):
		doc = self.statement()
		doc.append("payables", {"component": "Leave Encashment", "amount": 5953, "paid_via_salary_slip": 1})
		doc.append("payables", {"component": "Gratuity", "amount": 0})
		self.assertFalse(doc.pays_or_recovers_anything())
		doc.append("receivables", {"component": "Employee Advance", "amount": 100})
		self.assertTrue(doc.pays_or_recovers_anything())


class TestPaidOnce(unittest.TestCase):
	"""Every line is paid once: by the statement's journal entry, or from the
	document's own form before the statement is submitted."""

	def statement(self):
		doc = frappe.new_doc("Full and Final Statement")
		doc.update({"company": "_Test Company", "employee": "EMP-X", "name": "FNF-X"})
		return doc

	def payment(self, *references):
		return frappe._dict(
			references=[frappe._dict(reference_doctype=d, reference_name=n) for d, n in references]
		)

	def test_a_document_on_a_submitted_statement_is_not_paid_from_its_own_form(self):
		with patch(f"{MODULE}._statement_paying", return_value="FNF-1"):
			with self.assertRaises(frappe.ValidationError) as refused:
				ext.refuse_payment_outside_statement(self.payment(("Gratuity", "GRA-1")))
		self.assertIn("FNF-1", str(refused.exception))

	def test_other_payments_are_not_looked_at(self):
		with patch(f"{MODULE}._statement_paying", side_effect=AssertionError("not asked")):
			ext.refuse_payment_outside_statement(self.payment(("Expense Claim", "EXP-1")))

	def test_a_document_on_no_statement_is_paid_from_its_own_form(self):
		with patch(f"{MODULE}._statement_paying", return_value=None):
			ext.refuse_payment_outside_statement(self.payment(("Leave Encashment", "ENC-1")))

	def entry(self, docstatus, *statements):
		return frappe._dict(
			docstatus=docstatus,
			accounts=[
				frappe._dict(reference_type="Full and Final Statement", reference_name=name)
				for name in statements
			]
			+ [frappe._dict(reference_type="Expense Claim", reference_name="EXP-1")],
		)

	def statement_marked(self, entry, status, moved=1):
		from indian_hrms_compliance.hr.doctype.full_and_final_statement import full_and_final_statement

		fnf = unittest.mock.MagicMock()
		fnf.status = status
		fnf.money_moved_by.return_value = moved
		fnf.reversed_by = lambda doc: full_and_final_statement.FullandFinalStatement.reversed_by(fnf, doc)
		with (
			patch.object(frappe, "get_doc", return_value=fnf) as fetched,
			patch("indian_hrms_compliance.hr.doctype.exit_request.exit_request.sync_settlement") as told,
		):
			full_and_final_statement.update_full_and_final_statement_status(entry)
		# its exit hears of it whenever the status was looked at
		self.assertEqual(
			told.call_args_list, [unittest.mock.call(fnf, "payment")] if fnf.db_set.called else []
		)
		return fnf, fetched

	def test_a_second_entry_of_a_paid_statement_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.statement_marked(self.entry(1, "FNF-1"), "Paid")

	def test_a_reversal_takes_the_payment_back(self):
		fnf, _fetched = self.statement_marked(self.entry(1, "FNF-1"), "Paid", moved=-1)
		fnf.db_set.assert_called_once_with("status", "Unpaid")

	def test_cancelling_the_reversal_restores_the_payment(self):
		fnf, _fetched = self.statement_marked(self.entry(2, "FNF-1"), "Unpaid", moved=-1)
		fnf.db_set.assert_called_once_with("status", "Paid")

	def test_an_entry_that_moves_nothing_marks_it_paid_as_before(self):
		fnf, _fetched = self.statement_marked(self.entry(1, "FNF-1"), "Unpaid", moved=0)
		fnf.db_set.assert_called_once_with("status", "Paid")

	def test_which_way_an_entry_moves_the_statements_money(self):
		doc = self.statement()
		doc.append("payables", {"component": "Gratuity", "amount": 100000})
		doc.append("payables", {"component": "Leave Encashment", "amount": 5000, "paid_via_salary_slip": 1})
		doc.total_receivable_amount = 20000

		def entry(debit, credit, name="FNF-X"):
			row = frappe._dict(
				reference_type="Full and Final Statement",
				reference_name=name,
				debit_in_account_currency=debit,
				credit_in_account_currency=credit,
			)
			return frappe._dict(accounts=[row])

		self.assertEqual(doc.net_payable(), 80000)
		self.assertGreater(doc.money_moved_by(entry(0, 80000)), 0)
		self.assertLess(doc.money_moved_by(entry(80000, 0)), 0)
		self.assertEqual(doc.money_moved_by(entry(0, 80000, name="FNF-OTHER")), 0)
		# the employee owes the balance: the receipt is a debit to the bank
		doc.total_receivable_amount = 130000
		self.assertGreater(doc.money_moved_by(entry(30000, 0)), 0)
		self.assertLess(doc.money_moved_by(entry(0, 30000)), 0)

	def made_from(self, docstatus, statement="FNF-1", **extra):
		"""An entry made from the statement, none of whose lines names it."""
		entry = self.entry(docstatus)
		entry.update({"full_and_final_statement": statement, **extra})
		return entry

	def test_an_entry_made_from_the_statement_settles_it_without_a_line_naming_it(self):
		fnf, fetched = self.statement_marked(self.made_from(1), "Unpaid", moved=0)
		fetched.assert_called_once_with("Full and Final Statement", "FNF-1")
		fnf.db_set.assert_called_once_with("status", "Paid")
		fnf.update_linked_payable_documents.assert_called_once()

	def test_cancelling_it_reopens_the_statement(self):
		fnf, _fetched = self.statement_marked(self.made_from(2), "Paid", moved=0)
		fnf.db_set.assert_called_once_with("status", "Unpaid")

	def test_its_reversal_reopens_the_statement_though_no_money_moves(self):
		fnf, _fetched = self.statement_marked(self.made_from(1, reversal_of="JV-1"), "Paid", moved=0)
		fnf.db_set.assert_called_once_with("status", "Unpaid")
		fnf, _fetched = self.statement_marked(self.made_from(2, reversal_of="JV-1"), "Unpaid", moved=0)
		fnf.db_set.assert_called_once_with("status", "Paid")

	def test_a_second_entry_is_refused_though_no_money_moves(self):
		with self.assertRaises(frappe.ValidationError):
			self.statement_marked(self.made_from(1), "Paid", moved=0)

	def test_the_bank_line_decides_before_the_reversal_mark(self):
		# money back through the bank is a reversal whatever the entry says of itself
		fnf, _fetched = self.statement_marked(self.made_from(1), "Paid", moved=-1)
		fnf.db_set.assert_called_once_with("status", "Unpaid")
		# and money out is a payment even on an entry marked as reversing another
		with self.assertRaises(frappe.ValidationError):
			self.statement_marked(self.made_from(1, reversal_of="JV-1"), "Paid", moved=1)

	def test_an_entry_naming_its_statement_twice_settles_it_once(self):
		entry = self.entry(1, "FNF-1")
		entry.full_and_final_statement = "FNF-1"
		fnf, fetched = self.statement_marked(entry, "Unpaid")
		self.assertEqual(fetched.call_count, 1)
		fnf.db_set.assert_called_once_with("status", "Paid")

	def test_an_entry_of_no_statement_touches_none(self):
		_fnf, fetched = self.statement_marked(self.entry(1), "Unpaid")
		fetched.assert_not_called()

	def test_two_lines_of_one_entry_pay_the_statement_once(self):
		fnf, fetched = self.statement_marked(self.entry(1, "FNF-1", "FNF-1"), "Unpaid")
		self.assertEqual(fetched.call_count, 1)
		fnf.db_set.assert_called_once_with("status", "Paid")

	def test_cancelling_the_entry_reopens_the_statement(self):
		fnf, _fetched = self.statement_marked(self.entry(2, "FNF-1"), "Paid")
		fnf.db_set.assert_called_once_with("status", "Unpaid")

	def test_a_payment_entry_updates_each_document_once(self):
		from indian_hrms_compliance.overrides import employee_payment_entry

		paid = unittest.mock.MagicMock()
		entry = self.payment(("Gratuity", "GRA-1"), ("Gratuity", "GRA-1"), ("Expense Claim", "EXP-1"))
		with patch.object(frappe, "get_doc", return_value=paid) as fetched:
			employee_payment_entry.update_paid_amounts(entry)
		fetched.assert_called_once_with("Gratuity", "GRA-1")
		paid.set_total_advance_paid.assert_called_once_with()

	def test_the_encashment_is_cleared_on_the_account_it_was_booked_to(self):
		from indian_hrms_compliance.hr.doctype.full_and_final_statement import full_and_final_statement

		with patch.object(frappe.db, "get_value", return_value=(12000, 0, "Leave Payable - X")):
			found = full_and_final_statement.get_account_and_amount("Leave Encashment", "ENC-1", "X")
		self.assertEqual(found, ["Leave Payable - X", 12000])
		with (
			patch.object(frappe.db, "get_value", return_value=(12000, None, None)),
			patch.object(frappe, "get_cached_value", return_value="Payroll Payable - X"),
		):
			found = full_and_final_statement.get_account_and_amount("Leave Encashment", "ENC-1", "X")
		self.assertEqual(found, ["Payroll Payable - X", 12000])

	def test_a_part_paid_document_is_on_the_statement_for_the_rest(self):
		from indian_hrms_compliance.hr.doctype.full_and_final_statement import full_and_final_statement

		with patch.object(frappe.db, "get_value", return_value=("Payable - X", 100000, 30000)):
			found = full_and_final_statement.get_account_and_amount("Gratuity", "GRA-1", "X")
		self.assertEqual(found, ["Payable - X", 70000])
		with patch.object(frappe.db, "get_value", return_value=(12000, 2000, "Payable - X")):
			found = full_and_final_statement.get_account_and_amount("Leave Encashment", "ENC-1", "X")
		self.assertEqual(found, ["Payable - X", 10000])

	def linked(self, statement_status, doctype="Gratuity"):
		doc = self.statement()
		doc.docstatus, doc.status = 1, statement_status
		paid = unittest.mock.MagicMock()
		paid.doctype, paid.amount, paid.encashment_amount = doctype, 100000, 12000
		line = frappe._dict(reference_document_type=doctype, reference_document="DOC-1", amount=70000)
		with patch.object(frappe, "get_doc", return_value=paid):
			doc.update_reference_document_payment_status(line)
		return paid

	def test_paying_the_statement_marks_the_document_paid_in_full(self):
		paid = self.linked("Paid")
		paid.db_set.assert_called_once_with("paid_amount", 100000)
		self.assertEqual(
			self.linked("Paid", "Leave Encashment").db_set.call_args.args, ("paid_amount", 12000)
		)

	def test_cancelling_the_payment_leaves_what_its_own_entries_paid(self):
		paid = self.linked("Unpaid")
		paid.db_set.assert_not_called()
		paid.set_total_advance_paid.assert_called_once_with()


class TestStatementFollowsItsDocuments(unittest.TestCase):
	def refresh(self, docstatus, save=None):
		statement = unittest.mock.MagicMock()
		if save:
			statement.save.side_effect = save
		with (
			patch.object(frappe, "get_all", return_value=["FNF-1", "FNF-1"]),
			patch.object(frappe.db, "get_value", return_value=docstatus),
			patch.object(frappe.db, "savepoint"),
			patch.object(frappe.db, "rollback") as rolled_back,
			patch.object(frappe, "get_doc", return_value=statement) as fetched,
			patch.object(frappe, "log_error") as logged,
		):
			ext.refresh_statements(frappe._dict(doctype="Gratuity", name="GRA-1"))
		return statement, fetched, rolled_back, logged

	def test_a_draft_statement_is_worked_out_again_once(self):
		statement, fetched, _rolled_back, _logged = self.refresh(0)
		self.assertEqual(fetched.call_count, 1)
		statement.save.assert_called_once_with()

	def test_a_submitted_statement_is_left_alone(self):
		statement, fetched, _rolled_back, _logged = self.refresh(1)
		fetched.assert_not_called()
		statement.save.assert_not_called()

	def test_a_statement_that_cannot_be_saved_does_not_stop_the_document(self):
		_statement, _fetched, rolled_back, logged = self.refresh(0, save=frappe.ValidationError("no"))
		rolled_back.assert_called_once_with(save_point="fnf_refresh")
		logged.assert_called_once()

	def test_the_mode_of_payment_is_one_in_use(self):
		with (
			patch.object(frappe.db, "get_value", return_value="Bank"),
			patch.object(frappe.db, "exists", return_value=True),
		):
			self.assertEqual(ext._salary_mode("EMP-1"), "Bank")
		with (
			patch.object(frappe.db, "get_value", return_value="By hand"),
			patch.object(frappe.db, "exists", return_value=False),
		):
			self.assertIsNone(ext._salary_mode("EMP-1"))
