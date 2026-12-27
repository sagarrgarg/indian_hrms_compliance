# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, today

from erpnext.setup.doctype.employee.test_employee import make_employee

from indian_hrms_compliance.hr.doctype.exit_request import exit_request as exit_module
from indian_hrms_compliance.hr.doctype.exit_request.exit_request import (
	letters_given,
	process_exits,
	set_clearance,
)

COMPANY = "_Test Company"
BRANCH = "_Test Exit Branch"
TEMPLATE = "_Test Exit Clearance"


class TestExitRequest(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		for doctype in ("Exit Request", "Full and Final Statement", "Employee Separation Template"):
			frappe.db.delete(doctype)
		frappe.db.delete("ToDo", {"reference_type": "Exit Request"})
		if not frappe.db.exists("Branch", BRANCH):
			frappe.get_doc({"doctype": "Branch", "branch": BRANCH}).insert()

		self.head = self.make_person("exit_head@example.com")
		self.manager = self.make_person("exit_manager@example.com", reports_to=self.head)
		self.employee = self.make_person("exit_leaver@example.com", reports_to=self.manager)
		self.hr_user = "exit_hr@example.com"
		self.make_person(self.hr_user)
		frappe.get_doc("User", self.hr_user).add_roles("HR Manager")
		# HR works on every employee, not only on its own record.
		frappe.db.delete("User Permission", {"user": self.hr_user})
		frappe.clear_cache(user=self.hr_user)
		self.md = "exit_md@example.com"
		self.make_person(self.md)
		frappe.get_doc("User", self.md).add_roles("Hiring Approver")

	def tearDown(self):
		frappe.set_user("Administrator")

	def make_person(self, user, reports_to=None):
		# A person relieved by an earlier test has a disabled login.
		if frappe.db.exists("User", user):
			frappe.db.set_value("User", user, "enabled", 1)
		# ERPNext's helper finds an existing employee by this name
		if existing := frappe.db.get_value("Employee", {"user_id": user}):
			frappe.db.set_value("Employee", existing, "employee_name", user)
		return make_employee(
			user,
			company=COMPANY,
			branch=BRANCH,
			reports_to=reports_to,
			notice_number_of_days=30,
			relieving_date=None,
			resignation_letter_date=None,
		)

	def make_exit(self, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Exit Request",
				"request_type": "Resignation",
				"employee": self.employee,
				"reason_category": "Better Opportunity",
				**values,
			}
		)
		doc.insert()
		return doc

	def confirm(self, doc):
		"""HR sends an exit it raised; the MD approves it."""
		doc.request_approval()
		user = frappe.session.user
		frappe.set_user(self.md)
		frappe.get_doc("Exit Request", doc.name).approve()
		frappe.set_user(user)
		doc.reload()

	def resign(self, last_day=None):
		"""The leaver resigns from the app."""
		from indian_hrms_compliance.api import submit_resignation_request

		frappe.set_user("exit_leaver@example.com")
		name = submit_resignation_request("Better Opportunity", "Moving cities", last_day)["name"]
		frappe.set_user("Administrator")
		return frappe.get_doc("Exit Request", name)

	def let_last_day_pass(self, doc):
		"""Move the whole exit 40 days back, as if the notice has been served."""
		shift = {
			"submission_date": add_days(doc.submission_date, -40),
			"intended_last_working_date": add_days(doc.intended_last_working_date, -40),
		}
		frappe.db.set_value("Exit Request", doc.name, shift)
		frappe.db.set_value("Employee", doc.employee, "relieving_date", shift["intended_last_working_date"])
		return frappe.get_doc("Exit Request", doc.name)

	def run_daily_job(self):
		with patch.object(frappe.db, "commit"), patch.object(frappe.db, "rollback"):
			process_exits()

	# ------------------------------------------------------------------ the short path
	def test_resignation_takes_one_approval_then_runs_itself(self):
		from indian_hrms_compliance.api import approve_request

		doc = self.resign(last_day=add_days(today(), 10))
		self.assertEqual(doc.status, "Pending Approval")
		self.assertEqual(doc.approver, "exit_manager@example.com")
		self.assertEqual(doc.notice_shortfall_days, 20)
		self.assertEqual(doc.notice_disposition, "Short Notice (recovery)")

		frappe.set_user("exit_manager@example.com")
		approve_request("Exit Request", doc.name)
		frappe.set_user("Administrator")

		doc.reload()
		self.assertEqual(doc.status, "Approved")
		self.assertEqual(doc.decided_by, "exit_manager@example.com")
		employee = frappe.db.get_value(
			"Employee", self.employee, ["status", "relieving_date", "resignation_letter_date"], as_dict=True
		)
		self.assertEqual(employee.status, "Active")
		self.assertEqual(getdate(employee.relieving_date), getdate(add_days(today(), 10)))
		self.assertEqual(getdate(employee.resignation_letter_date), getdate(today()))

		# Nothing moves before the last working day has passed.
		self.run_daily_job()
		self.assertEqual(frappe.db.get_value("Employee", self.employee, "status"), "Active")

		doc = self.let_last_day_pass(doc)
		self.run_daily_job()
		doc.reload()
		self.assertEqual(frappe.db.get_value("Employee", self.employee, "status"), "Left")
		self.assertFalse(doc.exit_blocker)
		self.assertTrue(doc.linked_full_and_final)

		fnf = frappe.get_doc("Full and Final Statement", doc.linked_full_and_final)
		self.assertEqual(fnf.exit_request, doc.name)
		self.assertEqual(fnf.docstatus, 0)
		self.assertEqual(fnf.notice_balance_days, 20)

		for row in [*fnf.payables, *fnf.receivables]:
			row.status = "Settled"
		fnf.submit()
		# nothing to pay, so it is Paid; the letters are still to be given
		self.assertEqual(frappe.db.get_value("Exit Request", doc.name, "status"), "Approved")
		self.assertEqual(letters_given(doc.name), "Completed")

		fnf.cancel()
		self.assertEqual(frappe.db.get_value("Exit Request", doc.name, "status"), "Approved")

	def test_an_exit_of_hr_takes_one_approval_and_settles_at_once(self):
		frappe.set_user(self.hr_user)
		doc = self.make_exit(
			request_type="Termination",
			reason_category="Redundancy (Termination)",
			submission_date=add_days(today(), -3),
			intended_last_working_date=add_days(today(), -1),
		)
		# The employer cut the notice short, so it owes the balance.
		self.assertEqual(doc.notice_shortfall_days, 28)
		self.assertEqual(doc.notice_disposition, "Pay in Lieu of Notice")

		self.confirm(doc)
		self.assertEqual(doc.status, "Approved")
		self.assertEqual(frappe.db.get_value("Employee", self.employee, "status"), "Left")
		self.assertTrue(frappe.db.get_value("Exit Request", doc.name, "linked_full_and_final"))

	def test_misconduct_dismissal_waives_notice_pay(self):
		doc = self.make_exit(
			request_type="Termination",
			reason_category="Misconduct (Termination)",
			intended_last_working_date=today(),
		)
		self.assertEqual(doc.notice_shortfall_days, 30)
		self.assertEqual(doc.notice_disposition, "Waived")

	def test_retirement_and_death_carry_no_notice(self):
		for request_type, reason in (("Retirement", "Retirement"), ("Death", "Death")):
			frappe.db.delete("Exit Request")
			doc = self.make_exit(request_type=request_type, reason_category=None)
			self.assertEqual(doc.reason_category, reason)
			self.assertEqual(doc.notice_shortfall_days, 0)
			self.assertEqual(doc.notice_disposition, "Will Serve in Full")

	def test_absconding_may_be_dated_before_it_is_recorded(self):
		doc = self.make_exit(
			request_type="Absconding",
			reason_category=None,
			intended_last_working_date=add_days(today(), -12),
		)
		self.assertEqual(doc.notice_shortfall_days, 30)
		self.assertEqual(doc.notice_disposition, "Short Notice (recovery)")
		with self.assertRaises(frappe.ValidationError):
			self.make_exit(
				employee=self.manager,
				intended_last_working_date=add_days(today(), -12),
			)

	# ------------------------------------------------------------------ who may do what
	def test_only_the_manager_or_hr_decides_and_never_the_leaver(self):
		doc = self.resign()
		frappe.set_user("exit_leaver@example.com")
		self.assertRaises(frappe.PermissionError, frappe.get_doc("Exit Request", doc.name).approve)
		frappe.set_user("exit_head@example.com")
		self.assertRaises(frappe.PermissionError, frappe.get_doc("Exit Request", doc.name).approve)
		frappe.set_user(self.hr_user)
		frappe.get_doc("Exit Request", doc.name).approve()
		self.assertEqual(frappe.db.get_value("Exit Request", doc.name, "status"), "Approved")

	def test_hr_cannot_decide_its_own_exit(self):
		frappe.set_user(self.hr_user)
		doc = self.make_exit(employee=frappe.db.get_value("Employee", {"user_id": self.hr_user}))
		doc.request_approval()
		self.assertRaises(frappe.PermissionError, doc.approve)

	def test_reject_needs_a_comment_and_frees_the_employee_to_resign_again(self):
		doc = self.resign()
		frappe.set_user("exit_manager@example.com")
		self.assertRaises(frappe.ValidationError, frappe.get_doc("Exit Request", doc.name).reject)
		frappe.get_doc("Exit Request", doc.name).reject("Please stay till the audit closes")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Exit Request", doc.name, "status"), "Rejected")
		self.assertEqual(self.resign().status, "Pending Approval")

	def test_one_open_exit_per_employee(self):
		self.resign()
		self.assertRaises(frappe.ValidationError, self.make_exit, request_type="Termination")

	def test_leaver_raises_only_own_resignation_and_edits_only_the_draft(self):
		frappe.set_user("exit_leaver@example.com")
		with self.assertRaises(frappe.PermissionError):
			self.make_exit(employee=self.manager)
		with self.assertRaises(frappe.PermissionError):
			self.make_exit(request_type="Termination")

		doc = self.make_exit()
		doc.reason_details = "Still a draft"
		doc.save()
		# The status moves only through the transition methods.
		doc.status = "Approved"
		doc.save()
		self.assertEqual(doc.status, "Draft")

		doc.request_approval()
		doc.reason_details = "Changed after submitting"
		self.assertRaises(frappe.PermissionError, doc.save)

	def test_leaver_withdraws_before_the_decision(self):
		from indian_hrms_compliance.api import withdraw_resignation_request

		doc = self.resign()
		frappe.set_user("exit_leaver@example.com")
		withdraw_resignation_request(doc.name)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Exit Request", doc.name, "status"), "Withdrawn")
		self.assertIsNone(frappe.db.get_value("Employee", self.employee, "relieving_date"))

	# ------------------------------------------------------------------ approval effects
	def test_hr_calls_off_an_approved_exit(self):
		doc = self.resign(last_day=add_days(today(), 10))
		frappe.set_user(self.hr_user)
		doc = frappe.get_doc("Exit Request", doc.name)
		doc.approve()
		doc.start_full_and_final()
		fnf = doc.linked_full_and_final
		self.assertTrue(frappe.db.exists("Full and Final Statement", fnf))

		self.assertRaises(frappe.ValidationError, doc.withdraw)  # a comment is required
		doc.withdraw("Retained with a revised offer")
		self.assertEqual(doc.status, "Withdrawn")
		self.assertFalse(frappe.db.exists("Full and Final Statement", fnf))
		employee = frappe.db.get_value(
			"Employee", self.employee, ["status", "relieving_date", "resignation_letter_date"], as_dict=True
		)
		self.assertEqual(employee.status, "Active")
		self.assertIsNone(employee.relieving_date)
		self.assertIsNone(employee.resignation_letter_date)

	def test_changing_the_last_day_of_an_approved_exit_moves_the_relieving_date(self):
		doc = self.resign(last_day=add_days(today(), 10))
		frappe.set_user(self.hr_user)
		doc = frappe.get_doc("Exit Request", doc.name)
		doc.approve()
		doc.intended_last_working_date = add_days(today(), 20)
		doc.save()
		self.assertEqual(doc.notice_shortfall_days, 10)
		self.assertEqual(
			getdate(frappe.db.get_value("Employee", self.employee, "relieving_date")),
			getdate(add_days(today(), 20)),
		)

	def test_clearance_comes_from_the_template_and_holds_the_settlement(self):
		frappe.get_doc(
			{
				"doctype": "Employee Separation Template",
				"title": TEMPLATE,
				"company": COMPANY,
				"default_no_dues_items": [
					{"clearance_area": "Reporting Manager", "description": "Handover", "blocking": 1},
					{
						"clearance_area": "IT",
						"clearance_owner": "exit_head@example.com",
						"description": "Laptop and accounts",
						"blocking": 1,
					},
					{
						"clearance_area": "Admin",
						"clearance_owner": self.hr_user,
						"description": "ID card",
						"blocking": 0,
					},
				],
			}
		).insert()

		doc = self.resign(last_day=add_days(today(), 10))
		frappe.set_user(self.hr_user)
		frappe.get_doc("Exit Request", doc.name).approve()
		frappe.set_user("Administrator")
		doc.reload()

		owners = {row.clearance_area: row.clearance_owner for row in doc.no_dues_items}
		self.assertEqual(
			owners,
			{
				"Reporting Manager": "exit_manager@example.com",
				"IT": "exit_head@example.com",
				"Admin": self.hr_user,
			},
		)
		todos = frappe.get_all(
			"ToDo",
			filters={"reference_type": "Exit Request", "reference_name": doc.name, "status": "Open"},
			pluck="allocated_to",
		)
		self.assertCountEqual(todos, ["exit_manager@example.com", "exit_head@example.com", self.hr_user])

		doc = self.let_last_day_pass(doc)
		doc.settle()
		fnf = frappe.get_doc("Full and Final Statement", doc.linked_full_and_final)
		for row in [*fnf.payables, *fnf.receivables]:
			row.status = "Settled"
		fnf.save()
		self.assertRaises(frappe.ValidationError, fnf.submit)

		manager_row, it_row = doc.no_dues_items[0].name, doc.no_dues_items[1].name
		frappe.set_user("exit_manager@example.com")
		self.assertRaises(frappe.PermissionError, set_clearance, doc.name, it_row, "Cleared")
		set_clearance(doc.name, manager_row, "Cleared", "Handover done")
		frappe.set_user("exit_head@example.com")
		set_clearance(doc.name, it_row, "Cleared")
		frappe.set_user("Administrator")

		self.assertEqual(
			frappe.get_all(
				"ToDo",
				filters={"reference_type": "Exit Request", "reference_name": doc.name, "status": "Open"},
				pluck="allocated_to",
			),
			[self.hr_user],
		)
		# The non-blocking row is still pending and does not hold the settlement.
		frappe.get_doc("Full and Final Statement", fnf.name).submit()
		self.assertEqual(letters_given(doc.name), "Completed")

	def test_settled_lines_stay_settled_until_their_amount_changes(self):
		doc = self.make_exit(
			request_type="Termination",
			reason_category="Redundancy (Termination)",
			submission_date=add_days(today(), -3),
			intended_last_working_date=add_days(today(), -1),
		)
		self.confirm(doc)
		fnf = frappe.get_doc("Full and Final Statement", doc.reload().linked_full_and_final)
		# Nothing to settle on a line without an amount.
		fnf.append("payables", {"component": "Reward"})
		fnf.save()
		self.assertEqual([row.status for row in fnf.payables], ["Settled"])

		line = fnf.payables[0]
		line.amount = 5000
		fnf.save()
		self.assertEqual(line.status, "Unsettled")

		line.status = "Settled"
		fnf.save()
		fnf.save()  # the computed lines are refreshed on every save
		self.assertEqual(fnf.payables[0].status, "Settled")

		fnf.payables[0].amount = 6000
		fnf.save()
		self.assertEqual(fnf.payables[0].status, "Unsettled")

	def test_reportees_move_to_the_next_manager_before_the_leaver_is_relieved(self):
		doc = self.make_exit(
			employee=self.manager,
			request_type="Termination",
			reason_category="Redundancy (Termination)",
			submission_date=add_days(today(), -3),
			intended_last_working_date=add_days(today(), -1),
		)
		self.confirm(doc)
		self.assertEqual(frappe.db.get_value("Employee", self.manager, "status"), "Left")
		self.assertEqual(frappe.db.get_value("Employee", self.employee, "reports_to"), self.head)

	def test_a_failed_step_is_recorded_and_does_not_stop_the_rest(self):
		doc = self.make_exit(
			request_type="Termination",
			reason_category="Redundancy (Termination)",
			submission_date=add_days(today(), -3),
			intended_last_working_date=add_days(today(), -1),
		)
		with patch.object(
			exit_module.ExitRequest, "mark_left", side_effect=frappe.ValidationError("KRA owner")
		):
			self.confirm(doc)
		doc.reload()
		self.assertEqual(doc.status, "Approved")
		self.assertIn("KRA owner", doc.exit_blocker)
		self.assertTrue(doc.linked_full_and_final)
		steps = {step["key"]: step["state"] for step in doc.get_progress()["steps"]}
		self.assertEqual(steps["last_day"], "blocked")
		self.assertEqual(steps["settlement"], "current")

		# Once the cause is fixed the next run finishes the step and clears the note.
		doc.settle()
		doc.reload()
		self.assertFalse(doc.exit_blocker)
		self.assertEqual(frappe.db.get_value("Employee", self.employee, "status"), "Left")

	def test_disciplinary_dismissal_opens_a_draft_for_hr(self):
		action = frappe.new_doc("Disciplinary Action")
		action.update({"name": "_Test DA Exit", "employee": self.employee, "outcome": "Dismissal"})
		with patch.object(frappe, "msgprint"):
			action._trigger_termination()
		doc = frappe.get_doc("Exit Request", action.linked_exit_request)
		self.assertEqual((doc.request_type, doc.status), ("Termination", "Draft"))
		self.assertEqual(doc.notice_disposition, "Waived")
		self.assertEqual(frappe.db.get_value("Employee", self.employee, "status"), "Active")
