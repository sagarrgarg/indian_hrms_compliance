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

from indian_hrms_compliance.hr.doctype.statutory_component_mapping import (
	statutory_component_mapping as mapping_module,
)
from indian_hrms_compliance.overrides import _state_resolver as state_resolver
from indian_hrms_compliance.overrides import state_statutory
from indian_hrms_compliance.payroll.doctype.salary_slip import salary_slip as slip_module


def listing(doctype, rows):
	"""``frappe.get_all`` answered for one doctype only. Whatever else is listed is
	the framework's own (a doctype's meta is loaded with it when the cache is cold):
	answered for that too, a test would pass or fail with the state of the cache."""
	found = frappe.get_all

	def get_all(asked, *args, **kwargs):
		return rows if asked == doctype else found(asked, *args, **kwargs)

	return patch.object(frappe, "get_all", side_effect=get_all)


def asked_for(listed, doctype):
	return [call for call in listed.call_args_list if call[0][0] == doctype]


def opening(doctype, doc):
	"""``frappe.get_doc`` answered for one doctype only: see ``listing``."""
	found = frappe.get_doc

	def get_doc(asked, *args, **kwargs):
		return doc if asked == doctype else found(asked, *args, **kwargs)

	return patch.object(frappe, "get_doc", side_effect=get_doc)


class TestRowsTheStructureNoLongerGives(unittest.TestCase):
	"""Rows are kept from one save of a draft slip to the next and only updated. A row
	the Salary Structure no longer writes (its condition stopped holding once unpaid
	days were corrected, or there is no employer's share to show) would stay with its
	old amount: paid or deducted, taxed, and read by the PF and ESI returns."""

	def slip(self):
		# rows the slip came with have a name; one this calculation wrote has none yet
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"name": "r1", "salary_component": "Basic", "amount": 100})
		slip.append("earnings", {"name": "r2", "salary_component": "Employer ESI", "amount": 13})
		slip.append(
			"earnings",
			{"name": "r3", "salary_component": "Employer ESI", "amount": 5, "additional_salary": "ADS-1"},
		)
		slip.append("earnings", {"name": "r4", "salary_component": "Night Allowance", "amount": 40})
		slip.append("deductions", {"name": "r5", "salary_component": "Employer ESI", "amount": 7})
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

	def test_working_the_slip_out_writes_nothing_on_it(self):
		# the form works a slip out without saving it: thrown away, that leaves no trace
		slip = self.slip()
		with patch.object(frappe, "msgprint") as told, patch.object(type(slip), "add_comment") as noted:
			slip.drop_rows_no_longer_given("earnings", {"Night Allowance", "Employer ESI"})
		told.assert_called_once()
		noted.assert_not_called()

	def test_a_row_this_very_calculation_wrote_goes_without_a_word(self):
		# a new slip is worked out twice, a table may be gone over again: nobody saw the row
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "Night Allowance", "amount": 40})
		with patch.object(frappe, "msgprint") as told:
			slip.drop_rows_no_longer_given("earnings", {"Night Allowance"})
		self.assertEqual(slip.earnings, [])
		told.assert_not_called()


class TestWhatWentWithASave(unittest.TestCase):
	"""The slip keeps on its timeline which paid or deducted rows went with a save:
	slips submitted in bulk show the alert to nobody, and the pay now differs from the
	draft someone looked at. It is told from the slip as it was stored. The form works
	a slip out without saving it, and saves it with the rows off it already: told
	from what the saving calculation took off, that save would have nothing to say."""

	ROWS = (
		("earnings", "Basic", 100, None),
		("earnings", "Night Allowance", 40, None),
		("earnings", "Incentive", 25, "ADS-1"),
		("earnings", "Referral", 30, "ADS-2"),
		("deductions", "Canteen", 7, None),
		("deductions", "Welfare Fund", 0, None),
	)

	def slip(self, rows=ROWS, without=()):
		slip = frappe.new_doc("Salary Slip")
		slip.currency = "INR"
		for table, component, amount, additional_salary in rows:
			if component not in without:
				slip.append(
					table,
					{"salary_component": component, "amount": amount, "additional_salary": additional_salary},
				)
		return slip

	def notes(self, slip, stored, stands=("ADS-1", "ADS-2"), amends=None):
		"""What is written on the timeline when ``slip`` is saved over ``stored``."""
		slip.amended_from = amends and "SLIP-0"
		with (
			patch.object(type(slip), "get_doc_before_save", return_value=None if amends else stored),
			opening("Salary Slip", amends) as opened,
			listing("Additional Salary", list(stands)) as asked,
			patch.object(type(slip), "add_comment") as noted,
		):
			slip.note_what_went()
		self.opened, self.asked = opened, asked_for(asked, "Additional Salary")
		for call in noted.call_args_list:
			self.assertEqual(call[0][0], "Info")
		return [call[0][1] for call in noted.call_args_list]

	def test_rows_the_saved_slip_no_longer_has_are_noted_with_their_amounts(self):
		(note,) = self.notes(self.slip(without={"Night Allowance", "Canteen"}), self.slip())
		for part in ("Salary Structure", "Night Allowance", "40", "Canteen", "7"):
			self.assertIn(part, note)
		self.assertNotIn("Basic", note)
		# no Additional Salary's row went: none is looked up
		self.assertEqual(self.asked, [])

	def test_nothing_went_nothing_is_noted(self):
		self.assertEqual(self.notes(self.slip(), self.slip()), [])
		self.assertEqual(self.asked, [])

	def test_a_row_at_nil_and_an_employers_row_go_without_a_word(self):
		# neither was paid or deducted; the employer's row was never typed by hand
		stored = self.slip()
		stored.append(
			"earnings", {"salary_component": "Employer ESI", "amount": 13, "statistical_component": 1}
		)
		self.assertEqual(self.notes(self.slip(without={"Welfare Fund"}), stored), [])

	def test_what_an_additional_salary_gave_is_noted_with_why_it_went(self):
		lapsed, cancelled = self.notes(
			self.slip(without={"Incentive", "Referral"}), self.slip(), stands=["ADS-1"]
		)
		for part in ("does not apply", "Incentive", "25"):
			self.assertIn(part, lapsed)
		for part in ("ADS-2", "cancelled", "Referral", "30"):
			self.assertIn(part, cancelled)
		self.assertNotIn("Referral", lapsed)
		self.assertNotIn("ADS-1", cancelled)
		(call,) = self.asked
		self.assertEqual(call[1]["filters"]["docstatus"], ("<", 2))

	def test_an_amount_an_additional_salary_overwrites_has_not_gone(self):
		# the structure gives it still: it is under the Additional Salary's amount
		saved = self.slip(without={"Night Allowance"})
		saved.append(
			"earnings",
			{
				"salary_component": "Night Allowance",
				"amount": 80,
				"default_amount": 40,
				"additional_salary": "ADS-5",
			},
		)
		self.assertEqual(self.notes(saved, self.slip()), [])

	def test_beside_what_an_additional_salary_adds_the_components_own_row_has_gone(self):
		stored = self.slip()
		stored.append(
			"earnings", {"salary_component": "Night Allowance", "amount": 15, "additional_salary": "ADS-5"}
		)
		saved = self.slip(without={"Night Allowance"})
		saved.append(
			"earnings", {"salary_component": "Night Allowance", "amount": 15, "additional_salary": "ADS-5"}
		)
		(note,) = self.notes(saved, stored)
		for part in ("Salary Structure", "Night Allowance", "40"):
			self.assertIn(part, note)
		self.assertNotIn("15", note)

	def test_what_an_additional_salary_gave_has_gone_with_its_row(self):
		# whatever else the component still has on the slip: the tax's own row, at nil,
		# where an Additional Salary had fixed the tax
		saved = self.slip(without={"Incentive"})
		saved.append("earnings", {"salary_component": "Incentive", "amount": 10})
		(note,) = self.notes(saved, self.slip())
		for part in ("Incentive", "25"):
			self.assertIn(part, note)

	def test_a_new_slip_has_nothing_to_tell(self):
		self.assertEqual(self.notes(self.slip(without={"Night Allowance"}), None), [])
		self.assertEqual(asked_for(self.opened, "Salary Slip"), [])

	def test_a_slip_that_amends_another_is_told_from_that_one(self):
		(note,) = self.notes(self.slip(without={"Referral"}), None, stands=[], amends=self.slip())
		for part in ("ADS-2", "cancelled", "Referral", "30"):
			self.assertIn(part, note)
		(call,) = asked_for(self.opened, "Salary Slip")
		self.assertEqual(call[0], ("Salary Slip", "SLIP-0"))

	def test_it_is_written_when_the_slip_is_saved_or_submitted(self):
		slip = frappe.new_doc("Salary Slip")
		with patch.object(type(slip), "publish_update"), patch.object(type(slip), "note_what_went") as noted:
			slip.on_update()
		noted.assert_called_once()


class TestTheStructurePass(unittest.TestCase):
	"""One pass over the structure's rows of a table. A component may have two rows with
	conditions that exclude each other (PF below and above the ceiling): the row that
	does not hold must not take away what the other gave, whichever comes first."""

	def run_pass(self, verdicts, dropped=(False,), table="earnings", state_writes=()):
		# a verdict is (component, what the row gave) or (component, what the row gave, its condition)
		verdicts = [(*verdict, None)[:3] for verdict in verdicts]
		slip = frappe.new_doc("Salary Slip")
		slip._salary_structure_doc = frappe._dict(
			{
				table: [
					SimpleNamespace(salary_component=component, condition=condition, formula=None)
					for component, _, condition in verdicts
				]
			}
		)
		answers = iter([verdict for _, verdict, _ in verdicts] * len(dropped))
		with (
			patch.object(type(slip), "get_data_for_eval", return_value=({}, {})),
			patch.object(type(slip), "add_structure_component", side_effect=lambda *a: next(answers)) as row,
			patch.object(type(slip), "drop_rows_no_longer_given", side_effect=list(dropped)) as drop,
			patch.object(frappe, "get_cached_value", return_value=0),
			patch.object(state_statutory, "written_by_state_rules", return_value=set(state_writes)),
		):
			slip.add_structure_components(table)
		return drop, row

	def test_a_component_given_by_one_row_is_not_dropped_for_the_other(self):
		for verdicts in ([("PF", True), ("PF", False)], [("PF", False), ("PF", True)]):
			drop, _ = self.run_pass(verdicts)
			self.assertEqual(drop.call_args[0], ("earnings", set()))

	def test_withheld_by_every_row_it_is_dropped(self):
		drop, _ = self.run_pass([("PF", False), ("ESI", False), ("Basic", True), ("PT", None)])
		self.assertEqual(drop.call_args[0], ("earnings", {"PF", "ESI"}))

	def test_what_the_state_rules_write_is_theirs(self):
		# professional tax and the welfare fund: set after the pass, whatever the structure gives
		drop, _ = self.run_pass(
			[("Welfare Fund", False), ("Canteen", False)], table="deductions", state_writes={"Welfare Fund"}
		)
		self.assertEqual(drop.call_args[0], ("deductions", {"Canteen"}))

	def test_a_row_judged_on_the_slips_own_total_goes_like_any_other(self):
		# it is judged on the total without itself (see TestARowThatReadsATotalItIsPartOf),
		# so it does not come and go: an employer's share for a gross pay that is no more
		# must not stay on the slip
		for table, condition in (
			("deductions", "net_pay > 10000"),
			("deductions", "base_rounded_total < 5 or total_deduction > 3"),
			("earnings", "gross_pay < 15000"),
			("earnings", "net_pay > 10000"),
		):
			drop, _ = self.run_pass([("Welfare Club", False, condition)], table=table)
			self.assertEqual(drop.call_args[0], (table, {"Welfare Club"}), condition)

	def test_a_deduction_judged_on_gross_pay_goes(self):
		# gross pay is worked out before the deductions: nothing of the save before in it
		drop, _ = self.run_pass([("ESI", False, "gross_pay <= 21000")], table="deductions")
		self.assertEqual(drop.call_args[0], ("deductions", {"ESI"}))
		# and a name that only looks like a total is not one
		drop, _ = self.run_pass([("ESI", False, "my_net_pay_flag > 0")], table="deductions")
		self.assertEqual(drop.call_args[0], ("deductions", {"ESI"}))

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


class TestARowThatReadsATotalItIsPartOf(unittest.TestCase):
	"""An allowance for gross pay under a limit, a tenth of gross pay, a deduction for net
	pay above an amount: the row is part of the figure it reads. It gets the figure
	without its own amount, or it would be judged on what it gives itself."""

	TOTALS = {
		"gross_pay": 16000,
		"base_gross_pay": 32000,
		"gross_wages": 15000,
		"bonus_advance": 1000,
		"net_pay": 14000,
		"rounded_total": 14000,
		"total_deduction": 2000,
		"year_to_date": 50000,
		"B": 15000,
	}

	def seen(self, table, component, condition=None, formula=None, in_totals=None, excluded=()):
		"""The figures the row is given, and the figures as they are left afterwards."""
		slip = frappe.new_doc("Salary Slip")
		slip.exchange_rate = 2
		slip.data, slip.default_data = dict(self.TOTALS), dict(self.TOTALS)
		slip._in_totals = in_totals if in_totals is not None else {component: 1000}
		slip._excl_gross_cache = set(excluded)
		row = SimpleNamespace(salary_component=component, condition=condition, formula=formula)
		with slip.without_own_amount(row, table):
			given = (dict(slip.data), dict(slip.default_data))
		self.assertEqual(given[0], given[1])
		return given[0], (slip.data, slip.default_data)

	def changed(self, given):
		return {key: value for key, value in given.items() if value != self.TOTALS[key]}

	def test_an_earning_is_taken_out_of_gross_and_net_pay(self):
		given, left = self.seen("earnings", "Low Pay Allowance", condition="gross_pay < 15000")
		self.assertEqual(
			self.changed(given),
			{
				"gross_pay": 15000,
				"base_gross_pay": 30000,
				"gross_wages": 14000,
				"net_pay": 13000,
				"rounded_total": 13000,
				"year_to_date": 49000,
			},
		)
		# and the figures are as they were for the next row
		self.assertEqual(left, (self.TOTALS, self.TOTALS))

	def test_a_bonus_paid_in_advance_is_not_in_gross_wages(self):
		given, _ = self.seen("earnings", "Bonus", formula="gross_pay * 0.1", excluded={"Bonus"})
		self.assertEqual(
			(given["gross_wages"], given["bonus_advance"], given["gross_pay"]), (15000, 0, 15000)
		)

	def test_a_deduction_is_taken_out_of_the_deductions_and_put_back_into_net_pay(self):
		given, left = self.seen("deductions", "Club Fee", condition="net_pay > 14500")
		self.assertEqual(
			self.changed(given),
			{"total_deduction": 1000, "net_pay": 15000, "rounded_total": 15000, "year_to_date": 51000},
		)
		self.assertEqual(left, (self.TOTALS, self.TOTALS))

	def test_a_row_that_reads_no_total_of_its_table_is_given_the_figures_as_they_are(self):
		for table, condition in (
			("earnings", "B > 10000"),
			# gross pay is worked out before the deductions: a deduction is not part of it
			("deductions", "gross_pay <= 21000"),
			("earnings", "my_gross_pay_flag > 0"),
		):
			given, _ = self.seen(table, "Canteen", condition=condition)
			self.assertEqual(given, self.TOTALS, condition)

	def test_nor_is_a_row_that_is_not_part_of_the_totals(self):
		# an employer's share shown on the slip, or a component that has no row yet
		given, _ = self.seen("earnings", "Employer ESI", condition="gross_pay <= 21000", in_totals={})
		self.assertEqual(given, self.TOTALS)

	def test_the_figures_are_put_back_when_the_formula_fails(self):
		slip = frappe.new_doc("Salary Slip")
		slip.data, slip.default_data = dict(self.TOTALS), dict(self.TOTALS)
		slip._in_totals, slip._excl_gross_cache = {"Low Pay Allowance": 1000}, set()
		row = SimpleNamespace(salary_component="Low Pay Allowance", condition="gross_pay <", formula=None)
		with self.assertRaises(SyntaxError), slip.without_own_amount(row, "earnings"):
			raise SyntaxError
		self.assertEqual((slip.data, slip.default_data), (self.TOTALS, self.TOTALS))

	def test_what_is_taken_out_is_the_structures_own_row_as_it_is_in_the_totals(self):
		slip = frappe.new_doc("Salary Slip")
		slip._salary_structure_doc = frappe._dict(earnings=[])
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		slip.append("earnings", {"salary_component": "Night", "amount": 40})
		# what an Additional Salary gave is not the structure's; an employer's share is in no total
		slip.append("earnings", {"salary_component": "Night", "amount": 5, "additional_salary": "ADS-1"})
		slip.append(
			"earnings", {"salary_component": "Employer ESI", "amount": 13, "do_not_include_in_total": 1}
		)
		with patch.object(type(slip), "get_data_for_eval", return_value=({}, {})):
			slip.add_structure_components("earnings")
		self.assertEqual(slip._in_totals, {"Basic": 100, "Night": 40})


class TestATableGoneOverAgain(unittest.TestCase):
	"""A row that reads the slip's own totals is given the figures of the calculation
	before. Where they have changed since, the table is gone over again with them."""

	def settle(self, grosses, condition="gross_pay <= 21000", formula=None, before=20000):
		"""``grosses``: the gross pay after the first calculation, then after each one more."""
		slip = frappe.new_doc("Salary Slip")
		slip.salary_structure = "Structure"
		slip._salary_structure_doc = frappe._dict(
			earnings=[SimpleNamespace(salary_component="Employer ESI", condition=condition, formula=formula)]
		)
		rounds = iter(grosses)
		slip.gross_pay = next(rounds)
		calls = []

		def calculate():
			calls.append(1)
			slip.gross_pay = next(rounds)

		slip.settle("earnings", [before, 0, 0], calculate)
		return len(calls)

	def test_nothing_changed_since_the_calculation_before_it_is_not(self):
		self.assertEqual(self.settle([20000]), 0)

	def test_the_pay_changed_it_is_gone_over_with_the_new_figure(self):
		# and that once more only if going over it changed the figure again
		self.assertEqual(self.settle([25000, 25000]), 1)
		self.assertEqual(self.settle([25000, 24000, 24000]), 2)

	def test_rows_that_lean_on_one_another_are_cut_off(self):
		self.assertEqual(self.settle([1, 2, 3, 4, 5, 6]), 3)

	def test_a_formula_counts_like_a_condition(self):
		self.assertEqual(self.settle([25000, 25000], condition=None, formula="gross_pay * 0.03"), 1)

	def test_a_structure_that_reads_no_total_of_the_table_is_gone_over_once(self):
		self.assertEqual(self.settle([25000], condition="B <= 21000"), 0)
		slip = frappe.new_doc("Salary Slip")
		slip.settle("earnings", [1, 0, 0], self.fail)


class TestAStructureRowThatWritesNothing(unittest.TestCase):
	"""A formula that comes to nothing writes no row. The structure gives nothing then:
	said otherwise, a row an Additional Salary overwrote would keep the structure's part
	of an earlier save, and by that part its amount is paid as it is or for the paid
	days."""

	def gave(self, amount, written="a row", stays=True, remove_if_zero=1, formula=1):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_slip_based_on_timesheet = 0
		slip._salary_structure_doc = frappe._dict(salary_component=None)
		slip.data, slip.default_data = {"SA": 0}, {"SA": 0}
		row = slip.append("earnings", {"salary_component": "Shift Allowance"}) if written else None
		if row and not stays:
			slip.remove(row)
		struct_row = SimpleNamespace(
			salary_component="Shift Allowance",
			abbr="SA",
			statistical_component=0,
			amount_based_on_formula=formula,
			formula="x",
		)
		with (
			patch.object(type(slip), "eval_condition_and_formula", return_value=amount),
			patch.object(
				frappe,
				"get_cached_value",
				side_effect=lambda dt, name, field: remove_if_zero if field == "remove_if_zero_valued" else 0,
			),
			patch.object(type(slip), "update_component_row", return_value=row),
		):
			return slip.add_structure_component(struct_row, "earnings")

	def test_a_row_written_is_given(self):
		self.assertIs(self.gave(300), True)

	def test_a_formula_that_comes_to_nothing_and_writes_no_row_gives_nothing(self):
		self.assertIs(self.gave(0, written=None), False)

	def test_nor_does_a_row_that_went_again_for_the_unpaid_days(self):
		self.assertIs(self.gave(300, stays=False), False)

	def test_a_fixed_amount_of_nil_gives_nothing(self):
		self.assertIs(self.gave(0, written=None, formula=0), False)

	def test_a_condition_that_does_not_hold_gives_nothing(self):
		self.assertIs(self.gave(None), False)


class TestAnOverwrittenRowOnASavedDraft(unittest.TestCase):
	"""An Additional Salary that overwrites the structure's amount leaves one row, split
	into what the structure gives and what it adds. By the structure's part the amount
	is paid as it is; without one it is paid for the paid days, where the Salary
	Component says so. On a draft saved again that row is found by its Additional
	Salary, and the structure's part is the one of this save."""

	EXTRA = frappe._dict(name="ADS-1", overwrite=1, deduct_full_tax_on_selected_payroll_date=0)
	SHIFT = frappe._dict(salary_component="Shift Allowance", abbr="SA", depends_on_payment_days=1)

	def draft(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append(
			"earnings",
			{
				"salary_component": "Shift Allowance",
				"amount": 800,
				"default_amount": 300,
				"additional_amount": 500,
				"additional_salary": "ADS-1",
				"depends_on_payment_days": 0,
			},
		)
		return slip

	def overwrite(self, slip):
		with patch.object(type(slip), "update_component_amount_based_on_payment_days"):
			row = slip.update_component_row(self.SHIFT, 800, "earnings", self.EXTRA)
		self.assertEqual(len(slip.earnings), 1)
		return row.default_amount, row.additional_amount, row.amount, row.depends_on_payment_days

	def test_the_structure_gives_another_amount_now(self):
		slip = self.draft()
		# what the pass over the structure has just written
		slip.append(
			"earnings",
			{
				"salary_component": "Shift Allowance",
				"amount": 450,
				"default_amount": 450,
				"depends_on_payment_days": 1,
			},
		)
		self.assertEqual(self.overwrite(slip), (450, 350, 800, 1))

	def test_the_structure_gives_nothing_now(self):
		slip = self.draft()
		with patch.object(slip_module, "get_salary_component_data", return_value=self.SHIFT):
			changed = slip.drop_rows_no_longer_given("earnings", {"Shift Allowance"})
		# the row stays, as an Additional Salary put it there; the pass runs once more
		self.assertTrue(changed)
		# no part of the structure in it, and paid for the paid days as the component says
		self.assertEqual(self.overwrite(slip), (0, 800, 800, 1))

	def test_the_structure_says_nothing_either_way(self):
		# a row of the structure without an amount: the slip's row is left as it was
		self.assertEqual(self.overwrite(self.draft()), (300, 500, 800, 0))


class TestWhatTheStateRulesWrite(unittest.TestCase):
	"""The rows the state's rules set on a slip, whatever the Salary Structure gives."""

	MAPPING = frappe._dict(
		pt_component="Professional Tax",
		lwf_employee_component="Welfare Fund",
		lwf_employer_component="Employer Welfare Fund",
	)

	def written(self, state=None, mapping=MAPPING, month="2026-12-01"):
		slip = SimpleNamespace(company="Company", employee="EMP-1", start_date=month, name="SLIP-1")
		with (
			patch.object(mapping_module, "get_mapping_for_company", return_value=mapping),
			patch.object(state_resolver, "resolve_employee_state", return_value=state and "XX"),
			patch.object(frappe.db, "exists", return_value=bool(state)),
			patch.object(frappe, "get_cached_doc", return_value=state),
			patch.object(frappe, "log_error") as logged,
		):
			written = state_statutory.written_by_state_rules(slip)
		logged.assert_not_called()
		return written

	def state(self, **rules):
		return frappe._dict(
			{"pt_applicable": 0, "lwf_applicable": 0, "lwf_filing_frequency": "Monthly"} | rules
		)

	def test_professional_tax_where_the_state_has_one(self):
		self.assertEqual(self.written(self.state(pt_applicable=1)), {"Professional Tax"})
		self.assertEqual(self.written(self.state()), set())

	def test_the_welfare_fund_in_its_months_both_shares(self):
		yearly = self.state(lwf_applicable=1, lwf_filing_frequency="Annual")
		self.assertEqual(self.written(yearly), {"Welfare Fund", "Employer Welfare Fund"})
		self.assertEqual(self.written(yearly, month="2026-11-01"), set())

	def test_nothing_without_a_mapping_or_a_state(self):
		self.assertEqual(self.written(self.state(pt_applicable=1), mapping=None), set())
		# the state not found: said once, where the rules are applied, not here
		self.assertEqual(self.written(None), set())

	def test_the_state_is_not_looked_up_where_none_of_its_components_is_asked_about(self):
		slip = SimpleNamespace(company="Company", employee="EMP-1", start_date="2026-12-01", name="SLIP-1")
		with (
			patch.object(mapping_module, "get_mapping_for_company", return_value=self.MAPPING),
			patch.object(state_resolver, "resolve_employee_state") as looked_up,
		):
			self.assertEqual(state_statutory.written_by_state_rules(slip, {"ESI", "Canteen"}), set())
		looked_up.assert_not_called()
		# asked about one of them, it is
		yearly = self.state(lwf_applicable=1, lwf_filing_frequency="Annual")
		with (
			patch.object(mapping_module, "get_mapping_for_company", return_value=self.MAPPING),
			patch.object(state_resolver, "resolve_employee_state", return_value="XX"),
			patch.object(frappe.db, "exists", return_value=True),
			patch.object(frappe, "get_cached_doc", return_value=yearly),
		):
			written = state_statutory.written_by_state_rules(slip, {"ESI", "Welfare Fund"})
		self.assertEqual(written, {"Welfare Fund", "Employer Welfare Fund"})


class TestARowTheStateRulesBringToNothing(unittest.TestCase):
	"""No paid days now, wages under the slab: the row goes, as no row is written for
	nothing on a new slip. And a row written is one the income tax can read: it sets
	professional tax off against the salary."""

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("deductions", {"salary_component": "Professional Tax", "amount": 200})
		slip.append("deductions", {"salary_component": "Welfare Fund", "amount": 35})
		slip.append("earnings", {"salary_component": "Employer Welfare Fund", "amount": 70})
		return slip

	def set(self, slip, deduction=None, earning=None, amount=0, kept_at_nil=(), overwriting=()):
		def flag(doctype, component, field):
			return 0 if component in kept_at_nil else 1

		def looked_up(doctype, name, field):
			if doctype == "Additional Salary":
				return 1 if name in overwriting else 0
			return ("ABBR", 0) if isinstance(field, list) else "ABBR"

		with (
			patch.object(frappe, "get_cached_value", side_effect=flag),
			patch.object(frappe.db, "get_value", side_effect=looked_up),
		):
			if deduction:
				state_statutory._set_deduction(slip, deduction, amount)
			if earning:
				state_statutory._set_statistical_earning(slip, earning, amount)
		return [(row.salary_component, row.amount) for row in slip.deductions + slip.earnings]

	def test_it_goes(self):
		slip = self.slip()
		left = self.set(slip, deduction="Welfare Fund", earning="Employer Welfare Fund")
		self.assertEqual(left, [("Professional Tax", 200)])

	def test_an_amount_stays_and_is_set(self):
		left = self.set(self.slip(), deduction="Welfare Fund", earning="Employer Welfare Fund", amount=20)
		self.assertEqual(
			left, [("Professional Tax", 200), ("Welfare Fund", 20), ("Employer Welfare Fund", 20)]
		)

	def test_a_component_kept_at_nil_on_purpose_stays_at_nil(self):
		left = self.set(self.slip(), deduction="Welfare Fund", kept_at_nil={"Welfare Fund"})
		self.assertIn(("Welfare Fund", 0), left)

	def test_what_an_additional_salary_put_there_is_neither_taken_off_nor_written_over(self):
		# an arrear by Additional Salary: the state's amount has a row of its own
		slip = self.slip()
		slip.deductions[1].additional_salary = "ADS-1"
		self.assertIn(("Welfare Fund", 35), self.set(slip, deduction="Welfare Fund"))
		self.assertEqual(len(slip.deductions), 2)
		left = self.set(slip, deduction="Welfare Fund", amount=20)
		self.assertEqual(
			left,
			[
				("Professional Tax", 200),
				("Welfare Fund", 35),
				("Welfare Fund", 20),
				("Employer Welfare Fund", 70),
			],
		)
		# and it is the state's own row that is set from then on
		self.assertEqual(
			self.set(slip, deduction="Welfare Fund", amount=25)[1:3],
			[("Welfare Fund", 35), ("Welfare Fund", 25)],
		)

	def test_an_additional_salary_that_overwrites_fixes_the_amount(self):
		slip = self.slip()
		slip.deductions[1].additional_salary = "ADS-1"
		slip.earnings[0].additional_salary = "ADS-2"
		left = self.set(
			slip,
			deduction="Welfare Fund",
			earning="Employer Welfare Fund",
			amount=20,
			overwriting={"ADS-1", "ADS-2"},
		)
		self.assertEqual(
			left, [("Professional Tax", 200), ("Welfare Fund", 35), ("Employer Welfare Fund", 70)]
		)

	def test_nothing_to_write_and_no_row_is_no_row(self):
		slip = frappe.new_doc("Salary Slip")
		self.assertEqual(self.set(slip, deduction="Welfare Fund", earning="Employer Welfare Fund"), [])

	def test_a_row_written_has_both_amounts_the_tax_reads(self):
		# the tax takes amount less additional amount of a row it sets off: None would stop the slip
		slip = frappe.new_doc("Salary Slip")
		with patch.object(frappe.db, "get_value", return_value=("PT", 1)):
			state_statutory._set_deduction(slip, "Professional Tax", 200)
		row = slip.deductions[0]
		self.assertEqual(
			(row.amount, row.default_amount, row.additional_amount, row.exempted_from_income_tax),
			(200, 200, 0, 1),
		)


class TestTheStateRulesComeBeforeTheTax(unittest.TestCase):
	"""Professional tax is set off against the salary (section 16(iii)). Written after
	the tax was worked out, it was left out of it wherever the structure's own row gave
	nothing: the slab's amount is on the slip first."""

	def order(self, table):
		slip = frappe.new_doc("Salary Slip")
		slip._salary_structure_doc = frappe._dict(earnings=[], deductions=[])
		done = []
		steps = {
			"drop_rows_of_additional_salaries_gone": "gone",
			"add_structure_components": "structure",
			"add_additional_salary_components": "additional",
			"add_employee_benefits": "benefits",
			"apply_state_rules": "state",
			"add_tax_components": "tax",
		}
		patches = [
			patch.object(type(slip), method, side_effect=lambda *a, step=step: done.append(step))
			for method, step in steps.items()
		]
		for each in patches:
			each.start()
		try:
			slip.calculate_component_amounts(table)
		finally:
			for each in patches:
				each.stop()
		return done

	def test_in_the_deductions_the_state_then_the_tax(self):
		self.assertEqual(self.order("deductions"), ["gone", "structure", "additional", "state", "tax"])

	def test_the_earnings_are_not_theirs(self):
		self.assertEqual(self.order("earnings"), ["gone", "structure", "additional", "benefits"])

	def test_a_failure_of_the_rules_is_logged_and_the_slip_is_made_all_the_same(self):
		slip = frappe.new_doc("Salary Slip")
		with (
			patch.object(
				state_statutory, "apply_state_statutory_overrides", side_effect=ValueError("no slab")
			),
			patch.object(frappe, "log_error") as logged,
		):
			slip.apply_state_rules()
		logged.assert_called_once()


class TestRowsOfAnAdditionalSalaryThatNoLongerApplies(unittest.TestCase):
	"""What an Additional Salary put on a draft stays from one save to the next. One
	that was disabled since, or lies outside the slip's dates now, would be paid all
	the same."""

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		slip.append("earnings", {"salary_component": "Incentive", "amount": 40, "additional_salary": "ADS-1"})
		slip.append("earnings", {"salary_component": "Referral", "amount": 25, "additional_salary": "ADS-2"})
		return slip

	def save_again(self, slip, applies, table="earnings"):
		with (
			patch.object(slip_module, "get_additional_salaries", return_value=applies) as asked,
			patch.object(frappe, "msgprint") as told,
		):
			slip.drop_rows_of_additional_salaries_gone(table)
		return asked, told

	def taxed(self, *rows):
		slip = frappe.new_doc("Salary Slip")
		slip.append("deductions", {"salary_component": "Provident Fund", "amount": 1800})
		for row in rows:
			slip.append(
				"deductions", {"salary_component": "TDS", "variable_based_on_taxable_salary": 1, **row}
			)
		return slip

	def test_the_only_tax_row_stays_as_the_taxs_own_at_nil(self):
		# An Additional Salary that overwrote the tax took over the row the tax is found
		# by where the structure names no tax component: gone, no tax would be worked out
		slip = self.taxed(
			{
				"amount": 5000,
				"default_amount": 900,
				"additional_amount": 4100,
				"additional_salary": "ADS-9",
				"is_recurring_additional_salary": 1,
				"deduct_full_tax_on_selected_payroll_date": 1,
			}
		)
		_asked, told = self.save_again(slip, [], table="deductions")
		tax = slip.deductions[1]
		self.assertEqual(
			(
				tax.salary_component,
				tax.additional_salary,
				tax.amount,
				tax.default_amount,
				tax.additional_amount,
				tax.is_recurring_additional_salary,
				tax.deduct_full_tax_on_selected_payroll_date,
				tax.variable_based_on_taxable_salary,
			),
			("TDS", None, 0, 0, 0, 0, 0, 1),
		)
		# and what the Additional Salary had fixed is told as taken off
		self.assertIn("TDS", told.call_args[0][0])

	def test_beside_the_taxs_own_row_it_goes_like_any_other(self):
		slip = self.taxed({"amount": 900}, {"amount": 300, "additional_salary": "ADS-9"})
		self.save_again(slip, [], table="deductions")
		self.assertEqual([(d.salary_component, d.amount) for d in slip.deductions][1:], [("TDS", 900)])

	def test_of_two_that_go_one_tax_row_stays(self):
		slip = self.taxed(
			{"amount": 300, "additional_salary": "ADS-8"}, {"amount": 500, "additional_salary": "ADS-9"}
		)
		self.save_again(slip, [], table="deductions")
		self.assertEqual(
			[(d.salary_component, d.amount, d.additional_salary) for d in slip.deductions][1:],
			[("TDS", 0, None)],
		)

	def test_its_row_goes_and_the_slip_says_so(self):
		slip = self.slip()
		_asked, told = self.save_again(slip, [frappe._dict(name="ADS-2")])
		self.assertEqual([row.salary_component for row in slip.earnings], ["Basic", "Referral"])
		told.assert_called_once()
		self.assertIn("Incentive", told.call_args[0][0])
		self.assertNotIn("Referral", told.call_args[0][0])

	def test_all_still_apply_nothing_changes(self):
		slip = self.slip()
		_asked, told = self.save_again(slip, [frappe._dict(name="ADS-1"), frappe._dict(name="ADS-2")])
		self.assertEqual(len(slip.earnings), 3)
		told.assert_not_called()

	def test_a_slip_without_such_rows_asks_nothing(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		asked, _told = self.save_again(slip, [])
		asked.assert_not_called()


class TestRowsOfACancelledAdditionalSalary(unittest.TestCase):
	"""A cancelled document cannot be linked, and a slip's links are checked before it
	works itself out: a slip that carries a cancelled Additional Salary could never be
	saved or submitted. Its rows go before the links are checked, whichever way the
	slip came to carry them: a draft made before the cancelling, a slip amended or
	copied after it."""

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.currency = "INR"
		# a slip amended or copied: its rows have no names of their own yet
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		slip.append("earnings", {"salary_component": "Incentive", "amount": 40, "additional_salary": "ADS-1"})
		slip.append("earnings", {"salary_component": "Referral", "amount": 25, "additional_salary": "ADS-2"})
		slip.append("deductions", {"salary_component": "Canteen", "amount": 7, "additional_salary": "ADS-1"})
		return slip

	def drop(self, slip, stands):
		with (
			listing("Additional Salary", stands) as asked,
			patch.object(frappe, "msgprint") as told,
		):
			slip.drop_rows_of_cancelled_additional_salaries()
		return asked, told

	def test_they_go_from_both_tables_and_whoever_saves_is_told(self):
		slip = self.slip()
		asked, told = self.drop(slip, ["ADS-2"])
		self.assertEqual([row.salary_component for row in slip.earnings], ["Basic", "Referral"])
		self.assertEqual(slip.deductions, [])
		(call,) = asked_for(asked, "Additional Salary")
		self.assertEqual(call[1]["filters"]["docstatus"], ("<", 2))
		# rows without names of their own, of a slip amended or copied, are told all the same
		said = [call[0][0] for call in told.call_args_list]
		self.assertEqual(len(said), 2)
		self.assertIn("Incentive", said[0])
		self.assertNotIn("Referral", said[0])
		self.assertIn("Canteen", said[1])

	def test_all_stand_nothing_changes(self):
		slip = self.slip()
		_asked, told = self.drop(slip, ["ADS-1", "ADS-2"])
		self.assertEqual((len(slip.earnings), len(slip.deductions)), (3, 1))
		told.assert_not_called()

	def test_a_slip_without_such_rows_asks_nothing(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		asked, _told = self.drop(slip, [])
		self.assertEqual(asked_for(asked, "Additional Salary"), [])

	def checked(self, action):
		"""What happens, in order, when the slip's links are checked."""
		slip = frappe.new_doc("Salary Slip")
		slip._action = action
		order = []
		with (
			patch.object(
				type(slip),
				"drop_rows_of_cancelled_additional_salaries",
				side_effect=lambda: order.append("rows"),
			),
			patch.object(
				slip_module.AccountsController, "_validate_links", side_effect=lambda: order.append("links")
			),
		):
			slip._validate_links()
		return order

	def test_it_is_done_before_the_links_are_checked_on_a_save_and_on_a_submit(self):
		self.assertEqual(self.checked("save"), ["rows", "links"])
		self.assertEqual(self.checked("submit"), ["rows", "links"])

	def test_a_submitted_slip_is_not_touched(self):
		self.assertEqual(self.checked("cancel"), ["links"])
		self.assertEqual(self.checked("update_after_submit"), ["links"])


class TestACancelledAdditionalSalaryOnADraft(unittest.TestCase):
	"""A draft made before an Additional Salary was cancelled is saved when it is
	cancelled: the slip takes the rows off itself (see above), so it is right at once
	and not when someone next opens it."""

	def cancel(self, save=None, on_drafts=True, docstatus=0):
		slip = frappe.new_doc("Salary Slip")
		slip.name, slip.docstatus = "SLIP-1", docstatus
		extra = frappe.new_doc("Additional Salary")
		extra.name = "ADS-1"
		log = ["said before"]

		def saving():
			log.append("said by the slip that failed")
			if save:
				raise save

		with (
			listing("Salary Detail", ["SLIP-1", "SLIP-1"] if on_drafts else []),
			patch.object(frappe, "get_doc", return_value=slip) as opened,
			patch.object(frappe.local, "message_log", log, create=True),
			patch.object(frappe.db, "savepoint"),
			patch.object(frappe.db, "rollback") as rolled_back,
			patch.object(frappe.db, "delete") as deleted,
			patch.object(frappe, "log_error") as logged,
			patch.object(frappe, "msgprint") as told,
			patch.object(type(slip), "save", side_effect=saving) as saved,
		):
			try:
				extra.take_off_draft_salary_slips()
				raised = None
			except Exception as e:
				raised = e
		return frappe._dict(
			opened=opened,
			saved=saved,
			deleted=deleted,
			rolled_back=rolled_back,
			logged=logged,
			told=told,
			log=log,
			raised=raised,
		)

	def test_each_draft_is_saved_once(self):
		done = self.cancel()
		done.opened.assert_called_once_with("Salary Slip", "SLIP-1")
		done.saved.assert_called_once()
		done.rolled_back.assert_not_called()
		self.assertIsNone(done.raised)

	def test_a_slip_that_cannot_be_worked_out_is_left_as_it_is_and_named(self):
		# its rows are not deleted behind its back: they go when it is next saved
		done = self.cancel(save=frappe.ValidationError("no payroll period"))
		self.assertIsNone(done.raised)
		done.rolled_back.assert_called_once()
		done.deleted.assert_not_called()
		done.logged.assert_called_once()
		told = done.told.call_args[0][0]
		self.assertIn("SLIP-1", told)
		self.assertIn("no payroll period", told)
		# the slip's own error is not left to pop up as if cancelling had failed
		self.assertEqual(done.log, ["said before"])

	def test_a_slip_someone_else_is_saving_this_moment_stops_the_cancelling(self):
		# submitted meanwhile, it must keep the Additional Salary from being cancelled
		done = self.cancel(save=frappe.TimestampMismatchError("modified"))
		self.assertIsInstance(done.raised, frappe.TimestampMismatchError)
		done.rolled_back.assert_not_called()
		done.deleted.assert_not_called()

	def test_a_slip_submitted_meanwhile_is_not_touched(self):
		done = self.cancel(docstatus=1)
		done.saved.assert_not_called()

	def test_on_no_draft_nothing_is_opened(self):
		done = self.cancel(on_drafts=False)
		done.opened.assert_not_called()
		done.saved.assert_not_called()


class TestAnEmployersContributionInTheBooks(unittest.TestCase):
	"""An employer's contribution is booked as its cost against what it owes, never as
	pay. The employer's welfare fund share is one whatever its Salary Component says:
	the state's rules write it as a row that is neither pay nor in the totals."""

	def provision(self, row, statistical=False, welfare="LWF ER"):
		slip = frappe.new_doc("Salary Slip")
		with patch.object(type(slip), "_gl_is_statistical", return_value=statistical):
			return slip._gl_is_employer_provision(frappe._dict(row), welfare)

	def test_a_statistical_component_is_one(self):
		self.assertTrue(self.provision({"salary_component": "Employer PF"}, statistical=True))

	def test_the_welfare_share_is_one_though_its_component_is_not_statistical(self):
		share = {"salary_component": "LWF ER", "do_not_include_in_total": 1, "do_not_include_in_accounts": 1}
		self.assertTrue(self.provision(share))
		# without a mapping there is no such component
		self.assertFalse(self.provision(share, welfare=None))

	def test_a_paid_row_is_not(self):
		# in the totals: booked as pay by the earnings, not a second time here
		self.assertFalse(self.provision({"salary_component": "LWF ER", "do_not_include_in_total": 0}))
		self.assertFalse(self.provision({"salary_component": "Basic", "do_not_include_in_total": 0}))

	def test_nor_another_row_shown_for_information(self):
		other = {
			"salary_component": "Meal Card",
			"do_not_include_in_total": 1,
			"do_not_include_in_accounts": 1,
		}
		self.assertFalse(self.provision(other))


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
