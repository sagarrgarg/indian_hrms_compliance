# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""PF ECR maths: the split of a deduction into EPF / EPS / EDLI, the wage ceiling
by date, the challan heads and the points raised before filing.

Expected figures are EPFO's own, from its FAQ on the wage ceiling revision of
17 September 2026 (S.O. 5109(E)): the contribution table for October 2026 onwards
and the September 2026 illustration.
"""

import unittest
from unittest.mock import patch

import frappe

from indian_hrms_compliance.overrides import pf_ecr_generator as pfg

SETTINGS = {
	"pf_employee_rate_pct": 12.0,
	"pf_employer_rate_pct": 12.0,
	"pf_eps_rate_pct": 8.33,
	"pf_edli_rate_pct": 0.50,
	"pf_admin_charges_pct": 0.50,
	"pf_admin_charges_min": 500,
	"pf_ecr_exclude_employees_with_no_uan": 1,
}
MAPPING = frappe._dict(
	basic_component="Basic",
	da_component=None,
	pf_employee_component="Provident Fund",
	pf_employer_component=None,
)


def split(deducted, wage_base, month="2026-10-01", **kwargs):
	return pfg.split_pf(deducted, wage_base, pfg.pf_wage_ceiling_for_month(month), SETTINGS, **kwargs)


def slip(employee, basic, pf, paid_days=30, month="2026-10-01"):
	deductions = [frappe._dict(salary_component="Provident Fund", amount=pf)] if pf else []
	return frappe._dict(
		name=f"SLIP-{employee}-{basic}",
		employee=employee,
		employee_name=employee,
		start_date=month,
		earnings=[frappe._dict(salary_component="Basic", amount=basic)],
		deductions=deductions,
		payment_days=paid_days,
		total_working_days=30,
		leave_without_pay=30 - paid_days,
		absent_days=0,
	)


class TestPFWageCeiling(unittest.TestCase):
	def test_ceiling_follows_the_notified_date(self):
		self.assertEqual(pfg.pf_wage_ceiling_on("2026-09-16"), 15000)
		self.assertEqual(pfg.pf_wage_ceiling_on("2026-09-17"), 25000)
		self.assertEqual(pfg.pf_wage_ceiling_for_month("2026-08-01"), 15000)
		self.assertEqual(pfg.pf_wage_ceiling_for_month("2026-10-15"), 25000)

	def test_september_2026_is_weighted_by_days(self):
		# 15,000 x 16/30 + 25,000 x 14/30
		self.assertAlmostEqual(pfg.pf_wage_ceiling_for_month("2026-09-01"), 19666.67, places=2)


class TestSplitPF(unittest.TestCase):
	def test_epfo_table_from_october_2026(self):
		# PF wages -> employee 12%, EPS 8.33%, employer EPF 3.67%, EDLI 0.5%
		table = {
			10000: (1200, 833, 367, 50),
			15000: (1800, 1250, 550, 75),
			20000: (2400, 1666, 734, 100),
			25000: (3000, 2083, 917, 125),
		}
		for wages, (employee, eps, employer_epf, edli) in table.items():
			row = split(wages * 0.12, wages)
			self.assertEqual(row["epf_wages"], wages)
			self.assertEqual(row["epf_contribution"], employee)
			self.assertEqual(row["eps_contribution"], eps)
			self.assertEqual(row["epf_eps_diff"], employer_epf)
			self.assertEqual(pfg.pf_challan_totals([row], SETTINGS)["edli_contribution"], edli)

	def test_above_the_ceiling_and_outside_eps(self):
		# EPFO table, 35,000: 3,000 / EPS 0 / employer EPF 3,000 / EDLI 125
		row = split(3000, 35000, eps_member=False)
		self.assertEqual(row["epf_wages"], 25000)
		self.assertEqual(row["eps_wages"], 0)
		self.assertEqual(row["eps_contribution"], 0)
		self.assertEqual(row["epf_eps_diff"], 3000)
		self.assertEqual(row["edli_wages"], 25000)

	def test_follows_a_deduction_restricted_to_the_prorated_ceiling(self):
		# 50,000 a month, half the month paid: PF held back on 25,000 x 15/30
		row = split(1500, 25000)
		self.assertEqual(row["epf_wages"], 12500)
		self.assertEqual(row["eps_wages"], 12500)
		self.assertEqual(row["epf_contribution"], 1500)
		self.assertEqual(row["eps_contribution"], 1041)
		self.assertEqual(row["epf_eps_diff"], 459)

	def test_member_contributing_on_wages_above_the_ceiling(self):
		row = split(3600, 30000)
		self.assertEqual(row["epf_wages"], 30000)
		self.assertEqual(row["eps_wages"], 25000)
		self.assertEqual(row["edli_wages"], 25000)
		self.assertEqual(row["eps_contribution"], 2083)
		self.assertEqual(row["epf_eps_diff"], 1517)

	def test_voluntary_excess_is_not_wages(self):
		row = split(4000, 20000)
		self.assertEqual(row["epf_wages"], 20000)
		self.assertEqual(row["epf_contribution"], 4000)
		self.assertEqual(row["eps_contribution"], 1666)
		self.assertEqual(row["epf_eps_diff"], 734)

	def test_employer_share_on_the_slip_is_used(self):
		# member on 30,000, employer matching only up to the ceiling
		row = split(3600, 30000, employer_pf=3000)
		self.assertEqual(row["epf_eps_diff"], 917)

	def test_rounding_keeps_the_wages_paid(self):
		# 12% of 12,345 = 1,481.40, held back as 1,481
		row = split(1481, 12345)
		self.assertEqual(row["epf_wages"], 12345)
		self.assertEqual(row["epf_contribution"], 1481)

	def test_month_before_the_revision_uses_15000(self):
		capped = split(1800, 30000, month="2026-08-01")
		self.assertEqual(
			(capped["epf_wages"], capped["eps_contribution"], capped["epf_eps_diff"]), (15000, 1250, 550)
		)
		on_actual = split(2400, 20000, month="2026-08-01")
		self.assertEqual(on_actual["epf_wages"], 20000)
		self.assertEqual(on_actual["eps_wages"], 15000)
		self.assertEqual(on_actual["epf_eps_diff"], 1150)

	def test_september_2026_existing_member_on_the_old_cap(self):
		# EPFO scenario C, wages 20,000: 15,000 x 16/30 + 20,000 x 14/30 = 17,333.33
		# employee 2,080, EPS 1,443.87, employer EPF 636.13
		row = split(2080, 20000, month="2026-09-01")
		self.assertEqual(row["epf_wages"], 17333)
		self.assertEqual(row["eps_wages"], 17333)
		self.assertEqual(row["eps_contribution"], 1444)
		self.assertEqual(row["epf_eps_diff"], 636)


class TestChallanTotals(unittest.TestCase):
	def test_heads_add_up(self):
		rows = [split(1200, 10000), split(3000, 35000, eps_member=False), split(3600, 30000)]
		heads = pfg.pf_challan_totals(rows, SETTINGS)
		self.assertEqual(heads["epf_wages"], 65000)
		self.assertEqual(heads["eps_wages"], 35000)
		self.assertEqual(heads["edli_wages"], 60000)
		self.assertEqual(heads["epf_contribution"], 7800)
		self.assertEqual(heads["eps_contribution"], 833 + 2083)
		self.assertEqual(heads["epf_eps_diff"], 367 + 3000 + 1517)
		self.assertEqual(heads["edli_contribution"], 300)
		# 0.5% of 65,000 = 325, below the 500 minimum
		self.assertEqual(heads["admin_charges"], 500)
		self.assertEqual(heads["remittance"], 7800 + 2916 + 4884 + 300 + 500)

	def test_admin_charge_above_the_minimum(self):
		heads = pfg.pf_challan_totals([split(3000, 25000)] * 10, SETTINGS)
		self.assertEqual(heads["admin_charges"], 1250)

	def test_month_without_a_contributing_member(self):
		heads = pfg.pf_challan_totals([], SETTINGS)
		self.assertEqual(heads["admin_charges"], 75)
		self.assertEqual(heads["remittance"], 75)


class TestBuildRows(unittest.TestCase):
	def build(self, slips, uans):
		by_name = {s.name: s for s in slips}
		with (
			patch.object(pfg, "_get_eligible_salary_slips", return_value=slips),
			patch.object(pfg, "slips_with_rows", side_effect=lambda names: [by_name[n] for n in names]),
			patch.object(pfg, "_employee_uan", side_effect=lambda emp: uans.get(emp, "")),
			patch.object(pfg, "eps_eligible", return_value=True),
		):
			return pfg.build_pf_ecr_rows("Test Co", "2026-10-01", SETTINGS, MAPPING)

	def test_two_slips_in_a_month_make_one_line(self):
		slips = [slip("E1", 12000, 1440), slip("E1", 3000, 360)]
		rows, exceptions, _stats = self.build(slips, {"E1": "100000000001"})
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["epf_wages"], 15000)
		self.assertEqual(rows[0]["epf_contribution"], 1800)
		self.assertEqual(rows[0]["eps_contribution"], 1250)
		self.assertEqual(exceptions, [])

	def test_total_equals_what_payroll_deducted(self):
		slips = [slip("E1", 12000, 1440), slip("E2", 40000, 3000), slip("E3", 25000, 1500, paid_days=15)]
		rows, _exceptions, _stats = self.build(slips, {"E1": "1", "E2": "2", "E3": "3"})
		self.assertEqual(sum(r["epf_contribution"] for r in rows), 1440 + 3000 + 1500)

	def test_short_deduction_is_raised(self):
		# Basic 20,000 for the full month but only 1,800 held back
		rows, exceptions, _stats = self.build([slip("E1", 20000, 1800)], {"E1": "1"})
		self.assertEqual(rows[0]["epf_contribution"], 1800)
		self.assertTrue(any("less than 12%" in e and "E1" in e for e in exceptions))

	def test_prorated_ceiling_is_not_a_short_deduction(self):
		_rows, exceptions, _stats = self.build([slip("E1", 25000, 1500, paid_days=15)], {"E1": "1"})
		self.assertEqual(exceptions, [])

	def test_people_left_out_of_pf_are_raised(self):
		slips = [
			slip("MEMBER", 12000, 1440),
			slip("HAS-UAN", 40000, 0),
			slip("WITHIN", 18000, 0),
			slip("ABOVE", 40000, 0),
			slip("PART-MONTH-ABOVE", 20000, 0, paid_days=15),
		]
		_rows, exceptions, stats = self.build(slips, {"MEMBER": "1", "HAS-UAN": "2"})
		text = "\n".join(exceptions)
		self.assertEqual(stats["skipped_not_pf_member"], 4)
		self.assertIn("has a UAN", text)
		self.assertIn("HAS-UAN", text)
		self.assertIn("WITHIN", text)
		self.assertNotIn("ABOVE", text.replace("PART-MONTH-ABOVE", ""))
		# 20,000 for half a month is 40,000 a month: above the ceiling
		self.assertNotIn("PART-MONTH-ABOVE", text)
