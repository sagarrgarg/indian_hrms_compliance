# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A tax year the system holds only part of.

Salary of the year from before the system held it (an earlier employer, or months
paid before the system was in use) is entered once, as opening figures on a Salary
Structure Assignment. A salary slip must find them on whichever assignment of the
year carries them, and an assignment must say when part of the year is missing:
without the figures, tax is worked out on the rest of the year only.
"""

import unittest
from datetime import date
from unittest.mock import patch

import frappe

from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import SalarySlip
from indian_hrms_compliance.payroll.doctype.salary_structure_assignment import (
	salary_structure_assignment as ssa,
)

YEAR_START = date(2026, 4, 1)


class Slip:
	"""Just what the opening figures are read from."""

	get_opening_for = SalarySlip.get_opening_for
	_opening_figures = SalarySlip._opening_figures

	def __init__(self, from_date, earnings=0, tax=0):
		self.employee = "EMP-1"
		self.company = "_Test Company"
		self.payroll_period = frappe._dict(start_date=YEAR_START)
		self._salary_structure_assignment = frappe._dict(
			name="SSA-NOW",
			from_date=from_date,
			taxable_earnings_till_date=earnings,
			tax_deducted_till_date=tax,
		)

	def opening(self):
		return (
			self.get_opening_for("taxable_earnings_till_date", None, None),
			self.get_opening_for("tax_deducted_till_date", None, None),
		)


class TestOpeningFigures(unittest.TestCase):
	def test_figures_on_the_assignment_in_force_are_used(self):
		with patch.object(frappe, "get_all") as get_all:
			self.assertEqual(Slip(date(2026, 10, 1), 600000, 20000).opening(), (600000, 20000))
		get_all.assert_not_called()

	def test_after_a_raise_the_figures_of_the_earlier_assignment_still_count(self):
		earlier = [frappe._dict(taxable_earnings_till_date=600000, tax_deducted_till_date=20000)]
		with patch.object(frappe, "get_all", return_value=earlier) as get_all:
			self.assertEqual(Slip(date(2026, 11, 1)).opening(), (600000, 20000))
		filters = get_all.call_args.kwargs["filters"]
		self.assertEqual(filters["employee"], "EMP-1")
		self.assertEqual(filters["docstatus"], 1)
		self.assertEqual(filters["name"], ("!=", "SSA-NOW"))
		self.assertEqual(filters["from_date"], ("between", [YEAR_START, date(2026, 11, 1)]))

	def test_own_figures_are_not_added_to_earlier_ones(self):
		earlier = [frappe._dict(taxable_earnings_till_date=600000, tax_deducted_till_date=20000)]
		with patch.object(frappe, "get_all", return_value=earlier):
			self.assertEqual(Slip(date(2026, 11, 1), 700000, 0).opening(), (700000, 0))

	def test_nothing_when_no_assignment_of_the_year_carries_any(self):
		with patch.object(frappe, "get_all", return_value=[]):
			self.assertEqual(Slip(date(2026, 11, 1)).opening(), (0, 0))

	def test_an_assignment_from_before_the_year_brings_nothing_into_it(self):
		with patch.object(frappe, "get_all") as get_all:
			self.assertEqual(Slip(date(2025, 10, 1), 600000, 20000).opening(), (0, 0))
		get_all.assert_not_called()

	def test_the_earlier_assignment_is_looked_up_once_for_a_slip(self):
		slip = Slip(date(2026, 11, 1))
		with patch.object(frappe, "get_all", return_value=[]) as get_all:
			slip.opening()
			slip.opening()
		self.assertEqual(get_all.call_count, 1)


class TestYearNotHeld(unittest.TestCase):
	def held(self, before, openings=(), slips=(), period=True):
		rows = {"Salary Structure Assignment": list(openings), "Salary Slip": list(slips)}
		year = frappe._dict(start_date=YEAR_START, end_date=date(2027, 3, 31)) if period else None
		with (
			patch.object(ssa, "get_payroll_period", return_value=year),
			patch.object(frappe, "get_all", side_effect=lambda doctype, **kwargs: rows[doctype]),
		):
			return ssa.year_not_held("EMP-1", "_Test Company", before)

	def test_an_assignment_from_the_first_day_of_the_year_misses_nothing(self):
		self.assertIsNone(self.held(YEAR_START))

	def test_nothing_before_it_the_whole_stretch_is_missing(self):
		self.assertEqual(self.held(date(2026, 10, 1)), (YEAR_START, date(2026, 9, 30)))

	def test_slips_from_the_first_month_make_the_year_whole(self):
		self.assertIsNone(self.held(date(2026, 10, 1), slips=[frappe._dict(start_date=date(2026, 4, 1))]))

	def test_slips_that_start_later_leave_the_months_before_them_missing(self):
		self.assertEqual(
			self.held(date(2026, 12, 1), slips=[frappe._dict(start_date=date(2026, 7, 1))]),
			(YEAR_START, date(2026, 6, 30)),
		)

	def test_opening_figures_on_an_earlier_assignment_cover_it(self):
		self.assertIsNone(self.held(date(2026, 12, 1), openings=[frappe._dict(name="SSA-OLD")]))

	def test_without_a_payroll_period_nothing_is_said(self):
		self.assertIsNone(self.held(date(2026, 10, 1), period=False))
