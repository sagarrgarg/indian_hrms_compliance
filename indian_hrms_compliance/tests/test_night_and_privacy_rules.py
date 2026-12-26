# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What went wrong without anybody seeing it: work marked done with nothing handed in, a calendar
row that forgot its return was filed, personal data "erased" into a text, one bad record that
stopped the job of the night, and the figures of a company HR does not look after."""

import json
import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_years, getdate, today

from indian_hrms_compliance import api
from indian_hrms_compliance.hr.doctype.data_erasure_request.data_erasure_request import execute_erasure
from indian_hrms_compliance.hr.doctype.hrms_task import hrms_task
from indian_hrms_compliance.hr.doctype.monthly_score.monthly_score import may_note
from indian_hrms_compliance.hr.employee_access import within_companies
from indian_hrms_compliance.hr.people import people
from indian_hrms_compliance.hr.page.organizational_chart import organizational_chart
from indian_hrms_compliance.hr.report.project_profitability import project_profitability
from indian_hrms_compliance.overrides import compliance_calendar, dpdp_purge_scheduler
from indian_hrms_compliance.overrides.dpdp_sdf_checklist import get_sdf_readiness_report
from indian_hrms_compliance.tests.test_app_rules import AppFixtures
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MANAGER
from indian_hrms_compliance.tests.test_work import ANNA, BINA, CARL
from indian_hrms_compliance.utils.jobs import on_its_own

TAX = "ZZ Night Income Tax"


class TestWorkHandedIn(AppFixtures):
	def test_the_number_asked_for_is_given_also_when_it_is_zero(self):
		goal = self.goal(completion_type="Numeric Entry")
		frappe.set_user(ANNA)
		self.refused(api.complete_task_instance, goal.name, says="Enter the number")
		api.complete_task_instance(goal.name, numeric_value=0)
		self.assertEqual(frappe.db.get_value("Goal", goal.name, "status"), "Completed")

	def test_the_file_asked_for_is_added(self):
		job = self.job(requires_attachment=1)
		goal = self.goal(task_template=job.name, completion_type="Checkbox")
		frappe.set_user(ANNA)
		self.refused(api.complete_task_instance, goal.name, says="Add the file")
		doc = frappe.get_doc("Goal", goal.name)
		doc.progress = 100
		self.refused(doc.save, says="Add the file")
		api.complete_task_instance(goal.name, attachment="/private/files/zz.pdf")
		self.assertEqual(frappe.db.get_value("Goal", goal.name, "status"), "Completed")

	def test_the_doer_takes_no_job_out_of_the_score(self):
		goal = self.goal()
		frappe.set_user(ANNA)
		self.refused(frappe.delete_doc, "Goal", goal.name, says="cannot do it", exc=frappe.PermissionError)
		for field, value in (
			("status", "Closed"),
			("goal_type", "SMART"),
			("due_date", add_days(today(), 9)),
		):
			with self.subTest(field):
				doc = frappe.get_doc("Goal", goal.name)
				doc.set(field, value)
				self.refused(doc.save, exc=frappe.PermissionError)
		frappe.set_user(HR_EXEC)
		frappe.delete_doc("Goal", goal.name)

	def test_what_was_handed_in_stays(self):
		goal = self.goal(numeric_value=5, submitted_at="2026-01-01 10:00:00", completion_type="Numeric Entry")
		frappe.set_user(ANNA)
		doc = frappe.get_doc("Goal", goal.name)
		doc.numeric_value = 50
		self.refused(doc.save, says="is not changed here", exc=frappe.PermissionError)

	def test_one_message_for_all_that_is_late(self):
		frappe.db.set_value("Goal", {"employee": self.anna}, "last_reminder_sent_on", today())
		for number in range(5):
			self.goal(goal_name=f"ZZ Late {number}", due_date=add_days(today(), -3))
		with patch.object(hrms_task, "_safe_pwa_notification") as told:
			hrms_task.send_overdue_task_reminders()
		messages = [call.args[1] for call in told.call_args_list if call.args[0] == ANNA]
		self.assertEqual(len(messages), 1)
		self.assertIn("5 of your tasks are overdue", messages[0])
		self.assertIn("and 2 more", messages[0])

	def test_only_the_reviewer_or_hr_writes_feedback(self):
		doc = frappe.new_doc("Employee Performance Feedback")
		doc.update({"employee": self.anna, "reviewer": self.bina})
		for user, allowed in ((BINA, True), (HR_EXEC, True), (CARL, False), (ANNA, False)):
			with self.subTest(user):
				frappe.set_user(user)
				if allowed:
					doc.check_writer()
				else:
					self.refused(doc.check_writer, exc=frappe.PermissionError)
		# HR is no exception about themselves
		doc.employee = self.hr_exec
		frappe.set_user(HR_EXEC)
		self.refused(doc.check_writer, exc=frappe.PermissionError)


class TestCalendar(AppFixtures):
	YEAR = ("2031-04-01", "2032-03-31")

	def setUp(self):
		super().setUp()
		self.year = frappe.db.get_value(
			"Fiscal Year", {"year_start_date": self.YEAR[0], "year_end_date": self.YEAR[1]}
		)
		if not self.year:
			year = frappe.new_doc("Fiscal Year")
			year.update(
				{"year": "ZZ 2031-32", "year_start_date": self.YEAR[0], "year_end_date": self.YEAR[1]}
			)
			year.name = "ZZ 2031-32"
			year.db_insert()
			self.year = year.name

	def calendar_row(self, return_type="PF ECR", start="2031-05-01", end="2031-05-31", **fields):
		return frappe.get_doc(
			{
				"doctype": "Compliance Filing",
				"company": self.company,
				"return_type": return_type,
				"period_label": f"ZZ {start}",
				"period_start": start,
				"period_end": end,
				"due_date": add_days(end, 15),
				"filing_status": "Pending",
				**fields,
			}
		).insert()

	def ecr(self, **values):
		return self.raw(
			"PF ECR Filing",
			**{"company": self.company, "wage_month": "2031-05-01", "filing_status": "Draft", **values},
		)

	def follow(self, doc, before=None):
		doc._doc_before_save = before
		compliance_calendar.auto_link_filing_on_save(doc)

	def test_a_filed_row_stays_filed_when_another_draft_is_saved(self):
		row = self.calendar_row()
		filed = self.ecr(filing_status="Filed", filed_on="2031-06-10")
		self.follow(filed)
		row.reload()
		self.assertEqual((row.filing_status, row.linked_filing_name), ("Filed", filed.name))
		self.follow(self.ecr())
		row.reload()
		self.assertEqual((row.filing_status, row.linked_filing_name), ("Filed", filed.name))
		self.assertEqual(str(row.filed_on), "2031-06-10")

	def test_a_return_opened_again_opens_its_row(self):
		row = self.calendar_row()
		doc = self.ecr(filing_status="Filed", filed_on="2031-06-10")
		self.follow(doc)
		before = frappe.get_doc(doc.doctype, doc.name)
		doc.db_set({"filing_status": "Generated", "filed_on": None})
		self.follow(doc, before)
		row.reload()
		self.assertEqual((row.filing_status, row.filed_on), ("In Progress", None))

	def test_the_row_of_form_16_waits_for_everybody(self):
		frappe.get_doc(
			{
				"doctype": "Salary Component",
				"salary_component": TAX,
				"salary_component_abbr": "ZZNIT",
				"type": "Deduction",
				"variable_based_on_taxable_salary": 1,
			}
		).insert()
		for employee in (self.anna, self.bina):
			slip = self.raw(
				"Salary Slip",
				employee=employee,
				company=self.company,
				start_date="2031-05-01",
				end_date="2031-05-31",
				docstatus=1,
				status="Submitted",
			)
			self.raw(
				"Salary Detail",
				parent=slip.name,
				parenttype="Salary Slip",
				parentfield="deductions",
				salary_component=TAX,
				amount=500,
			)
		row = self.calendar_row("Form 16", *self.YEAR, due_date="2032-06-15")

		def form(employee, status="Issued", issued_on=None):
			doc = self.raw(
				"Form 16",
				employee=employee,
				company=self.company,
				fiscal_year=self.year,
				issue_status=status,
				issued_on=issued_on,
			)
			self.follow(doc)
			return doc

		form(self.anna, issued_on="2032-06-01")
		self.assertEqual(row.reload().filing_status, "In Progress")
		last = form(self.bina, "Draft")
		self.assertEqual(row.reload().filing_status, "In Progress")
		last.db_set({"issue_status": "Issued", "issued_on": "2032-06-20"})
		self.follow(last)
		row.reload()
		self.assertEqual((row.filing_status, str(row.filed_on)), ("Late Filed", "2032-06-20"))

	def populate(self, start, end):
		return compliance_calendar.populate_compliance_filings_for_period(self.company, start, end)

	def test_one_form_16_opened_again_opens_the_row_of_all(self):
		row = self.calendar_row("Form 16", *self.YEAR, due_date="2032-06-15")
		forms = [
			self.raw(
				"Form 16",
				employee=employee,
				company=self.company,
				fiscal_year=self.year,
				issue_status="Issued",
				issued_on="2032-06-01",
			)
			for employee in (self.anna, self.bina)
		]
		for form in forms:
			self.follow(form)
		self.assertEqual(row.reload().filing_status, "Filed")
		before = frappe.get_doc("Form 16", forms[0].name)
		forms[0].db_set("issue_status", "Draft")
		self.follow(forms[0], before)
		row.reload()
		self.assertEqual((row.filing_status, row.filed_on), ("In Progress", None))

	def test_a_challan_not_deposited_after_all(self):
		row = self.calendar_row("TDS Deposit")
		first, second = (
			self.raw(
				"TDS Challan",
				company=self.company,
				period_from="2031-05-01",
				period_to="2031-05-31",
				challan_date="2031-06-05",
				status="Deposited",
				tds_amount=amount,
			)
			for amount in (100, 40)
		)
		self.follow(first)
		self.follow(second)
		self.assertEqual(row.reload().amount_filed, 140)
		before = frappe.get_doc("TDS Challan", first.name)
		first.db_set("status", "Draft")
		self.follow(first, before)
		row.reload()
		self.assertEqual((row.filing_status, row.amount_filed), ("Filed", 40))

	def test_a_kra_takes_on_a_return_of_a_sister_company(self):
		self.only(HR_EXEC, self.company)
		frappe.set_user(HR_EXEC)
		with patch.object(compliance_calendar, "fill_calendar") as filled:
			with patch.object(compliance_calendar, "_definitions_of", return_value=["ZZ"]):
				compliance_calendar.start_returns(self.other_company(), ["PF ECR"])
		filled.assert_called_once()

	def test_the_first_days_of_a_year_and_a_return_made_before_its_row(self):
		frappe.db.set_value("Compliance Return Definition", {"company": self.company}, "applicable", 0)
		self.raw(
			"Compliance Return Definition",
			company=self.company,
			return_type="PF ECR",
			applicable=1,
			frequency="Monthly",
			due_offset_days=15,
			due_offset_from="Period End",
		)
		# from the 20th to the 5th: the step of a month jumps over April
		self.assertEqual(self.populate("2031-03-20", "2031-04-05")["created_count"], 2)

		row = self.calendar_row()
		doc = self.ecr(filing_status="Filed", filed_on="2031-06-10")
		self.populate("2031-05-01", "2031-05-31")
		row.reload()
		self.assertEqual((row.filing_status, row.linked_filing_name), ("Filed", doc.name))

	def test_the_calendar_of_another_company_is_not_filled(self):
		self.only(HR_HEAD, self.other_company())
		frappe.set_user(HR_HEAD)
		self.refused(self.populate, "2031-04-01", "2031-04-30", says="company", exc=frappe.PermissionError)


class PrivacyFixtures(AppFixtures):
	def employee_with_data(self, **values):
		values = {
			"personal_email": "zz.private@example.com",
			"emergency_phone_number": "9000000001",
			"current_address": "ZZ Street",
			"bank_ac_no": "0001112223",
			**values,
		}
		frappe.db.set_value("Employee", self.anna, dict(values))
		return values

	def request(self, **values):
		return self.raw(
			"Data Erasure Request",
			**{
				"employee": self.anna,
				"request_date": today(),
				"scope": "All Personal Data",
				"workflow_state": "Decision Made",
				"decision": "Approved Full",
				**values,
			},
		)


class TestPersonalData(PrivacyFixtures):
	def test_erased_is_empty_and_the_state_follows_the_deed(self):
		self.employee_with_data()
		doc = self.request()
		frappe.set_user(HR_HEAD)
		done = execute_erasure(doc.name)
		self.assertEqual(done["touched_count"], 3)
		held = frappe.db.get_value(
			"Employee", self.anna, ["personal_email", "emergency_phone_number", "bank_ac_no"]
		)
		self.assertEqual(held, (None, None, "0001112223"))  # the bank account is kept for payroll
		doc.reload()
		self.assertEqual((doc.workflow_state, str(doc.erasure_executed_on)), ("Executed", today()))
		self.assertEqual(len(json.loads(doc.erasure_log)), 3)

	def test_nothing_is_called_erased_when_it_was_not(self):
		self.employee_with_data()
		doc = self.request()
		doc.workflow_state = "Executed"
		self.refused(doc.validate, says="Nothing is erased yet")
		with patch.object(dpdp_purge_scheduler, "erase", side_effect=RuntimeError):
			self.assertRaises(RuntimeError, execute_erasure, doc.name)
		self.assertEqual(frappe.db.get_value(doc.doctype, doc.name, "workflow_state"), "Decision Made")

	def test_hr_of_another_company_erases_nothing_here(self):
		doc = self.request()
		self.only(HR_HEAD, self.other_company())
		frappe.set_user(HR_HEAD)
		self.refused(execute_erasure, doc.name, exc=frappe.PermissionError)

	def rule(self, doctype, action, **values):
		return self.raw(
			"Data Retention Rule",
			**{
				"doctype_name": doctype,
				"field_or_record": "Record-Level",
				"field_name": "_record_",
				"retention_period_years": 8,
				"anchor_field": "creation",
				"action_on_expiry": action,
				"is_active": 1,
				**values,
			},
		)

	def test_a_purge_empties_once_and_goes_on_to_the_next(self):
		self.employee_with_data(relieving_date=add_years(today(), -9))
		rule = self.rule("Employee", "Anonymize", anchor_field="relieving_date")
		rule.applicable_when_condition = f"name = '{self.anna}' and employee_name like 'ZZ%'"
		self.assertEqual(dpdp_purge_scheduler._apply_rule(rule, 50), 1)
		held = frappe.db.get_value("Employee", self.anna, ["personal_email", "bank_ac_no", "current_address"])
		self.assertEqual(held, (None, None, None))
		self.assertEqual(dpdp_purge_scheduler._apply_rule(rule, 50), 0)

	def old_goal(self, **values):
		doc = self.goal(**values)
		doc.db_set("creation", add_years(today(), -9), update_modified=False)
		return doc.name

	def test_deleted_leaves_no_copy_and_submitted_stays(self):
		draft, submitted = self.old_goal(), self.old_goal(docstatus=1)
		rule = self.rule("Goal", "Delete")
		rule.applicable_when_condition = f"name in ('{draft}', '{submitted}')"
		self.assertEqual(dpdp_purge_scheduler._apply_rule(rule, 50), 1)
		self.assertFalse(frappe.db.exists("Goal", draft))
		self.assertTrue(frappe.db.exists("Goal", submitted))
		self.assertFalse(frappe.db.exists("Deleted Document", {"deleted_name": draft}))

	def test_a_record_that_cannot_go_keeps_no_copy_and_stops_nobody(self):
		first, second = self.old_goal(), self.old_goal()
		rule = self.rule("Goal", "Archive")
		rule.applicable_when_condition = f"name in ('{first}', '{second}')"
		really = dpdp_purge_scheduler._delete

		def delete(doctype, name):
			if name == first:
				raise frappe.LinkExistsError("ZZ in use")
			really(doctype, name)

		with (
			TemporaryDirectory() as folder,
			patch.object(dpdp_purge_scheduler, "_delete", delete),
			patch.object(dpdp_purge_scheduler, "get_files_path", lambda **kw: folder),
		):
			self.assertEqual(dpdp_purge_scheduler._apply_rule(rule, 50), 1)
			self.assertEqual(os.listdir(f"{folder}/dpdp_archive/Goal"), [f"{second}.json"])
		self.assertTrue(frappe.db.exists("Goal", first))
		self.assertFalse(frappe.db.exists("Goal", second))

	def test_a_rule_reaches_only_the_records_of_people(self):
		doc = self.rule("Sales Invoice", "Delete")
		self.refused(doc.validate, says="HR or Payroll")
		doc = self.rule("Employee", "Anonymize", field_or_record="Field-Level", field_name="zz_no_field")
		self.refused(doc.validate, says="has no field")
		frappe.set_user(HR_HEAD)
		doc = self.rule("Goal", "Delete")
		doc._doc_before_save = frappe.get_doc(doc.doctype, doc.name)
		doc.applicable_when_condition = "1 = 1"
		self.refused(doc.validate, says="System Manager", exc=frappe.PermissionError)

	def test_the_readiness_report_is_for_who_reads_the_profile(self):
		frappe.set_user(ANNA)
		self.refused(get_sdf_readiness_report, exc=frappe.PermissionError)


class TestOneFailureOneRecord(AppFixtures):
	def test_the_others_go_on(self):
		names = [self.goal().name for _number in range(3)]
		failed = []
		with patch("frappe.log_error") as logged:
			for name in names:
				with on_its_own(f"ZZ {name}") as record:
					frappe.db.set_value("Goal", name, "goal_name", "ZZ Changed")
					if name == names[1]:
						raise ValueError("ZZ broken")
				failed.append(record.failed)
		self.assertEqual(failed, [False, True, False])
		self.assertIn(names[1], logged.call_args.kwargs["title"])
		self.assertEqual(
			[frappe.db.get_value("Goal", name, "goal_name") for name in names],
			["ZZ Changed", "ZZ One Thing", "ZZ Changed"],
		)


class TestStandingOrders(AppFixtures):
	def test_out_of_force_is_said_in_both_places(self):
		def orders(version, **values):
			return self.raw(
				"Standing Orders",
				company=self.company,
				version=version,
				standing_orders_html="ZZ",
				**{"docstatus": 1, "status": "Active", "workflow_state": "Active", **values},
			)

		old = orders("ZZ 1", effective_from="2026-01-01")
		old.workflow_state = "Superseded"
		old.on_update_after_submit()
		self.assertEqual(
			frappe.db.get_value(old.doctype, old.name, ["status", "effective_to"]), ("Superseded", getdate())
		)
		second, third = orders("ZZ 2"), orders("ZZ 3")
		third.on_submit()
		self.assertEqual(
			frappe.db.get_value(old.doctype, second.name, ["status", "workflow_state", "superseded_by"]),
			("Superseded", "Superseded", third.name),
		)


class TestOneselfAndOnesCompanies(PrivacyFixtures):
	def report(self, **filters):
		return within_companies(lambda filters: (filters or {}).get("company"))(filters)

	def test_a_report_is_about_the_companies_of_the_user(self):
		other = self.other_company()
		frappe.set_user(HR_EXEC)
		self.assertIsNone(self.report())
		frappe.set_user("Administrator")
		self.only(HR_EXEC, self.company)
		frappe.set_user(HR_EXEC)
		self.assertEqual(self.report(), self.company)
		self.assertEqual(self.report(company=self.company), self.company)
		self.refused(self.report, company=other, exc=frappe.PermissionError)
		frappe.set_user("Administrator")
		self.only(HR_EXEC, other)
		frappe.set_user(HR_EXEC)
		self.refused(self.report, says="Choose the Company")
		self.assertEqual(self.report(company=other), other)

	def test_a_record_without_a_company_has_that_of_its_employee(self):
		punch = self.raw("Employee Checkin", employee=self.anna, time=f"{today()} 09:00:00", log_type="IN")
		request = self.request()
		request.db_set("owner", ANNA)

		def seen(user):
			frappe.set_user(user)
			listed = [
				doc.name in frappe.get_list(doc.doctype, {"name": doc.name}, pluck="name")
				for doc in (punch, request)
			]
			opened = [bool(frappe.has_permission(doc.doctype, "read", doc)) for doc in (punch, request)]
			frappe.set_user("Administrator")
			return listed + opened

		self.assertEqual(seen(HR_EXEC), [True] * 4)
		other = self.other_company()
		self.only(HR_EXEC, other)
		self.assertEqual(seen(HR_EXEC), [False] * 4)
		self.assertEqual(seen(ANNA), [True] * 4)
		self.only(HR_EXEC, self.company)
		self.assertEqual(seen(HR_EXEC), [True] * 4)

	def test_who_can_be_chosen(self):
		other = self.other_company()
		chosen = {login for login, *_rest in people("ZZ", companies=[other], limit=500)}
		self.assertNotIn(BINA, chosen)
		self.only(BINA, other)
		chosen = {login for login, *_rest in people("ZZ", companies=[other], limit=500)}
		self.assertIn(BINA, chosen)
		self.assertNotIn(CARL, chosen)

	def test_the_note_and_the_place_of_somebody_of_another_company(self):
		score = frappe._dict(employee=self.anna, company=self.company)
		frappe.set_user(HR_HEAD)
		self.assertTrue(may_note(score))
		frappe.set_user(HR_EXEC)
		organizational_chart.get_my_team(self.anna)
		frappe.set_user("Administrator")
		for user in (HR_HEAD, HR_EXEC):
			self.only(user, self.other_company())
		frappe.set_user(HR_HEAD)
		self.assertFalse(may_note(score))
		frappe.set_user(HR_EXEC)
		self.refused(organizational_chart.get_my_team, self.anna, exc=frappe.PermissionError)
		frappe.set_user(MANAGER)
		self.assertTrue(may_note(score))
		organizational_chart.get_my_team(self.anna)

	def test_what_somebody_costs_is_for_who_reads_salary_slips(self):
		def shown(user):
			frappe.set_user(user)
			row = {"employee": self.anna, "base_gross_pay": 1, "fractional_cost": 1, "profit": 1}
			with (
				patch.object(project_profitability, "get_data", lambda filters: [frappe._dict(row)]),
				patch.object(project_profitability, "get_chart_data", lambda data: None),
			):
				columns, data, *_rest = project_profitability.execute({"company": self.company})
			named = {column["fieldname"] for column in columns}
			return [field in named or any(field in r for r in data) for field in project_profitability.PAY]

		self.assertEqual(shown(HR_HEAD), [True] * 3)
		self.assertEqual(shown(ANNA), [False] * 3)

	def test_no_shift_after_the_last_day(self):
		last = add_days(today(), 10)
		frappe.db.set_value("Employee", self.anna, "relieving_date", last)
		doc = frappe.new_doc("Shift Schedule Assignment")
		doc.update({"employee": self.anna, "shift_schedule": "ZZ Every Day"})
		schedule = frappe._dict(
			frequency="Every Week",
			shift_type="ZZ Day",
			repeat_on_days=[
				frappe._dict(day=day)
				for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
			],
		)
		with (
			patch("frappe.get_doc", return_value=schedule),
			patch.object(doc, "create_individual_assignment") as made,
		):
			doc.create_shifts(today())
		made.assert_called_once()
		self.assertEqual(made.call_args.args[1:3], (getdate(), getdate(last)))
