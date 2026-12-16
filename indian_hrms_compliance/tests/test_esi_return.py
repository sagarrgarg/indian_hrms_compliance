# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The reason and last working day on the ESI monthly return, as ESIC's template takes them."""

import csv
import datetime
import io
import json
import os
import unittest

import indian_hrms_compliance
from indian_hrms_compliance.overrides import esi_generator as esi


def options_on_the_form():
	path = os.path.join(
		os.path.dirname(indian_hrms_compliance.__file__),
		"payroll",
		"doctype",
		"esi_monthly_row",
		"esi_monthly_row.json",
	)
	with open(path) as source:
		fields = {field["fieldname"]: field for field in json.load(source)["fields"]}
	return fields["reason_code_for_zero"]["options"].split("\n")


class TestReason(unittest.TestCase):
	"""ESIC's template: a reason is for a month without wages, and "in case IP has worked
	for part of the month ... and left in between of the month, then last working day
	shouldn't be mentioned"."""

	def test_a_paid_month_needs_no_reason(self):
		self.assertEqual(esi.reason_for(wages=12000), "")

	def test_not_even_the_month_someone_leaves_in(self):
		self.assertEqual(esi.reason_for(wages=12000, leaving=esi.LEFT), "")

	def test_nothing_paid_and_still_here_is_leave(self):
		self.assertEqual(esi.reason_for(wages=0), esi.ON_LEAVE)

	def test_nothing_paid_and_gone_is_how_they_left(self):
		self.assertEqual(esi.reason_for(wages=0, leaving=esi.RETIRED), esi.RETIRED)


class TestDays(unittest.TestCase):
	"""ESIC's template: "Number of days must be a whole number. Fractions should be
	rounded up to next higher whole number"."""

	def test_a_fraction_of_a_day_is_the_next_day(self):
		self.assertEqual(esi.days_paid(25.5), 26)
		self.assertEqual(esi.days_paid(25.01), 26)

	def test_whole_days_stay(self):
		self.assertEqual(esi.days_paid(26), 26)
		self.assertEqual(esi.days_paid(0), 0)
		self.assertEqual(esi.days_paid(None), 0)


class TestExitRow(unittest.TestCase):
	def test_it_has_no_days_no_wages_and_the_last_working_day(self):
		row = esi.exit_row(
			"E-1", "A B", "1234567890", datetime.date(2026, 11, 28), "Retirement", "Retirement"
		)
		self.assertEqual(
			(
				row["no_of_days"],
				row["total_wages"],
				row["employee_contribution"],
				row["employer_contribution"],
			),
			(0, 0, 0, 0),
		)
		self.assertEqual(row["reason_code_for_zero"], esi.RETIRED)
		self.assertEqual(row["last_working_day"], datetime.date(2026, 11, 28))
		self.assertEqual(
			(row["employee"], row["employee_name"], row["ip_number"]), ("E-1", "A B", "1234567890")
		)


class TestHowTheyLeft(unittest.TestCase):
	def test_a_resignation_or_no_request_at_all_is_left_service(self):
		self.assertEqual(esi.left_as("Resignation", "Better Opportunity"), esi.LEFT)
		self.assertEqual(esi.left_as(None, None), esi.LEFT)
		self.assertEqual(esi.left_as("Termination", "Misconduct (Termination)"), esi.LEFT)
		self.assertEqual(esi.left_as("End of Contract", "End of Contract"), esi.LEFT)

	def test_retirement_death_and_redundancy_have_their_own(self):
		self.assertEqual(esi.left_as("Retirement", "Retirement"), esi.RETIRED)
		self.assertEqual(esi.left_as("Death", "Death"), esi.EXPIRED)
		self.assertEqual(esi.left_as("Termination", "Redundancy (Termination)"), esi.RETRENCHED)


class TestTheForm(unittest.TestCase):
	def test_it_offers_esics_codes_and_no_others(self):
		self.assertEqual(
			options_on_the_form(),
			[
				"",
				"0 - Without Reason",
				"1 - On Leave",
				"2 - Left Service",
				"3 - Retired",
				"4 - Out of Coverage",
				"5 - Expired",
				"6 - Non Implemented area",
				"7 - Compliance by Immediate Employer",
				"8 - Suspension of work",
				"9 - Strike/Lockout",
				"10 - Retrenchment",
				"11 - No Work",
				"12 - Doesnt Belong To This Employer",
				"13 - Duplicate IP",
			],
		)

	def test_every_reason_this_app_sets_is_one_of_them(self):
		offered = options_on_the_form()
		for reason in (esi.ON_LEAVE, esi.LEFT, esi.RETIRED, esi.EXPIRED, esi.RETRENCHED):
			self.assertIn(reason, offered)


class TestTheFile(unittest.TestCase):
	def rows(self, **row):
		base = {"ip_number": "1234567890", "employee_name": "A B", "no_of_days": 26, "total_wages": 12000}
		text = esi._build_esi_csv([base | row])
		return list(csv.reader(io.StringIO(text)))

	def test_the_reason_goes_in_as_its_number(self):
		_header, row = self.rows(
			reason_code_for_zero=esi.RETRENCHED, last_working_day=datetime.date(2026, 11, 9)
		)
		self.assertEqual(row[4], "10")
		self.assertEqual(row[5], "09/11/2026")

	def test_no_reason_is_a_zero_and_no_day(self):
		_header, row = self.rows(reason_code_for_zero="", last_working_day=None)
		self.assertEqual(row[4], "0")
		self.assertEqual(row[5], "")

	def test_the_columns_are_the_templates_six(self):
		header, row = self.rows()
		self.assertEqual(len(header), 6)
		self.assertEqual(row[:4], ["1234567890", "A B", "26", "12000"])
