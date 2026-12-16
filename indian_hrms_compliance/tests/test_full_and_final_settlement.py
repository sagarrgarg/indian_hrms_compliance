# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Rules behind the lines a Full and Final Statement works out by itself.

Gratuity is fifteen days' wages for every completed year of service, a part of a
year over six months counting as a year; on death and at the end of a fixed term
no minimum service applies and the exact service counts (Code on Social Security,
2020, s.53). Absence does not shorten service (s.54). The daily rate is the
full-month rate, not what a short month paid. Tax is taken only on the lines that
are income and that no salary slip pays.
"""

import unittest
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
			f"{MODULE}._reference_state", side_effect=lambda ref_type, name, company: self.open.get(name)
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
	def gratuity(self, days, exit_type=None, reason=None, method="Round off Work Experience", minimum=5):
		doc = frappe.new_doc("Gratuity")
		doc._gratuity_settings = frappe._dict(
			method=method, total_working_days_per_year=365, minimum_year_for_gratuity=minimum
		)
		doc.get_total_working_days = lambda: days
		doc.exit_details = lambda: (exit_type, reason)
		return doc

	def test_over_six_months_counts_as_a_year(self):
		self.assertEqual(self.gratuity(5 * 365 + 200).service_years(), (6, True))
		self.assertEqual(self.gratuity(5 * 365 + 150).service_years(), (5, True))

	def test_under_the_minimum_is_not_due(self):
		years, due = self.gratuity(4 * 365 + 60).service_years()
		self.assertEqual((years, due), (4, False))

	def test_death_needs_no_minimum_and_is_pro_rata(self):
		years, due = self.gratuity(822, exit_type="Death").service_years()
		self.assertTrue(due)
		self.assertAlmostEqual(years, 2.25, places=2)

	def test_end_of_a_fixed_term_too(self):
		years, due = self.gratuity(400, exit_type="End of Contract").service_years()
		self.assertTrue(due)
		self.assertAlmostEqual(years, 1.1, places=1)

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
