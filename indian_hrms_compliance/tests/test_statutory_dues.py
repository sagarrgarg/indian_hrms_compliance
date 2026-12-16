# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What a late statutory payment costs, and when each payment falls due.

Rates and periods are those of the EPF Scheme 2026 (paras 23, 28, 29), the Code
on Social Security (s.127) and the ESI Regulations 2026 (regs 19, 21, 22).
"""

import unittest

from frappe.utils import getdate

from indian_hrms_compliance.overrides import compliance_calendar as calendar
from indian_hrms_compliance.overrides.statutory_dues import late_cost


class TestLateCost(unittest.TestCase):
	def test_on_time_costs_nothing(self):
		for paid_on in ("2026-12-10", "2026-12-15"):
			cost = late_cost("PF ECR", 100000, "2026-12-15", paid_on, admin_charges=500)
			self.assertEqual((cost["total"], cost["days"]), (0, 0))

	def test_pf_one_day_late(self):
		cost = late_cost("PF ECR", 100000, "2026-12-15", "2026-12-16", admin_charges=500)
		# 100,000 x 12% x 1/365 = 33; damages 0.25% for one month = 250; late return 500
		self.assertEqual((cost["interest"], cost["damages"], cost["fee"]), (33, 250, 500))
		self.assertEqual(cost["total"], 783)
		self.assertIn("1 day(s) late", cost["basis"])

	def test_pf_damages_rate_rises_with_the_delay(self):
		under_two_months = late_cost("PF ECR", 100000, "2026-01-15", "2026-03-10")  # 54 days
		self.assertEqual(under_two_months["damages"], 500)  # 0.25% x 2 months
		two_to_four = late_cost("PF ECR", 100000, "2026-01-15", "2026-04-15")  # 90 days
		self.assertEqual(two_to_four["damages"], 1500)  # 0.50% x 3 months
		beyond_four = late_cost("PF ECR", 100000, "2026-01-15", "2026-07-14")  # 180 days
		self.assertEqual(beyond_four["damages"], 6000)  # 1% x 6 months
		self.assertEqual(beyond_four["interest"], 5918)  # 12% x 180/365

	def test_pf_damages_never_exceed_the_arrears(self):
		cost = late_cost("PF ECR", 1000, "2010-01-15", "2026-01-15")
		self.assertEqual(cost["damages"], 1000)

	def test_pf_late_return_fee_stops_at_the_admin_charges(self):
		cost = late_cost("PF ECR", 500000, "2026-12-15", "2026-12-25", admin_charges=2500)
		self.assertEqual(cost["fee"], 2500)  # 10 days x 500 = 5,000, limited to 2,500
		self.assertEqual(late_cost("PF ECR", 500000, "2026-12-15", "2026-12-25")["fee"], 0)

	def test_esi_interest_and_damages(self):
		cost = late_cost("ESI Monthly", 40000, "2026-12-15", "2027-01-20")  # 36 days
		self.assertEqual(cost["interest"], 473)  # 40,000 x 12% x 36/365
		self.assertEqual(cost["damages"], 800)  # 1% x 2 months
		self.assertEqual(cost["fee"], 0)

	def test_tds_deposit_counts_calendar_months_from_deduction(self):
		# November salary, deposit due 7 December, paid 8 December: November and December
		cost = late_cost("TDS Deposit", 50000, "2026-12-07", "2026-12-08", period_end="2026-11-30")
		self.assertEqual(cost["interest"], 1500)
		later = late_cost("TDS Deposit", 50000, "2026-12-07", "2027-01-02", period_end="2026-11-30")
		self.assertEqual(later["interest"], 2250)

	def test_tds_statement_fee_stops_at_the_tax(self):
		self.assertEqual(late_cost("TDS Form 24Q", 100000, "2027-01-31", "2027-02-10")["fee"], 2000)
		self.assertEqual(late_cost("TDS Form 138", 1500, "2027-01-31", "2027-02-10")["fee"], 1500)

	def test_other_returns_have_no_statutory_rule_here(self):
		self.assertEqual(late_cost("Form 16", 0, "2026-06-15", "2026-07-15")["total"], 0)


class TestDueDates(unittest.TestCase):
	def test_tds_deposit_is_due_on_the_7th_and_30_april_for_march(self):
		self.assertEqual(calendar._tds_deposit_due_date("2026-11-30"), getdate("2026-12-07"))
		self.assertEqual(calendar._tds_deposit_due_date("2026-12-31"), getdate("2027-01-07"))
		self.assertEqual(calendar._tds_deposit_due_date("2027-03-31"), getdate("2027-04-30"))

	def test_quarterly_tds_statement_dates(self):
		self.assertEqual(calendar._tds_statement_due_date("2026-06-30"), getdate("2026-07-31"))
		self.assertEqual(calendar._tds_statement_due_date("2026-09-30"), getdate("2026-10-31"))
		self.assertEqual(calendar._tds_statement_due_date("2026-12-31"), getdate("2027-01-31"))
		self.assertEqual(calendar._tds_statement_due_date("2027-03-31"), getdate("2027-05-31"))

	def test_the_posh_report_is_for_the_calendar_year_and_customarily_due_on_31_january(self):
		import frappe

		seeded = next(d for d in calendar.SEED_DEFINITIONS if d["return_type"] == "POSH Annual Report")
		definition = frappe._dict(seeded, use_cadence_schedule=0, cadence_schedule=[])
		rows = list(calendar._spec_for_definition(definition, getdate("2026-04-01")))
		self.assertEqual(
			rows, [("2026", getdate("2026-01-01"), getdate("2026-12-31"), getdate("2027-01-31"))]
		)
		# the Act names no date, and the definition says so
		self.assertIn("31 January is customary", seeded["notes"])

	def test_other_annual_returns_keep_the_fiscal_year(self):
		import frappe

		definition = frappe._dict(
			return_type="Form 16",
			frequency="Annual",
			due_offset_days=76,
			due_offset_from="Period End",
			use_cadence_schedule=0,
			cadence_schedule=[],
		)
		((_label, start, end, due),) = calendar._spec_for_definition(definition, getdate("2026-04-01"))
		self.assertEqual(
			(start, end, due), (getdate("2026-04-01"), getdate("2027-03-31"), getdate("2027-06-15"))
		)


class TestPoshReportYear(unittest.TestCase):
	def report(self, year):
		import frappe

		return frappe.get_doc(
			{"doctype": "POSH Annual Report", "company": "_Test Company", "calendar_year": year}
		)

	def test_the_year_is_a_calendar_year_already_begun(self):
		import frappe

		doc = self.report(" 2026 ")
		doc.validate_year()
		self.assertEqual(doc.calendar_year, "2026")
		for wrong in ("", "2012", "2026-27", str(getdate().year + 1)):
			with self.assertRaises(frappe.ValidationError):
				self.report(wrong).validate_year()

	def test_complaints_are_counted_from_january_to_december(self):
		import frappe
		from unittest.mock import patch

		asked = []

		def counted(query, values):
			asked.append(values)
			return [[len(asked)]]

		doc = self.report("2026")
		with patch.object(frappe.db, "sql", side_effect=counted):
			with patch.object(frappe.db, "get_value", return_value=None):
				doc._recompute_stats()
		first, last = getdate("2026-01-01"), getdate("2026-12-31")
		self.assertEqual(asked[0], ("_Test Company", first, last))
		self.assertEqual(asked[1], ("_Test Company", first, last))
		# open at the end of the year, and of those the ones older than ninety days
		self.assertEqual(asked[2], ("_Test Company", last, last))
		self.assertEqual(asked[3], ("_Test Company", getdate("2026-10-02"), last))
		self.assertEqual(
			(
				doc.complaints_received,
				doc.complaints_disposed,
				doc.complaints_pending_at_year_end,
				doc.complaints_pending_over_90_days,
			),
			(1, 2, 3, 4),
		)


class TestHaryanaWelfareFund(unittest.TestCase):
	"""0.2% of the wages a month, capped at 35 from January 2026, and twice that from
	the employer (Punjab Labour Welfare Fund Act, 1965, s.9A as it applies in Haryana;
	Board notification of 8 May 2026)."""

	SHIPPED = {"lwf_calculation": "Flat", "lwf_employee_amount": 31, "lwf_employer_amount": 62}

	def seeded(self):
		import frappe

		from indian_hrms_compliance.patches.v15_0.seed_indian_states import STATES

		return frappe._dict(next(s for s in STATES if s["state_code"] == "HR"))

	def moved(self, on_the_site):
		import frappe
		from unittest.mock import patch

		from indian_hrms_compliance.patches.v15_0 import haryana_welfare_fund_of_2026

		written = {}
		state = frappe._dict(on_the_site) if on_the_site else None
		with (
			patch.object(frappe.db, "get_value", return_value=state),
			patch.object(frappe.db, "set_value", side_effect=lambda dt, name, values: written.update(values)),
		):
			haryana_welfare_fund_of_2026.execute()
		return written

	def test_a_new_site_starts_on_the_rate_of_2026(self):
		from indian_hrms_compliance.overrides.state_statutory import lwf_amounts

		state = self.seeded()
		self.assertEqual(lwf_amounts(state, 12000), (24, 48))
		self.assertEqual(lwf_amounts(state, 17500), (35, 70))
		self.assertEqual(lwf_amounts(state, 60000), (35, 70))
		# deducted every month; the year's total is paid before 31 December
		self.assertEqual(state.lwf_filing_frequency, "Monthly")

	def test_a_site_still_on_the_flat_amounts_it_was_given_is_moved(self):
		written = self.moved(self.SHIPPED)
		self.assertEqual(
			(
				written["lwf_calculation"],
				written["lwf_employee_percent"],
				written["lwf_employer_multiplier"],
				written["lwf_employee_amount"],
				written["lwf_employer_amount"],
				written["lwf_filing_frequency"],
			),
			("Percentage of Gross", 0.2, 2, 35, 70, "Monthly"),
		)

	def test_figures_hr_entered_are_left_alone(self):
		self.assertEqual(
			self.moved(self.SHIPPED | {"lwf_employee_amount": 34, "lwf_employer_amount": 68}), {}
		)
		self.assertEqual(self.moved(self.SHIPPED | {"lwf_calculation": "Percentage of Gross"}), {})
		self.assertEqual(self.moved(None), {})
