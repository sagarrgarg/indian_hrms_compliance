# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Hiring and Onboarding page: each figure counts what it says, and the list it opens counts
the same documents.

The documents are written straight to the database, in a company and branch of their own, so
the figures are exact and do not depend on the checks the hiring forms make on a save. Dates
are relative to today and sit well inside or well outside the period of the last 3 months.
"""

import frappe
from frappe.utils import add_days, getdate, now_datetime

from indian_hrms_compliance.api import hiring_dashboard
from indian_hrms_compliance.api.hiring_dashboard import (
	DEFAULT_PERIOD,
	TONE_ORDER,
	get_hiring_dashboard,
	get_scope,
	joined_by_requisition,
)
from indian_hrms_compliance.tests.utils import HRMSTestSuite, make_company_restricted_user, make_user

COMPANY = "_Test Hiring Co"
OTHER = "_Test Hiring Other Co"
BRANCH = "_Test Hiring Branch"
EMPTY_BRANCH = "_Test Hiring Empty Branch"
DEPT = "_Test Hiring Floor - _THC"
PERIOD = "last_3_months"

RESTRICTED = "hiring.dash.hr@example.com"
NOT_HR = "hiring.dash.staff@example.com"


def put(doctype, name, **fields):
	"""Write the row as it is: no validation, no hooks, rolled back with the test class."""
	if frappe.db.exists(doctype, name):
		return name
	if fields.get("creation"):
		fields.setdefault("modified", fields["creation"])
		fields.setdefault("owner", "Administrator")
		fields.setdefault("modified_by", "Administrator")
	frappe.get_doc({"doctype": doctype, "name": name, **fields}).db_insert()
	return name


def ago(days):
	return add_days(now_datetime(), -days)


def make_records(today):
	put("Company", COMPANY, company_name=COMPANY, abbr="_THC", default_currency="INR", country="India")
	put("Company", OTHER, company_name=OTHER, abbr="_THO", default_currency="INR", country="India")
	for branch in (BRANCH, EMPTY_BRANCH):
		put("Branch", branch, branch=branch)
	put("Department", DEPT, department_name="_Test Hiring Floor", company=COMPANY)
	here = {"company": COMPANY, "branch": BRANCH}

	# requisitions: one at each approval, one approved for three people, one filled in 10 days
	put(
		"Job Requisition",
		"_T-HIRE-REQ-P",
		status="Pending",
		no_of_positions=1,
		department=DEPT,
		posting_date=add_days(today, -10),
		creation=ago(10),
		**here,
	)
	put(
		"Job Requisition",
		"_T-HIRE-REQ-M",
		status="Waiting for MD",
		no_of_positions=1,
		department=DEPT,
		hr_approved_on=ago(2),
		**here,
	)
	put(
		"Job Requisition",
		"_T-HIRE-REQ-A",
		status="Open & Approved",
		no_of_positions=3,
		department=DEPT,
		md_approved_on=ago(40),
		job_opening="_T-HIRE-OPN-A",
		**here,
	)
	put(
		"Job Requisition",
		"_T-HIRE-REQ-F",
		status="Filled",
		no_of_positions=1,
		department=DEPT,
		posting_date=add_days(today, -20),
		md_approved_on=ago(12),
		completed_on=add_days(today, -2),
		job_opening="_T-HIRE-OPN-F",
		**here,
	)

	# openings: the approved one is open, with a pay band of 10,000 to 20,000 a month
	put(
		"Job Opening",
		"_T-HIRE-OPN-A",
		job_title="ZZ Line Operator",
		status="Open",
		company=COMPANY,
		location=BRANCH,
		job_requisition="_T-HIRE-REQ-A",
		vacancies=3,
		posted_on=ago(5),
		lower_range=10000,
		upper_range=20000,
		salary_per="Month",
	)
	put(
		"Job Opening",
		"_T-HIRE-OPN-F",
		job_title="ZZ Line Lead",
		status="Closed",
		company=COMPANY,
		location=BRANCH,
		job_requisition="_T-HIRE-REQ-F",
		posted_on=ago(15),
	)
	# a band a year: 1,20,000 to 2,40,000 is 10,000 to 20,000 a month
	put(
		"Job Opening",
		"_T-HIRE-OPN-Y",
		job_title="ZZ Packer",
		status="Closed",
		company=COMPANY,
		location=BRANCH,
		posted_on=ago(15),
		lower_range=120000,
		upper_range=240000,
		salary_per="Year",
	)

	for name, status, opening in (
		("1", "Open", "_T-HIRE-OPN-A"),
		("2", "Accepted", "_T-HIRE-OPN-A"),
		("3", "Accepted", "_T-HIRE-OPN-A"),
		("4", "Rejected", "_T-HIRE-OPN-A"),
		("5", "Hold", "_T-HIRE-OPN-A"),
		("6", "Shortlisted", "_T-HIRE-OPN-A"),
		("7", "Shortlisted", "_T-HIRE-OPN-A"),
		("F", "Accepted", "_T-HIRE-OPN-F"),
		("Y", "Shortlisted", "_T-HIRE-OPN-Y"),
	):
		put(
			"Job Applicant",
			f"_T-HIRE-APP-{name}",
			applicant_name=f"ZZ Candidate {name}",
			email_id=f"zz.candidate.{name.lower()}@hiring-test.example.com",
			status=status,
			job_title=opening,
		)

	def offer(name, status, docstatus=1, **fields):
		put(
			"Job Offer",
			f"_T-HIRE-OFF-{name}",
			job_applicant=f"_T-HIRE-APP-{name}",
			applicant_name=f"ZZ Candidate {name}",
			applicant_email=f"zz.candidate.{name.lower()}@hiring-test.example.com",
			status=status,
			docstatus=docstatus,
			offer_date=fields.pop("offer_date", today),
			**here,
			**fields,
		)

	offer("2", "Accepted", date_of_joining=today)
	offer("3", "Accepted", date_of_joining=add_days(today, -1))
	offer("4", "Rejected")
	# "Lapsed" is written even on a site whose Job Offer does not list it yet
	offer("5", "Lapsed")
	offer("6", "Awaiting Response", offer_date=add_days(today, -3), offer_valid_till=add_days(today, -1))
	# above the band (the offer marks it on save): 7 waits for approval, Y has both
	offer("7", "Draft", docstatus=0, gross=50000, above_band=1, band_approved_by="Administrator")
	offer(
		"Y",
		"Draft",
		docstatus=0,
		gross=25000,
		above_band=1,
		band_approved_by="Administrator",
		band_md_approved_by="Administrator",
	)
	offer("F", "Accepted", date_of_joining=add_days(today, -2))
	put(
		"Job Offer",
		"_T-HIRE-OFF-OLD",
		applicant_name="ZZ Candidate Old",
		status="Rejected",
		docstatus=1,
		offer_date=add_days(today, -200),
		**here,
	)

	def employee(name, **fields):
		put(
			"Employee",
			f"_T-HIRE-EMP-{name}",
			first_name=f"ZZ Hire {name}",
			employee_name=f"ZZ Hire {name}",
			gender="Female",
			date_of_birth="1995-04-12",
			status="Active",
			**{"company": COMPANY, "branch": BRANCH, **fields},
		)

	# one joined through the offer and its applicant, one through the applicant only
	employee("2", date_of_joining=today, job_applicant="_T-HIRE-APP-2", job_offer="_T-HIRE-OFF-2")
	employee("F", date_of_joining=add_days(today, -2), job_applicant="_T-HIRE-APP-F")
	employee("OLD", date_of_joining=add_days(today, -200))
	employee("LEAVE", date_of_joining="2024-01-01", relieving_date=add_days(today, 20))

	# joining forms: one at each status
	for name, status, fields in (
		("D", "Draft", {"creation": ago(1)}),
		("V", "Pending Verification", {"submitted_on": ago(9)}),
		("OK", "Verified", {"verified_on": ago(1)}),
		("C", "Converted", {}),
	):
		put(
			"Employee Onboarding Application",
			f"_T-HIRE-ONB-{name}",
			first_name=f"ZZ Joiner {name}",
			personal_email=f"zz.joiner.{name.lower()}@hiring-test.example.com",
			status=status,
			target_company=COMPANY,
			target_branch=BRANCH,
			**fields,
		)

	# the onboarding of the one who joined: one task late, one done, one not due yet
	put("Project", "_T-HIRE-PROJ-1", project_name="ZZ Onboarding One", company=COMPANY, status="Open")
	put(
		"Employee Onboarding",
		"_T-HIRE-EO-1",
		job_applicant="_T-HIRE-APP-2",
		job_offer="_T-HIRE-OFF-2",
		employee_name="ZZ Hire 2",
		company=COMPANY,
		project="_T-HIRE-PROJ-1",
		boarding_status="In Process",
		date_of_joining=today,
		docstatus=1,
	)
	for name, status, due in (
		("1", "Open", add_days(today, -3)),
		("2", "Completed", add_days(today, -5)),
		("3", "Working", add_days(today, 5)),
	):
		put(
			"Task",
			f"_T-HIRE-TASK-{name}",
			subject=f"ZZ Induction {name}",
			project="_T-HIRE-PROJ-1",
			status=status,
			exp_end_date=due,
			company=COMPANY,
		)

	# the other company: one of each, none of which may show for the first
	there = {"company": OTHER}
	put("Job Requisition", "_T-HIRE-REQ-X", status="Pending", no_of_positions=1, creation=ago(1), **there)
	put("Job Opening", "_T-HIRE-OPN-X", job_title="ZZ Other", status="Open", posted_on=ago(1), **there)
	put(
		"Job Applicant",
		"_T-HIRE-APP-X",
		applicant_name="ZZ Candidate X",
		email_id="zz.candidate.x@hiring-test.example.com",
		status="Open",
		job_title="_T-HIRE-OPN-X",
	)
	put(
		"Job Offer",
		"_T-HIRE-OFF-X",
		job_applicant="_T-HIRE-APP-X",
		status="Awaiting Response",
		docstatus=1,
		offer_date=today,
		**there,
	)
	employee("X", date_of_joining=today, company=OTHER, branch=None)
	put(
		"Employee Onboarding Application",
		"_T-HIRE-ONB-X",
		first_name="ZZ Joiner X",
		status="Pending Verification",
		submitted_on=ago(1),
		target_company=OTHER,
	)
	put("Project", "_T-HIRE-PROJ-X", project_name="ZZ Onboarding X", company=OTHER, status="Open")
	put(
		"Employee Onboarding",
		"_T-HIRE-EO-X",
		job_applicant="_T-HIRE-APP-X",
		company=OTHER,
		project="_T-HIRE-PROJ-X",
		docstatus=1,
	)
	put(
		"Task",
		"_T-HIRE-TASK-X",
		subject="ZZ Induction X",
		project="_T-HIRE-PROJ-X",
		status="Open",
		exp_end_date=add_days(today, -1),
		company=OTHER,
	)


def figures(payload):
	"""Every figure of the page with the count its link must reproduce."""
	for step in payload["steps"]:
		yield f"step {step['key']}", step["count"], step["route"]
	for tile in payload["tiles"]:
		yield f"tile {tile['key']}", tile["count"], tile["route"]
	for chart in payload["charts"]:
		for point in chart["points"]:
			yield f"chart {chart['key']}: {point['label']}", point["value"], point["route"]
	for row in payload["actions"]:
		yield f"waiting {row['key']}", row["count"], row["route"]


class TestHiringDashboard(HRMSTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# a payload built from these rows must not outlive them in the cache
		cls.addClassCleanup(frappe.cache.delete_value, hiring_dashboard.CACHE_KEY)
		frappe.set_user("Administrator")
		cls.today = getdate()
		make_records(cls.today)
		cls.payload = get_hiring_dashboard(company=COMPANY, period=PERIOD, refresh=1)
		cls.steps = {step["key"]: step for step in cls.payload["steps"]}
		cls.tiles = {tile["key"]: tile for tile in cls.payload["tiles"]}
		cls.charts = {chart["key"]: chart for chart in cls.payload["charts"]}
		cls.actions = {row["key"]: row for row in cls.payload["actions"]}

	def tearDown(self):
		frappe.set_user("Administrator")

	# ------------------------------------------------------------------ links

	def test_every_figure_opens_the_documents_it_counted(self):
		for name, count, route in figures(self.payload):
			with self.subTest(figure=name):
				if route["type"] == "List":
					self.assertEqual(frappe.db.count(route["doctype"], route["filters"]), count)
				else:
					self.assertEqual(route["type"], "Names")
					self.assertEqual(len(route["names"]), count)
					self.assertEqual(
						frappe.db.count(route["doctype"], {"name": ("in", route["names"] or [""])}), count
					)

	def test_no_part_of_the_page_failed(self):
		self.assertEqual(len(self.payload["steps"]), len(hiring_dashboard.STEPS))
		self.assertEqual(len(self.payload["tiles"]), len(hiring_dashboard.TILES))
		self.assertEqual(len(self.payload["charts"]), len(hiring_dashboard.CHARTS))

	# ------------------------------------------------------------------ steps

	def test_each_step_counts_what_waits_there(self):
		counts = {key: step["count"] for key, step in self.steps.items()}
		self.assertEqual(
			counts,
			{
				"hr_head": 1,
				"md": 1,
				"opening": 1,
				# Open, Hold and three Shortlisted
				"applicants": 5,
				# the two drafts
				"offer": 2,
				"accept": 1,
				"form": 1,
				"verify": 1,
				# Open and Working, not Completed
				"tasks": 2,
				"employee": 1,
			},
		)
		self.assertEqual([step["key"] for step in self.payload["steps"]][:2], ["hr_head", "md"])

	def test_a_step_waiting_over_a_week_turns_red(self):
		self.assertEqual((self.steps["hr_head"]["oldest_days"], self.steps["hr_head"]["tone"]), (10, "red"))
		self.assertEqual((self.steps["verify"]["oldest_days"], self.steps["verify"]["tone"]), (9, "red"))
		self.assertEqual((self.steps["md"]["oldest_days"], self.steps["md"]["tone"]), (2, "amber"))
		self.assertEqual(self.steps["accept"]["oldest_days"], 3)
		self.assertEqual(self.steps["opening"]["oldest_days"], 5)

	def test_tasks_are_aged_by_how_late_they_are(self):
		tasks = self.steps["tasks"]
		self.assertEqual((tasks["oldest_days"], tasks["tone"]), (3, "amber"))
		self.assertIn("late", tasks["age_text"])

	def test_every_step_says_who_acts_and_what_to_do(self):
		for step in self.payload["steps"]:
			with self.subTest(step=step["key"]):
				self.assertTrue(step["who"])
				self.assertTrue(step["next"])

	# ---------------------------------------------------------------- figures

	def test_open_positions_are_asked_for_less_joined(self):
		tile = self.tiles["open_positions"]
		# three asked for on the approved requisition, one joined through its opening
		self.assertEqual((tile["value"], tile["count"]), (2, 1))
		self.assertEqual(
			joined_by_requisition(["_T-HIRE-REQ-A", "_T-HIRE-REQ-F", "_T-HIRE-REQ-P"]),
			{"_T-HIRE-REQ-A": 1, "_T-HIRE-REQ-F": 1},
		)

	def test_offers(self):
		awaiting = self.tiles["awaiting_reply"]
		self.assertEqual((awaiting["count"], awaiting["tone"]), (1, "red"))
		self.assertIn("1", awaiting["sub"])
		# joined through the offer (2) and through the applicant (F); 3 has not joined
		self.assertEqual(self.tiles["accepted_not_joined"]["route"]["names"], ["_T-HIRE-OFF-3"])
		self.assertEqual(self.tiles["lost"]["count"], 1)

	def test_acceptance_rate_is_of_the_answered_offers_of_the_period(self):
		tile = self.tiles["acceptance_rate"]
		# Accepted 2, 3 and F; Rejected 4; Lapsed 5. The offer of 200 days ago is not in the period.
		self.assertEqual((tile["count"], tile["accepted"], tile["value"]), (5, 3, 60))
		self.assertEqual(tile["fmt"], "percent")

	def test_time_to_fill_runs_from_the_mds_approval(self):
		tile = self.tiles["time_to_fill"]
		self.assertEqual((tile["count"], tile["value"], tile["fmt"]), (1, 10.0, "days"))

	def test_joined_and_overdue_tasks(self):
		self.assertEqual(self.tiles["joined"]["count"], 2)
		self.assertEqual(self.tiles["tasks_overdue"]["count"], 1)

	# ----------------------------------------------------------------- charts

	def test_the_funnel(self):
		funnel = self.charts["funnel"]
		self.assertEqual(
			dict(zip(funnel["labels"], funnel["values"], strict=True)),
			{"Applicants": 9, "Offers made": 6, "Offers accepted": 3, "Joined": 2},
		)

	def test_joiners_per_month_cover_twelve_months(self):
		joiners = self.charts["joiners"]
		self.assertEqual(len(joiners["values"]), 12)
		# today, two days ago and two hundred days ago; not the one who joined in 2024
		self.assertEqual(sum(joiners["values"]), 3)

	def test_open_requisitions_by_department(self):
		departments = self.charts["departments"]
		self.assertEqual(dict(zip(departments["labels"], departments["values"], strict=True)), {DEPT: 3})

	# ----------------------------------------------------------- waiting list

	def test_the_waiting_list(self):
		names = {key: row["route"].get("names") for key, row in self.actions.items()}
		counts = {key: row["count"] for key, row in self.actions.items()}
		self.assertEqual(
			counts,
			{
				"hr_head": 1,
				"md": 1,
				"slow_to_fill": 1,
				"no_replacement": 1,
				"above_band": 1,
				"offer_expired": 1,
				"joining_date_passed": 1,
				"no_joining_form": 1,
				"forms_to_check": 1,
				"to_make_employees": 1,
				"tasks_overdue": 1,
			},
		)
		# approved by the HR Head only: still waiting; approved by both: not listed
		self.assertEqual(names["above_band"], ["_T-HIRE-OFF-7"])
		self.assertEqual(names["joining_date_passed"], ["_T-HIRE-OFF-3"])
		self.assertEqual(names["no_joining_form"], ["_T-HIRE-OFF-3"])
		self.assertEqual(names["no_replacement"], ["_T-HIRE-EMP-LEAVE"])
		self.assertEqual(self.actions["hr_head"]["tone"], "red")
		self.assertEqual(self.actions["md"]["tone"], "amber")

	def test_urgent_rows_come_first(self):
		order = [TONE_ORDER.get(row["tone"], 3) for row in self.payload["actions"]]
		self.assertEqual(order, sorted(order))

	# ------------------------------------------------------------------ scope

	def test_another_company_counts_only_its_own(self):
		other = get_hiring_dashboard(company=OTHER, period=PERIOD, refresh=1)
		steps = {step["key"]: step["count"] for step in other["steps"]}
		self.assertEqual(
			(steps["hr_head"], steps["opening"], steps["applicants"], steps["accept"], steps["verify"]),
			(1, 1, 1, 1, 1),
		)
		self.assertEqual(steps["tasks"], 1)
		tiles = {tile["key"]: tile for tile in other["tiles"]}
		self.assertEqual((tiles["joined"]["count"], tiles["tasks_overdue"]["count"]), (1, 1))
		for name, count, route in figures(other):
			if route["type"] == "List":
				with self.subTest(figure=name):
					self.assertEqual(frappe.db.count(route["doctype"], route["filters"]), count)

	def test_a_branch_with_nothing_in_it_counts_nothing(self):
		empty = get_hiring_dashboard(company=COMPANY, branch=EMPTY_BRANCH, period=PERIOD, refresh=1)
		self.assertEqual([step["count"] for step in empty["steps"]], [0] * len(hiring_dashboard.STEPS))
		self.assertEqual([tile["count"] for tile in empty["tiles"]], [0] * len(hiring_dashboard.TILES))
		self.assertEqual(empty["actions"], [])

	def test_a_user_limited_to_one_company_sees_that_company(self):
		make_company_restricted_user(RESTRICTED, COMPANY, "HR Manager")
		frappe.set_user(RESTRICTED)
		self.assertRaises(frappe.PermissionError, get_hiring_dashboard, company=OTHER, refresh=1)
		mine = get_hiring_dashboard(period=PERIOD, refresh=1)
		self.assertEqual(mine["companies"], [COMPANY])
		self.assertEqual({step["key"]: step["count"] for step in mine["steps"]}["hr_head"], 1)

	def test_only_hr_may_open_it(self):
		make_user(NOT_HR, "Employee")
		frappe.set_user(NOT_HR)
		self.assertRaises(frappe.PermissionError, get_hiring_dashboard, company=COMPANY, refresh=1)

	def test_the_payload_is_served_from_the_cache_until_refreshed(self):
		again = get_hiring_dashboard(company=COMPANY, period=PERIOD)
		self.assertEqual(again["as_of"], self.payload["as_of"])
		self.assertEqual(again["steps"], self.payload["steps"])

	def test_the_period(self):
		this_month = get_scope(COMPANY, None, "this_month")
		self.assertEqual(this_month.period_start, getdate(self.today.replace(day=1)))
		self.assertEqual(this_month.period_end, self.today)
		self.assertEqual(get_scope(COMPANY, None, "next_century").period, DEFAULT_PERIOD)
		year = get_scope(COMPANY, None, "last_12_months")
		self.assertEqual(year.period_start.day, 1)
		self.assertEqual(
			(self.today.year - year.period_start.year) * 12 + self.today.month - year.period_start.month, 11
		)
