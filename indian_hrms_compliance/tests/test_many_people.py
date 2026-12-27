# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A page over a few hundred people reads what it needs once, not once a person, and shows the
same figures as when each person is asked for alone."""

import random
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, getdate, today

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import employee_access, request_approvers, work
from indian_hrms_compliance.hr.dashboard_chart_source.employees_by_age import employees_by_age
from indian_hrms_compliance.hr.dashboard_chart_source.hiring_vs_attrition_count import (
	hiring_vs_attrition_count,
)
from indian_hrms_compliance.hr.doctype.leave_application import leave_application as leave
from indian_hrms_compliance.hr.doctype.pwa_notification.pwa_notification import PWANotification
from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
	get_mapping_for_company,
)
from indian_hrms_compliance.hr.employee_facts import fact, read_once
from indian_hrms_compliance.hr.leave_book import LeaveBook
from indian_hrms_compliance.hr.report.employee_analytics import employee_analytics
from indian_hrms_compliance.hr.report.employee_birthday import employee_birthday
from indian_hrms_compliance.hr.report.employee_leave_balance import employee_leave_balance
from indian_hrms_compliance.hr.report.employee_leave_balance_summary import employee_leave_balance_summary
from indian_hrms_compliance.hr.report.monthly_attendance_sheet import monthly_attendance_sheet as sheet_report
from indian_hrms_compliance.mixins.pwa_notifications import tell_quietly
from indian_hrms_compliance.overrides import esi_generator as esi
from indian_hrms_compliance.overrides import pf_ecr_generator as pf
from indian_hrms_compliance.payroll.report.salary_bank_statement import salary_bank_statement
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD
from indian_hrms_compliance.tests.test_work import ANNA, BINA, WorkFixtures

KINDS = ("ZZ Book Casual", "ZZ Book Earned")


@contextmanager
def queries():
	"""The text of every query sent while inside."""
	sent, send = [], frappe.db.sql

	def counted(query, *args, **kwargs):
		sent.append(str(query))
		return send(query, *args, **kwargs)

	with patch.object(frappe.db, "sql", counted):
		yield sent


class Counting(WorkFixtures):
	def grows(self, ask, few, many):
		"""How many more queries `ask` needs for many than for few."""
		ask(many)  # what is read once for the whole site is known by now
		counts = []
		for people in (few, many):
			frappe.local.request_cache.clear()
			with queries() as sent:
				ask(people)
			counts.append(len(sent))
		self.assertGreater(counts[0], 0)
		return counts[1] - counts[0]


class TestLeaveBook(Counting):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for kind in KINDS:
			frappe.get_doc(
				{
					"doctype": "Leave Type",
					"leave_type_name": kind,
					"include_holiday": int(kind == KINDS[1]),
				}
			).insert()
		cls.people = [cls.anna, cls.bina, cls.carl]
		cls.serial = 0
		cls.holiday_lists()
		rng = random.Random(7)
		for person in cls.people:
			for kind in KINDS:
				cls.ledger_of(person, kind, rng)

	@classmethod
	def row(cls, doctype, **values):
		cls.serial += 1
		doc = frappe.new_doc(doctype)
		doc.update({"company": cls.company, "docstatus": 1, **values})
		doc.name = f"ZZBOOK-{cls.serial:05d}"
		doc.db_insert()
		return doc.name

	@classmethod
	def holiday_lists(cls):
		"""Sundays off; Saturdays as well; from one to the other in the middle of a leave."""
		for name, days in (("ZZ Book One Day", (6,)), ("ZZ Book Two Days", (5, 6))):
			doc = frappe.new_doc("Holiday List")
			doc.update({"holiday_list_name": name, "from_date": "2025-01-01", "to_date": "2026-12-31"})
			for n in range(730):
				day = add_days(getdate("2025-01-01"), n)
				if day.weekday() in days:
					doc.append("holidays", {"holiday_date": day, "description": "ZZ", "weekly_off": 1})
			doc.insert()
		for person, name in zip(
			cls.people, ("ZZ Book One Day", "ZZ Book Two Days", "ZZ Book One Day"), strict=True
		):
			frappe.db.delete("Holiday List Assignment", {"assigned_to": person})
			frappe.db.set_value("Employee", person, "holiday_list", name)
		cls.row(
			"Holiday List Assignment",
			applicable_for="Employee",
			assigned_to=cls.carl,
			holiday_list="ZZ Book Two Days",
			from_date="2026-02-07",
		)

	@classmethod
	def ledger_of(cls, employee, kind, rng):
		"""Two years of leave: allocations with leave carried into the second, taken, encashed,
		expired by the job and by hand."""
		about = {"employee": employee, "leave_type": kind}

		def entry(**values):
			cls.row("Leave Ledger Entry", **about, **{"transaction_type": "Leave Allocation", **values})

		for year in (2025, 2026):
			first, last = f"{year}-01-01", f"{year}-12-31"
			given = rng.randint(10, 20)
			allocation = cls.row(
				"Leave Allocation", **about, from_date=first, to_date=last, new_leaves_allocated=given
			)
			entry(transaction_name=allocation, from_date=first, to_date=last, leaves=given)
			if year == 2026:
				carried, until = rng.randint(1, 8), f"2026-0{rng.randint(3, 6)}-28"
				entry(
					transaction_name=allocation,
					from_date=first,
					to_date=until,
					leaves=carried,
					is_carry_forward=1,
				)
				entry(
					transaction_name=allocation,
					from_date=until,
					to_date=until,
					leaves=-rng.randint(0, carried),
					is_carry_forward=1,
					is_expired=1,
				)
			for _ in range(rng.randint(3, 7)):
				start = add_days(first, rng.randint(0, 355))
				end = add_days(start, rng.randint(0, 9))
				entry(
					transaction_type="Leave Application",
					transaction_name=None,
					from_date=start,
					to_date=end,
					leaves=-(1 + (getdate(end) - getdate(start)).days),
				)
			if year == 2026:
				# over the first day of the report below, with a half day on either side of it, and
				# over the day the carried leave ends
				half = rng.choice(("2026-02-07", "2026-02-12"))
				taken = cls.row(
					"Leave Application",
					**about,
					from_date="2026-02-05",
					to_date="2026-02-13",
					half_day_date=half,
				)
				for name, start, end, days in (
					(taken, "2026-02-05", "2026-02-13", 8.5),
					(None, add_days(until, -3), add_days(until, 9), 13),
				):
					entry(
						transaction_type="Leave Application",
						transaction_name=name,
						from_date=start,
						to_date=end,
						leaves=-days,
					)
			if rng.random() < 0.6:
				day = f"{year}-08-15"
				entry(
					transaction_type="Leave Encashment",
					transaction_name=None,
					from_date=day,
					to_date=day,
					leaves=-2,
				)
			if rng.random() < 0.6:
				entry(
					transaction_name=allocation,
					from_date=f"{year}-10-01",
					to_date=f"{year}-10-01",
					leaves=-1,
					is_expired=1,
				)
		# a cancelled one counts for nothing
		entry(
			transaction_type="Leave Application",
			transaction_name=None,
			from_date="2026-02-01",
			to_date="2026-02-05",
			leaves=-5,
			docstatus=2,
		)

	def test_every_figure_is_the_one_of_the_person_alone(self):
		book = LeaveBook(self.people)
		seen = set()
		for employee in self.people:
			for kind in KINDS:
				for step in range(0, 24):
					day = add_days(add_months("2025-01-10", step), step)
					alone = leave.get_leave_allocation_records(employee, day).get(kind)
					self.assertEqual(book.allocations(employee, day).get(kind), alone)
					for whole in (False, True):
						values = [
							leave.leave_balance_on(
								employee,
								kind,
								day,
								to_date=alone.to_date if alone else day,
								consider_all_leaves_in_the_allocation_period=whole,
								**extra,
							)
							for extra in ({}, {"book": book})
						]
						self.assertEqual(values[0], values[1], (employee, kind, day, whole))
						seen.add(values[0])
					for last in (add_days(day, 20), add_days(day, 400)):
						asked = (employee, kind, getdate(day), getdate(last))
						self.assertEqual(
							leave.get_leaves_for_period(*asked, book=book),
							leave.get_leaves_for_period(*asked),
						)
						self.assertEqual(
							leave.get_manually_expired_leaves(*asked, book=book),
							leave.get_manually_expired_leaves(*asked),
						)
						until = (employee, kind, getdate(last), getdate(day))
						self.assertEqual(
							leave.get_allocation_expiry_for_cf_leaves(*until, book=book),
							leave.get_allocation_expiry_for_cf_leaves(*until),
						)
		self.assertGreater(len(seen), 20)  # the ledgers above are worth comparing

	def test_the_days_at_the_edges(self):
		book = LeaveBook(self.people)
		rows = frappe.get_all(
			"Leave Ledger Entry",
			filters={"employee": ("in", self.people), "leave_type": ("in", KINDS), "docstatus": 1},
			fields=["employee", "leave_type", "from_date", "to_date"],
		)
		inside = 0
		for row in rows:
			about = (row.employee, row.leave_type)
			for first, last in (
				(row.from_date, row.to_date),
				(add_days(row.from_date, 1), add_days(row.to_date, -1)),
				(add_days(row.from_date, -3), row.from_date),
				(row.to_date, add_days(row.to_date, 3)),
			):
				if first > last:
					continue
				inside += first > row.from_date and last < row.to_date
				for ask in (leave.get_leaves_for_period, leave.get_manually_expired_leaves):
					self.assertEqual(ask(*about, first, last, book=book), ask(*about, first, last))
				ask = leave.get_allocation_expiry_for_cf_leaves
				self.assertEqual(ask(*about, last, first, book=book), ask(*about, last, first))
		self.assertGreater(inside, 5)

	def test_asking_twice_gives_the_same(self):
		# the caller cuts the dates of a leave to the period it asks for
		book = LeaveBook(self.people)
		first = leave.get_leaves_for_period(self.anna, KINDS[0], "2026-03-03", "2026-03-20", book=book)
		self.assertEqual(
			leave.get_leaves_for_period(self.anna, KINDS[0], "2025-01-01", "2026-12-31", book=book),
			leave.get_leaves_for_period(self.anna, KINDS[0], "2025-01-01", "2026-12-31"),
		)
		self.assertEqual(
			leave.get_leaves_for_period(self.anna, KINDS[0], "2026-03-03", "2026-03-20", book=book), first
		)

	def test_a_book_of_nobody(self):
		self.assertEqual(LeaveBook([]).allocations(self.anna, "2026-05-05"), {})

	def test_holidays_are_left_out_unless_the_type_counts_them(self):
		book = LeaveBook(self.people)
		period = ("2026-01-01", "2026-03-31")
		casual, earned = (book.holidays(self.anna, kind, *period) for kind in KINDS)
		self.assertEqual(casual, leave.get_holidays(self.anna, *period))
		self.assertEqual(casual, 13)  # Sundays
		# the list of the third person changes on 7 February
		self.assertEqual(book.holidays(self.carl, KINDS[0], "2026-02-01", "2026-02-15"), 1 + 4)
		self.assertEqual(earned, 0)
		# somebody without a holiday list does not stop the report about everybody
		book._holidays.pop(self.anna)
		self.assertEqual(book.holidays(self.anna, KINDS[0], *period), 0)

	def test_the_summary_says_what_the_leave_page_says(self):
		filters = frappe._dict(company=self.company, date="2026-05-20", employee_status="Active")
		columns, data = employee_leave_balance_summary.execute(filters)
		kinds = [column.split(":")[0] for column in columns[3:]]
		found = {row[0]: dict(zip(kinds, row[3:], strict=True)) for row in data}
		for employee in self.people:
			said = leave.get_leave_details(employee, "2026-05-20")["leave_allocation"]
			for kind in KINDS:
				self.assertEqual(found[employee][kind], said[kind]["remaining_leaves"])

	def test_the_balance_report_adds_up(self):
		filters = frappe._dict(company=self.company, from_date="2026-02-10", to_date="2026-09-30")
		rows = {
			(row.employee, row.leave_type): row
			for row in employee_leave_balance.get_data(filters)
			if row.get("employee")
		}
		for employee in self.people:
			for kind in KINDS:
				row = rows[(employee, kind)]
				self.assertEqual(
					row.opening_balance,
					leave.leave_balance_on(employee, kind, add_days(filters.from_date, -1)),
				)
				self.assertEqual(
					row.leaves_taken,
					-leave.get_leaves_for_period(employee, kind, filters.from_date, filters.to_date),
				)

	def test_more_people_ask_no_more(self):
		def summary(people):
			filters = {"company": self.company, "date": "2026-05-20", "employee": ("in", people)}
			employee_leave_balance_summary.get_data(frappe._dict(filters), list(KINDS))

		def balance(people):
			filters = {
				"company": self.company,
				"from_date": "2026-02-10",
				"to_date": "2026-09-30",
				"employee": ("in", people),
			}
			employee_leave_balance.get_data(frappe._dict(filters))

		with queries() as sent:
			balance(self.people)
		self.assertTrue(any("tabHoliday" in query for query in sent))  # leaves cross the period
		self.assertEqual(self.grows(summary, self.people[:1], self.people), 0)
		self.assertEqual(self.grows(balance, self.people[:1], self.people), 0)


class TestStatutoryRegisters(Counting):
	def setUp(self):
		super().setUp()
		for n, employee in enumerate((self.anna, self.bina, self.carl)):
			frappe.db.set_value(
				"Employee",
				employee,
				{
					"uan_number": f"10000000000{n}",
					"esic_ip_number": f"310000000{n}",
					"eps_member": int(n != 1),
					"date_of_birth": "1950-01-01" if n == 2 else "1990-01-01",
				},
				update_modified=False,
			)

	def slips(self, people):
		return [
			frappe._dict(
				name=f"ZZSLIP-{employee}",
				employee=employee,
				employee_name=employee,
				start_date=getdate("2026-10-01"),
				earnings=[frappe._dict(salary_component="Basic", amount=15000, default_amount=15000)],
				deductions=[
					frappe._dict(salary_component="Provident Fund", amount=1800),
					frappe._dict(salary_component="Employee State Insurance", amount=113),
				],
				payment_days=31,
				total_working_days=31,
				leave_without_pay=0,
				absent_days=0,
				gross_pay=15000,
			)
			for employee in people
		]

	def rows(self, module, build, people):
		slips = self.slips(people)
		by_name = {slip.name: slip for slip in slips}
		mapping = frappe._dict(
			basic_component="Basic",
			pf_employee_component="Provident Fund",
			esi_employee_component="Employee State Insurance",
		)
		with (
			patch.object(module, "_get_eligible_salary_slips", return_value=slips),
			patch.object(module, "slips_with_rows", side_effect=lambda names: [by_name[n] for n in names]),
		):
			return {row["employee"]: row for row in build(self.company, "2026-10-01", mapping=mapping)[0]}

	def test_each_register_has_the_facts_of_each_person(self):
		people = (self.anna, self.bina, self.carl)
		provident = self.rows(pf, pf.build_pf_ecr_rows, people)
		self.assertEqual([provident[p]["uan"] for p in people], [f"10000000000{n}" for n in range(3)])
		# not a pension member; past 58
		self.assertEqual([bool(provident[p]["eps_contribution"]) for p in people], [True, False, False])
		insured = self.rows(esi, esi.build_esi_rows, people)
		self.assertEqual([insured[p]["ip_number"] for p in people], [f"310000000{n}" for n in range(3)])

	def test_more_people_ask_no_more(self):
		for module, build in ((pf, pf.build_pf_ecr_rows), (esi, esi.build_esi_rows)):
			more = self.grows(
				lambda people, module=module, build=build: self.rows(module, build, people),
				[self.anna],
				[self.anna, self.bina, self.carl],
			)
			self.assertEqual(more, 0, build.__name__)

	def test_more_who_may_have_left_ask_no_more(self):
		everybody = [self.anna, self.bina, self.carl]
		for employee in everybody:
			slip = frappe.new_doc("Salary Slip")
			slip.update({"employee": employee, "company": self.company, "start_date": "2026-09-01"})
			slip.name = f"ZZLAST-{employee}"
			slip.db_insert()

		def leavers(people):
			frappe.db.set_value("Salary Slip", {"name": ("like", "ZZLAST-%")}, "docstatus", 0)
			frappe.db.set_value(
				"Salary Slip", {"name": ("in", [f"ZZLAST-{p}" for p in people])}, "docstatus", 1
			)
			self.rows(esi, esi.build_esi_rows, [])

		self.assertEqual(self.grows(leavers, [self.anna], everybody), 0)

	def test_facts_are_read_once_and_only_inside(self):
		with read_once([self.anna, self.bina]):
			with queries() as sent:
				self.assertEqual(fact(self.anna, "uan_number"), "100000000000")
				self.assertFalse(pf.eps_eligible(self.bina, getdate("2026-10-01")))
			self.assertEqual(sent, [])
			# somebody who is not on the list is asked for alone
			self.assertEqual(fact(self.carl, "uan_number"), "100000000002")
			with read_once([self.carl]):
				pass
			with queries() as sent:
				fact(self.anna, "uan_number")
			self.assertEqual(sent, [])
		frappe.db.set_value("Employee", self.anna, "uan_number", "999999999999")
		self.assertEqual(fact(self.anna, "uan_number"), "999999999999")

	def test_an_error_inside_leaves_nothing_behind(self):
		with self.assertRaises(ValueError), read_once([self.anna]):
			raise ValueError
		self.assertFalse(frappe.flags.employee_facts)


class TestWhoseWork(Counting):
	def test_the_kras_of_a_person_a_stand_in_and_the_accountable_one(self):
		self.sheet(self.anna, {self.gst: 60, self.tds: 40}, backup=self.bina)
		self.sheet(self.carl, {self.bills: 100})
		mine = {self.gst, self.tds, self.bills}
		self.assertEqual(work.kras_around(self.anna) & mine, {self.gst, self.tds})
		self.assertEqual(work.kras_around(self.bina) & mine, {self.gst, self.tds})
		self.assertEqual(work.kras_around(self.carl) & mine, {self.bills})
		self.assertEqual(work.kras_around(self.manager) & mine, mine)

	def test_a_stand_in_of_an_assignment_that_is_over(self):
		self.sheet(self.anna, {self.gst: 100}, backup=self.bina)
		self.sheet(self.anna, {self.tds: 100}, from_date=today())
		self.assertNotIn(self.gst, work.kras_around(self.bina))

	def test_about_oneself(self):
		about = request_approvers.is_about
		frappe.local.request_cache.clear()
		self.assertTrue(about(frappe._dict(employee=self.anna), ANNA))
		self.assertFalse(about(frappe._dict(employee=self.anna), BINA))
		self.assertTrue(about(frappe._dict(raised_by=self.carl, employee_responsible=self.bina), BINA))
		self.assertFalse(about(frappe._dict(), BINA))
		with queries() as sent:
			about(frappe._dict(employee=self.anna), ANNA)
		self.assertEqual(len(sent), 1)

	def test_the_inbox_of_grievances_asks_once_and_leaves_out_my_own(self):
		frappe.db.set_value("Employee", self.carl, "user_id", HR_HEAD)

		def inbox(raised):
			frappe.db.delete("Employee Grievance")
			for n, (by, about) in enumerate(raised):
				doc = frappe.new_doc("Employee Grievance")
				doc.update(
					{"raised_by": by, "employee_responsible": about, "subject": "ZZ", "status": "Open"}
				)
				doc.update({"name": f"ZZGRV-{n}", "date": today()})
				doc.db_insert()
			with queries() as sent:
				names = {row["name"] for row in api._pending_grievance_approvals(HR_HEAD)}
			return names, len(sent)

		inbox([])  # what is read once for the whole site is known by now
		one, few = inbox([(self.anna, self.bina)])
		all_of_them, many = inbox(
			[(self.anna, self.bina)] * 4 + [(self.carl, self.bina), (self.anna, self.carl)]
		)
		self.assertEqual(one, {"ZZGRV-0"})
		self.assertEqual(all_of_them, {f"ZZGRV-{n}" for n in range(4)})
		self.assertEqual(few, many)

	def test_a_login_linked_a_moment_ago_counts(self):
		mine = frappe._dict(employee=self.carl)
		frappe.db.set_value("Employee", self.bina, "user_id", None)
		self.assertFalse(request_approvers.is_about(mine, BINA))
		frappe.db.set_value("Employee", self.carl, "user_id", BINA)
		self.assertTrue(request_approvers.is_about(mine, BINA))


class TestNotices(WorkFixtures):
	def test_a_notice_arrives(self):
		notice = tell_quietly(ANNA, "ZZ told", "Employee", self.anna)
		self.assertEqual(
			frappe.db.get_value(
				"PWA Notification", notice.name, ["to_user", "from_user", "reference_document_name"]
			),
			(ANNA, "Administrator", self.anna),
		)
		self.assertEqual(tell_quietly(ANNA, "ZZ", "Employee", None, from_user=BINA).from_user, BINA)

	def test_one_that_fails_stops_nothing_and_shows_nothing(self):
		frappe.local.message_log = []
		frappe.msgprint("ZZ from before")

		def fails(doc, *args, **kwargs):
			frappe.throw("ZZ the push failed")

		with patch.object(PWANotification, "insert", fails), patch.object(frappe, "log_error") as logged:
			self.assertIsNone(tell_quietly(ANNA, "ZZ told", "Employee", self.anna))
		self.assertIn("Employee", logged.call_args.kwargs["title"])
		self.assertIn("the push failed", logged.call_args.kwargs["message"])
		self.assertEqual(len(frappe.local.message_log), 1)
		self.assertIn("ZZ from before", str(frappe.local.message_log[0]))


class TestCharts(WorkFixtures):
	def test_a_chart_with_its_filters_cleared(self):
		frappe.db.set_value("Employee", self.anna, "date_of_joining", add_days(today(), -20))
		chart = {"chart_name": "ZZ Chart"}
		company = frappe.as_json({"company": self.company})
		for filters in (None, "{}", company):
			joined = hiring_vs_attrition_count.get_data(filters=filters, **chart)
			self.assertEqual(len(joined["labels"]), 13)
			self.assertGreater(sum(joined["datasets"][0]["values"]), 0)
			ages = employees_by_age.get_data(filters=filters, **chart)
			self.assertGreater(sum(ages["datasets"][0]["values"]), 0)

	def test_a_chart_counts_the_company_it_is_asked_for(self):
		chart = {"chart_name": "ZZ Chart"}
		nobody = frappe.as_json({"company": self.other_company()})
		self.assertEqual(sum(employees_by_age.get_data(filters=nobody, **chart)["datasets"][0]["values"]), 0)
		joined = hiring_vs_attrition_count.get_data(filters=nobody, **chart)
		self.assertEqual(sum(joined["datasets"][0]["values"]), 0)

	def test_a_chart_is_not_the_one_of_who_asked_before(self):
		"""Frappe keeps one result of a chart for everybody."""
		chart = {"chart_name": "Employees by Age", "filters": "{}"}
		before = sum(employees_by_age.get_data(**chart)["datasets"][0]["values"])
		self.assertGreater(before, 1)
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Employee", "for_value": self.anna}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		self.assertEqual(sum(employees_by_age.get_data(**chart)["datasets"][0]["values"]), 1)
		joined = hiring_vs_attrition_count.get_data(chart_name="Hiring vs Attrition Count", filters="{}")
		self.assertLessEqual(sum(joined["datasets"][0]["values"]), 1)
		frappe.set_user("Administrator")
		self.assertEqual(sum(employees_by_age.get_data(**chart)["datasets"][0]["values"]), before)

	def test_employee_analytics_counts_whom_the_user_may_see(self):
		filters = {"company": self.company, "parameter": "Designation"}
		everybody = frappe.db.count("Employee", {"company": self.company, "status": "Active"})

		def slices():
			with queries() as sent:
				chart = employee_analytics.execute(filters)[3]["data"]
			about = [query for query in sent if "tabEmployee`" in query and "COUNT(" in query.upper()]
			self.assertLessEqual(len(about), 1)
			return dict(zip(chart["labels"], chart["datasets"][0]["values"], strict=True))

		frappe.db.set_value("Employee", self.bina, "designation", None)
		found = slices()
		self.assertEqual(sum(found.values()), everybody)
		self.assertGreaterEqual(found["Not Set"], 1)
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Employee", "for_value": self.anna}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		mine = frappe.db.get_value("Employee", self.anna, "designation")
		self.assertEqual(slices(), {mine: 1, "Not Set": 0})


class TestWhoIsShown(WorkFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.set_value(
			"Employee", self.anna, {"date_of_birth": "1990-05-08", "reports_to": self.manager}
		)
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Employee", "for_value": self.anna}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)

	def test_birthdays_of_the_employees_the_user_may_see(self):
		rows = employee_birthday.execute({"month": "May", "company": self.company})[1]
		self.assertEqual([row[0] for row in rows], [self.anna])

	def pay(self):
		"""A slip of each this month."""
		for employee in (self.anna, self.bina):
			slip = frappe.new_doc("Salary Slip")
			slip.update({"employee": employee, "employee_name": employee, "company": self.company})
			slip.update({"start_date": "2026-10-01", "status": "Submitted", "docstatus": 1, "net_pay": 9})
			slip.name = f"ZZPAID-{employee}"
			slip.db_insert()

	def test_the_bank_statement_has_the_pay_of_the_employees_the_user_may_see(self):
		self.pay()
		filters = frappe._dict(company=self.company, from_date="2026-10-01", to_date="2026-10-31")
		self.assertEqual([r["employee_name"] for r in salary_bank_statement.execute(filters)[1]], [self.anna])
		frappe.set_user("Administrator")
		self.assertEqual(len(salary_bank_statement.execute(filters)[1]), 2)

	def test_a_limit_by_department_holds_for_a_report_without_one(self):
		frappe.set_user("Administrator")
		department = frappe.get_doc(
			{"doctype": "Department", "department_name": "ZZ Shown", "company": self.company}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Employee", self.bina, "department", department.name)
		frappe.db.delete("User Permission", {"user": HR_HEAD})
		result = (
			[{"fieldname": "employee", "fieldtype": "Link", "options": "Employee"}],
			[
				{"employee": self.anna},
				{"employee": self.bina},
				{"total": 2},
			],
		)
		report = employee_access.readable_only(lambda filters: (*result, None, "chart"))

		def limited(allow, value, **more):
			frappe.set_user("Administrator")
			frappe.db.delete("User Permission", {"user": HR_HEAD})
			frappe.get_doc(
				{"doctype": "User Permission", "user": HR_HEAD, "allow": allow, "for_value": value, **more}
			).insert(ignore_permissions=True)
			frappe.clear_cache(user=HR_HEAD)
			frappe.set_user(HR_HEAD)
			return report()

		self.assertEqual(limited("Department", department.name), (result[0], [{"employee": self.bina}]))
		everything = (*result, None, "chart")
		# a company is held against the filter of the report, not against where somebody is today
		self.assertEqual(limited("Company", self.other_company()), everything)
		elsewhere = {"apply_to_all_doctypes": 0, "applicable_for": "Leave Application"}
		self.assertEqual(limited("Department", department.name, **elsewhere), everything)

	def test_shifts_are_given_to_the_employees_the_user_may_see(self):
		tool = frappe.new_doc("Shift Assignment Tool")
		tool.update(
			{"action": "Assign Shift", "company": self.company, "start_date": today(), "status": "Active"}
		)
		self.assertEqual([row.employee for row in tool.get_employees()], [self.anna])


class TestMappingOfACompany(WorkFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.delete("Statutory Component Mapping", {"company": self.company})
		frappe.clear_document_cache("Statutory Component Mapping", self.company)
		frappe.db.value_cache.clear()
		frappe.local.request_cache.clear()

	def mapping(self, name=None, company=None):
		doc = frappe.new_doc("Statutory Component Mapping")
		doc.company = company or self.company
		if name:
			doc.name = name
			doc.db_insert()
		else:
			doc.insert(ignore_permissions=True)
		return doc.name

	def test_asked_once_and_found_when_it_is_made(self):
		self.assertIsNone(get_mapping_for_company(self.company))
		with queries() as sent:
			self.assertIsNone(get_mapping_for_company(self.company))
		self.assertEqual(sent, [])
		self.mapping()
		self.assertEqual(get_mapping_for_company(self.company).company, self.company)
		with queries() as sent:
			get_mapping_for_company(self.company)
		self.assertEqual(sent, [])
		self.assertIsNone(get_mapping_for_company(None))

	def test_a_company_that_was_renamed(self):
		self.mapping("ZZ Its Old Name")
		self.assertEqual(get_mapping_for_company(self.company).name, "ZZ Its Old Name")
		# another company bears the old name now: this mapping is not its own
		self.assertIsNone(get_mapping_for_company("ZZ Its Old Name"))


class TestAttendanceSheet(Counting):
	def mark(self, day, employee=None, **values):
		doc = frappe.new_doc("Attendance")
		doc.update(
			{
				"employee": employee or self.anna,
				"company": self.company,
				"attendance_date": day,
				"status": "Present",
				"docstatus": 1,
				**values,
			}
		)
		doc.name = f"ZZATT-{day}-{employee or ''}"
		doc.db_insert()

	def summary(self, **values):
		filters = {"filter_based_on": "Month", "month": "2", "year": "2024", "summarized_view": 1, **values}
		rows = sheet_report.execute(frappe._dict(company=self.company, **filters))[1]
		return {row["employee"]: row for row in rows if row.get("employee")}

	def test_the_summary_of_a_month(self):
		leave = frappe.get_all("Leave Type", pluck="name", limit=1)[0]
		frappe.db.delete("Attendance", {"company": self.company})
		self.mark("2024-02-01", late_entry=1)
		self.mark("2024-02-02", status="Absent")
		self.mark("2024-02-05", status="On Leave", leave_type=leave)
		self.mark("2024-02-06", status="Half Day", leave_type=leave, leave_application="ZZ", early_exit=1)
		self.mark("2024-02-01", self.bina, late_entry=1)
		for grouped in ({}, {"group_by": "Designation"}):
			rows = self.summary(**grouped)
			self.assertEqual(set(rows), {self.anna, self.bina})
			anna, bina = rows[self.anna], rows[self.bina]
			self.assertEqual(
				(anna["total_present"], anna["total_leaves"], anna["total_absent"]), (1.5, 1.5, 1)
			)
			self.assertEqual((anna[frappe.scrub(leave)], bina[frappe.scrub(leave)]), (1.5, 0))
			self.assertEqual((anna["total_late_entries"], anna["total_early_exits"]), (1, 1))
			self.assertEqual((bina["total_late_entries"], bina["total_early_exits"]), (1, 0))

	def test_the_summary_shows_whom_the_sheet_shows(self):
		for employee in (self.anna, self.bina):
			self.mark("2024-02-01", employee)
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Employee", "for_value": self.anna}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		self.assertEqual(set(self.summary(summarized_view=0)), {self.anna})
		self.assertEqual(set(self.summary()), {self.anna})

	def test_a_limit_that_attendance_does_not_carry(self):
		"""Attendance has no branch, so ERPNext's own conditions let everybody through. The headings
		of the groups stay, and the chart counts the people of the rows."""
		for branch, employee in (("ZZ Near", self.anna), ("ZZ Far", self.bina)):
			frappe.get_doc({"doctype": "Branch", "branch": branch}).insert(ignore_permissions=True)
			frappe.db.set_value("Employee", employee, "branch", branch)
			self.mark("2024-02-01", employee)
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Branch", "for_value": "ZZ Near"}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		filters = {"filter_based_on": "Month", "month": "2", "year": "2024", "group_by": "Branch"}
		_columns, rows, message, chart = sheet_report.execute(frappe._dict(company=self.company, **filters))
		self.assertEqual([row.get("employee") for row in rows], [None, self.anna])
		self.assertTrue(message)
		present = next(d["values"] for d in chart["data"]["datasets"] if d["name"] == "Present")
		self.assertEqual(sum(present), 1)

	def test_people_without_the_value_grouped_by_come_last(self):
		frappe.db.set_value("Employee", self.bina, "designation", None)
		for employee in (self.anna, self.bina):
			self.mark("2024-02-01", employee)
		filters = {"filter_based_on": "Month", "month": "2", "year": "2024", "group_by": "Designation"}
		for view in ({}, {"summarized_view": 1}):
			rows = sheet_report.execute(frappe._dict(company=self.company, **filters, **view))[1]
			self.assertEqual(
				[row.get("employee") or row["designation"] for row in rows],
				[self.title, self.anna, "Not Set", self.bina],
			)
			self.assertEqual([bool(row.get("no_group")) for row in rows], [False, False, True, False])

	def test_more_people_ask_no_more(self):
		def summary(people):
			frappe.db.set_value("Attendance", {"company": self.company}, "docstatus", 2)
			frappe.db.set_value("Attendance", {"employee": ("in", people)}, "docstatus", 1)
			self.assertEqual(set(self.summary()), set(people))

		for employee in (self.anna, self.bina, self.carl):
			self.mark("2024-02-01", employee)
		self.assertEqual(self.grows(summary, [self.anna], [self.anna, self.bina, self.carl]), 0)

	def test_the_years_there_is_attendance_for(self):
		frappe.db.delete("Attendance")
		self.assertEqual(sheet_report.get_attendance_years(), str(getdate().year))
		for day in ("2021-12-31", "2023-01-01", "2023-12-31", "2026-02-01"):
			self.mark(day)
		self.assertEqual(sheet_report.get_attendance_years(), "2026\n2023\n2021")

	def test_a_month_from_its_first_day_to_its_last(self):
		frappe.db.delete("Attendance", {"employee": self.anna})
		for day in ("2024-01-31", "2024-02-01", "2024-02-29", "2024-03-01", "2025-02-10"):
			self.mark(day)
		filters = frappe._dict(
			filter_based_on="Month", month="2", year="2024", company=self.company, companies=[self.company]
		)
		days = [
			str(row.attendance_date)
			for row in sheet_report.get_attendance_records(filters)
			if row.employee == self.anna
		]
		self.assertEqual(sorted(days), ["2024-02-01", "2024-02-29"])
