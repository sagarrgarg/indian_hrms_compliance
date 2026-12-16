# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What stays on a salary slip from one save to the next.

Rows are kept between the saves of a draft and only updated. These tests hold the
slip to one rule: a draft saved again is what a new slip would be; and an
employer's share shown on it is never the employee's pay or income.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe


class TestRowsTheStructureNoLongerGives(unittest.TestCase):
	"""Rows are kept from one save of a draft slip to the next and only updated. A row
	the Salary Structure no longer writes (its condition stopped holding once unpaid
	days were corrected, or there is no employer's share to show) would stay with its
	old amount: paid or deducted, taxed, and read by the PF and ESI returns."""

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		slip.append("earnings", {"salary_component": "Employer ESI", "amount": 13})
		slip.append(
			"earnings", {"salary_component": "Employer ESI", "amount": 5, "additional_salary": "ADS-1"}
		)
		slip.append("earnings", {"salary_component": "Night Allowance", "amount": 40})
		slip.append("deductions", {"salary_component": "Employer ESI", "amount": 7})
		return slip

	def rows(self, slip, table):
		return [(row.salary_component, row.amount) for row in slip.get(table)]

	def test_their_rows_go_and_nothing_else(self):
		slip = self.slip()
		with patch.object(frappe, "msgprint") as told:
			slip.drop_rows_no_longer_given("earnings", {"Employer ESI", "Night Allowance"})
		# what an Additional Salary put there stays; so does the other table
		self.assertEqual(self.rows(slip, "earnings"), [("Basic", 100), ("Employer ESI", 5)])
		self.assertEqual(self.rows(slip, "deductions"), [("Employer ESI", 7)])
		self.assertIn("Night Allowance", told.call_args[0][0])
		# and it says whether anything went
		self.assertTrue(slip.drop_rows_no_longer_given("deductions", {"Employer ESI"}))
		self.assertFalse(slip.drop_rows_no_longer_given("deductions", {"Employer ESI"}))

	def test_a_tax_row_is_left_to_the_tax(self):
		# worked out afresh on every save by the tax itself, and found again by its row
		slip = frappe.new_doc("Salary Slip")
		slip.append(
			"deductions", {"salary_component": "TDS", "amount": 900, "variable_based_on_taxable_salary": 1}
		)
		slip.drop_rows_no_longer_given("deductions", {"TDS"})
		self.assertEqual(self.rows(slip, "deductions"), [("TDS", 900)])

	def test_nothing_withheld_is_no_change(self):
		slip = self.slip()
		before = list(slip.earnings)
		with patch.object(frappe, "msgprint") as told:
			slip.drop_rows_no_longer_given("earnings", set())
			slip.drop_rows_no_longer_given("earnings", {"Travel Allowance"})
		self.assertEqual(list(slip.earnings), before)
		told.assert_not_called()

	def test_an_employer_row_goes_without_a_word(self):
		# it was never typed by hand: nothing to tell
		slip = frappe.new_doc("Salary Slip")
		slip.append(
			"earnings", {"salary_component": "Employer ESI", "amount": 13, "statistical_component": 1}
		)
		with patch.object(frappe, "msgprint") as told:
			slip.drop_rows_no_longer_given("earnings", {"Employer ESI"})
		self.assertEqual(slip.earnings, [])
		told.assert_not_called()

	def test_a_saved_slip_keeps_a_note_of_what_went_and_how_much(self):
		# slips submitted in bulk show no alert to anyone: the slip's own timeline says it
		slip = self.slip()
		with (
			patch.object(frappe, "msgprint"),
			patch.object(type(slip), "is_new", return_value=False),
			patch.object(type(slip), "add_comment") as noted,
		):
			slip.drop_rows_no_longer_given("earnings", {"Night Allowance", "Employer ESI"})
		kind, text = noted.call_args[0]
		self.assertEqual(kind, "Info")
		self.assertIn("Night Allowance", text)
		self.assertIn("40", text)
		self.assertIn("Employer ESI", text)
		self.assertIn("13", text)

	def test_a_slip_not_yet_saved_has_no_timeline_to_write_on(self):
		slip = self.slip()
		with patch.object(frappe, "msgprint"), patch.object(type(slip), "add_comment") as noted:
			slip.drop_rows_no_longer_given("earnings", {"Night Allowance"})
		noted.assert_not_called()


class TestTheStructurePass(unittest.TestCase):
	"""One pass over the structure's rows of a table. A component may have two rows with
	conditions that exclude each other (PF below and above the ceiling): the row that
	does not hold must not take away what the other gave, whichever comes first."""

	def run_pass(self, verdicts, dropped=(False,)):
		slip = frappe.new_doc("Salary Slip")
		slip._salary_structure_doc = frappe._dict(
			earnings=[SimpleNamespace(salary_component=component) for component, _ in verdicts]
		)
		answers = iter([verdict for _, verdict in verdicts] * len(dropped))
		with (
			patch.object(type(slip), "get_data_for_eval", return_value=({}, {})),
			patch.object(type(slip), "add_structure_component", side_effect=lambda *a: next(answers)) as row,
			patch.object(type(slip), "drop_rows_no_longer_given", side_effect=list(dropped)) as drop,
			patch.object(frappe, "get_cached_value", return_value=0),
		):
			slip.add_structure_components("earnings")
		return drop, row

	def test_a_component_given_by_one_row_is_not_dropped_for_the_other(self):
		for verdicts in ([("PF", True), ("PF", False)], [("PF", False), ("PF", True)]):
			drop, _ = self.run_pass(verdicts)
			self.assertEqual(drop.call_args[0], ("earnings", set()))

	def test_withheld_by_every_row_it_is_dropped(self):
		drop, _ = self.run_pass([("PF", False), ("ESI", False), ("Basic", True), ("PT", None)])
		self.assertEqual(drop.call_args[0], ("earnings", {"PF", "ESI"}))

	def test_rows_dropped_the_pass_runs_again_until_nothing_more_goes(self):
		# a formula may have counted a row that has now gone, and the next one that
		drop, row = self.run_pass(
			[("Canteen", False), ("Card", True), ("Fee", True)], dropped=(True, True, False)
		)
		self.assertEqual((drop.call_count, row.call_count), (3, 9))
		drop, row = self.run_pass([("Night", False), ("Shift", True)])
		self.assertEqual((drop.call_count, row.call_count), (1, 2))

	def test_no_more_passes_than_a_chain_can_be_long(self):
		# two rows that keep taking each other off: a chain is never longer than the table
		drop, row = self.run_pass([("Night", False), ("Shift", True)], dropped=(True,) * 9)
		self.assertEqual((drop.call_count, row.call_count), (3, 6))

	def test_what_the_pass_rebuilds_starts_empty_each_time(self):
		# or a second pass would count an accrual twice
		slip = frappe.new_doc("Salary Slip")
		slip._salary_structure_doc = frappe._dict(earnings=[])
		slip.append("accrued_benefits", {"salary_component": "Bonus", "amount": 100})
		slip.append("employer_provisions", {"salary_component": "Gratuity", "amount": 50})
		slip.benefit_ledger_components = [{"salary_component": "Bonus", "amount": 100}]
		with patch.object(type(slip), "get_data_for_eval", return_value=({}, {})):
			slip.add_structure_components("earnings")
		self.assertEqual(
			(slip.accrued_benefits, slip.employer_provisions, slip.benefit_ledger_components), ([], [], [])
		)


class TestEmployerWelfareRow(unittest.TestCase):
	"""The employer's welfare fund share is on the slip for information: the employer's
	cost, not the employee's pay. Its tax flag is fetched from the Salary Component on
	every draft save (on there by default), before the tax is worked out: left on, the
	share is taxed as the employee's income and stays in the income of the year. And a
	row that is not kept out of the accounts is credited to Payroll Payable and paid
	with the salary, unless the component happens to be flagged statistical."""

	MAPPING = (
		"indian_hrms_compliance.hr.doctype.statutory_component_mapping."
		"statutory_component_mapping.get_mapping_for_company"
	)

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.company = "X"
		slip.append("earnings", {"salary_component": "Basic", "amount": 100, "is_tax_applicable": 1})
		slip.append(
			"earnings",
			{
				"salary_component": "LWF ER",
				"amount": 70,
				"is_tax_applicable": 1,
				"do_not_include_in_total": 1,
			},
		)
		return slip

	def flags(self, slip):
		return {row.salary_component: row.is_tax_applicable for row in slip.earnings}

	def test_the_flag_comes_off_before_the_tax_is_worked_out(self):
		from indian_hrms_compliance.overrides import state_statutory

		slip = self.slip()
		with patch(self.MAPPING, return_value=frappe._dict(lwf_employer_component="LWF ER")):
			state_statutory.welfare_row_is_not_income(slip)
		self.assertEqual(self.flags(slip), {"Basic": 1, "LWF ER": 0})

	def test_without_a_mapping_nothing_is_touched(self):
		from indian_hrms_compliance.overrides import state_statutory

		slip = self.slip()
		with patch(self.MAPPING, return_value=None):
			state_statutory.welfare_row_is_not_income(slip)
		self.assertEqual(self.flags(slip), {"Basic": 1, "LWF ER": 1})

	def test_the_row_is_written_without_the_flag(self):
		from indian_hrms_compliance.overrides import state_statutory

		slip = self.slip()
		state_statutory._set_statistical_earning(slip, "LWF ER", 60)
		self.assertEqual(self.flags(slip)["LWF ER"], 0)
		fresh = frappe.new_doc("Salary Slip")
		with patch.object(frappe.db, "get_value", return_value="LWFER"):
			state_statutory._set_statistical_earning(fresh, "LWF ER", 60)
		self.assertEqual([(row.amount, row.is_tax_applicable) for row in fresh.earnings], [(60, 0)])

	def test_the_row_is_kept_out_of_the_accounts(self):
		from indian_hrms_compliance.overrides import state_statutory

		slip = self.slip()
		state_statutory._set_statistical_earning(slip, "LWF ER", 60)
		fresh = frappe.new_doc("Salary Slip")
		with patch.object(frappe.db, "get_value", return_value="LWFER"):
			state_statutory._set_statistical_earning(fresh, "LWF ER", 60)
		for row in (slip.earnings[1], fresh.earnings[0]):
			self.assertEqual((row.do_not_include_in_total, row.do_not_include_in_accounts), (1, 1))
			self.assertFalse(slip._gl_hits_accounts(row))
