# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What the employee app asks of the server (api/__init__.py and its neighbours): one decision on
a request, HR in its own companies only, pages that load no more than they show, and a part that
fails is named instead of reading as "nothing to do"."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate, today

from indian_hrms_compliance import api
from indian_hrms_compliance.api import cockpit, command_centre, hiring_dashboard, roster
from indian_hrms_compliance.api.accountability import get_accountability
from indian_hrms_compliance.hr import task_moves
from indian_hrms_compliance.hr.people import name_of
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, MANAGER
from indian_hrms_compliance.tests.test_work import ANNA, BINA, OTHER_COMPANY, WorkFixtures


class AppFixtures(WorkFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for user in (HR_EXEC, MANAGER):
			frappe.get_doc("User", user).add_roles("Employee")

	def raw(self, doctype, **values):
		"""A record as it is found, without the checks of making one."""
		doc = frappe.new_doc(doctype)
		doc.update(values)
		doc.name = f"ZZ {doctype} {frappe.generate_hash(length=6)}"
		doc.db_insert()
		return doc

	def only(self, user, company, **extra):
		"""The user is kept to this company, as HR of one company is."""
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Company",
				"for_value": company,
				"apply_to_all_doctypes": 0 if extra.get("applicable_for") else 1,
				**extra,
			}
		).insert(ignore_permissions=True)

	def goal(self, employee=None, **values):
		return self.raw(
			"Goal",
			**{
				"goal_type": "Task Instance",
				"goal_name": "ZZ One Thing",
				"employee": employee or self.anna,
				"employee_name": "ZZ Anna",
				"company": self.company,
				"status": "Pending",
				"due_date": today(),
				"start_date": today(),
				**values,
			},
		)


class TestOneDecision(AppFixtures):
	def attendance(self, status="Open", **values):
		return self.raw(
			"Attendance Request",
			employee=self.anna,
			company=self.company,
			from_date=today(),
			to_date=today(),
			reason="On Duty",
			status=status,
			**values,
		)

	def test_a_decided_attendance_request_stays_decided(self):
		frappe.set_user(MANAGER)
		for status in ("Approved", "Rejected"):
			doc = self.attendance(status)
			self.refused(api.approve_request, doc.doctype, doc.name, says="decided already")
			self.refused(api.reject_request, doc.doctype, doc.name, "No", says="decided already")
			self.refused(api.request_attendance_clarification, doc.name, "Why?", says="decided already")
			self.assertEqual(frappe.db.get_value(doc.doctype, doc.name, "status"), status)

	def test_an_open_one_can_be_rejected_also_while_a_question_waits(self):
		frappe.set_user(MANAGER)
		for status in ("Open", "Needs Clarification"):
			doc = self.attendance(status)
			api.reject_request(doc.doctype, doc.name, "Not on duty")
			self.assertEqual(frappe.db.get_value(doc.doctype, doc.name, "status"), "Rejected")

	def test_a_verified_joining_form_is_not_rejected_from_an_old_list(self):
		doc = self.raw(
			"Employee Onboarding Application",
			first_name="ZZ New",
			personal_email="zz.new@example.com",
			target_company=self.company,
			company=self.company,
			status="Verified",
		)
		frappe.set_user(HR_EXEC)
		self.refused(api.reject_request, doc.doctype, doc.name, "Late", says="decided already")
		self.refused(api.approve_request, doc.doctype, doc.name, says="decided already")

	def test_a_grievance_taken_up_is_not_called_invalid(self):
		doc = self.raw("Employee Grievance", raised_by=self.anna, company=self.company, status="Investigated")
		frappe.set_user(HR_EXEC)
		self.refused(api.reject_request, doc.doctype, doc.name, "Nothing in it", says="decided already")

	def test_the_others_who_had_it_in_their_list_are_told(self):
		frappe.set_user(MANAGER)
		with patch.object(api, "_broadcast_hr_inbox_refresh") as told:
			doc = self.attendance()
			api.reject_request(doc.doctype, doc.name, "Not on duty")
		told.assert_called_once()

	def test_whoever_asked_for_extra_pay_hears_of_it_not_who_gets_it(self):
		doc = frappe._dict(doctype="Additional Salary", employee=self.anna, owner=BINA, sent_by=MANAGER)
		self.assertEqual(api._requester_user(doc.doctype, doc), MANAGER)
		doc.sent_by = None
		self.assertEqual(api._requester_user(doc.doctype, doc), BINA)
		self.assertEqual(api._requester_user("Leave Application", doc), ANNA)

	def test_a_closed_job_is_not_handed_in(self):
		for status in ("Closed", "Archived", "Completed"):
			goal = self.goal(status=status)
			frappe.set_user(ANNA)
			self.refused(api.complete_task_instance, goal.name, says="already")
			self.assertEqual(frappe.db.get_value("Goal", goal.name, "status"), status)


class TestOwnCompanies(AppFixtures):
	def scope(self):
		return api._hr_company_scope(HR_EXEC)

	def test_the_companies_below_count_unless_hidden(self):
		top, below = "ZZ App Group", "ZZ App Plant"
		for name, lft, rgt in ((top, 900001, 900004), (below, 900002, 900003)):
			doc = frappe.new_doc("Company")
			doc.update({"company_name": name, "abbr": name[-5:], "default_currency": "INR"})
			doc.update({"lft": lft, "rgt": rgt})
			doc.name = name
			doc.db_insert()
		self.assertIsNone(self.scope())
		self.only(HR_EXEC, top)
		self.assertEqual(self.scope(), [top, below])
		frappe.db.set_value("User Permission", {"user": HR_EXEC, "for_value": top}, "hide_descendants", 1)
		self.assertEqual(self.scope(), [top])

	def test_a_rule_for_another_document_says_nothing_about_people(self):
		self.only(HR_EXEC, self.company, applicable_for="Sales Invoice")
		self.assertIsNone(self.scope())
		self.only(HR_EXEC, self.company, applicable_for="Employee")
		self.assertEqual(self.scope(), [self.company])

	def test_hr_of_another_company_gives_and_takes_no_work_here(self):
		goal = self.goal()
		frappe.set_user(HR_EXEC)
		self.assertIn(self.bina, task_moves.may_have(goal))
		self.assertEqual(api.create_team_task(self.anna, "ZZ Call the bank")["employee"], self.anna)

		frappe.set_user("Administrator")
		self.only(HR_EXEC, self.other_company())
		frappe.set_user(HR_EXEC)
		self.assertEqual(task_moves.may_have(goal), {})
		self.refused(api.create_team_task, self.anna, "ZZ Call the bank", exc=frappe.PermissionError)
		self.refused(api.reassign_task_instance, goal.name, self.bina, exc=frappe.PermissionError)
		self.refused(get_accountability, self.anna, exc=frappe.PermissionError)

	def test_hr_of_another_company_reopens_nothing_here(self):
		done = {"status": "Completed", "approved_by": MANAGER, "submitted_by": ANNA}
		self.only(HR_EXEC, self.other_company())
		goal = self.goal(**done)
		frappe.set_user(HR_EXEC)
		self.refused(api.reopen_task_instance, goal.name, exc=frappe.PermissionError)
		doc = self.raw(
			"Attendance Request",
			employee=self.anna,
			company=self.company,
			from_date=today(),
			to_date=today(),
			status="Needs Clarification",
		)
		self.refused(api.resubmit_attendance_request, doc.name, exc=frappe.PermissionError)

	def test_no_work_for_who_has_left(self):
		frappe.db.set_value("Employee", self.anna, "status", "Left")
		frappe.set_user(MANAGER)
		self.refused(api.create_team_task, self.anna, "ZZ Call the bank", says="not an active employee")

	def test_a_manager_sees_the_load_of_their_people_and_nobody_else_does(self):
		frappe.set_user(MANAGER)
		get_accountability(self.anna)
		frappe.set_user(ANNA)
		get_accountability()
		self.refused(get_accountability, self.bina, exc=frappe.PermissionError)


class TestLightPages(AppFixtures):
	def test_a_card_is_a_name_and_a_photo(self):
		frappe.set_user(ANNA)
		rows = api.get_employee_cards([self.anna, self.carl])
		self.assertEqual([row["name"] for row in rows], [self.anna])
		self.assertEqual(set(rows[0]), {"name", "employee_name", "image"})

	def test_the_list_of_policies_comes_without_their_text(self):
		policy = self.raw(
			"HRMS Policy",
			policy_name="ZZ Code",
			version="1",
			status="Active",
			company=self.company,
			kind="Policy",
			content_html="<p>Be on time.</p>",
		)
		ack = self.raw(
			"Employee Policy Acknowledgement",
			employee=self.anna,
			company=self.company,
			policy=policy.name,
			status="Pending",
			signed_text="I agree",
		)
		frappe.set_user(ANNA)
		(row,) = (r for r in api.get_pending_policy_acknowledgements() if r["name"] == ack.name)
		self.assertEqual(row["kind"], "Policy")
		self.assertFalse({"content_html", "signed_text", "steps"} & set(row))
		one = api.get_policy_acknowledgement(ack.name)
		self.assertEqual((one["content_html"], one["signed_text"]), ("<p>Be on time.</p>", "I agree"))
		frappe.set_user(BINA)
		self.assertEqual(api.get_policy_acknowledgement(ack.name), {})

	def test_home_gets_what_is_open_and_what_is_recent(self):
		old = {"due_date": add_days(today(), -400)}
		missed, done = self.goal(**old), self.goal(status="Completed", **old)
		recent = self.goal(status="Completed", due_date=add_days(today(), -20))
		frappe.set_user(ANNA)
		names = {row["name"] for row in api.get_my_task_instances()}
		self.assertLessEqual({missed.name, recent.name}, names)
		self.assertNotIn(done.name, names)
		self.assertEqual(api.get_my_task_instance(done.name)["name"], done.name)
		frappe.set_user(BINA)
		self.assertEqual(api.get_my_task_instance(done.name), {})

	def test_whose_job_it_was_is_told_by_name(self):
		goal = self.goal(delegated_from=self.bina)
		frappe.set_user(ANNA)
		self.assertEqual(
			api.get_my_task_instance(goal.name)["delegated_from_name"],
			frappe.db.get_value("Employee", self.bina, "employee_name"),
		)

	def test_a_half_day_is_one_day_of_the_leave(self):
		leave = {"half_day": 1, "half_day_date": getdate("2025-06-03")}
		self.assertEqual([api._is_half_day(leave, f"2025-06-0{d}") for d in (2, 3, 4)], [0, 1, 0])
		self.assertEqual(api._is_half_day({"half_day": 1, "half_day_date": None}, "2025-06-02"), 1)
		self.assertEqual(api._is_half_day({"half_day": 0, "half_day_date": None}, "2025-06-02"), 0)

	def test_a_name_never_the_login(self):
		self.assertEqual(name_of(ANNA), frappe.db.get_value("User", ANNA, "full_name"))
		frappe.db.set_value("User", HR_EXEC, "full_name", HR_EXEC)
		self.assertEqual(name_of(HR_EXEC), "ZZ Exec")
		frappe.db.set_value("Employee", self.hr_exec, "status", "Left")
		for login in (HR_EXEC, "nobody@example.com", None):
			self.assertEqual(name_of(login), "Name not available")


class TestFailuresAreNamed(AppFixtures):
	def broken(self, *args):
		raise ValueError("ZZ broken")

	def test_a_part_of_the_inbox(self):
		def _pending_leave_approvals(user):
			raise ValueError("ZZ broken")

		with patch.object(api, "_APPROVAL_PROVIDERS", (_pending_leave_approvals, lambda user: [])):
			self.assertEqual(api.get_pending_approvals(), [{"failed": "Leave"}])
			self.assertEqual(cockpit._approvals_waiting({}), 0)

	def test_a_part_of_the_dashboards(self):
		for page in (command_centre, hiring_dashboard):
			scope = page.get_scope()
			self.assertEqual(page.build(scope)["failed"], [], page.__name__)
			with patch.object(page, "_actions", side_effect=ValueError, __name__="_actions"):
				payload = page.build(page.get_scope())
			self.assertEqual((payload["failed"], payload["actions"]), (["Actions"], []))

	def test_applicants_are_counted_in_the_company_of_the_opening(self):
		opening = self.raw("Job Opening", job_title="ZZ Fitter", company=self.company, status="Open")
		scope = command_centre.get_scope(self.company)
		self.assertIn(opening.name, command_centre._applicants(scope, {})["job_title"][1])
		scope = command_centre.get_scope()
		scope.company_filter = OTHER_COMPANY
		self.assertEqual(command_centre._applicants(scope, {})["job_title"][1], command_centre.NOBODY)
		scope.company_filter = None
		self.assertEqual(command_centre._applicants(scope, {"status": "Open"}), {"status": "Open"})


class TestRoster(AppFixtures):
	def test_the_rest_of_a_broken_shift_stays_in_its_schedule(self):
		shift = frappe.new_doc("Shift Type")
		shift.update({"start_time": "09:00:00", "end_time": "17:00:00"})
		shift.name = "ZZ App Shift"
		shift.insert()
		schedule = self.raw("Shift Schedule Assignment", employee=self.anna, company=self.company)
		assignment = frappe.get_doc(
			{
				"doctype": "Shift Assignment",
				"employee": self.anna,
				"company": self.company,
				"shift_type": shift.name,
				"start_date": "2025-06-02",
				"end_date": "2025-06-10",
				"status": "Active",
				"shift_schedule_assignment": schedule.name,
			}
		).insert()
		assignment.submit()
		roster.break_shift(assignment.name, "2025-06-05")
		self.assertEqual(
			frappe.get_all(
				"Shift Assignment",
				filters={"employee": self.anna, "docstatus": 1, "shift_schedule_assignment": schedule.name},
				fields=["start_date", "end_date"],
				order_by="start_date",
				as_list=True,
			),
			(
				(getdate("2025-06-02"), getdate("2025-06-04")),
				(getdate("2025-06-06"), getdate("2025-06-10")),
			),
		)

	def test_the_holidays_of_each_one(self):
		days = {self.anna: "2025-06-09", self.bina: "2025-06-16"}
		for employee, day in days.items():
			holidays = frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": f"ZZ App {day}",
					"from_date": "2025-01-01",
					"to_date": "2025-12-31",
					"holidays": [{"holiday_date": day, "description": "ZZ Day"}],
				}
			).insert()
			frappe.db.set_value("Employee", employee, "holiday_list", holidays.name)
		shown = roster.get_holidays("2025-06-01", "2025-06-30", {"department": self.dept})
		for employee, day in days.items():
			(row,) = shown[employee]
			self.assertEqual(set(row), {"holiday", "holiday_date", "description", "weekly_off"})
			self.assertEqual((row["holiday_date"], row["description"]), (getdate(day), "ZZ Day"))
