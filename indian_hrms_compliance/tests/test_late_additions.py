# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Rules behind the ESI return and supplementary returns.

ESI contributions are 0.75% and 3.25% of the wages, each rounded to the next
higher rupee (Central Rules 2026, rule 19); contribution periods run April to
September and October to March (ESI Regulations 2026, reg. 5).
"""

import unittest
from datetime import date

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
