# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""From the offer to the last day: what is checked again on sending, who works on a grievance,
where a team goes when its manager leaves or moves, and what cancelling puts back."""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.model.workflow import apply_workflow
from frappe.utils import add_days, add_to_date, add_years, getdate, now_datetime, today

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import employee_setup, onboarding_hub
from indian_hrms_compliance.hr.doctype.employee_referral.employee_referral import create_additional_salary
from indian_hrms_compliance.hr.doctype.exit_interview import exit_interview
from indian_hrms_compliance.hr.doctype.interview import interview
from indian_hrms_compliance.hr.doctype.job_opening.job_opening import close_expired_job_openings
from indian_hrms_compliance.hr.doctype.probation_review.probation_review import (
	create_probation_review_reminders,
)
from indian_hrms_compliance.hr.utils import (
	delete_employee_work_history,
	hr_of_company,
	rows_for_hr,
)
from indian_hrms_compliance.hr.virtual_employee import create_virtual_record
from indian_hrms_compliance.overrides import grievance_workflow, org_tree
from indian_hrms_compliance.overrides.disciplinary_action_workflow import (
	setup_disciplinary_action_workflow,
)
from indian_hrms_compliance.tests.test_hiring_flow import (
	HR_EXEC,
	HR_HEAD,
	MANAGER,
	HiringFixtures,
)
from indian_hrms_compliance.tests.test_offer_flow import OfferFixtures

PERSON = "exit.move.person@example.com"
RAISER = "exit.move.raiser@example.com"
PAN = "ZZMPK1234K"


class TestSendingAnOffer(OfferFixtures):
	def test_pay_raised_together_with_sending_is_above_the_band_too(self):
		self.band(25000)
		offer = self.offer(base=20000)
		self.assertFalse(offer.above_band)
		offer.base = 40000
		with self.assertRaisesRegex(frappe.ValidationError, "above the pay band"):
			offer.submit()

	def test_the_applicant_is_not_changed_to_one_without_a_requisition(self):
		offer = self.offer()
		stray = self.applicant("ZZ Stray Candidate")
		stray.db_set("job_title", None)
		for change in (offer.save, offer.submit):
			offer.reload()
			offer.job_applicant = stray.name
			with self.assertRaisesRegex(frappe.ValidationError, "choose an applicant of its job opening"):
				change()


class MovingFixtures(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for email in (PERSON, RAISER):
			cls.user(email, ["Employee"])
		frappe.get_doc("User", MANAGER).add_roles("Employee")
		cls.other_company = frappe.db.get_value("Company", {"name": ("!=", cls.company)}, "name")
		grievance_workflow.setup_grievance_workflow()
		setup_disciplinary_action_workflow()

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("moving")
		frappe.db.delete("User Permission", {"user": ("in", (HR_EXEC, HR_HEAD))})
		frappe.local.request_cache.clear()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="moving")
		frappe.local.request_cache.clear()

	def value(self, employee, field):
		return frappe.db.get_value("Employee", employee, field)

	def limited(self, user, company):
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Company", "for_value": company}
		).insert(ignore_permissions=True)
		frappe.clear_cache(user=user)


class TestGrievance(MovingFixtures):
	def setUp(self):
		super().setUp()
		self.raiser = self.employee("ZZ Grievance Raiser", self.dept, self.op, self.manager, RAISER)
		if not frappe.db.exists("Grievance Type", "ZZ Moving"):
			frappe.get_doc({"doctype": "Grievance Type", "name": "ZZ Moving"}).insert()
		self.grievance = frappe.get_doc(
			{
				"doctype": "Employee Grievance",
				"subject": "ZZ Too hot",
				"raised_by": self.raiser,
				"date": today(),
				"grievance_type": "ZZ Moving",
				"grievance_against_party": "Company",
				"grievance_against": self.company,
				"description": "ZZ",
			}
		).insert()

	def holders(self, status="Open"):
		return set(
			frappe.get_all(
				"ToDo",
				filters={
					"reference_type": "Employee Grievance",
					"reference_name": self.grievance.name,
					"status": status,
				},
				pluck="allocated_to",
			)
		)

	def decide(self, method, note="We looked at it"):
		frappe.set_user(HR_HEAD)
		with patch("frappe.db.commit"):
			method("Employee Grievance", self.grievance.name, comment=note)
		frappe.set_user("Administrator")
		self.grievance.reload()

	def test_hr_takes_it_up_in_the_app(self):
		self.decide(api.approve_request)
		doc = self.grievance
		self.assertEqual((doc.workflow_state, doc.status), ("HR Review", "Investigated"))
		self.assertEqual(doc.cause_of_grievance, "We looked at it")
		self.assertIn(HR_HEAD, self.holders())
		self.assertNotIn(doc.name, [r["name"] for r in api._pending_grievance_approvals(HR_HEAD)])
		# and the state holds on the next save
		doc.save()
		self.assertEqual(doc.status, "Investigated")

	def test_hr_closes_it_as_invalid_in_the_app(self):
		self.decide(api.reject_request)
		doc = self.grievance
		self.assertEqual((doc.workflow_state, doc.status, doc.docstatus), ("Invalid", "Invalid", 1))

	def test_the_manager_it_was_sent_to_finishes_it(self):
		doc = self.grievance
		apply_workflow(doc, "Send to Manager")
		self.assertEqual(self.holders(), {MANAGER})
		frappe.set_user(MANAGER)
		frappe.local.request_cache.clear()
		doc.reload()
		doc.update({"cause_of_grievance": "Old fans", "resolution_detail": "New fans"})
		doc.save()
		apply_workflow(doc, "Resolve")
		frappe.set_user("Administrator")
		doc.reload()
		self.assertEqual((doc.status, doc.docstatus), ("Resolved", 1))
		self.assertEqual((self.holders(), self.holders("Closed")), (set(), {MANAGER}))

	def test_a_step_that_is_over_holds_nobody(self):
		apply_workflow(self.grievance, "Send to Manager")
		self.grievance.reload()
		apply_workflow(self.grievance, "Escalate to HR")
		self.assertNotIn(MANAGER, self.holders())
		self.assertIn(HR_HEAD, self.holders())
		# whoever looked into it reads on, and decides no more
		share = {"share_doctype": self.grievance.doctype, "share_name": self.grievance.name, "user": MANAGER}
		self.assertEqual(frappe.db.get_value("DocShare", share, ["read", "write", "submit"]), (1, 0, 0))

	def test_hr_of_another_company_hears_nothing(self):
		self.limited(HR_EXEC, self.other_company)
		self.assertNotIn(HR_EXEC, hr_of_company(self.company, "HR User", "HR Manager"))
		self.assertIn(HR_EXEC, hr_of_company(self.other_company, "HR User"))
		self.decide(api.approve_request)
		self.assertIn(HR_HEAD, self.holders())
		self.assertNotIn(HR_EXEC, self.holders())

	def test_a_digest_holds_the_companies_its_reader_looks_after(self):
		self.limited(HR_EXEC, self.other_company)
		rows = [frappe._dict(company=self.company), frappe._dict(company=self.other_company)]
		seen = {
			user: companies
			for users, companies in rows_for_hr(rows, "HR User", "HR Manager")
			for user in users
		}
		self.assertEqual([r.company for r in seen[HR_EXEC]], [self.other_company])
		self.assertEqual(len(seen[HR_HEAD]), 2)

	def test_the_open_step_is_not_listed_to_all_staff(self):
		self.assertFalse(frappe.db.exists("Workflow Action", {"reference_name": self.grievance.name}))

	def test_an_older_workflow_gets_the_missing_steps_and_a_changed_one_stays(self):
		workflow = frappe.get_doc("Workflow", grievance_workflow.GRIEVANCE_WORKFLOW)
		steps = {(t.state, t.action, t.allowed) for t in workflow.transitions}
		self.assertIn(("Skip-Level Review", "Resolve", "Employee"), steps)
		workflow.set("transitions", [t for t in workflow.transitions if t.allowed != "HR Manager"])
		workflow.save()
		grievance_workflow.let_reviewers_finish()
		workflow.reload()
		self.assertFalse([t for t in workflow.transitions if t.allowed == "HR Manager"])


class TestLeavingManager(MovingFixtures):
	def leave(self, employee, new_manager=None, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Exit Request",
				"request_type": "Resignation",
				"employee": employee,
				"reason_category": "Better Opportunity",
				"submission_date": add_days(today(), -40),
				"intended_last_working_date": add_days(today(), -1),
				"reassign_reportees_to": new_manager,
				**values,
			}
		).insert()
		doc.db_set("status", "Approved")
		doc.reload()
		doc.settle()
		doc.reload()
		return doc

	def test_one_of_the_team_takes_over(self):
		boss = self.value(self.manager, "reports_to")
		doc = self.leave(self.manager, self.sub)
		self.assertNotIn("report to", doc.exit_blocker or "")
		self.assertEqual(self.value(self.manager, "status"), "Left")
		self.assertEqual(self.value(self.sub, "reports_to"), boss)
		self.assertEqual(self.value(self.sub2, "reports_to"), self.sub)

	def test_somebody_further_down_takes_over(self):
		deep = self.employee("ZZ Deep", self.dept, self.op, self.sub)
		boss = self.value(self.manager, "reports_to")
		self.leave(self.manager, deep)
		self.assertEqual(self.value(deep, "reports_to"), boss)
		self.assertEqual({self.value(e, "reports_to") for e in (self.sub, self.sub2)}, {deep})

	def test_a_new_manager_who_left_since_is_a_blocker(self):
		doc = self.leave(self.manager)  # to the boss
		self.assertEqual(self.value(self.manager, "status"), "Left")
		other = self.employee("ZZ Other Lead", self.dept, self.lead, None)
		reportee = self.employee("ZZ Reportee", self.dept, self.op, other)
		gone = self.employee("ZZ Gone", self.dept, self.lead, None)
		frappe.db.set_value("Employee", other, "reports_to", None)
		doc = frappe.get_doc(
			{
				"doctype": "Exit Request",
				"request_type": "Resignation",
				"employee": other,
				"reason_category": "Better Opportunity",
				"submission_date": add_days(today(), -40),
				"intended_last_working_date": add_days(today(), -1),
				"reassign_reportees_to": gone,
			}
		).insert()
		doc.db_set("status", "Approved")
		frappe.db.set_value("Employee", gone, "status", "Left")
		doc.reload()
		doc.save()  # HR works on the clearance: the choice made earlier does not stop them
		doc.settle()
		doc.reload()
		self.assertIn("Reassign Reportees To", doc.exit_blocker)
		self.assertEqual(self.value(other, "status"), "Active")
		self.assertEqual(self.value(reportee, "reports_to"), other)

	def test_the_team_of_a_virtual_record_gets_its_manager(self):
		person = self.employee("ZZ Both Sides", self.dept, self.lead, self.manager, PERSON)
		head = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "ZZ Head There",
				"company": self.other_company,
				"date_of_birth": "1980-01-01",
				"date_of_joining": "2020-01-01",
				"gender": "Female",
				"status": "Active",
				"designation": self.lead,
			}
		).insert(ignore_permissions=True)
		record = create_virtual_record(person, self.other_company, self.lead, reports_to=head.name)
		there = frappe.copy_doc(head)
		there.update({"first_name": "ZZ Under Virtual", "reports_to": record})
		there.insert(ignore_permissions=True)
		self.leave(person)
		self.assertEqual({self.value(e, "status") for e in (person, record)}, {"Left"})
		self.assertEqual(self.value(there.name, "reports_to"), head.name)

	def test_the_settlement_of_an_earlier_exit_is_not_taken(self):
		frappe.db.set_value("Employee", self.sub, "relieving_date", add_days(today(), -400))
		old = frappe.get_doc(
			{
				"doctype": "Full and Final Statement",
				"employee": self.sub,
				"company": self.company,
				"relieving_date": add_days(today(), -400),
				"transaction_date": today(),
			}
		)
		old.flags.ignore_mandatory = True
		old.insert(ignore_permissions=True)
		frappe.db.set_value("Employee", self.sub, "relieving_date", None)
		doc = self.leave(self.sub)
		self.assertTrue(doc.linked_full_and_final)
		self.assertNotEqual(doc.linked_full_and_final, old.name)

	def test_hr_of_another_company_is_not_told(self):
		self.limited(HR_EXEC, self.other_company)
		frappe.get_doc("User", HR_EXEC).add_roles("HR Manager")
		doc = self.leave(self.sub)
		told = frappe.get_all("PWA Notification", {"reference_document_name": doc.name}, pluck="to_user")
		self.assertNotIn(HR_EXEC, told)


class TestTransfer(MovingFixtures):
	def transfer(self, employee, submit=True, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Employee Transfer",
				"employee": employee,
				"company": self.value(employee, "company"),
				"transfer_date": today(),
				"transfer_details": [
					{
						"property": "Designation",
						"fieldname": "designation",
						"current": self.op,
						"new": self.lead,
					}
				],
				**values,
			}
		).insert()
		if submit:
			doc.submit()
		return doc

	def head_of_a_team(self):
		person = self.employee("ZZ Mover", self.dept, self.lead, self.manager, PERSON, pan_number=PAN)
		frappe.db.set_value("Employee", person, "is_primary_employer", 1)
		return person, self.employee("ZZ Movers Team", self.dept, self.op, person)

	def test_a_new_id_takes_the_team_and_the_primary_employer(self):
		person, member = self.head_of_a_team()
		doc = self.transfer(person, create_new_employee_id=1)
		new = doc.new_employee_id
		self.assertEqual((self.value(person, "status"), self.value(person, "user_id")), ("Left", ""))
		self.assertEqual((self.value(new, "user_id"), self.value(new, "is_primary_employer")), (PERSON, 1))
		self.assertEqual(self.value(member, "reports_to"), new)
		# taken back: the new record is deleted, then the transfer is cancelled
		frappe.delete_doc("Employee", new, ignore_permissions=True, force=True)
		self.assertEqual(self.value(member, "reports_to"), person)
		doc.reload()
		doc.cancel()
		self.assertEqual((self.value(person, "status"), self.value(person, "user_id")), ("Active", PERSON))

	def test_the_virtual_records_follow_the_new_id(self):
		person, _member = self.head_of_a_team()
		record = create_virtual_record(person, self.other_company, self.lead)
		doc = self.transfer(person, create_new_employee_id=1)
		self.assertEqual(
			frappe.db.get_value("Employee", record, ["virtual_of", "status"]), (doc.new_employee_id, "Active")
		)

	def test_a_move_to_another_company_leaves_the_team_and_the_manager_behind(self):
		person, member = self.head_of_a_team()
		self.limited(PERSON, self.company) if not frappe.db.exists(
			"User Permission", {"user": PERSON, "allow": "Company"}
		) else None
		joined = self.value(person, "date_of_joining")
		doc = self.transfer(person, new_company=self.other_company)
		self.assertEqual(self.value(person, "company"), self.other_company)
		self.assertNotEqual(self.value(person, "reports_to"), self.manager)
		self.assertEqual(self.value(member, "reports_to"), self.manager)
		self.assertEqual(getdate(self.value(person, "date_of_joining")), getdate(today()))
		permission = {"user": PERSON, "allow": "Company", "for_value": self.other_company}
		self.assertTrue(frappe.db.exists("User Permission", permission))
		doc.reload()
		doc.cancel()
		self.assertEqual(
			(
				self.value(person, "company"),
				self.value(person, "reports_to"),
				self.value(member, "reports_to"),
			),
			(self.company, self.manager, person),
		)
		self.assertEqual(self.value(person, "date_of_joining"), joined)
		self.assertFalse(frappe.db.exists("User Permission", permission))

	def test_a_team_without_another_manager_stops_the_move(self):
		person, _member = self.head_of_a_team()
		frappe.db.set_value("Employee", person, "reports_to", None)
		with self.assertRaisesRegex(frappe.ValidationError, "still report to"):
			self.transfer(person, new_company=self.other_company)

	def test_cancelling_removes_the_history_of_that_person_only(self):
		rows = []
		for name in ("ZZ History One", "ZZ History Two"):
			doc = frappe.get_doc("Employee", self.employee(name, self.dept, self.op))
			doc.append("internal_work_history", {"department": self.dept, "from_date": today()})
			doc.save()
			rows.append(doc)
		details = [frappe._dict(property="Department", new=self.dept)]
		delete_employee_work_history(details, rows[0], getdate(today()))
		left = [
			frappe.db.count("Employee Internal Work History", {"parent": doc.name, "department": self.dept})
			for doc in rows
		]
		self.assertEqual(left[1], 1)


class TestProbation(MovingFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.set_value(
			"Employee",
			self.sub,
			{
				"confirmation_status": "Probation",
				"scheduled_confirmation_date": add_days(today(), 5),
				"final_confirmation_date": None,
			},
		)

	def review(self, recommendation, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Probation Review",
				"employee": self.sub,
				"company": self.company,
				"review_date": today(),
				"recommendation": recommendation,
				**values,
			}
		)
		doc.flags.ignore_mandatory = True
		return doc.insert()

	def confirmation(self):
		fields = ["confirmation_status", "scheduled_confirmation_date", "final_confirmation_date"]
		return frappe.db.get_value("Employee", self.sub, fields)

	def reminders(self, status="Open"):
		return frappe.get_all(
			"ToDo",
			filters={"reference_type": "Employee", "reference_name": self.sub, "status": status},
			pluck="allocated_to",
		)

	def test_cancelling_puts_the_confirmation_back(self):
		before = self.confirmation()
		for recommendation, values in (
			("Confirm", {}),
			("Extend Probation", {"extension_days": 60}),
			("Release", {}),
		):
			doc = self.review(recommendation, **values)
			doc.submit()
			self.assertNotEqual(self.confirmation(), before)
			doc.cancel()
			self.assertEqual(self.confirmation(), before, recommendation)

	def test_a_later_decision_stays(self):
		doc = self.review("Extend Probation", extension_days=10)
		doc.submit()
		frappe.db.set_value("Employee", self.sub, "confirmation_status", "Confirmed")
		doc.cancel()
		self.assertEqual(self.confirmation()[0], "Confirmed")

	def test_an_extended_probation_is_reminded_of_again(self):
		create_probation_review_reminders()
		self.assertIn(HR_HEAD, self.reminders())
		self.review("Extend Probation", extension_days=10).submit()
		self.assertFalse(self.reminders())
		create_probation_review_reminders()
		self.assertIn(HR_HEAD, self.reminders())
		self.review("Confirm").submit()
		create_probation_review_reminders()
		self.assertFalse(self.reminders())

	def test_nobody_submits_the_review_of_themselves(self):
		mine = self.employee("ZZ HR Own", self.dept, self.op, self.manager, HR_HEAD)
		frappe.db.delete("User Permission", {"user": HR_HEAD})
		frappe.clear_cache(user=HR_HEAD)
		doc = self.review("Confirm", employee=mine)
		frappe.set_user(HR_HEAD)
		with self.assertRaisesRegex(frappe.PermissionError, "about yourself"):
			frappe.get_doc("Probation Review", doc.name).submit()


class TestDiscipline(MovingFixtures):
	def action(self, employee, **values):
		doc = frappe.get_doc(
			{
				"doctype": "Disciplinary Action",
				"employee": employee,
				"company": self.company,
				"action_date": today(),
				"nature_of_misconduct": "Policy Breach",
				"incident_description": "ZZ",
				**values,
			}
		)
		doc.flags.ignore_mandatory = True
		return doc.insert()

	def decided(self, doc, outcome):
		doc.db_set({"workflow_state": "Outcome Decided", "outcome": outcome})
		doc.reload()
		frappe.clear_messages()
		doc.save()
		return " ".join(str(m) for m in frappe.get_message_log())

	def test_a_written_warning_makes_the_letter(self):
		for nature, category in (("Policy Breach", "Policy"), ("POSH-related", None), ("Fraud", None)):
			doc = self.action(self.sub, nature_of_misconduct=nature)
			self.decided(doc, "Written Warning")
			self.assertTrue(doc.linked_warning_letter, nature)
			self.assertEqual(
				frappe.db.get_value("Appointment Letter", doc.linked_warning_letter, "warning_category")
				or None,
				category,
			)

	def test_a_resignation_does_not_stand_in_for_a_termination(self):
		resignation = frappe.get_doc(
			{
				"doctype": "Exit Request",
				"request_type": "Resignation",
				"employee": self.sub,
				"reason_category": "Better Opportunity",
				"submission_date": today(),
			}
		).insert()
		doc = self.action(self.sub)
		self.assertIn(resignation.name, self.decided(doc, "Termination"))
		self.assertFalse(doc.linked_exit_request)
		resignation.db_set("status", "Withdrawn")
		doc.save()
		self.assertEqual(
			frappe.db.get_value("Exit Request", doc.linked_exit_request, "request_type"), "Termination"
		)

	def test_hr_does_not_write_their_own(self):
		mine = self.employee("ZZ HR Own Action", self.dept, self.op, self.manager, HR_HEAD)
		frappe.db.delete("User Permission", {"user": HR_HEAD})
		frappe.clear_cache(user=HR_HEAD)
		doc = self.action(mine)
		frappe.set_user(HR_HEAD)
		doc = frappe.get_doc("Disciplinary Action", doc.name)
		for change in (doc.save, doc.delete):
			with self.assertRaisesRegex(frappe.PermissionError, "about yourself"):
				change()


class TestJoining(MovingFixtures):
	def application(self, **values):
		doc = frappe.new_doc("Employee Onboarding Application")
		doc.update(values)
		return doc

	def test_the_age_is_counted_in_birthdays(self):
		youngest = 18
		frappe.db.set_single_value("HR Settings", "onboarding_min_employment_age", youngest)
		with self.assertRaisesRegex(frappe.ValidationError, "under 18"):
			self.application(date_of_birth=add_days(add_years(today(), -youngest), 1))._validate_dob()
		self.application(date_of_birth=add_years(today(), -youngest))._validate_dob()

	def test_a_candidate_is_not_told_whose_number_it_is(self):
		known = self.employee("ZZ Known Pan", self.dept, self.op, pan_number=PAN)
		form = self.application(pan_number=PAN)
		with self.assertRaisesRegex(frappe.ValidationError, known):
			form._check_duplicates()
		frappe.flags.in_web_form = True
		try:
			with self.assertRaises(frappe.ValidationError) as refused:
				form._check_duplicates()
		finally:
			frappe.flags.in_web_form = False
		self.assertNotIn(known, str(refused.exception))
		# without a link the form is refused before any number is looked at
		frappe.set_user("Guest")
		with self.assertRaisesRegex(frappe.ValidationError, "link HR sent you"):
			self.application(pan_number=PAN).validate()

	def test_who_comes_back_signs_in_again_as_an_employee_only(self):
		person = self.employee("ZZ Comes Back", self.dept, self.op, None, PERSON)
		frappe.get_doc("User", PERSON).add_roles("HR User")
		login = frappe.get_doc("User", PERSON)
		login.enabled = 0
		login.save()
		employee_setup._open_again(login)
		self.assertFalse(frappe.db.get_value("User", PERSON, "enabled"))  # still employed elsewhere
		frappe.db.set_value("Employee", person, "status", "Left")
		employee_setup._open_again(frappe.get_doc("User", PERSON))
		self.assertTrue(frappe.db.get_value("User", PERSON, "enabled"))
		self.assertNotIn("HR User", frappe.get_roles(PERSON))

	def test_the_tasks_of_somebody_with_another_job_stay_with_them(self):
		one = frappe.get_doc("Employee", self.employee("ZZ Two Jobs", self.dept, self.op, None, PERSON))
		ended = SimpleNamespace(
			name="ZZ Other Job", user_id=PERSON, status="Left", has_value_changed=lambda field: True
		)
		with patch.object(onboarding_hub, "reassign_from") as handed:
			onboarding_hub.on_employee_update(ended)
			handed.assert_not_called()
			one.db_set("status", "Left")
			onboarding_hub.on_employee_update(ended)
			handed.assert_called_once_with(PERSON)

	def test_hr_makes_virtual_records_only_where_they_work(self):
		self.limited(HR_HEAD, self.company)
		frappe.set_user(HR_HEAD)
		with self.assertRaisesRegex(frappe.PermissionError, "do not look after"):
			create_virtual_record(self.sub, self.other_company, self.lead)

	def test_what_the_approvers_read_does_not_follow_the_chart(self):
		doc = self.approved()
		frappe.db.set_value("Employee", doc.reports_to, "department", self.other_dept)
		doc.department = None
		doc.fill_from_chart()
		self.assertIsNone(doc.department)

	def test_the_bonus_of_a_referral_is_paid_once(self):
		doc = frappe._dict(name="ZZ Referral", doctype="Employee Referral", referrer=self.sub)
		self.assertEqual(create_additional_salary(doc).employee, self.sub)
		made = frappe.new_doc("Additional Salary")
		made.update({"employee": self.sub, "ref_doctype": "Employee Referral", "ref_docname": "ZZ Referral"})
		made.db_insert()
		with self.assertRaisesRegex(frappe.ValidationError, "already in"):
			create_additional_salary(doc)

	def test_one_opening_that_fails_does_not_keep_the_others_open(self):
		names = []
		for title in ("ZZ Closing One", "ZZ Closing Two"):
			doc = frappe.new_doc("Job Opening")
			doc.update(
				{"job_title": title, "company": self.company, "designation": self.op, "status": "Open"}
			)
			doc.name, doc.closes_on = title, add_days(today(), -1)
			doc.route = frappe.scrub(title)
			doc.db_insert()
			names.append(title)
		real = frappe.get_doc

		def failing(*args, **kwargs):
			if args == ("Job Opening", names[0]):
				raise frappe.ValidationError("ZZ")
			return real(*args, **kwargs)

		with patch("frappe.get_doc", failing):
			close_expired_job_openings()
		self.assertEqual([frappe.db.get_value("Job Opening", n, "status") for n in names], ["Open", "Closed"])


class TestHeadWithTwoRecords(MovingFixtures):
	def test_the_head_is_known_by_any_of_their_records(self):
		head = self.employee("ZZ Two Records", self.dept, self.lead, None, PERSON)
		create_virtual_record(head, self.other_company, self.lead)
		frappe.db.set_value("Department", self.dept, "department_head", head)
		frappe.set_user(PERSON)
		mine = org_tree.get_my_department()
		found = next(d for d in mine["departments"] if d["department"] == self.dept)
		self.assertEqual((found["is_head"], found["head"]), (True, head))
		self.assertNotIn(head, [m["name"] for m in found["members"]])
		self.assertTrue(org_tree._heads_department(org_tree._caller_records(), self.dept))


class TestInterviews(MovingFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.delete("Interview")
		template = frappe.get_doc(
			{"doctype": "Email Template", "name": "ZZ Interview", "subject": "ZZ", "response": "ZZ"}
		).insert(ignore_if_duplicate=True)
		for field, value in {
			"send_interview_reminder": 1,
			"interview_reminder_template": template.name,
			"remind_before": "01:00:00",
			"send_interview_feedback_reminder": 1,
			"feedback_reminder_notification_template": template.name,
		}.items():
			frappe.db.set_single_value("HR Settings", field, value)

	def at(self, start, status="Pending"):
		doc = frappe.new_doc("Interview")
		doc.update(
			{
				"scheduled_on": start.date(),
				"from_time": start.time(),
				"to_time": add_to_date(start, minutes=5).time(),
				"status": status,
			}
		)
		doc.name = frappe.generate_hash(length=10)
		doc.db_insert()
		row = doc.append("interview_details", {"interviewer": HR_HEAD})
		row.parent, row.name = doc.name, frappe.generate_hash(length=10)
		row.db_insert()
		return doc.name

	def told(self, job, now):
		with patch.object(interview, "now_datetime", return_value=now), patch("frappe.sendmail") as mail:
			job()
		return {call.kwargs["reference_name"] for call in mail.call_args_list}

	def test_the_reminder_comes_in_the_hour_before(self):
		now = now_datetime().replace(hour=10, minute=0, second=0, microsecond=0)
		soon = self.at(add_to_date(now, minutes=30))
		self.at(add_to_date(now, hours=5))
		self.at(add_to_date(now, hours=-1))
		self.assertEqual(self.told(interview.send_interview_reminder, now), {soon})
		self.assertEqual(self.told(interview.send_interview_reminder, now), set())

	def test_feedback_is_asked_for_an_evening_interview_the_next_morning(self):
		now = now_datetime().replace(hour=0, minute=5, second=0, microsecond=0)
		evening = self.at(add_to_date(now, hours=-6), "Under Review")
		self.at(add_to_date(now, hours=9), "Under Review")
		self.assertEqual(self.told(interview.send_daily_feedback_reminder, now), {evening})

	def test_the_questionnaire_says_who_got_it_by_name(self):
		frappe.clear_messages()
		exit_interview.show_email_summary(["<a>ZZ One</a>"], ["<a>ZZ Two</a>"])
		message = str(frappe.get_message_log()[-1])
		self.assertIn("ZZ One", message)
		self.assertIn("ZZ Two", message)
