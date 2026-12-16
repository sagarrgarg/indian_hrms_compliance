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

	def run_pass(self, verdicts, dropped=(False,), table="earnings", state_writes=()):
		# a verdict is (component, what the row gave) or (component, what the row gave, its condition)
		verdicts = [(*verdict, None)[:3] for verdict in verdicts]
		slip = frappe.new_doc("Salary Slip")
		slip._salary_structure_doc = frappe._dict(
			{
				table: [
					SimpleNamespace(salary_component=component, condition=condition)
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

	def test_a_row_judged_on_the_slips_own_total_stays_as_it_was(self):
		# the total is the one of the save before: the row would come and go with every save
		for table, condition in (
			("deductions", "net_pay > 10000"),
			("deductions", "base_rounded_total < 5 or total_deduction > 3"),
			("earnings", "gross_pay < 15000"),
			("earnings", "net_pay > 10000"),
		):
			drop, _ = self.run_pass([("Welfare Club", False, condition)], table=table)
			self.assertEqual(drop.call_args[0], (table, set()), condition)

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

	def save_again(self, slip, applies):
		with (
			patch.object(slip_module, "get_additional_salaries", return_value=applies) as asked,
			patch.object(frappe, "msgprint") as told,
			patch.object(type(slip), "is_new", return_value=False),
			patch.object(type(slip), "add_comment") as noted,
		):
			slip.drop_rows_of_additional_salaries_gone("earnings")
		return asked, told, noted

	def test_its_row_goes_and_the_slip_says_so(self):
		slip = self.slip()
		_asked, told, noted = self.save_again(slip, [frappe._dict(name="ADS-2")])
		self.assertEqual([row.salary_component for row in slip.earnings], ["Basic", "Referral"])
		self.assertIn("Incentive", told.call_args[0][0])
		kind, text = noted.call_args[0]
		self.assertEqual(kind, "Info")
		self.assertIn("Incentive", text)
		self.assertIn("40", text)
		self.assertNotIn("Referral", text)

	def test_all_still_apply_nothing_changes(self):
		slip = self.slip()
		_asked, told, noted = self.save_again(slip, [frappe._dict(name="ADS-1"), frappe._dict(name="ADS-2")])
		self.assertEqual(len(slip.earnings), 3)
		told.assert_not_called()
		noted.assert_not_called()

	def test_a_slip_without_such_rows_asks_nothing(self):
		slip = frappe.new_doc("Salary Slip")
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		asked, _told, _noted = self.save_again(slip, [])
		asked.assert_not_called()


class TestACancelledAdditionalSalaryOnADraft(unittest.TestCase):
	"""A cancelled document cannot be linked, and a slip's links are checked before it
	works itself out: a draft that still carried a cancelled Additional Salary could
	not be saved or submitted. The row goes when the Additional Salary is cancelled."""

	def cancel(self, save=None, on_drafts=True):
		slip = frappe.new_doc("Salary Slip")
		slip.name, slip.currency = "SLIP-1", "INR"
		slip.append("earnings", {"salary_component": "Basic", "amount": 100})
		slip.append("earnings", {"salary_component": "Incentive", "amount": 40, "additional_salary": "ADS-1"})
		slip.append("earnings", {"salary_component": "Referral", "amount": 25, "additional_salary": "ADS-2"})
		extra = frappe.new_doc("Additional Salary")
		extra.name = "ADS-1"
		row = frappe._dict(
			name="row-2", parent="SLIP-1", parentfield="earnings", salary_component="Incentive", amount=40
		)
		with (
			patch.object(frappe, "get_all", return_value=[row] if on_drafts else []),
			patch.object(frappe.db, "get_value", return_value=0),
			patch.object(frappe, "get_doc", return_value=slip) as opened,
			patch.object(frappe.db, "savepoint"),
			patch.object(frappe.db, "rollback") as rolled_back,
			patch.object(frappe.db, "delete") as deleted,
			patch.object(frappe, "msgprint") as told,
			patch.object(type(slip), "save", side_effect=save) as saved,
			patch.object(type(slip), "add_comment") as noted,
		):
			extra.take_off_draft_salary_slips()
		return frappe._dict(
			slip=slip,
			opened=opened,
			saved=saved,
			noted=noted,
			deleted=deleted,
			rolled_back=rolled_back,
			told=told,
		)

	def test_its_row_goes_and_the_slip_is_worked_out_again(self):
		done = self.cancel()
		self.assertEqual([row.salary_component for row in done.slip.earnings], ["Basic", "Referral"])
		done.saved.assert_called_once()
		done.deleted.assert_not_called()
		kind, text = done.noted.call_args[0]
		self.assertEqual(kind, "Info")
		for part in ("ADS-1", "Incentive", "40"):
			self.assertIn(part, text)

	def test_a_slip_that_cannot_be_worked_out_loses_the_row_all_the_same(self):
		done = self.cancel(save=frappe.ValidationError("no payroll period"))
		done.rolled_back.assert_called_once()
		self.assertEqual(done.deleted.call_args[0], ("Salary Detail", {"name": ("in", ["row-2"])}))
		self.assertIn("SLIP-1", done.told.call_args[0][0])
		done.noted.assert_called_once()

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
