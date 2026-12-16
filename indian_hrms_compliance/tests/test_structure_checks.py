# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The statutory checks on salary structures, assignments and salary slips: how hard
they are enforced, and when a lower Basic on a slip is a new assignment's doing.

HR Settings holds one level for all of them. HARD refuses the save, WARN shows the
issue and saves, OFF lets it through unsaid. A site that could only choose between
refusing and saying nothing switches the checks off to get one case through.
"""

import unittest
from contextlib import contextmanager
from datetime import date
from unittest.mock import patch

import frappe

from indian_hrms_compliance.overrides import salary_structure_validator as checks

LOWER_BASIC = ("HARD", "BASIC_REDUCED_AFTER_PF", "Basic went down")
NO_PAN = ("WARN", "EMP_PAN_MISSING", "No PAN")


def setting(level):
	def read(fieldname, default=None):
		return level if fieldname == "wage_code_enforcement" else default

	return read


@contextmanager
def enforced(level):
	"""The checks at one level; gives what was shown and what was put on record."""
	shown, logged = [], []
	with (
		patch.object(checks, "_hr_setting", setting(level)),
		patch.object(checks, "record_issue", lambda *row: logged.append(row)),
		patch.object(frappe, "msgprint", lambda message, **how: shown.append((message, how))),
	):
		yield shown, logged


class TestHowHardTheChecksAre(unittest.TestCase):
	def test_hard_refuses_the_save(self):
		with enforced("HARD") as (shown, logged):
			with self.assertRaises(frappe.ValidationError) as refused:
				checks._dispatch_issues_with_target("Structure A", [LOWER_BASIC])
		self.assertIn("BASIC_REDUCED_AFTER_PF", str(refused.exception))
		self.assertEqual(logged, [("Structure A", *LOWER_BASIC)])

	def test_warn_shows_the_issue_and_saves(self):
		with enforced("WARN") as (shown, logged):
			checks._dispatch_issues_with_target("Structure A", [LOWER_BASIC])
		self.assertEqual(len(shown), 1)
		message, how = shown[0]
		self.assertIn("[BASIC_REDUCED_AFTER_PF] Basic went down", message)
		self.assertIn("HR Settings", message)
		self.assertEqual(how["indicator"], "orange")
		# a box to close, not a note that fades: this would have refused the save
		self.assertFalse(how.get("alert"))
		self.assertEqual(logged, [("Structure A", *LOWER_BASIC)])

	def test_off_lets_it_through_unsaid_and_on_record(self):
		with enforced("OFF") as (shown, logged):
			checks._dispatch_issues_with_target("Structure A", [LOWER_BASIC])
		self.assertEqual(shown, [])
		self.assertEqual(logged, [("Structure A", *LOWER_BASIC)])

	def test_a_level_nobody_defined_is_hard(self):
		for level in ("LOUD", "", None):
			with self.subTest(level=level), enforced(level):
				with self.assertRaises(frappe.ValidationError):
					checks._dispatch_issues_with_target("Structure A", [LOWER_BASIC])

	def test_the_level_is_read_in_any_case(self):
		with enforced("warn") as (shown, _logged):
			checks._dispatch_issues_with_target("Structure A", [LOWER_BASIC])
		self.assertEqual(len(shown), 1)

	def test_a_warning_is_a_note_at_every_level(self):
		for level in ("HARD", "WARN", "OFF"):
			with self.subTest(level=level), enforced(level) as (shown, logged):
				checks._dispatch_issues_with_target("Structure A", [NO_PAN])
				self.assertEqual([how.get("alert") for _message, how in shown], [True])
				self.assertEqual(logged, [("Structure A", *NO_PAN)])

	def test_hard_refuses_before_any_warning_is_shown(self):
		with enforced("HARD") as (shown, logged):
			with self.assertRaises(frappe.ValidationError):
				checks._dispatch_issues_with_target("Structure A", [NO_PAN, LOWER_BASIC])
		self.assertEqual(shown, [])
		self.assertEqual(len(logged), 2)

	def test_nothing_found_does_nothing(self):
		with enforced("HARD") as (shown, logged):
			checks._dispatch_issues_with_target("Structure A", [])
		self.assertEqual((shown, logged), ([], []))


class TestTheFiftyPercentRule(unittest.TestCase):
	"""Basic + DA under half of the earnings: the one check whose own severity is the level."""

	def severity(self, level):
		with (
			patch.object(checks, "_hr_setting", setting(level)),
			patch.object(checks, "get_mapping_for_company", lambda company: None),
			patch.object(checks, "_earnings_total_monthly", lambda doc: 30000),
			patch.object(checks, "_basic_plus_da", lambda doc, mapping=None: 9000),
		):
			issue = checks.check_wage_code_50_rule(frappe._dict(company="Acme"))
		return issue and issue[0]

	def test_it_takes_the_level(self):
		self.assertEqual(self.severity("HARD"), "HARD")
		self.assertEqual(self.severity("WARN"), "WARN")

	def test_off_skips_it(self):
		self.assertIsNone(self.severity("OFF"))

	def test_a_level_nobody_defined_is_hard(self):
		self.assertEqual(self.severity("LOUD"), "HARD")


class TestALowerBasicOnASlip(unittest.TestCase):
	"""The slip is the backstop for a Basic that fell without a new assignment: a formula
	that reads the UAN, a structure worked out again. A new assignment is judged when it
	is saved, and the slips that follow it are not judged a second time."""

	def slip(self, **changes):
		slip = frappe._dict(
			name="SLIP-NOV",
			docstatus=0,
			employee="EMP-1",
			company="Acme",
			salary_structure="Structure B",
			start_date=date(2026, 11, 1),
			end_date=date(2026, 11, 30),
		)
		slip.update(changes)
		return slip

	def judge(self, slip, assignments, now=15000, before=20000, gives=15000):
		"""The issues the slip raises, and how the assignment was looked up. `gives` is the
		Basic the assignment works out to."""
		raised, asked = [], []

		def get_all(doctype, **how):
			asked.append((doctype, how))
			return assignments

		def get_value(doctype, name, fieldname, *args, **kwargs):
			self.assertEqual((doctype, name, fieldname), ("Salary Slip", "SLIP-OCT", "start_date"))
			return date(2026, 10, 1)

		with (
			patch.object(
				checks, "_last_pf_wage", lambda *args: (before, "SLIP-OCT") if before else (None, None)
			),
			patch.object(checks, "_slip_pf_wage", lambda doc, mapping=None: now),
			patch.object(checks, "_assigned_pf_wage", lambda doc, assignment: gives),
			patch.object(checks, "get_mapping_for_company", lambda company: None),
			patch.object(
				checks, "_dispatch_issues_with_target", lambda target, issues: raised.extend(issues)
			),
			patch.object(frappe, "get_all", get_all),
			patch.object(frappe.db, "get_value", get_value),
		):
			checks.validate_salary_slip_basic_floor(slip)
		return raised, asked

	def assignment(self, from_date):
		return [frappe._dict(name="SSA-1", from_date=from_date, salary_structure="Structure B", base=30000)]

	def test_a_slip_paying_less_than_its_new_assignment_gives_is_an_issue(self):
		# the assignment kept the Basic; it fell for another reason, after it
		raised, _asked = self.judge(self.slip(), self.assignment(date(2026, 11, 1)), gives=20000)
		self.assertEqual([code for _severity, code, _message in raised], ["BASIC_REDUCED_AFTER_PF"])

	def test_the_assignment_answers_only_down_to_what_it_gives(self):
		for gives, issues in ((15000.6, 0), (15001, 0), (15001.5, 1), (17000, 1), (14000, 0)):
			with self.subTest(gives=gives):
				raised, _asked = self.judge(self.slip(), self.assignment(date(2026, 11, 1)), gives=gives)
				self.assertEqual(len(raised), issues)

	def test_an_assignment_that_cannot_be_worked_out_answers_for_nothing(self):
		raised, _asked = self.judge(self.slip(), self.assignment(date(2026, 11, 1)), gives=0)
		self.assertEqual(len(raised), 1)

	def test_an_assignment_dated_back_is_not_worked_out(self):
		with patch.object(checks, "_assigned_pf_wage", side_effect=AssertionError("worked out")):
			self.assertFalse(
				self.after(self.assignment(date(2026, 10, 1)))
				or self.after(self.assignment(date(2026, 9, 1)))
			)

	def after(self, assignments):
		with (
			patch.object(frappe, "get_all", lambda doctype, **how: assignments),
			patch.object(frappe.db, "get_value", lambda *args, **kwargs: date(2026, 10, 1)),
		):
			return checks._assigned_after(self.slip(), "SLIP-OCT", 15000)

	def gives(self, uan, base=30000, rows=None):
		"""What an assignment on a structure whose Basic reads the UAN works out to."""
		rows = rows or [
			frappe._dict(
				salary_component="Basic",
				amount_based_on_formula=1,
				formula="20000 if uan_number else 15000",
			),
			frappe._dict(salary_component="Basic", amount=900, statistical_component=1),
			frappe._dict(salary_component="House Rent Allowance", amount=5000),
		]
		asked = []

		def get_value(doctype, name, fieldname, *args, **kwargs):
			asked.append((doctype, name, fieldname))
			return uan

		with (
			patch.object(frappe.db, "get_value", get_value),
			patch.object(checks, "get_mapping_for_company", lambda company: None),
			patch.object(
				frappe,
				"get_cached_doc",
				lambda doctype, name: frappe._dict(earnings=rows, asked=(doctype, name)),
			),
		):
			wage = checks._assigned_pf_wage(
				self.slip(), frappe._dict(salary_structure="Structure B", base=base)
			)
		self.assertEqual(asked, [("Employee", "EMP-1", "uan_number")])
		return wage

	def test_the_assignment_is_worked_out_for_a_pf_member(self):
		# someone PF was deducted from: a UAN taken off since does not lower what the assignment gives
		self.assertEqual(self.gives(None), 20000)
		self.assertEqual(self.gives(""), 20000)
		self.assertEqual(self.gives("100200300400"), 20000)

	def test_the_assignment_is_worked_out_on_its_own_base(self):
		half = [frappe._dict(salary_component="Basic", amount_based_on_formula=1, formula="base * 0.5")]
		self.assertEqual(self.gives("100200300400", base=30000, rows=half), 15000)
		self.assertEqual(self.gives("100200300400", base=44000, rows=half), 22000)

	def test_the_same_assignment_as_last_month_is_an_issue(self):
		raised, _asked = self.judge(self.slip(), self.assignment(date(2026, 9, 1)))
		self.assertEqual([(severity, code) for severity, code, _message in raised], [LOWER_BASIC[:2]])
		self.assertIn("15000.00", raised[0][2])
		self.assertIn("20000.00", raised[0][2])
		self.assertIn("SLIP-OCT", raised[0][2])

	def test_an_assignment_that_began_after_that_slip_was_judged_when_it_was_saved(self):
		# the month after, or part way through the month that slip paid on the old assignment
		for began in (date(2026, 11, 1), date(2026, 10, 15), date(2026, 10, 2)):
			with self.subTest(began=began):
				raised, _asked = self.judge(self.slip(), self.assignment(began))
				self.assertEqual(raised, [])

	def test_one_dated_back_to_that_slips_start_or_before_is_not_new(self):
		# it claims months already paid on the higher wage
		for began in (date(2026, 10, 1), date(2026, 9, 1), date(2026, 1, 1)):
			with self.subTest(began=began):
				raised, _asked = self.judge(self.slip(), self.assignment(began))
				self.assertEqual(len(raised), 1)

	def test_a_slip_on_no_assignment_is_an_issue(self):
		raised, _asked = self.judge(self.slip(), [])
		self.assertEqual(len(raised), 1)

	def test_the_assignment_is_found_as_the_slip_finds_it(self):
		_raised, asked = self.judge(self.slip(), self.assignment(date(2026, 11, 1)))
		self.assertEqual(len(asked), 1)
		doctype, how = asked[0]
		self.assertEqual(doctype, "Salary Structure Assignment")
		self.assertEqual(
			how["filters"],
			{"employee": "EMP-1", "docstatus": 1, "from_date": ("<=", date(2026, 11, 30))},
		)
		self.assertEqual(how["order_by"], "from_date desc")
		self.assertEqual(how["limit"], 1)

	def test_a_slip_without_an_end_is_read_by_its_start(self):
		_raised, asked = self.judge(self.slip(end_date=None), self.assignment(date(2026, 11, 1)))
		self.assertEqual(asked[0][1]["filters"]["from_date"], ("<=", date(2026, 11, 1)))

	def test_a_basic_that_did_not_fall_asks_nothing(self):
		for now in (20000, 19999.6, 24000):
			with self.subTest(now=now):
				raised, asked = self.judge(self.slip(), self.assignment(date(2026, 9, 1)), now=now)
				self.assertEqual((raised, asked), ([], []))

	def test_nobody_paid_pf_before_asks_nothing(self):
		raised, asked = self.judge(self.slip(), self.assignment(date(2026, 9, 1)), before=None)
		self.assertEqual((raised, asked), ([], []))

	def test_a_slip_without_basic_asks_nothing(self):
		raised, asked = self.judge(self.slip(), self.assignment(date(2026, 9, 1)), now=None)
		self.assertEqual((raised, asked), ([], []))

	def test_a_cancelled_slip_is_left_alone(self):
		raised, asked = self.judge(self.slip(docstatus=2), self.assignment(date(2026, 9, 1)))
		self.assertEqual((raised, asked), ([], []))

	def test_the_issue_is_filed_under_the_slips_structure(self):
		filed = []
		with (
			patch.object(checks, "_last_pf_wage", lambda *args: (20000, "SLIP-OCT")),
			patch.object(checks, "_slip_pf_wage", lambda doc, mapping=None: 15000),
			patch.object(checks, "get_mapping_for_company", lambda company: None),
			patch.object(checks, "_dispatch_issues_with_target", lambda target, issues: filed.append(target)),
			patch.object(frappe, "get_all", lambda doctype, **how: []),
		):
			checks.validate_salary_slip_basic_floor(self.slip())
		self.assertEqual(filed, ["Structure B"])
