# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The reason and last working day on the ESI monthly return, as ESIC's template takes them."""

import csv
import datetime
import io
import json
import os
import unittest
from unittest.mock import patch

import frappe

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


PAID = {"employee": 90, "employer": 390, "basic_da": 12000, "gross": 12000}
UNPAID = {"employee": 0, "employer": 0, "basic_da": 0, "gross": 0}
NO_ESI = {"employee": 0, "employer": 0, "basic_da": 30000, "gross": 30000}
JANUARY = (datetime.date(2027, 1, 1), datetime.date(2027, 1, 31))
NOVEMBER, DECEMBER = datetime.date(2026, 11, 1), datetime.date(2026, 12, 1)


class TestWhoIsToldAsHavingLeft(unittest.TestCase):
	"""ESIC drops an insured person once a return says they left. So the return says it
	of the right person (the IP number, not the Employee record), when their wages are
	all on a return, and once."""

	def left(self, day="2026-12-20", ip="11"):
		return {"esic_ip_number": ip, "relieving_date": day}

	def january(
		self, employees, slips=("A",), made=(), paid=(), drafts=(), figures=None, in_service=None, covered=()
	):
		def on_slip(slip, mapping):
			return (figures or {}).get(slip, PAID)

		with (
			patch.object(esi, "_returns_made", return_value=[frappe._dict(row) for row in made]),
			patch.object(
				frappe,
				"get_all",
				# a slip is named like its employee, or given as (slip, employee)
				return_value=[
					frappe._dict(name=slip, employee=employee, employee_name=employee.lower())
					for slip, employee in (e if isinstance(e, tuple) else (e, e) for e in slips)
				],
			),
			patch.object(
				frappe.db, "get_value", side_effect=lambda dt, name, *a, **k: frappe._dict(employees[name])
			),
			patch.object(
				frappe.db,
				"exists",
				side_effect=lambda dt, filters: any(e in drafts for e in filters["employee"][1]),
			),
			patch.object(
				esi,
				"_records_of_ip",
				side_effect=lambda company, ip: [
					n for n, e in employees.items() if e["esic_ip_number"] == ip
				],
			),
			patch.object(esi, "_load_slip", side_effect=lambda name: name),
			patch.object(esi, "_slip_esi", side_effect=on_slip),
			patch.object(esi, "covered_earlier_in_period", return_value=set(covered)),
			patch.object(esi, "_ips_in_service", return_value=in_service or {}),
			patch.object(esi, "_how_they_left", return_value=(None, None)),
		):
			exits, self.notes = esi._exits_to_say("Company", *JANUARY, list(paid), None)
		return {row["employee"]: str(row["last_working_day"]) for row in exits}, self.notes.held

	def carried(self, employee, month, wages=12000, ip="11", reason="", last_day=None):
		return {
			"employee": employee,
			"employee_name": employee.lower(),
			"ip_number": ip,
			"total_wages": wages,
			"reason_code_for_zero": reason,
			"last_working_day": last_day,
			"wage_month": month,
		}

	def test_paid_last_month_and_gone_is_told_now(self):
		self.assertEqual(self.january({"A": self.left()}), ({"A": "2026-12-20"}, []))

	def test_still_here_or_leaving_later_is_not(self):
		for employee in ({"esic_ip_number": "11", "relieving_date": None}, self.left("2027-02-03")):
			self.assertEqual(self.january({"A": employee}), ({}, []))

	def test_on_this_months_return_already_is_not(self):
		paid = [{"employee": "A", "ip_number": "11"}]
		self.assertEqual(self.january({"A": self.left()}, paid=paid), ({}, []))

	def test_the_ip_number_paid_this_month_under_another_record_is_not(self):
		# a transfer to a new Employee ID, or someone taken on again
		paid = [{"employee": "B", "ip_number": "11"}]
		self.assertEqual(self.january({"A": self.left()}, paid=paid), ({}, []))

	def test_nor_the_ip_number_still_in_service_under_another_record(self):
		self.assertEqual(self.january({"A": self.left()}, in_service={"11": {"B"}}), ({}, []))
		# their own record does not keep them
		self.assertEqual(self.january({"A": self.left()}, in_service={"11": {"A"}})[0], {"A": "2026-12-20"})

	def test_a_return_made_here_told_it_already(self):
		by_reason = self.carried("A", DECEMBER, wages=0, reason=esi.LEFT)
		by_day = self.carried("A", DECEMBER, last_day=datetime.date(2026, 12, 20))
		under_another_record = self.carried("B", DECEMBER, wages=0, reason=esi.RETIRED)
		for made in ([by_reason], [by_day], [under_another_record]):
			self.assertEqual(self.january({"A": self.left()}, made=made), ({}, []))

	def test_an_exit_before_they_were_taken_on_again_is_not_this_one(self):
		# told on August's return, taken on again under the same record, left in December
		earlier = self.carried(
			"A", datetime.date(2026, 8, 1), wages=0, reason=esi.LEFT, last_day=datetime.date(2026, 7, 20)
		)
		exits, _held = self.january({"A": self.left("2026-12-20")}, made=[earlier])
		self.assertEqual(exits, {"A": "2026-12-20"})
		# the same under another record of the insured person
		earlier["employee"] = "B"
		exits, _held = self.january({"A": self.left("2026-12-20")}, made=[earlier])
		self.assertEqual(exits, {"A": "2026-12-20"})
		# a return of the month they left in, or of a later one, has told it
		for month in (DECEMBER, datetime.date(2027, 2, 1)):
			told = self.carried("A", month, wages=0, reason=esi.LEFT)
			self.assertEqual(self.january({"A": self.left("2026-12-20")}, made=[told]), ({}, []))

	def test_a_slip_still_in_draft_holds_it_back(self):
		self.assertEqual(self.january({"A": self.left()}, drafts={"A"}), ({}, ["A (a)"]))

	def test_a_draft_under_any_record_of_the_insured_person_holds_them_all(self):
		# A went over to a new Employee record B, which has left too; B's last slip is a draft
		employees = {"A": self.left("2026-11-30"), "B": self.left("2027-01-20")}
		exits, held = self.january(employees, slips=("B",), made=[self.carried("A", NOVEMBER)], drafts={"B"})
		self.assertEqual(exits, {})
		self.assertEqual(sorted(held), ["A (a)", "B (b)"])

	def test_every_slip_of_last_month_counts(self):
		# two slips for parts of the month: the one read first carries no ESI
		slips = (("S1", "A"), ("S2", "A"))
		exits, _held = self.january({"A": self.left()}, slips=slips, figures={"S1": NO_ESI, "S2": PAID})
		self.assertEqual(exits, {"A": "2026-12-20"})
		exits, _held = self.january({"A": self.left()}, slips=slips, figures={"S1": NO_ESI, "S2": NO_ESI})
		self.assertEqual(exits, {})

	def test_a_return_that_carried_them_is_enough_whatever_last_months_slip_says(self):
		# out of the scheme's reach this period, but ESIC has them: a return made here carried their wages
		exits, _held = self.january(
			{"A": self.left()}, figures={"A": NO_ESI}, made=[self.carried("A", datetime.date(2026, 9, 1))]
		)
		self.assertEqual(exits, {"A": "2026-12-20"})

	def test_an_exit_left_out_for_its_ip_number_is_named(self):
		# right for one person under two records; for two people, one IP number is wrong
		paid = [{"employee": "B", "ip_number": "11"}]
		self.assertEqual(self.january({"A": self.left()}, paid=paid), ({}, []))
		self.assertEqual(self.notes.same_ip, ["A (a): IP 11 is with B"])
		self.january({"A": self.left()}, in_service={"11": {"B"}})
		self.assertEqual(self.notes.same_ip, ["A (a): IP 11 is with B"])
		# said in the month after they left, not for the six months their wages are looked back
		self.january({"A": self.left("2026-11-30")}, slips=(), made=[self.carried("A", NOVEMBER)], paid=paid)
		self.assertEqual(self.notes.same_ip, [])

	def test_told_in_the_month_they_left_without_a_slip_of_it_is_said(self):
		# if days of the month are still to be paid, the exit is told too early
		exits, _held = self.january({"A": self.left("2027-01-10")})
		self.assertEqual(exits, {"A": "2027-01-10"})
		self.assertEqual(self.notes.no_slip, ["A (a)"])
		self.january({"A": self.left("2026-12-20")})
		self.assertEqual(self.notes.no_slip, [])

	def test_a_last_day_typed_late_is_still_told(self):
		# no slip last month; an earlier return made here carried their wages
		made = [self.carried("A", NOVEMBER)]
		exits, _held = self.january({"A": self.left("2026-11-30")}, slips=(), made=made)
		self.assertEqual(exits, {"A": "2026-11-30"})

	def test_never_insured_is_not_told(self):
		self.assertEqual(self.january({"A": self.left()}, figures={"A": UNPAID}), ({}, []))

	def test_unpaid_last_month_and_gone_before_it_was_told_by_that_months_own_row(self):
		gone = {"A": self.left("2026-11-30")}
		self.assertEqual(self.january(gone, figures={"A": UNPAID}, covered={"A"}), ({}, []))
		# unless the return made here for that month said "on leave": the day came later
		made = [self.carried("A", DECEMBER, wages=0, reason=esi.ON_LEAVE)]
		exits, _held = self.january(gone, figures={"A": UNPAID}, covered={"A"}, made=made)
		self.assertEqual(exits, {"A": "2026-11-30"})

	def test_two_records_of_one_insured_person_are_one_row_with_the_later_day(self):
		employees = {"A": self.left("2026-11-30"), "B": self.left("2027-01-20")}
		exits, _held = self.january(employees, slips=("A", "B"))
		self.assertEqual(exits, {"B": "2027-01-20"})
		# whichever record comes first
		employees = {"A": self.left("2027-01-20"), "B": self.left("2026-11-30")}
		exits, _held = self.january(employees, slips=("A", "B"))
		self.assertEqual(exits, {"A": "2027-01-20"})
