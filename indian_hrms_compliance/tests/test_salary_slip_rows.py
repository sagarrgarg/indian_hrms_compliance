# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What stays on a salary slip from one save to the next.

Rows are kept between the saves of a draft and only updated. These tests hold the
slip to one rule: a draft saved again is what a new slip would be. So a row is on a
slip only because something gives it (the Salary Structure, an Additional Salary,
the state's rules, the tax, a benefit, the timesheets): an amount typed on the
slip is not kept. And an employer's share shown on it is never the employee's pay
or income.
"""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from indian_hrms_compliance.hr.doctype.statutory_component_mapping import (
	statutory_component_mapping as mapping_module,
)
from indian_hrms_compliance.overrides import _state_resolver as state_resolver
from indian_hrms_compliance.overrides import state_statutory
from indian_hrms_compliance.payroll.doctype.salary_slip import salary_slip as slip_module

TABLES = ("earnings", "deductions")


def listing(doctype, rows):
	"""``frappe.get_all`` answered for one doctype only. Whatever else is listed is
	the framework's own (a doctype's meta is loaded with it when the cache is cold):
	answered for that too, a test would pass or fail with the state of the cache."""
	found = frappe.get_all

	def get_all(asked, *args, **kwargs):
		return rows if asked == doctype else found(asked, *args, **kwargs)

	return patch.object(frappe, "get_all", side_effect=get_all)


@contextmanager
def messages_so_far(log):
	"""The messages of the request, ``log`` for a while and put back after. A patch
	that makes the attribute takes it away at its end, and whatever is said after
	that (by this module's tests or the next one's) fails for want of a log."""
	kept = frappe.local.message_log
	frappe.local.message_log = log
	try:
		yield log
	finally:
		frappe.local.message_log = kept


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
		# the tax writes it after this pass: taken off here, it would be told as gone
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
		slip.given(slip.append("earnings", {"salary_component": "Night Allowance", "amount": 40}))
		with patch.object(frappe, "msgprint") as told:
			slip.drop_rows_no_longer_given("earnings", {"Night Allowance"})
		self.assertEqual(slip.earnings, [])
		told.assert_not_called()

	def test_one_sent_with_a_new_slip_is_told(self):
		# by API or by import: it has no name yet, but this calculation did not write it
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "Night Allowance", "amount": 40})
		with patch.object(frappe, "msgprint") as told:
			slip.drop_rows_no_longer_given("earnings", {"Night Allowance"})
		self.assertEqual(slip.earnings, [])
		self.assertIn("Night Allowance", told.call_args[0][0])

	def test_a_working_copy_tells_nobody(self):
		# the copy a slip works out for a later month's figure: its rows are copies,
		# without a name, that no calculation of its own wrote
		slip = self.slip()
		with (
			patch.object(type(slip), "calculate_net_pay") as worked_out,
			patch.object(frappe, "copy_doc", return_value=slip),
		):
			slip.remaining_sub_periods = 4
			slip.get_future_period_non_taxable_earnings()
		worked_out.assert_called_once()
		self.assertTrue(slip.is_working_copy())
		with patch.object(frappe, "msgprint") as told:
			slip.drop_rows_no_longer_given("earnings", {"Night Allowance"})
		told.assert_not_called()
		self.assertFalse(frappe.new_doc("Salary Slip").is_working_copy())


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

	def notes(self, slip, stored, stands=("ADS-1", "ADS-2"), amends=None, state_sets=(), came=None):
		"""What is written on the timeline when ``slip`` is saved over ``stored``."""
		slip.amended_from = amends and "SLIP-0"
		slip.company = "Company"
		if came:
			slip._as_it_came = frappe._dict(
				{table: [frappe._dict(row.as_dict()) for row in came.get(table)] for table in TABLES}
			)
		with (
			patch.object(state_statutory, "mapped_components", return_value=set(state_sets)),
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
		# nothing gives them now: the structure does not, or they were typed on the slip
		for part in (
			"Salary Structure",
			"Additional Salary",
			"typed",
			"Night Allowance",
			"40",
			"Canteen",
			"7",
		):
			self.assertIn(part, note)
		self.assertNotIn("Basic", note)
		# no Additional Salary's row went: none is looked up
		self.assertEqual(self.asked, [])

	def test_nothing_went_nothing_is_noted(self):
		self.assertEqual(self.notes(self.slip(), self.slip()), [])
		self.assertEqual(self.asked, [])

	def test_a_row_the_states_rules_set_is_not_laid_at_the_structures_door(self):
		# professional tax or the welfare fund: the structure may name it, the state says how much
		(note,) = self.notes(self.slip(without={"Canteen"}), self.slip(), state_sets={"Canteen"})
		self.assertIn("state", note)
		self.assertNotIn("Salary Structure", note)
		self.assertIn("Canteen", note)

	def test_each_is_told_in_its_own_note(self):
		notes = self.notes(
			self.slip(without={"Night Allowance", "Canteen"}), self.slip(), state_sets={"Canteen"}
		)
		self.assertEqual(len(notes), 2)
		self.assertIn("Canteen", notes[0])
		self.assertIn("state", notes[0])
		self.assertIn("Night Allowance", notes[1])
		self.assertIn("Salary Structure", notes[1])

	def test_an_amount_brought_to_nil_has_gone(self):
		# typed over a component the structure keeps at nil: the row stays, at nil
		stored = self.slip()
		stored.deductions[1].amount = 1200
		(note,) = self.notes(self.slip(), stored)
		for part in ("Welfare Fund", "1,200"):
			self.assertIn(part, note)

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

	def test_a_new_slip_made_here_has_nothing_to_tell(self):
		self.assertEqual(self.notes(self.slip(without={"Night Allowance"}), None), [])
		self.assertEqual(asked_for(self.opened, "Salary Slip"), [])

	def test_one_that_came_with_rows_is_told_from_those(self):
		# sent by API or by import, copied from another slip: what was typed there and
		# went with the first save would leave no trace, and the alert reaches nobody
		(note,) = self.notes(self.slip(without={"Night Allowance"}), None, came=self.slip())
		for part in ("typed", "Night Allowance", "40"):
			self.assertIn(part, note)
		self.assertNotIn("Basic", note)

	def test_so_is_what_a_save_of_a_stored_slip_came_with(self):
		# a row typed on a draft and sent with the save: never stored, and gone with it
		stored = self.slip(without={"Night Allowance"})
		(note,) = self.notes(self.slip(without={"Night Allowance"}), stored, came=self.slip())
		for part in ("typed", "Night Allowance", "40"):
			self.assertIn(part, note)
		# a row that came as it was stored is one row, told once
		(note,) = self.notes(self.slip(without={"Canteen"}), self.slip(), came=self.slip())
		self.assertEqual(note.count("Canteen"), 1)
		# and a save that came with what stays has nothing to tell
		self.assertEqual(self.notes(self.slip(), self.slip(), came=self.slip()), [])

	def test_the_rows_a_save_comes_with_are_kept_before_any_goes(self):
		slip = self.slip()
		slip._action = "save"
		seen = []
		with (
			patch.object(
				type(slip),
				"drop_rows_of_cancelled_additional_salaries",
				side_effect=lambda: seen.append(len(slip._as_it_came.earnings)),
			),
			patch.object(slip_module.AccountsController, "_validate_links"),
		):
			slip._validate_links()
		self.assertEqual(seen, [4])
		self.assertEqual(
			[(row.salary_component, row.amount) for row in slip._as_it_came.deductions],
			[("Canteen", 7), ("Welfare Fund", 0)],
		)
		# not where nothing is saved: a slip cancelled, one changed after its submission
		for action in ("cancel", "update_after_submit"):
			other = self.slip()
			other._action = action
			with patch.object(slip_module.AccountsController, "_validate_links"):
				other._validate_links()
			self.assertFalse(hasattr(other, "_as_it_came"))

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

	def seen(self, table, component, condition=None, formula=None, in_gross=1000, in_net=1000, excluded=()):
		"""The figures the row is given, and the figures as they are left afterwards."""
		slip = frappe.new_doc("Salary Slip")
		slip.exchange_rate = 2
		slip.data, slip.default_data = dict(self.TOTALS), dict(self.TOTALS)
		slip._now_in_gross = {(table, component): in_gross} if in_gross else {}
		slip._now_in_net = {(table, component): in_net} if in_net else {}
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
		given, _ = self.seen("earnings", "Employer ESI", condition="gross_pay <= 21000", in_gross=0, in_net=0)
		self.assertEqual(given, self.TOTALS)

	def test_each_total_loses_the_amount_it_holds(self):
		# The gross figures have just been worked out with a top-up of 1000. The net
		# pay is still the one of the calculation before, when the top-up was 400:
		# with 1000 taken out of it, the top-up would be judged on a net pay 600 too low.
		given, left = self.seen(
			"earnings", "Top Up", condition="net_pay < 14000", formula="14000 - net_pay", in_net=400
		)
		self.assertEqual(
			self.changed(given),
			{
				"gross_pay": 15000,
				"base_gross_pay": 30000,
				"gross_wages": 14000,
				"net_pay": 13600,
				"rounded_total": 13600,
				"year_to_date": 49600,
			},
		)
		self.assertEqual(left, (self.TOTALS, self.TOTALS))

	def test_a_row_new_to_the_gross_figures_is_not_taken_out_of_a_net_pay_without_it(self):
		given, _ = self.seen("earnings", "Top Up", condition="net_pay < 14000", in_net=0)
		self.assertEqual((given["gross_pay"], given["net_pay"]), (15000, 14000))

	def test_the_figures_are_put_back_when_the_formula_fails(self):
		slip = frappe.new_doc("Salary Slip")
		slip.data, slip.default_data = dict(self.TOTALS), dict(self.TOTALS)
		slip._now_in_gross = slip._now_in_net = {("earnings", "Low Pay Allowance"): 1000}
		slip._excl_gross_cache = set()
		row = SimpleNamespace(salary_component="Low Pay Allowance", condition="gross_pay <", formula=None)
		with self.assertRaises(SyntaxError), slip.without_own_amount(row, "earnings"):
			raise SyntaxError
		self.assertEqual((slip.data, slip.default_data), (self.TOTALS, self.TOTALS))

	def rows(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		slip.append("earnings", {"salary_component": "Night", "amount": 40})
		# what an Additional Salary gave is not the structure's; an employer's share is in no total
		slip.append("earnings", {"salary_component": "Night", "amount": 5, "additional_salary": "ADS-1"})
		slip.append(
			"earnings", {"salary_component": "Employer ESI", "amount": 13, "do_not_include_in_total": 1}
		)
		slip.append("deductions", {"salary_component": "Club Fee", "amount": 7})
		return slip

	def test_what_a_total_holds_is_the_structures_own_rows(self):
		self.assertEqual(
			self.rows().own_amounts(),
			{("earnings", "Basic"): 100, ("earnings", "Night"): 40, ("deductions", "Club Fee"): 7},
		)

	def test_a_pass_starts_from_what_the_totals_held_when_they_were_worked_out(self):
		slip = self.rows()
		slip._salary_structure_doc = frappe._dict(earnings=[])
		slip._in_gross = {("earnings", "Night"): 40}
		slip._in_net = {("earnings", "Night"): 15}
		with patch.object(type(slip), "get_data_for_eval", return_value=({}, {})):
			slip.structure_pass("earnings")
		self.assertEqual(slip._now_in_gross, {("earnings", "Night"): 40})
		self.assertEqual(slip._now_in_net, {("earnings", "Night"): 15})
		# the pass has its own copy: what the totals hold changes only when they are worked out
		self.assertIsNot(slip._now_in_gross, slip._in_gross)

	def test_outside_a_calculation_the_totals_hold_the_rows_as_they_stand(self):
		slip = self.rows()
		slip._salary_structure_doc = frappe._dict(deductions=[])
		with patch.object(type(slip), "get_data_for_eval", return_value=({}, {})):
			slip.structure_pass("deductions")
		self.assertEqual(slip._now_in_net[("deductions", "Club Fee")], 7)


class TestRowsFurtherDownTheTable(unittest.TestCase):
	"""Rows further down the table read the slip's totals with what the rows above
	have just been given. Two allowances for gross pay under a limit are not both paid
	where the first takes the pay over it; judged side by side on the same figure,
	they would come and go together, save after save."""

	TOTALS = {
		"gross_pay": 19500,
		"gross_wages": 19500,
		"bonus_advance": 0,
		"net_pay": 17000,
		"total_deduction": 2500,
	}

	def carried(self, table, component, amount, in_gross=0, in_net=0, other_rows=()):
		slip = frappe.new_doc("Salary Slip")
		slip.exchange_rate = 1
		slip._excl_gross_cache = set()
		slip.data, slip.default_data = dict(self.TOTALS), dict(self.TOTALS)
		slip._now_in_gross = {(table, component): in_gross} if in_gross else {}
		slip._now_in_net = {(table, component): in_net} if in_net else {}
		if amount:
			slip.append(table, {"salary_component": component, "amount": amount})
		for row in other_rows:
			slip.append(table, row)
		slip.carry_into_totals(table, component)
		self.assertEqual(slip.data, slip.default_data)
		return slip

	def changed(self, slip):
		return {key: value for key, value in slip.data.items() if value != self.TOTALS[key]}

	def test_an_allowance_just_given_is_in_the_pay_the_next_row_reads(self):
		slip = self.carried("earnings", "Low Pay A", 1000)
		self.assertEqual(self.changed(slip), {"gross_pay": 20500, "gross_wages": 20500, "net_pay": 18000})
		self.assertEqual(slip._now_in_gross, {("earnings", "Low Pay A"): 1000})
		self.assertEqual(slip._now_in_net, {("earnings", "Low Pay A"): 1000})

	def test_one_that_stays_as_it_was_changes_nothing(self):
		self.assertEqual(
			self.changed(self.carried("earnings", "Low Pay A", 1000, in_gross=1000, in_net=1000)), {}
		)

	def test_one_that_went_is_out_of_it(self):
		slip = self.carried("earnings", "Low Pay A", 0, in_gross=1000, in_net=1000)
		self.assertEqual(self.changed(slip), {"gross_pay": 18500, "gross_wages": 18500, "net_pay": 16000})

	def test_each_total_moves_by_what_it_did_not_hold_yet(self):
		# gross pay was worked out with the row at 1000, the net pay before it, at 400
		slip = self.carried("earnings", "Top Up", 1500, in_gross=1000, in_net=400)
		self.assertEqual(self.changed(slip), {"gross_pay": 20000, "gross_wages": 20000, "net_pay": 18100})

	def test_a_recovery_just_taken_is_out_of_the_net_pay_the_next_one_reads(self):
		slip = self.carried("deductions", "Recovery A", 2000)
		self.assertEqual(self.changed(slip), {"net_pay": 15000, "total_deduction": 4500})

	def test_only_the_structures_own_rows_of_the_component_count(self):
		slip = self.carried(
			"earnings",
			"Night",
			300,
			other_rows=(
				{"salary_component": "Night", "amount": 50, "additional_salary": "ADS-1"},
				{"salary_component": "Night", "amount": 9, "do_not_include_in_total": 1},
				{"salary_component": "Basic", "amount": 19500},
			),
		)
		self.assertEqual(self.changed(slip)["gross_pay"], 19800)

	def run_pass(self, reads):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_structure = "Structure"
		slip._salary_structure_doc = frappe._dict(
			earnings=[
				SimpleNamespace(salary_component="Basic", condition=None, formula="base"),
				SimpleNamespace(salary_component="Low Pay A", condition=reads, formula="1000"),
			]
		)
		with (
			patch.object(type(slip), "get_data_for_eval", return_value=({}, {})),
			patch.object(type(slip), "add_structure_component", return_value=True),
			patch.object(type(slip), "carry_into_totals") as carry,
			patch.object(frappe, "get_cached_value", return_value=0),
		):
			slip.structure_pass("earnings")
		return [call[0] for call in carry.call_args_list]

	def test_every_row_is_carried_where_a_row_of_the_table_reads_a_total(self):
		self.assertEqual(
			self.run_pass("gross_pay < 20000"), [("earnings", "Basic"), ("earnings", "Low Pay A")]
		)

	def test_and_none_where_no_row_does(self):
		self.assertEqual(self.run_pass("B < 20000"), [])


class TestTheYearToDateAsThePayIsWorkedOut(unittest.TestCase):
	"""A row that reads the year or the month to date is given them with the pay as it
	stands, like the slip's other totals: not the figures of the save before, which on
	a new slip are nothing."""

	def slip(self, reads):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_structure = "Structure"
		slip._salary_structure_doc = frappe._dict(
			earnings=[SimpleNamespace(salary_component="Basic", condition=None, formula="base")],
			deductions=[SimpleNamespace(salary_component="Later", condition=reads, formula="500")],
		)
		slip.gross_pay, slip.net_pay = 30000, 28200
		return slip

	def noted(self, reads):
		slip = self.slip(reads)
		with (
			patch.object(type(slip), "paid_earlier_in_the_year", return_value=(28200, 30000)) as year,
			patch.object(type(slip), "paid_earlier_in_the_month", return_value=100) as month,
		):
			slip.note_paid_before()
		return slip, year, month

	def test_what_was_paid_before_is_looked_up_where_the_structure_reads_it(self):
		for reads in ("year_to_date > 50000", "base_gross_year_to_date > 1", "month_to_date < 5"):
			slip, year, month = self.noted(reads)
			year.assert_called_once()
			month.assert_called_once()
			self.assertEqual(
				(slip.year_to_date, slip.gross_year_to_date, slip.month_to_date), (56400, 60000, 28300), reads
			)

	def test_and_not_where_it_does_not(self):
		slip, year, month = self.noted("net_pay > 50000")
		year.assert_not_called()
		month.assert_not_called()
		self.assertIsNone(slip.year_to_date)
		# nor are the figures touched when the pay is worked out
		slip.set_paid_to_date()
		self.assertIsNone(slip.year_to_date)

	def test_they_follow_the_net_pay_as_it_is_worked_out(self):
		slip, _year, _month = self.noted("year_to_date > 50000")
		slip.append("earnings", {"salary_component": "Basic", "amount": 30000})
		slip.append("deductions", {"salary_component": "Later", "amount": 500})
		with patch.object(type(slip), "_set_gross_wages_split"):
			slip.set_net_pay()
		self.assertEqual((slip.net_pay, slip.year_to_date, slip.month_to_date), (29500, 57700, 29600))
		self.assertEqual(slip._in_net, {("earnings", "Basic"): 30000, ("deductions", "Later"): 500})


class TestAnEarningThatReadsTheNetPay(unittest.TestCase):
	"""A top-up to a least net pay is worked out before the deductions the net pay
	depends on: earnings and deductions are gone over again, until the net pay is the
	one the earnings were given."""

	def rounds(self, nets, reads_net=True, deduction_reads_net=False, went=()):
		"""``went``: (which time, table) a row goes that nothing gives."""
		slip = frappe.new_doc("Salary Slip")
		slip.salary_structure = "Structure"
		nets, calculated = iter(nets), []
		self.left = nets

		def net_pay():
			slip.net_pay = next(nets)

		def calculate(table):
			calculated.append(table)
			if (calculated.count(table), table) in went:
				slip._swept = True

		with (
			patch.object(type(slip), "payroll_period", new=None),
			patch.object(type(slip), "calculate_component_amounts", side_effect=calculate),
			patch.object(
				type(slip),
				"structure_reads",
				# asked of the earnings, and of the deductions: whether one reads the net pay
				side_effect=lambda totals, *tables: (
					(reads_net and tables == ("earnings",))
					or (deduction_reads_net and tables == ("deductions",))
				),
			),
			patch.object(type(slip), "get_component_totals", return_value=0),
			patch.object(type(slip), "_set_gross_wages"),
			patch.object(type(slip), "own_amounts", return_value={}),
			patch.object(type(slip), "note_paid_before"),
			patch.object(type(slip), "settle"),
			patch.object(type(slip), "set_precision_for_component_amounts"),
			patch.object(type(slip), "set_net_pay", side_effect=net_pay),
			patch.object(type(slip), "compute_income_tax_breakup") as breakup,
			patch.object(slip_module, "set_loan_repayment"),
			patch.object(state_statutory, "welfare_row_is_not_income"),
		):
			slip.calculate_net_pay()
		breakup.assert_called_once()
		return calculated

	def test_once_where_no_earning_reads_it(self):
		self.assertEqual(self.rounds([10000], reads_net=False), ["earnings", "deductions"])

	def test_again_until_the_net_pay_is_the_one_the_earnings_were_given(self):
		self.assertEqual(self.rounds([8540, 10000, 10000]), ["earnings", "deductions"] * 3)

	def test_a_net_pay_that_comes_out_as_it_was_needs_no_second_round(self):
		self.assertEqual(self.rounds([0]), ["earnings", "deductions"])

	def test_it_is_cut_off_after_three_more_times(self):
		self.assertEqual(self.rounds([1, 2, 3, 4, 5, 6]), ["earnings", "deductions"] * 4)

	def test_a_round_in_which_a_row_went_that_nothing_gives_is_followed_by_another(self):
		# a formula may have read an earning typed on the slip, the tax a deduction:
		# everything is worked out once more without it, and that is all
		for table in ("earnings", "deductions"):
			self.assertEqual(
				self.rounds([9000, 9000, 9000], reads_net=False, went={(1, table)}),
				["earnings", "deductions"] * 2,
			)
		# cut off like any other round
		always = {(time, "deductions") for time in range(1, 9)}
		self.assertEqual(
			self.rounds([9000] * 6, reads_net=False, went=always), ["earnings", "deductions"] * 4
		)

	def test_a_deduction_that_reads_the_net_pay_is_given_it_with_the_earnings_as_they_are_now(self):
		# the net pay is worked out once more before the deductions are gone over
		self.assertEqual(
			self.rounds([31000, 29000], reads_net=False, deduction_reads_net=True), ["earnings", "deductions"]
		)
		self.assertEqual(list(self.left), [])
		# and only then: no deduction reads it, it is worked out after them and that is all
		self.rounds([31000, 29000], reads_net=False)
		self.assertEqual(list(self.left), [29000])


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

	def gave(self, amount, written="a row", stays=True, remove_if_zero=1, formula=1, on_slip=0):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_slip_based_on_timesheet = 0
		slip._salary_structure_doc = frappe._dict(salary_component=None)
		slip.data, slip.default_data = {"SA": on_slip}, {"SA": on_slip}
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
			patch.object(type(slip), "update_component_row", return_value=row) as self.updated,
		):
			return slip.add_structure_component(struct_row, "earnings")

	def test_a_row_written_is_given(self):
		self.assertIs(self.gave(300), True)

	def test_a_formula_that_comes_to_nothing_and_writes_no_row_gives_nothing(self):
		self.assertIs(self.gave(0, written=None), False)

	def test_nor_does_a_row_that_went_again_for_the_unpaid_days(self):
		self.assertIs(self.gave(300, stays=False), False)

	def test_a_fixed_amount_of_nil_gives_nothing(self):
		# Nil is what the structure gives, like any other amount. An amount typed on the
		# slip in its place has nothing behind it: the row goes with the rows withheld.
		self.assertIs(self.gave(0, written=None, formula=0), False)
		self.assertIs(self.gave(0, written=None, formula=0, on_slip=5000), False)
		# and the row is left as it is for the rows nothing gives, which say what went:
		# taken off here, it would go without a word
		self.assertIs(self.gave(0, formula=0, on_slip=5000), False)
		self.updated.assert_not_called()
		# a component kept at nil: its row is written, at nil, over whatever was typed
		self.assertIs(self.gave(0, formula=0, remove_if_zero=0), True)
		self.assertIs(self.gave(0, formula=0, remove_if_zero=0, on_slip=5000), True)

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
	"""No paid days now, wages under the slab: the row is not written, as none is
	written for nothing on a new slip, and goes with the rows nothing gives. And a row
	written is one the income tax can read: it sets professional tax off against the
	salary."""

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("deductions", {"salary_component": "Professional Tax", "amount": 200, "name": "r1"})
		slip.append("deductions", {"salary_component": "Welfare Fund", "amount": 35, "name": "r2"})
		slip.append(
			"earnings",
			{
				"salary_component": "Employer Welfare Fund",
				"amount": 70,
				"name": "r3",
				"statistical_component": 1,
				"do_not_include_in_total": 1,
			},
		)
		return slip

	def set(self, slip, deduction=None, earning=None, amount=0, kept_at_nil=(), overwriting=()):
		def flag(doctype, component, field):
			if isinstance(field, list):
				return "ABBR", 0
			return 0 if component in kept_at_nil else 1

		def looked_up(doctype, name, field):
			if doctype == "Additional Salary":
				return 1 if name in overwriting else 0
			return "ABBR"

		# as the deductions are worked out: what the rules are asked about is theirs to
		# write again, the rest has been written by what gives it
		for row in slip.deductions + slip.earnings:
			row._given = bool(row.additional_salary) or row.salary_component not in (deduction, earning)
		with (
			patch.object(frappe, "get_cached_value", side_effect=flag),
			patch.object(frappe.db, "get_value", side_effect=looked_up),
			patch.object(state_statutory, "mapped_components", return_value={deduction, earning}),
			patch.object(frappe, "msgprint") as told,
		):
			if deduction:
				state_statutory._set_deduction(slip, deduction, amount)
			if earning:
				state_statutory._set_statistical_earning(slip, earning, amount)
			slip.drop_rows_nothing_gives("deductions")
		self.told = [call[0][0] for call in told.call_args_list]
		return [(row.salary_component, row.amount) for row in slip.deductions + slip.earnings]

	def test_it_goes(self):
		slip = self.slip()
		left = self.set(slip, deduction="Welfare Fund", earning="Employer Welfare Fund")
		self.assertEqual(left, [("Professional Tax", 200)])
		# what was deducted is told, as the state's; the employer's share was never
		# the employee's to see go
		(told,) = self.told
		self.assertIn("state", told)
		self.assertIn("Welfare Fund", told)
		self.assertNotIn("Employer", told)

	def test_an_amount_stays_and_is_set(self):
		left = self.set(self.slip(), deduction="Welfare Fund", earning="Employer Welfare Fund", amount=20)
		self.assertEqual(
			left, [("Professional Tax", 200), ("Welfare Fund", 20), ("Employer Welfare Fund", 20)]
		)

	def test_a_component_kept_at_nil_on_purpose_stays_at_nil(self):
		left = self.set(self.slip(), deduction="Welfare Fund", kept_at_nil={"Welfare Fund"})
		self.assertIn(("Welfare Fund", 0), left)

	def test_the_states_amount_is_for_the_month_not_for_the_paid_days(self):
		# The structure names professional tax at an amount for the paid days (the Salary
		# Component's default). The slab's amount is deducted whole, and the tax sets off
		# what is deducted: counted for the paid days again, it would set off a part of it.
		slip = self.slip()
		slip.salary_slip_based_on_timesheet = 0
		slip._salary_structure_doc = frappe._dict(salary_component=None)
		slip.payment_days, slip.total_working_days = 20, 30
		for row in slip.deductions + slip.earnings:
			row.depends_on_payment_days = 1
		self.set(slip, deduction="Professional Tax", earning="Employer Welfare Fund", amount=200)
		tax, share = slip.deductions[0], slip.earnings[0]
		self.assertEqual((tax.amount, tax.default_amount, tax.depends_on_payment_days), (200, 200, 0))
		self.assertEqual(slip.get_amount_based_on_payment_days(tax)[0], 200)
		self.assertEqual((share.amount, share.depends_on_payment_days), (200, 0))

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
		found = frappe.get_cached_value

		def of_the_component(doctype, *args):
			# whatever else is looked up is the framework's own (a cold cache loads meta)
			return ("PT", 1) if doctype == "Salary Component" else found(doctype, *args)

		with patch.object(frappe, "get_cached_value", side_effect=of_the_component):
			state_statutory._set_deduction(slip, "Professional Tax", 200)
		row = slip.deductions[0]
		self.assertEqual(
			(row.amount, row.default_amount, row.additional_amount, row.exempted_from_income_tax),
			(200, 200, 0, 1),
		)


class TestWhatTheStateGivesNoMore(unittest.TestCase):
	"""The state's master is corrected after a draft was made (no welfare fund there
	after all, the employee's branch is in another state), the slip is for a month the
	fund is not deducted in, or the work state is not known any more. The rules write
	only what the state gives: a row they wrote on an earlier save, or one typed on
	the slip, is not written again and goes with the rows nothing gives, as it would
	not be on a new slip."""

	MAPPING = TestWhatTheStateRulesWrite.MAPPING

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.company, slip.employee, slip.start_date = "Company", "EMP-1", "2026-12-01"
		slip.gross_pay, slip.payment_days = 30000, 31
		slip.append("deductions", {"salary_component": "Professional Tax", "amount": 200, "name": "row-1"})
		slip.append("deductions", {"salary_component": "Welfare Fund", "amount": 35, "name": "row-2"})
		slip.append(
			"earnings",
			{
				"salary_component": "Employer Welfare Fund",
				"amount": 70,
				"statistical_component": 1,
				"do_not_include_in_total": 1,
				"name": "row-3",
			},
		)
		return slip

	def apply(self, slip, state, given=()):
		"""The deductions worked out: ``given`` are the rows something else writes."""
		for row in slip.deductions + slip.earnings:
			row._given = row.salary_component in given or bool(row.additional_salary)
		with (
			patch.object(mapping_module, "get_mapping_for_company", return_value=self.MAPPING),
			patch.object(state_resolver, "resolve_employee_state", return_value=state and "XX"),
			patch.object(frappe.db, "exists", return_value=bool(state)),
			patch.object(frappe, "get_cached_doc", return_value=state),
			patch.object(frappe.db, "get_value", return_value="Female"),
			patch.object(frappe, "log_error") as logged,
			patch.object(frappe, "msgprint") as told,
		):
			state_statutory.apply_state_statutory_overrides(slip)
			slip.drop_rows_nothing_gives("deductions")
		self.told = [call[0][0] for call in told.call_args_list]
		self.logged = logged
		return [(row.salary_component, row.amount) for row in slip.deductions + slip.earnings]

	def state(self, **rules):
		return frappe._dict(
			{"name": "XX", "pt_applicable": 0, "lwf_applicable": 0, "lwf_filing_frequency": "Monthly"} | rules
		)

	def test_what_the_rules_wrote_goes_and_whoever_saves_is_told(self):
		slip = self.slip()
		self.assertEqual(self.apply(slip, self.state()), [])
		# in one alert, as the state's; the employer's share was never the employee's to see go
		(told,) = self.told
		for part in ("state", "Professional Tax", "Welfare Fund"):
			self.assertIn(part, told)
		self.assertNotIn("Employer", told)
		# the pay is gone over again: the tax has read the professional tax that went
		self.assertTrue(slip._swept)

	def test_a_row_the_salary_structure_gives_is_the_structures(self):
		# a fixed professional tax, an employer's share it shows: written by it, they stay
		left = self.apply(self.slip(), self.state(), given={"Professional Tax", "Employer Welfare Fund"})
		self.assertEqual(left, [("Professional Tax", 200), ("Employer Welfare Fund", 70)])

	def test_what_an_additional_salary_put_there_stays(self):
		slip = self.slip()
		slip.deductions[1].additional_salary = "ADS-1"
		self.assertEqual(self.apply(slip, self.state()), [("Welfare Fund", 35)])

	def test_where_the_work_state_is_not_known_they_go_and_it_is_said_once(self):
		# nothing is known of what is due: no row, as on a new slip
		slip = self.slip()
		slip._action = "save"
		self.assertEqual(self.apply(slip, None), [])
		not_known, taken_off = self.told
		self.assertIn("work state is not known", not_known)
		self.assertIn("Professional Tax", taken_off)
		self.logged.assert_called_once()
		# the slip is worked out several times in one save: said once all the same
		self.apply(slip, None)
		self.assertEqual(self.told, [])
		self.logged.assert_not_called()

	def test_a_form_that_only_works_the_slip_out_shows_it_and_logs_nothing(self):
		# the Error Log is for a slip that is saved: a payroll run shows the alert to nobody
		self.apply(self.slip(), None)
		self.assertIn("work state is not known", self.told[0])
		self.logged.assert_not_called()

	def test_nor_is_it_said_of_the_working_copy(self):
		slip = self.slip()
		slip._action, slip._working_copy = "save", True
		self.apply(slip, None)
		self.assertEqual(self.told, [])
		self.logged.assert_not_called()

	def test_what_the_state_gives_stays_at_its_amount(self):
		from indian_hrms_compliance.overrides import pt_return_generator

		with patch.object(pt_return_generator, "_compute_expected_pt", return_value=150):
			left = self.apply(self.slip(), self.state(pt_applicable=1))
		self.assertEqual(left, [("Professional Tax", 150)])

	def test_no_row_nothing_to_do(self):
		slip = self.slip()
		slip.deductions, slip.earnings = [], []
		self.assertEqual(self.apply(slip, self.state()), [])
		self.assertEqual(self.told, [])
		self.assertFalse(getattr(slip, "_swept", False))


class TestRowsNothingGives(unittest.TestCase):
	"""A row is on a slip because something gives it, and each writes its row again
	whenever the slip is worked out. What none of them wrote has no base: an amount
	typed on the slip, the row of a structure the employee has no more. It goes."""

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.company = "Company"
		slip.append("earnings", {"name": "r1", "salary_component": "Basic", "amount": 100})
		slip.append("earnings", {"name": "r2", "salary_component": "Incentive", "amount": 5000})
		slip.append(
			"earnings",
			{
				"name": "r3",
				"salary_component": "Employer Welfare Fund",
				"amount": 70,
				"do_not_include_in_total": 1,
				"statistical_component": 1,
			},
		)
		slip.append("deductions", {"name": "r4", "salary_component": "Provident Fund", "amount": 12})
		slip.append("deductions", {"name": "r5", "salary_component": "Canteen", "amount": 7})
		return slip

	def sweep(self, slip, table, given=(), state_sets=("Employer Welfare Fund", "Welfare Fund")):
		for row in slip.earnings + slip.deductions:
			row._given = row.salary_component in given
		with (
			patch.object(state_statutory, "mapped_components", return_value=set(state_sets)),
			patch.object(frappe, "msgprint") as told,
		):
			slip.drop_rows_nothing_gives(table)
		self.told = [call[0][0] for call in told.call_args_list]
		return [row.salary_component for row in slip.earnings + slip.deductions]

	def test_a_row_nothing_wrote_goes_and_whoever_saves_is_told(self):
		slip = self.slip()
		left = self.sweep(slip, "earnings", given={"Basic"})
		# the other table is not this pass's to judge, nor the employer's welfare share
		self.assertEqual(left, ["Basic", "Employer Welfare Fund", "Provident Fund", "Canteen"])
		(told,) = self.told
		for part in ("Incentive", "Salary Structure", "Additional Salary"):
			self.assertIn(part, told)
		self.assertTrue(slip._swept)

	def test_all_given_nothing_changes(self):
		slip = self.slip()
		left = self.sweep(slip, "earnings", given={"Basic", "Incentive"})
		self.assertEqual(len(left), 5)
		self.assertEqual(self.told, [])
		self.assertFalse(getattr(slip, "_swept", False))

	def test_the_employers_welfare_share_is_judged_with_the_deductions(self):
		# the state's rules write it, and they run with the deductions
		slip = self.slip()
		left = self.sweep(slip, "deductions", given={"Provident Fund", "Canteen"})
		self.assertEqual(left, ["Basic", "Incentive", "Provident Fund", "Canteen"])
		# an employer's row goes without a word
		self.assertEqual(self.told, [])
		self.assertTrue(slip._swept)
		kept = self.sweep(
			self.slip(), "deductions", given={"Provident Fund", "Canteen", "Employer Welfare Fund"}
		)
		self.assertIn("Employer Welfare Fund", kept)

	def test_a_row_of_its_component_that_is_part_of_the_pay_is_an_earning_like_any_other(self):
		# typed in the earnings without the flag: not the share the state's rules write
		slip = self.slip()
		slip.earnings[2].do_not_include_in_total = 0
		left = self.sweep(slip, "earnings", given={"Basic", "Incentive"})
		self.assertNotIn("Employer Welfare Fund", left)

	def test_a_tax_row_goes_like_any_other(self):
		# the tax finds its components without it: see TestTheTaxComponents
		slip = self.slip()
		slip.append(
			"deductions",
			{"name": "r6", "salary_component": "TDS", "amount": 900, "variable_based_on_taxable_salary": 1},
		)
		left = self.sweep(slip, "deductions", given={"Provident Fund", "Canteen"})
		self.assertNotIn("TDS", left)

	def test_what_the_state_gives_no_more_is_told_as_the_states(self):
		slip = self.slip()
		slip.append("deductions", {"name": "r6", "salary_component": "Welfare Fund", "amount": 35})
		self.sweep(slip, "deductions", given={"Provident Fund"})
		by_state, other = self.told
		self.assertIn("state", by_state)
		self.assertIn("Welfare Fund", by_state)
		self.assertIn("Canteen", other)
		self.assertNotIn("Canteen", by_state)

	def test_a_row_this_calculation_wrote_goes_without_a_word(self):
		slip = self.slip()
		slip.given(slip.append("earnings", {"salary_component": "Referral", "amount": 30}))
		left = self.sweep(slip, "earnings", given={"Basic", "Incentive"})
		self.assertNotIn("Referral", left)
		self.assertEqual(self.told, [])

	def test_every_writer_marks_its_row(self):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_slip_based_on_timesheet = 0
		slip._salary_structure_doc = frappe._dict(salary_component=None)
		slip.payment_days = slip.total_working_days = 30
		component = frappe._dict(salary_component="Basic", abbr="B", depends_on_payment_days=0)
		row = slip.update_component_row(component, 100, "earnings")
		self.assertTrue(row._given)
		info = slip.add_statistical_info_row(
			SimpleNamespace(
				salary_component="Employer ESI", abbr="EESI", depends_on_payment_days=0, precision=lambda f: 2
			),
			13,
			"earnings",
		)
		self.assertTrue(info._given)
		for row in slip.earnings:
			row._given = False
		slip.hour_rate, slip.total_working_hours = 50, 10
		slip.add_earning_for_hourly_wages(slip, "Basic", 500)
		self.assertEqual((slip.earnings[0].amount, slip.earnings[0]._given), (500, True))


class TestATableWorkedOutAnew(unittest.TestCase):
	"""Every row of a table is unmarked, written again by what gives it, and what is
	left unmarked goes: with or without a Salary Structure."""

	def worked_out(self, table, structure="S", timesheet=0):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_structure, slip.salary_slip_based_on_timesheet = structure, timesheet
		slip._salary_structure_doc = frappe._dict(earnings=[], deductions=[])
		slip.given(slip.append(table, {"salary_component": "Basic", "amount": 100}))
		done = []
		steps = {
			"set_timesheet_wages": "wages",
			"drop_rows_of_additional_salaries_gone": "gone",
			"add_structure_components": "structure",
			"add_additional_salary_components": "additional",
			"add_employee_benefits": "benefits",
			"apply_state_rules": "state",
			"add_tax_components": "tax",
			"drop_rows_nothing_gives": "sweep",
		}
		patches = [
			patch.object(
				type(slip),
				method,
				side_effect=lambda *a, step=step: done.append((step, slip.get(table)[0]._given)),
			)
			for method, step in steps.items()
		]
		for each in patches:
			each.start()
		try:
			slip.calculate_component_amounts(table)
		finally:
			for each in patches:
				each.stop()
		# no row is marked when the first writer comes
		self.assertEqual({marked for _step, marked in done}, {False})
		return [step for step, _marked in done]

	def test_in_the_deductions_the_state_then_the_tax_then_what_nothing_gave(self):
		# Professional tax is set off against the salary (section 16(iii)): the slab's
		# amount is on the slip before the tax is worked out
		self.assertEqual(
			self.worked_out("deductions"), ["gone", "structure", "additional", "state", "tax", "sweep"]
		)

	def test_the_earnings_are_not_the_states(self):
		self.assertEqual(
			self.worked_out("earnings"), ["gone", "structure", "additional", "benefits", "sweep"]
		)

	def test_timesheet_wages_are_written_before_the_rows_that_may_read_them(self):
		self.assertEqual(
			self.worked_out("earnings", timesheet=1),
			["wages", "gone", "structure", "additional", "benefits", "sweep"],
		)
		self.assertNotIn("wages", self.worked_out("deductions", timesheet=1))

	def test_without_a_salary_structure_nothing_gives_an_earning(self):
		self.assertEqual(self.worked_out("earnings", structure=None), ["sweep"])
		self.assertEqual(self.worked_out("deductions", structure=None), ["state", "sweep"])


class TestTimesheetWages(unittest.TestCase):
	"""The wages of a slip made from timesheets are the hours of its timesheets at the
	hour rate, written again whenever the slip is worked out: an amount typed in
	their place does not stand."""

	def slip(self, hours=(8, 6.5), typed=99999):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_slip_based_on_timesheet, slip.hour_rate, slip.total_working_hours = 1, 100, 3
		slip._salary_structure_doc = frappe._dict(salary_component="Wages")
		for worked in hours:
			slip.append("timesheets", {"time_sheet": "TS", "working_hours": worked})
		if typed is not None:
			slip.append("earnings", {"salary_component": "Wages", "amount": typed})
			slip.earnings[0]._given = False
		return slip

	def test_the_hours_of_the_timesheets_at_the_hour_rate(self):
		slip = self.slip()
		slip.set_timesheet_wages()
		(row,) = slip.earnings
		self.assertEqual((slip.total_working_hours, row.amount, row._given), (14.5, 1450, True))

	def test_a_slip_made_from_one_timesheet_keeps_the_hours_it_was_made_with(self):
		slip = self.slip(hours=())
		slip.set_timesheet_wages()
		self.assertEqual((slip.total_working_hours, slip.earnings[0].amount), (3, 300))

	def test_a_structure_without_a_wages_component_writes_nothing(self):
		slip = self.slip()
		slip._salary_structure_doc = frappe._dict(salary_component=None)
		slip.set_timesheet_wages()
		self.assertEqual((slip.earnings[0].amount, slip.earnings[0]._given), (99999, False))


class TestTheTaxComponents(unittest.TestCase):
	"""The tax is worked out for the tax components the Salary Structure names, or
	else those of the Salary Component master: on every working out. Not for a tax
	row left on the slip: one taken off by hand would leave the pay untaxed, one
	typed there would be taxed a second time."""

	def taxed(self, structure=(), master=("TDS",), on_slip=(), new=False, working_copy=False):
		slip = frappe.new_doc("Salary Slip")
		slip.set("__islocal", 1 if new else 0)
		slip._working_copy = working_copy
		slip.salary_structure, slip.company = "S", "Company"
		slip._salary_structure_doc = frappe._dict(
			deductions=[
				SimpleNamespace(
					salary_component=component, variable_based_on_taxable_salary=flag, formula=None, amount=0
				)
				for component, flag in structure
			]
		)
		for component in on_slip:
			slip.append(
				"deductions",
				{"salary_component": component, "amount": 900, "variable_based_on_taxable_salary": 1},
			)
		worked = []
		with (
			patch.object(type(slip), "get_tax_components", return_value=list(master)) as asked,
			patch.object(
				type(slip),
				"calculate_variable_based_on_taxable_salary",
				side_effect=lambda component: worked.append(component),
			),
			patch.object(type(slip), "handle_additional_salary_tax_component", return_value=False),
			patch.object(frappe, "msgprint") as told,
		):
			slip.add_tax_components()
		self.asked, self.told = asked, told
		return worked

	def test_the_structures_own(self):
		self.assertEqual(self.taxed(structure=(("PF", 0), ("Income Tax", 1))), ["Income Tax"])
		self.asked.assert_not_called()

	def test_the_masters_where_the_structure_names_none(self):
		self.assertEqual(self.taxed(structure=(("PF", 0),), new=True), ["TDS"])
		self.told.assert_called_once()

	def test_the_slips_working_copy_says_nothing_of_it(self):
		# a new, unsaved copy worked out with every save for the months to come
		self.assertEqual(self.taxed(structure=(("PF", 0),), new=True, working_copy=True), ["TDS"])
		self.told.assert_not_called()

	def test_and_on_a_slip_saved_before_too_with_or_without_its_row(self):
		# the row taken off by hand: the pay is taxed all the same
		self.assertEqual(self.taxed(structure=(("PF", 0),)), ["TDS"])
		self.assertEqual(self.taxed(structure=(("PF", 0),), on_slip=("TDS",)), ["TDS"])
		# said only when the slip is made
		self.told.assert_not_called()

	def test_a_tax_row_typed_on_the_slip_is_not_taxed_as_well(self):
		self.assertEqual(self.taxed(structure=(("PF", 0),), on_slip=("TDS", "Surcharge")), ["TDS"])
		self.assertEqual(
			self.taxed(structure=(("Income Tax", 1),), on_slip=("Income Tax", "TDS")), ["Income Tax"]
		)


class TestAFailureOfTheStateRules(unittest.TestCase):
	"""A slab that cannot be read, a master gone wrong: the slip is made all the same,
	without what the rules would have given, and whoever saves it is told."""

	def fail(self, working_copy=False):
		slip = frappe.new_doc("Salary Slip")
		slip.employee, slip._working_copy = "EMP-1", working_copy
		with (
			patch.object(
				state_statutory, "apply_state_statutory_overrides", side_effect=ValueError("no slab")
			),
			patch.object(frappe, "log_error") as logged,
			patch.object(frappe, "msgprint") as told,
		):
			slip.apply_state_rules()
		return logged, told

	def test_it_is_logged_and_told_and_the_slip_is_made(self):
		logged, told = self.fail()
		logged.assert_called_once()
		told.assert_called_once()
		self.assertIn("EMP-1", told.call_args[0][0])
		self.assertIn("Error Log", told.call_args[0][0])

	def test_once_for_the_slip_and_not_again_for_its_working_copy(self):
		logged, told = self.fail(working_copy=True)
		logged.assert_not_called()
		told.assert_not_called()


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

	def test_a_tax_row_goes_like_any_other(self):
		# An Additional Salary that overwrote the tax took over the tax's row. The tax
		# is not found by that row (TestTheTaxComponents): it writes its own again.
		slip = self.taxed(
			{"amount": 5000, "default_amount": 900, "additional_amount": 4100, "additional_salary": "ADS-9"}
		)
		_asked, told = self.save_again(slip, [], table="deductions")
		self.assertEqual([d.salary_component for d in slip.deductions], ["Provident Fund"])
		self.assertIn("TDS", told.call_args[0][0])
		# beside the tax's own row, only the Additional Salary's goes
		slip = self.taxed({"amount": 900}, {"amount": 300, "additional_salary": "ADS-9"})
		self.save_again(slip, [], table="deductions")
		self.assertEqual([(d.salary_component, d.amount) for d in slip.deductions][1:], [("TDS", 900)])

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

	def test_the_employers_hidden_rows_go_too_without_a_word(self):
		# An employer's share given by Additional Salary (the arrear of a Payroll
		# Correction) sits in a hidden table, rebuilt whenever the slip is worked out.
		# Its link is checked like any other: left there, the slip could not be saved.
		slip = frappe.new_doc("Salary Slip")
		slip.currency = "INR"
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		for name in ("ADS-2", "ADS-3"):
			slip.append(
				"employer_provisions",
				{
					"salary_component": "Employer PF",
					"amount": 240,
					"additional_salary": name,
					"statistical_component": 1,
				},
			)
		slip.append(
			"employer_provisions", {"salary_component": "Gratuity", "amount": 481, "statistical_component": 1}
		)
		asked, told = self.drop(slip, ["ADS-2"])
		(call,) = asked_for(asked, "Additional Salary")
		self.assertEqual(sorted(call[1]["filters"]["name"][1]), ["ADS-2", "ADS-3"])
		self.assertEqual(
			[(row.salary_component, row.additional_salary) for row in slip.employer_provisions],
			[("Employer PF", "ADS-2"), ("Gratuity", None)],
		)
		told.assert_not_called()

	def test_every_table_that_can_link_an_additional_salary_is_looked_at(self):
		can_link = {
			df.fieldname
			for df in frappe.get_meta("Salary Slip").get_table_fields()
			if any(
				f.fieldtype == "Link" and f.options == "Additional Salary"
				for f in frappe.get_meta(df.options).fields
			)
		}
		self.assertEqual(can_link, set(slip_module.TABLES_AN_ADDITIONAL_SALARY_WRITES))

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
			messages_so_far(log),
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

	def test_nor_does_a_slip_that_fails_for_any_other_reason_stop_the_cancelling(self):
		# a fault in the slip's own working out is the slip's to put right: the
		# Additional Salary is cancelled all the same, and the fault is in the Error Log
		done = self.cancel(save=TypeError("unsupported operand type(s) for -: 'int' and 'NoneType'"))
		self.assertIsNone(done.raised)
		done.rolled_back.assert_called_once()
		done.logged.assert_called_once()
		self.assertIn("SLIP-1", done.told.call_args[0][0])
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


class TestWhatWasPaidBeforeDoesNotDependOnWhoSaves(unittest.TestCase):
	"""The year and the month to date add up the employee's submitted slips. Whoever
	saves the slip, or whatever saves it for them (an Additional Salary cancelled by
	someone who may not read salary slips), the figures are the same."""

	def slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.name, slip.employee, slip.company = "SLIP-9", "EMP-1", "A Company"
		slip.start_date, slip.end_date = "2026-10-01", "2026-10-31"
		slip.net_pay, slip.gross_pay = 900, 1000
		return slip

	def test_the_year_to_date(self):
		slip = self.slip()
		with (
			listing("Salary Slip", [frappe._dict(net_sum=8100, gross_sum=9000)]) as asked,
			patch.object(frappe, "get_list", side_effect=frappe.PermissionError("Salary Slip")),
			patch.object(type(slip), "get_year_to_date_period", return_value=("2026-01-01", "2026-12-31")),
		):
			slip.compute_year_to_date()
		self.assertEqual((slip.year_to_date, slip.gross_year_to_date), (9000, 10000))
		(call,) = asked_for(asked, "Salary Slip")
		self.assertEqual(call[1]["filters"]["employee"], "EMP-1")
		self.assertEqual(call[1]["filters"]["docstatus"], 1)

	def test_the_month_to_date(self):
		slip = self.slip()
		with (
			listing("Salary Slip", [frappe._dict(sum=450)]),
			patch.object(frappe, "get_list", side_effect=frappe.PermissionError("Salary Slip")),
		):
			slip.compute_month_to_date()
		self.assertEqual(slip.month_to_date, 1350)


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


class TestTheTotalsOfTheForm(unittest.TestCase):
	"""The form asks for the totals again when the exchange rate or a timesheet
	changes. A row shown for information (the employer's welfare fund share, an
	information deduction) is no part of the pay there either."""

	def slip(self, timesheet=0):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_slip_based_on_timesheet, slip.exchange_rate = timesheet, 1
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		slip.append(
			"earnings",
			{"salary_component": "Employer Welfare Fund", "amount": 25, "do_not_include_in_total": 1},
		)
		slip.append("deductions", {"salary_component": "Provident Fund", "amount": 12})
		slip.append(
			"deductions", {"salary_component": "Shown Only", "amount": 7, "do_not_include_in_total": 1}
		)
		return slip

	def test_they_are_left_out_of_gross_and_deductions(self):
		slip = self.slip()
		slip.set_totals()
		self.assertEqual((slip.gross_pay, slip.total_deduction, slip.net_pay), (100, 12, 88))

	def test_and_out_of_the_gross_of_a_timesheet_slip(self):
		slip = self.slip(timesheet=1)
		slip.hour_rate, slip.total_working_hours, slip.total_deduction = 50, 10, 12
		found = frappe.db.get_value

		def wages_component(doctype, *args, **kwargs):
			# whatever else is looked up is the framework's own (a cold cache loads meta)
			return "Basic" if doctype == "Salary Structure" else found(doctype, *args, **kwargs)

		with patch.object(frappe.db, "get_value", side_effect=wages_component):
			slip.set_totals()
		# the wages row is the hours at the rate
		self.assertEqual((slip.earnings[0].amount, slip.gross_pay, slip.net_pay), (500, 500, 488))


class TestASlipWithoutRows(unittest.TestCase):
	"""A slip without a row is loaded from the Salary Structure as for the first time,
	with the unpaid days of the leave records. A stored slip may be without a row
	because nothing is payable (unpaid leave typed for every day): loaded anew, it
	would lose those days and pay in full at its next save, or as it is submitted."""

	def slip(self, new, rows=0, structure="Structure"):
		slip = frappe.new_doc("Salary Slip")
		slip.salary_structure = structure
		if not new:
			slip.set("__islocal", False)
		for _n in range(rows):
			slip.append("deductions", {"salary_component": "Welfare Fund", "amount": 10})
		return slip

	def test_a_new_one_is_loaded_for_the_first_time(self):
		self.assertTrue(self.slip(new=True).is_to_be_loaded())

	def test_a_stored_one_keeps_what_was_typed_on_it(self):
		self.assertFalse(self.slip(new=False).is_to_be_loaded())

	def test_one_stored_without_a_structure_has_never_been_worked_out(self):
		self.assertTrue(self.slip(new=False, structure=None).is_to_be_loaded())

	def test_one_with_rows_is_worked_out_as_it_is(self):
		for new in (True, False):
			self.assertFalse(self.slip(new=new, rows=1).is_to_be_loaded())

	def test_validate_takes_the_days_typed_on_a_stored_slip_without_rows(self):
		slip = self.slip(new=False)
		slip.leave_without_pay = 31
		calls = []
		stop = RuntimeError("far enough")

		def days(lwp=None, **kwargs):
			calls.append(("days", lwp))

		with (
			patch.object(type(slip), "check_salary_withholding"),
			patch.object(type(slip), "get_status", return_value="Draft"),
			patch.object(slip_module, "validate_active_employee"),
			patch.object(type(slip), "validate_dates"),
			patch.object(type(slip), "check_existing"),
			patch.object(type(slip), "get_date_details"),
			patch.object(
				type(slip),
				"load_from_structure",
				side_effect=lambda lwp=None: calls.append(("loaded", lwp)),
			),
			patch.object(type(slip), "get_working_days_details", side_effect=days),
			patch.object(type(slip), "set_salary_structure_assignment", side_effect=stop),
		):
			with self.assertRaises(RuntimeError):
				slip.validate()
			self.assertEqual(calls, [("days", 31)])
			# a new one is loaded: with the days typed on it, if any
			for typed in (None, 31):
				calls.clear()
				new = self.slip(new=True)
				new.leave_without_pay = typed
				with self.assertRaises(RuntimeError):
					new.validate()
				self.assertEqual(calls, [("loaded", typed)])

	def first_load(self, load):
		slip = self.slip(new=True)
		slip.employee = "EMP-1"
		with (
			patch.object(type(slip), "validate_dates"),
			patch.object(type(slip), "check_sal_struct", return_value=None),
			patch.object(slip_module, "process_loan_interest_accrual_and_demand"),
			patch.object(type(slip), "get_working_days_details") as days,
		):
			load(slip)
		return days

	def test_the_first_load_of_a_save_takes_the_days_typed_on_the_slip(self):
		# a new slip made by hand, unpaid leave typed for every day: no row is left on the
		# form, and saved it would be loaded with the days of the leave records and paid in full
		kept = []
		days = self.first_load(lambda slip: (slip.load_from_structure(lwp=31), kept.append(slip._lwp_typed)))
		days.assert_called_once_with(lwp=31)
		self.assertEqual(kept, [31])

	def test_and_so_does_the_structure_as_it_is_pulled(self):
		# the Salary Structure works the days out once more when it is put on the slip
		for typed in (31, None):
			slip = self.slip(new=True)
			slip.employee = "EMP-1"
			if typed:
				slip._lwp_typed = typed
			with (
				patch.object(type(slip), "pull_emp_details"),
				patch.object(type(slip), "calculate_net_pay"),
				patch.object(type(slip), "get_working_days_details") as days,
			):
				slip.process_salary_structure()
			self.assertEqual(days.call_args[1]["lwp"], typed)

	def test_the_forms_own_load_takes_the_days_of_the_leave_records(self):
		# asked for when the employee or the dates change: what was typed was for another slip
		kept = []
		days = self.first_load(
			lambda slip: (slip.get_emp_and_working_day_details(), kept.append(slip._lwp_typed))
		)
		days.assert_called_once_with(lwp=None)
		self.assertEqual(kept, [None])


class TestTheMessageLogIsLeftInPlace(unittest.TestCase):
	"""A test that swaps the request's messages puts them back: a throw said after it
	needs the log."""

	def test_it_is_the_same_list_after(self):
		kept = frappe.local.message_log
		with messages_so_far(["said before"]) as log:
			self.assertIs(frappe.local.message_log, log)
		self.assertIs(frappe.local.message_log, kept)

	def test_and_after_a_failure(self):
		kept = frappe.local.message_log
		with self.assertRaises(RuntimeError), messages_so_far([]):
			raise RuntimeError("the save failed")
		self.assertIs(frappe.local.message_log, kept)


class TestWhereTheMappedComponentsGo(unittest.TestCase):
	"""The state's rules write professional tax and the employee's welfare fund share
	among a slip's deductions, and the employer's share among its earnings, where it
	is booked as the employer's cost. A mapping that names a component of the other
	kind is refused: its row would be on the slip and wrong, or missing, in the books."""

	KINDS = {"Professional Tax": "Deduction", "Welfare Fund": "Deduction", "Employer Welfare Fund": "Earning"}

	def validate(self, kinds=KINDS, **components):
		doc = frappe.new_doc("Statutory Component Mapping")
		doc.company = "Company"
		doc.update(components)
		found = frappe.db.get_value

		def kind_of(doctype, name, *args, **kwargs):
			# whatever else is looked up is the framework's own
			if doctype == "Salary Component":
				return kinds[name]
			return found(doctype, name, *args, **kwargs)

		with patch.object(frappe.db, "get_value", side_effect=kind_of), patch.object(frappe, "msgprint"):
			doc.validate()

	def test_each_of_its_kind_is_taken(self):
		self.validate(
			pt_component="Professional Tax",
			lwf_employee_component="Welfare Fund",
			lwf_employer_component="Employer Welfare Fund",
		)
		# none named: nothing to check
		self.validate()

	def test_an_employers_share_that_is_a_deduction_is_refused(self):
		# it would get a liability for its account and no payable: the share is not booked
		with self.assertRaises(frappe.ValidationError) as refused:
			self.validate(lwf_employer_component="Welfare Fund")
		self.assertIn("Earning", str(refused.exception))

	def test_a_deduction_that_is_an_earning_is_refused(self):
		for field in ("pt_component", "lwf_employee_component"):
			with self.assertRaises(frappe.ValidationError) as refused:
				self.validate(**{field: "Employer Welfare Fund"})
			self.assertIn("Deduction", str(refused.exception))


class TestAnAccountThatCannotBeMade(unittest.TestCase):
	"""The accounts of a Salary Component are made under the groups of the standard
	chart. A chart without them gets none, and an employer's share without accounts
	is not booked: said once in the Error Log, for whoever sets up the accounts."""

	def ensure(self, group_found=None):
		from indian_hrms_compliance.payroll import salary_component_accounts as accounts

		def value(doctype, filters, field=None, *a, **k):
			return group_found if doctype == "Account" else None

		frappe.flags.pop("payroll_account_groups_missing", None)
		with (
			patch.object(frappe, "get_cached_value", return_value="C"),
			patch.object(frappe.db, "exists", return_value=False),
			patch.object(frappe.db, "get_value", side_effect=value),
			patch.object(frappe, "log_error") as logged,
		):
			made = [
				accounts._ensure_account("Company", name, "Current Liabilities", "Liability")
				for name in ("PF Payable", "ESI Payable")
			]
		frappe.flags.pop("payroll_account_groups_missing", None)
		return made, logged

	def test_no_group_of_that_name_is_said_once(self):
		made, logged = self.ensure()
		self.assertEqual(made, [None, None])
		logged.assert_called_once()
		self.assertIn("Current Liabilities", logged.call_args[1]["title"] + logged.call_args[1]["message"])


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
