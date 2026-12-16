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


class TestTheInsuredStillInService(unittest.TestCase):
	"""An insured person whose IP number another Employee record of the company carries
	is not told as having left, if that record is in service at the month's end: joined
	by then, and not relieved by then."""

	def in_service(self, *records):
		with patch.object(frappe, "get_all", return_value=[frappe._dict(r) for r in records]) as asked:
			found = esi._ips_in_service("Company", datetime.date(2027, 1, 31))
		self.asked = asked
		return found

	def record(self, name, joined="2020-01-01", relieved=None, ip="11", status="Active"):
		return {
			"name": name,
			"esic_ip_number": ip,
			"date_of_joining": joined,
			"relieving_date": relieved,
			"status": status,
		}

	def test_joined_and_not_relieved_by_the_months_end(self):
		found = self.in_service(
			self.record("A"),
			self.record("B", relieved="2027-02-10"),
			self.record("C", relieved="2027-01-31"),
			self.record("D", relieved="2026-12-20"),
		)
		self.assertEqual(found, {"11": {"A", "B"}})

	def test_a_record_made_in_advance_for_someone_who_joins_later_is_not(self):
		# taken on again from March under the same IP number: in January and February
		# they are out of service, and the exit is to be told
		found = self.in_service(self.record("A", joined="2027-03-01"), self.record("B", joined="2027-01-31"))
		self.assertEqual(found, {"11": {"B"}})
		self.assertIn("date_of_joining", self.asked.call_args[1]["fields"])

	def test_a_record_put_out_of_use_is_not(self):
		# a second record made by mistake, or the old one of a transfer: Inactive, never
		# relieved, and nothing can be paid under it. Suspended is still on the rolls.
		found = self.in_service(
			self.record("A", status="Inactive"),
			self.record("B", status="Suspended", ip="22"),
			self.record("C", status="Left", relieved="2027-02-10", ip="33"),
		)
		self.assertEqual(found, {"22": {"B"}, "33": {"C"}})


class TestOneIpNumberOnTwoRows(unittest.TestCase):
	"""The portal takes one row for an insured person. Two Employee records of one IP
	number paid in one month (a transfer to a new Employee ID) come out as two rows:
	named, as nobody but the employer can say whether they are one person."""

	def rows(self, *pairs):
		return [{"employee": employee, "ip_number": ip} for employee, ip in pairs]

	def test_they_are_named_with_their_records(self):
		twice = esi.ips_on_two_rows(self.rows(("A", "11"), ("B", "22"), ("C", "11")))
		self.assertEqual(twice, ["IP 11: A, C"])

	def test_one_row_each_is_nothing_to_say(self):
		self.assertEqual(esi.ips_on_two_rows(self.rows(("A", "11"), ("B", "22"))), [])

	def test_rows_without_an_ip_number_are_not_one_person(self):
		# said elsewhere: the portal rejects a row without one
		self.assertEqual(esi.ips_on_two_rows(self.rows(("A", ""), ("B", ""))), [])


class TestWhoIsToldAsHavingLeft(unittest.TestCase):
	"""ESIC drops an insured person once a return says they left. So the return says it
	of the right person (the IP number, not the Employee record), when their wages are
	all on a return, and once."""

	def left(self, day="2026-12-20", ip="11"):
		return {"esic_ip_number": ip, "relieving_date": day}

	def january(
		self,
		employees,
		slips=("A",),
		made=(),
		paid=(),
		drafts=(),
		figures=None,
		in_service=None,
		covered=(),
		records=None,
		before=(),
		submitted=(),
	):
		def on_slip(slip, mapping):
			return (figures or {}).get(slip, PAID)

		with (
			patch.object(esi, "_returns_made", return_value=[frappe._dict(row) for row in made]),
			patch.object(
				frappe,
				"get_all",
				# a slip is named like its employee, or given as (slip, employee): those of
				# last month, and ``before`` those of the month before it
				return_value=[
					frappe._dict(
						name=slip, employee=employee, employee_name=employee.lower(), start_date=month
					)
					for month, given in ((DECEMBER, slips), (NOVEMBER, before))
					for slip, employee in (e if isinstance(e, tuple) else (e, e) for e in given)
				],
			),
			patch.object(
				frappe.db, "get_value", side_effect=lambda dt, name, *a, **k: frappe._dict(employees[name])
			),
			patch.object(
				frappe.db,
				"exists",
				# a draft of theirs, or a submitted slip of this month
				side_effect=lambda dt, filters: any(
					e in (submitted if filters["docstatus"] else drafts) for e in filters["employee"][1]
				),
			),
			patch.object(
				esi,
				"_records_of_ip",
				side_effect=lambda company, ip: (
					[n for n, e in employees.items() if e["esic_ip_number"] == ip]
					if records is None
					else records
				),
			),
			patch.object(esi, "_load_slip", side_effect=lambda name: name),
			patch.object(esi, "_slip_esi", side_effect=on_slip),
			patch.object(esi, "covered_earlier_in_period", return_value=set(covered)) as self.covered_asked,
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

	def test_a_draft_of_their_own_holds_the_exit_whatever_company_their_record_is_of_now(self):
		# the Employee record moved to another company: no record of this company carries
		# the IP number, and the draft is under the very record that left
		exits, held = self.january({"A": self.left()}, drafts=("A",), records=[])
		self.assertEqual((exits, held), ({}, ["A (a)"]))

	def test_in_the_month_they_left_the_exit_waits_for_a_slip_of_it(self):
		# days of the month may still be paid, and ESIC drops them once told
		exits, _held = self.january({"A": self.left("2027-01-10")})
		self.assertEqual(exits, {})
		self.assertEqual(self.notes.no_slip, ["A (a)"])
		# someone who left last month is told, and nothing is said
		self.january({"A": self.left("2026-12-20")})
		self.assertEqual(self.notes.no_slip, [])

	def test_with_a_submitted_slip_of_the_month_it_is_told(self):
		# a slip without ESI wages, so they are not on the return: what the month pays is known
		exits, _held = self.january({"A": self.left("2027-01-10")}, submitted={"A"})
		self.assertEqual(exits, {"A": "2027-01-10"})
		self.assertEqual(self.notes.no_slip, [])

	def test_it_waits_under_every_record_of_the_insured_person(self):
		# A went over to a new Employee record B, which left this month: A's earlier day is not told either
		employees = {"A": self.left("2026-11-30"), "B": self.left("2027-01-20")}
		for slips in (("A", "B"), ("B", "A")):
			exits, _held = self.january(employees, slips=slips)
			self.assertEqual(exits, {})
			self.assertEqual(self.notes.no_slip, ["B (b)"])

	def test_one_who_waited_is_told_the_month_after_from_the_slip_before(self):
		# left in December with no slip of it, so not told on December's return: January
		# tells it from November's slip, whether or not returns were made here before
		exits, _held = self.january({"A": self.left("2026-12-20")}, slips=(), before=("A",))
		self.assertEqual(exits, {"A": "2026-12-20"})
		self.assertEqual(self.notes.no_slip, [])

	def test_a_slip_of_the_month_before_tells_of_nobody_else(self):
		# left in November: December's return told it. Leaving in January: no slip of December
		for day in ("2026-11-25", "2027-01-10"):
			exits, held = self.january({"A": self.left(day)}, slips=(), before=("A",))
			self.assertEqual((exits, held, self.notes.no_slip), ({}, [], []))

	def test_last_months_slip_comes_before_the_one_of_the_month_before(self):
		# November's carried ESI, December's did not and they are not covered: not ESIC's
		slips = {"slips": (("S2", "A"),), "before": (("S1", "A"),)}
		exits, _held = self.january({"A": self.left()}, figures={"S1": PAID, "S2": NO_ESI}, **slips)
		self.assertEqual(exits, {})

	def test_one_who_waited_is_judged_by_the_month_of_that_slip(self):
		# nothing paid in November, but covered in that contribution period: ESIC has them
		left = {"A": self.left("2026-12-20")}
		exits, _held = self.january(left, slips=(), before=("A",), figures={"A": UNPAID}, covered={"A"})
		self.assertEqual(exits, {"A": "2026-12-20"})
		self.assertEqual(self.covered_asked.call_args[0][1], NOVEMBER)
		# and last month's own slip by last month
		self.january({"A": self.left("2026-12-20")}, figures={"A": NO_ESI}, covered={"A"})
		self.assertEqual(self.covered_asked.call_args[0][1], DECEMBER)

	def test_the_ip_number_with_another_record_is_said_once(self):
		# said on the return of the month they left in; not again when the exit is told
		paid = [{"employee": "B", "ip_number": "11"}]
		self.january({"A": self.left("2026-12-20")}, slips=(), before=("A",), paid=paid)
		self.assertEqual(self.notes.same_ip, [])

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
		employees = {"A": self.left("2026-11-30"), "B": self.left("2026-12-20")}
		exits, _held = self.january(employees, slips=("A", "B"))
		self.assertEqual(exits, {"B": "2026-12-20"})
		# whichever record comes first
		employees = {"A": self.left("2026-12-20"), "B": self.left("2026-11-30")}
		exits, _held = self.january(employees, slips=("A", "B"))
		self.assertEqual(exits, {"A": "2026-12-20"})


class TestASupplementaryReturn(unittest.TestCase):
	"""A supplementary return carries what the filed returns of the month did not:
	the wages and shares that came since, and the days that came with them."""

	def supplementary(self, now, filed=(), later=()):
		def listed(doctype, **kwargs):
			if doctype == "ESI Monthly Contribution":
				return ["ESI-1"]
			return [frappe._dict(row) for row in filed]

		doc = frappe._dict(company="Company", wage_month=datetime.date(2027, 1, 1), name="ESI-2")
		self.said = []
		with (
			patch.object(frappe, "get_all", side_effect=listed),
			patch.object(esi, "_returns_made", return_value=[frappe._dict(row) for row in later]),
		):
			return esi._supplementary(doc, [dict(row) for row in now], self.said)

	def row(self, employee, wages, days, share=0, reason="", last_day=None, month=None, ip="11"):
		return {
			"employee": employee,
			"employee_name": employee.lower(),
			"ip_number": ip,
			"no_of_days": days,
			"total_wages": wages,
			"employee_contribution": share,
			"employer_contribution": 0,
			"reason_code_for_zero": reason,
			"last_working_day": last_day,
			"wage_month": month,
		}

	def figures(self, rows):
		return [(r["employee"], r["total_wages"], r["no_of_days"]) for r in rows]

	def told_since(self):
		return [line for line in self.said if "told ESIC" in line]

	def test_wages_that_grew_come_without_the_days_the_filed_return_carried(self):
		rest = self.supplementary([self.row("A", 14000, 26)], filed=[self.row("A", 12000, 26)])
		self.assertEqual(self.figures(rest), [("A", 2000, 0)])

	def test_days_paid_since_come_with_their_wages(self):
		# on the filed return without days (on leave, or told as having left) and paid since
		rest = self.supplementary([self.row("A", 4000, 10)], filed=[self.row("A", 0, 0, reason=esi.ON_LEAVE)])
		self.assertEqual(self.figures(rest), [("A", 4000, 10)])
		rest = self.supplementary([self.row("A", 14000, 26)], filed=[self.row("A", 6000, 12)])
		self.assertEqual(self.figures(rest), [("A", 8000, 14)])

	def test_someone_not_on_the_filed_return_comes_whole(self):
		rest = self.supplementary([self.row("A", 4000, 10)])
		self.assertEqual(self.figures(rest), [("A", 4000, 10)])
		self.assertEqual(self.told_since(), [])

	def test_wages_for_someone_the_filed_return_told_as_gone_are_named(self):
		# ESIC dropped them when the exit was told: the portal may not take the row
		gone = self.row("A", 0, 0, reason=esi.LEFT, last_day=datetime.date(2027, 1, 10))
		self.supplementary([self.row("A", 4000, 10)], filed=[gone])
		self.assertEqual(len(self.told_since()), 1)
		self.assertIn("A (a)", self.told_since()[0])

	def test_and_for_someone_a_later_months_return_told(self):
		told = self.row("A", 0, 0, reason=esi.LEFT, month=datetime.date(2027, 2, 1))
		self.supplementary([self.row("A", 4000, 10)], later=[told])
		self.assertIn("A (a)", self.told_since()[0])
		# under another record of the insured person
		told["employee"] = "B"
		self.supplementary([self.row("A", 4000, 10)], later=[told])
		self.assertIn("A (a)", self.told_since()[0])

	def test_an_exit_told_before_this_month_is_not_this_one(self):
		# told on December's return and taken on again since: January's wages are another service
		told = self.row("A", 0, 0, reason=esi.LEFT, month=DECEMBER)
		self.supplementary([self.row("A", 4000, 10)], later=[told])
		self.assertEqual(self.told_since(), [])

	def test_a_later_return_that_carried_wages_told_nothing(self):
		self.supplementary(
			[self.row("A", 4000, 10)], later=[self.row("A", 9000, 20, month=datetime.date(2027, 2, 1))]
		)
		self.assertEqual(self.told_since(), [])
