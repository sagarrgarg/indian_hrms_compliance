# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Rules behind the ESI return and supplementary returns.

ESI contributions are 0.75% and 3.25% of the wages, each rounded to the next
higher rupee (Central Rules 2026, rule 19); contribution periods run April to
September and October to March (ESI Regulations 2026, reg. 5). No employee's
share is taken on an average daily wage up to 176 (S.O. 6338(E) of 20 November
2026), and no employer's share is payable for a person with disability for three
years from the start of the contribution period (rule 19(2)).
"""

import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from indian_hrms_compliance.overrides import esi_generator
from indian_hrms_compliance.overrides.esi_generator import _esi_contribution_period, esi_wages, round_up
from indian_hrms_compliance.overrides.statutory_dues import less_filed


class TestEsiRules(unittest.TestCase):
	def test_contribution_is_rounded_to_the_next_rupee(self):
		self.assertEqual(round_up(21000 * 0.0075), 158)  # 157.50
		self.assertEqual(round_up(21000 * 0.0325), 683)  # 682.50
		self.assertEqual(round_up(12000 * 0.0075), 90)  # exact: stays
		self.assertEqual(round_up(8001 * 0.0075), 61)  # 60.0075
		self.assertEqual(round_up(0), 0)

	def test_float_noise_does_not_add_a_rupee(self):
		# 16,000 x 0.0325 is 520 exactly; binary floats can land a hair above
		self.assertEqual(round_up(16000 * 0.0325), 520)
		self.assertEqual(round_up(520.0000001), 520)

	def test_contribution_periods(self):
		self.assertEqual(_esi_contribution_period("2026-04-01")[1:], (date(2026, 4, 1), date(2026, 9, 30)))
		self.assertEqual(_esi_contribution_period("2026-09-30")[1:], (date(2026, 4, 1), date(2026, 9, 30)))
		self.assertEqual(_esi_contribution_period("2026-10-01")[1:], (date(2026, 10, 1), date(2027, 3, 31)))
		self.assertEqual(_esi_contribution_period("2027-02-15")[1:], (date(2026, 10, 1), date(2027, 3, 31)))

	def test_wages_are_the_base_the_deduction_was_worked_on(self):
		figures = {"basic_da": 12000, "gross": 24000}
		self.assertEqual(esi_wages(90, figures, 0.0075), (12000, True))  # on Basic + DA
		self.assertEqual(esi_wages(180, figures, 0.0075), (24000, True))  # on the gross
		# on neither: the deduction divided by the rate, and flagged
		self.assertEqual(esi_wages(120, figures, 0.0075), (16000, False))

	def test_wages_allow_a_rupee_of_rounding(self):
		# two slips in a month, each rounded up on its own: 61 + 61 on 16,002
		self.assertEqual(esi_wages(122, {"basic_da": 16002, "gross": 30000}, 0.0075), (16002, True))


class TestEsiSharesNotDue(unittest.TestCase):
	MAPPING = {
		"basic_component": "Basic",
		"da_component": "DA",
		"esi_employee_component": "ESI",
		"esi_employer_component": "ESI Employer",
	}

	def slip(self, basic, paid=None, employee="EMP-1"):
		row = frappe._dict(
			salary_component="Basic", amount=basic if paid is None else paid, default_amount=basic
		)
		return SimpleNamespace(
			company="_Test Company",
			employee=employee,
			start_date="2026-12-01",
			earnings=[row],
			deductions=[],
			payment_days=30,
			get=lambda key, default=None: {
				"start_date": "2026-12-01",
				"employee": employee,
				"employer_provisions": [],
			}.get(key, default),
		)

	def not_due(self, slip, component, joined=None, disabled=False):
		with (
			patch.object(esi_generator, "get_mapping_for_company", return_value=self.MAPPING),
			patch.object(esi_generator, "_with_disability", return_value=disabled),
			patch.object(frappe.db, "get_value", return_value=joined),
		):
			return esi_generator.share_not_due(slip, component)

	def test_the_exempt_amount_is_a_daily_wage_of_176_on_26_days(self):
		self.assertTrue(esi_generator.employee_share_exempt(4576))
		self.assertTrue(esi_generator.employee_share_exempt(3000))
		self.assertFalse(esi_generator.employee_share_exempt(4577))
		# wages not known: nothing to judge by
		self.assertFalse(esi_generator.employee_share_exempt(0))

	def test_no_employee_share_on_exempt_wages_and_the_employer_still_pays(self):
		self.assertTrue(self.not_due(self.slip(4500), "ESI"))
		self.assertFalse(self.not_due(self.slip(4500), "ESI Employer"))
		self.assertFalse(self.not_due(self.slip(12000), "ESI"))

	def test_the_exempt_amount_is_judged_on_the_monthly_rate_not_on_a_short_month(self):
		# 12,000 a month, eleven days paid: 4,400 this month, and no exemption
		self.assertFalse(self.not_due(self.slip(12000, paid=4400), "ESI"))

	def test_no_employer_share_for_three_years_from_the_period_the_person_joined_in(self):
		with (
			patch.object(esi_generator, "_with_disability", return_value=True),
			patch.object(frappe.db, "get_value", return_value=date(2026, 6, 15)),
		):
			self.assertEqual(esi_generator.employer_share_relieved_until("EMP-1"), date(2029, 4, 1))
		with (
			patch.object(esi_generator, "_with_disability", return_value=True),
			patch.object(frappe.db, "get_value", return_value=date(2026, 1, 20)),
		):
			self.assertEqual(esi_generator.employer_share_relieved_until("EMP-1"), date(2028, 10, 1))
		with patch.object(esi_generator, "_with_disability", return_value=False):
			self.assertIsNone(esi_generator.employer_share_relieved_until("EMP-1"))

	def test_the_relief_is_the_employers_alone_and_ends_with_the_three_years(self):
		joined = date(2026, 6, 15)
		self.assertTrue(self.not_due(self.slip(12000), "ESI Employer", joined, disabled=True))
		self.assertFalse(self.not_due(self.slip(12000), "ESI", joined, disabled=True))
		self.assertFalse(self.not_due(self.slip(12000), "ESI Employer", joined, disabled=False))
		# joined in the period that began on 1 October 2023: the relief ended in 2026
		self.assertFalse(self.not_due(self.slip(12000), "ESI Employer", date(2023, 11, 1), disabled=True))

	def covered(self, slip, component, disabled, earlier=()):
		slip._esi_stays_covered = None
		with (
			patch.object(esi_generator, "get_mapping_for_company", return_value=self.MAPPING),
			patch.object(esi_generator, "covered_earlier_in_period", return_value=set(earlier)),
			patch.object(esi_generator, "_with_disability", return_value=disabled),
			patch.object(esi_generator, "_hr_setting", return_value=25000),
		):
			return esi_generator.stays_covered(slip, component)

	def test_a_person_with_disability_is_covered_up_to_the_higher_ceiling(self):
		# the structure's condition, written for everyone, stops at 21,000
		self.assertTrue(self.covered(self.slip(23000), "ESI", disabled=True))
		self.assertTrue(self.covered(self.slip(25000), "ESI Employer", disabled=True))
		self.assertFalse(self.covered(self.slip(25001), "ESI", disabled=True))
		self.assertFalse(self.covered(self.slip(23000), "ESI", disabled=False))
		self.assertFalse(self.covered(self.slip(23000), "Provident Fund", disabled=True))
		# covered earlier in the period: whatever the wages are now
		self.assertTrue(self.covered(self.slip(40000), "ESI", disabled=False, earlier={"EMP-1"}))

	def test_other_components_are_left_alone(self):
		self.assertFalse(self.not_due(self.slip(4500), "Provident Fund", date(2026, 6, 15), disabled=True))


class TestSupplementaryRows(unittest.TestCase):
	FIELDS = ("wages", "contribution")

	def rows(self, *triples):
		return [{"employee": e, "wages": w, "contribution": c, "days": 30} for e, w, c in triples]

	def test_a_member_not_in_the_filed_return_comes_whole(self):
		rest, already = less_filed(
			self.rows(("A", 12000, 90), ("B", 12000, 90)), self.rows(("A", 12000, 90)), self.FIELDS
		)
		self.assertEqual([r["employee"] for r in rest], ["B"])
		self.assertEqual((rest[0]["wages"], rest[0]["contribution"], rest[0]["days"]), (12000, 90, 30))
		self.assertEqual(already, {"A"})

	def test_a_member_whose_pay_grew_comes_with_the_difference(self):
		rest, _already = less_filed(self.rows(("A", 14000, 105)), self.rows(("A", 12000, 90)), self.FIELDS)
		self.assertEqual((rest[0]["wages"], rest[0]["contribution"]), (2000, 15))

	def test_two_filed_returns_are_added_up(self):
		filed = self.rows(("A", 12000, 90), ("A", 2000, 15))
		self.assertEqual(less_filed(self.rows(("A", 14000, 105)), filed, self.FIELDS)[0], [])

	def test_unchanged_and_reduced_members_drop_out(self):
		now = self.rows(("A", 12000, 90), ("B", 10000, 75))
		filed = self.rows(("A", 12000, 90), ("B", 12000, 90))
		self.assertEqual(less_filed(now, filed, self.FIELDS)[0], [])

	def test_nothing_filed_means_everything_is_due(self):
		now = self.rows(("A", 12000, 90))
		self.assertEqual(less_filed(now, [], self.FIELDS), (now, set()))
