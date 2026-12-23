"""The hiring chain cannot be walked round: what each step decides (a status, an approval,
the pay, a link to the next document) is written by that step, and a save by hand, the API
or a cancel leaves neither a person hired without it nor a record that cannot be deleted."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance.hr import offer_flow, onboarding_hub
from indian_hrms_compliance.hr.doctype.employee_onboarding_application import (
	employee_onboarding_application as eoa,
)
from indian_hrms_compliance.hr.doctype.job_opening.job_opening import close_expired_job_openings
from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import decide
from indian_hrms_compliance.patches.v15_0 import end_the_hire_of_cancelled_offers
from indian_hrms_compliance.tests.pay_fixture import active_structure
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MD, HiringFixtures

FORM = "Employee Onboarding Application"
refused = frappe.ValidationError


class TestHiringTightness(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.structure = active_structure(cls.company)

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("tight")
		self.req = self.approved(reports_to=self.manager, no_of_positions=3)

	def tearDown(self):
		frappe.flags.check_direct_add = False
		frappe.flags.in_web_form = False
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="tight")

	# ------------------------------------------------------------------ builders
	def applicant(self, **fields):
		return frappe.get_doc(
			{
				"doctype": "Job Applicant",
				"applicant_name": "ZZ Tight",
				"email_id": f"zz.{frappe.generate_hash(length=6)}@example.com",
				"phone_number": "9876500022",
				"job_title": self.req.job_opening,
				**fields,
			}
		).insert(ignore_permissions=True)

	def offer(self, applicant=None, **fields):
		applicant = applicant or self.applicant()
		return frappe.get_doc(
			{
				"doctype": "Job Offer",
				"job_applicant": applicant.name,
				"applicant_name": applicant.applicant_name,
				"applicant_email": applicant.email_id,
				"company": self.company,
				"offer_date": today(),
				"designation": self.op,
				"salary_structure": self.structure,
				"calculate_component_amount_from": "Base and Variable",
				"base": 20000,
				"date_of_joining": add_days(today(), 10),
				"offer_valid_till": add_days(today(), 5),
				**fields,
			}
		).insert(ignore_permissions=True)

	def accepted(self, **fields):
		"""An offer the candidate accepted, its onboarding and its joining form."""
		offer = self.offer(**fields)
		offer.submit()
		frappe.set_user("Guest")
		offer_flow.answer_offer(offer.response_token, "accept")
		frappe.set_user("Administrator")
		offer.reload()
		hub = frappe.get_doc("Employee Onboarding", onboarding_hub.hub_of(offer.name))
		return offer, hub, frappe.get_doc(FORM, hub.onboarding_application)

	def joins(self, name="ZZ Tight Joiner", **fields):
		return self.employee(name, self.dept, self.op, self.manager, **fields)

	def as_hr(self, doctype, name):
		frappe.set_user(HR_EXEC)
		return frappe.get_doc(doctype, name)

	def status(self, doctype, name):
		return frappe.db.get_value(doctype, name, "status")

	# --------------------------------------------------------------- the requisition
	def test_what_was_approved_does_not_change(self):
		req = self.as_hr("Job Requisition", self.req.name)
		req.expected_compensation = 90000
		with self.assertRaisesRegex(refused, "Expected Pay"):
			req.save()
		# from the HR Head's approval on: the MD approves what the HR Head approved
		frappe.set_user("Administrator")
		waiting = self.raised(reports_to=self.manager)
		frappe.set_user(HR_HEAD)
		decide(waiting.name, "approve")
		waiting = self.as_hr("Job Requisition", waiting.name)
		waiting.no_of_positions = 9
		with self.assertRaisesRegex(refused, "Send it back"):
			waiting.save()

	def test_the_manager_who_left_can_be_replaced_on_it(self):
		boss = self.employee("ZZ Tight Boss", self.dept, self.lead, self.manager)
		req = self.approved(reports_to=boss)
		doc = self.as_hr("Job Requisition", req.name)
		doc.reports_to = self.manager
		with self.assertRaisesRegex(refused, "cannot change"):
			doc.save()
		frappe.db.set_value("Employee", boss, {"status": "Left", "relieving_date": today()})
		doc = self.as_hr("Job Requisition", req.name)
		doc.reports_to = self.manager
		doc.save()
		self.assertEqual(frappe.db.get_value("Job Requisition", req.name, "reports_to"), self.manager)

	def test_the_approvers_are_not_typed_in(self):
		doc = self.raised(reports_to=self.manager)
		doc = self.as_hr("Job Requisition", doc.name)
		doc.update({"hr_approver": HR_HEAD, "md_approver": MD, "job_opening": self.req.job_opening})
		doc.save()
		self.assertFalse(doc.hr_approver or doc.md_approver or doc.job_opening)

	def test_the_expected_pay_is_there_before_it_is_approved(self):
		doc = self.raised(reports_to=self.manager, expected_compensation=0)
		frappe.set_user(HR_HEAD)
		with self.assertRaisesRegex(refused, "Expected Pay per Month"):
			decide(doc.name, "approve")
		decide(doc.name, "send_back", "Say the pay")
		self.assertEqual(self.status("Job Requisition", doc.name), "Sent Back")

	def test_it_is_not_cancelled_behind_an_offer(self):
		offer = self.offer()
		offer.submit()
		frappe.set_user(HR_HEAD)
		with self.assertRaisesRegex(refused, offer.name):
			decide(self.req.name, "cancel", "ZZ no need")
		frappe.get_doc("Job Offer", offer.name).cancel()
		decide(self.req.name, "cancel", "ZZ no need")
		self.assertEqual(self.status("Job Requisition", self.req.name), "Cancelled")

	def test_an_employee_made_by_mistake_frees_the_position(self):
		self.req.db_set("no_of_positions", 1)
		offer, hub, form = self.accepted()
		person = self.joins(job_offer=offer.name, job_applicant=offer.job_applicant)
		form.db_set({"status": "Converted", "linked_employee": person})
		self.assertEqual(self.status("Job Requisition", self.req.name), "Filled")
		self.assertEqual(self.status("Job Opening", self.req.job_opening), "Closed")
		frappe.delete_doc("Employee", person)
		self.assertEqual(self.status("Job Requisition", self.req.name), "Open & Approved")
		self.assertEqual(self.status("Job Opening", self.req.job_opening), "Open")
		self.assertFalse(frappe.db.get_value("Employee Onboarding", hub.name, "employee"))
		form.reload()
		self.assertEqual((form.status, form.linked_employee), ("Verified", None))

	# ------------------------------------------------------------------ the opening
	def test_an_opening_comes_from_an_approved_requisition(self):
		frappe.flags.check_direct_add = True
		frappe.set_user(HR_EXEC)
		opening = {
			"doctype": "Job Opening",
			"job_title": "ZZ Loose",
			"company": self.company,
			"designation": self.op,
			"status": "Open",
		}
		with self.assertRaisesRegex(refused, "comes from a Job Requisition"):
			frappe.get_doc(opening).insert()
		with self.assertRaisesRegex(refused, "already"):
			frappe.get_doc({**opening, "job_requisition": self.req.name}).insert()

	def test_closing_the_opening_does_not_fill_the_requisition(self):
		opening = self.as_hr("Job Opening", self.req.job_opening)
		opening.status = "Closed"
		opening.save()
		self.assertEqual(self.status("Job Requisition", self.req.name), "Open & Approved")
		opening.status = "Open"
		opening.save()
		# nor does its last date
		frappe.set_user("Administrator")
		frappe.db.set_value(
			"Job Opening",
			opening.name,
			{"posted_on": add_days(today(), -9), "closes_on": add_days(today(), -1)},
		)
		close_expired_job_openings()
		self.assertEqual(self.status("Job Opening", opening.name), "Closed")
		self.assertEqual(self.status("Job Requisition", self.req.name), "Open & Approved")

	def test_the_opening_of_a_cancelled_requisition_stays_closed(self):
		decide(self.req.name, "cancel", "ZZ no need")
		opening = self.as_hr("Job Opening", self.req.job_opening)
		opening.status = "Open"
		with self.assertRaisesRegex(refused, "stays closed"):
			opening.save()

	def test_an_old_opening_is_taken_over_only_by_an_approved_requisition(self):
		waiting = self.raised(reports_to=self.manager)
		with self.assertRaisesRegex(refused, "Only an approved requisition"):
			self.as_hr("Job Requisition", waiting.name).associate_job_opening(self.req.job_opening)
		frappe.set_user("Administrator")
		other = self.approved(reports_to=self.manager)
		other.db_set("job_opening", None)
		with self.assertRaisesRegex(refused, "belongs to"):
			self.as_hr("Job Requisition", other.name).associate_job_opening(self.req.job_opening)

	# ---------------------------------------------------------------- the applicant
	def test_accepted_is_the_answer_to_an_offer(self):
		applicant = self.applicant()
		doc = self.as_hr("Job Applicant", applicant.name)
		doc.status = "Accepted"
		with self.assertRaisesRegex(refused, "accept their Job Offer"):
			doc.save()

	def test_an_applicant_with_an_offer_is_not_turned_down_or_moved(self):
		offer, _hub, _form = self.accepted()
		other = self.approved(reports_to=self.manager)
		doc = self.as_hr("Job Applicant", offer.job_applicant)
		doc.status = "Rejected"
		with self.assertRaisesRegex(refused, "Did Not Join"):
			doc.save()
		doc.reload()
		doc.job_title = other.job_opening
		with self.assertRaisesRegex(refused, "job opening cannot change"):
			doc.save()

	def test_a_joiner_is_not_an_internal_applicant(self):
		offer, _hub, _form = self.accepted()
		applicant = frappe.get_doc("Job Applicant", offer.job_applicant)
		self.joins(job_offer=offer.name, job_applicant=applicant.name, personal_email=applicant.email_id)
		applicant.reload()
		applicant.save()
		self.assertFalse(applicant.source_employee)

	# -------------------------------------------------------------------- the offer
	def test_the_status_of_an_offer_is_not_typed(self):
		offer = self.offer()
		draft = self.as_hr("Job Offer", offer.name)
		draft.status = "Accepted"
		draft.save()
		draft.submit()
		self.assertEqual(draft.status, "Ready to Send")
		draft.status = "Accepted"
		with self.assertRaisesRegex(refused, "candidate's answer"):
			draft.save()

	def test_pay_above_the_band_cannot_be_hidden(self):
		self.req.db_set("expected_compensation", 1000)
		# HR edits the opening's range: it does not lift what was approved
		frappe.db.set_value(
			"Job Opening", self.req.job_opening, {"upper_range": 900000, "salary_per": "Month"}
		)
		offer = self.offer()
		self.assertEqual((offer.above_band, offer.band_ceiling), (1, 1000))
		doc = self.as_hr("Job Offer", offer.name)
		doc.update({"band_approved_by": HR_HEAD, "band_md_approved_by": MD})
		doc.save()
		self.assertFalse(doc.band_approved_by or doc.band_md_approved_by)
		doc.gross = 500
		doc.save()
		self.assertEqual((doc.gross, doc.above_band), (offer.gross, 1))
		with self.assertRaisesRegex(refused, "above the pay band"):
			doc.submit()

	def test_the_dates_and_the_manager_are_right_before_it_is_sent(self):
		with self.assertRaisesRegex(refused, "before the offer date"):
			self.offer(date_of_joining=add_days(today(), -1)).submit()
		with self.assertRaisesRegex(refused, "after the Date of Joining"):
			self.offer(offer_valid_till=add_days(today(), 20)).submit()
		boss = self.employee("ZZ Tight Boss", self.dept, self.lead, None)
		self.req.db_set("reports_to", boss)
		offer = self.offer()
		frappe.db.set_value("Employee", boss, {"status": "Left", "relieving_date": today()})
		with self.assertRaisesRegex(refused, "not an active employee"):
			offer.submit()

	def test_a_rejected_applicant_gets_no_offer(self):
		applicant = self.applicant()
		applicant.db_set("status", "Rejected")
		with self.assertRaisesRegex(refused, "Mark them Shortlisted"):
			self.offer(applicant)

	def test_accepting_in_person_needs_the_signed_paper(self):
		offer = self.offer()
		offer.submit()
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(refused, "Upload the offer"):
			offer_flow.accept_in_person(offer.name, "/files/zz-there-is-none.pdf")
		self.assertEqual(self.status("Job Offer", offer.name), "Ready to Send")

	def test_a_new_offer_after_a_lapse_or_a_no_show(self):
		offer = self.offer()
		offer.submit()
		offer.db_set("status", "Lapsed")
		applicant = frappe.get_doc("Job Applicant", offer.job_applicant)
		self.offer(applicant).delete()
		offer, _hub, _form = self.accepted()
		frappe.set_user(HR_EXEC)
		offer_flow.mark_did_not_join(offer.name, "ZZ stayed")
		applicant = frappe.get_doc("Job Applicant", offer.job_applicant)
		self.assertEqual(applicant.status, "Rejected")
		applicant.status = "Shortlisted"
		applicant.save()
		self.assertTrue(self.offer(applicant).name)

	def test_one_offer_at_a_time_still(self):
		offer = self.offer()
		offer.submit()
		with self.assertRaises(refused):
			self.offer(frappe.get_doc("Job Applicant", offer.job_applicant))

	def test_cancelling_an_offer_ends_everything_it_started(self):
		offer, hub, form = self.accepted()
		frappe.set_user(HR_HEAD)
		frappe.get_doc("Job Offer", offer.name).cancel()
		frappe.set_user("Administrator")
		self.assertEqual(self.status("Job Offer", offer.name), "Cancelled")
		self.assertEqual(self.status("Job Applicant", offer.job_applicant), "Shortlisted")
		self.assertEqual(self.status(FORM, form.name), "Rejected")
		self.assertEqual(frappe.db.get_value("Employee Onboarding", hub.name, "docstatus"), 2)
		self.assertNotIn(offer.name, offer_flow.offers_holding(self.req.name))

	def test_an_offer_somebody_joined_on_is_not_cancelled(self):
		offer, _hub, _form = self.accepted()
		self.joins(job_offer=offer.name)
		with self.assertRaisesRegex(refused, "joined on this offer"):
			frappe.get_doc("Job Offer", offer.name).cancel()

	def test_offers_cancelled_before_are_put_right(self):
		offer, _hub, form = self.accepted()
		# as the old cancel left it: every record still said accepted
		frappe.db.set_value("Job Offer", offer.name, "docstatus", 2)
		joined, _hub, _form = self.accepted()
		self.joins(job_offer=joined.name, job_applicant=joined.job_applicant)
		frappe.db.set_value("Job Offer", joined.name, "docstatus", 2)
		end_the_hire_of_cancelled_offers.execute()
		self.assertEqual(self.status("Job Offer", offer.name), "Cancelled")
		self.assertEqual(self.status("Job Applicant", offer.job_applicant), "Shortlisted")
		self.assertEqual(self.status(FORM, form.name), "Rejected")
		# somebody joined on this one: they stay accepted
		self.assertEqual(self.status("Job Offer", joined.name), "Cancelled")
		self.assertEqual(self.status("Job Applicant", joined.job_applicant), "Accepted")

	# --------------------------------------------------------------- the onboarding
	def test_the_onboarding_ends_only_with_its_offer(self):
		offer, hub, _form = self.accepted()
		frappe.set_user(HR_HEAD)
		with self.assertRaisesRegex(refused, "ends with its offer"):
			frappe.get_doc("Employee Onboarding", hub.name).cancel()
		frappe.set_user("Administrator")
		self.joins(job_offer=offer.name)
		with self.assertRaisesRegex(refused, "joined through this onboarding"):
			frappe.get_doc("Employee Onboarding", hub.name).cancel()

	def test_an_onboarding_is_of_an_accepted_offer(self):
		offer = self.offer()
		offer.submit()
		hub = frappe.new_doc("Employee Onboarding")
		hub.update(
			{
				"job_offer": offer.name,
				"job_applicant": offer.job_applicant,
				"company": self.company,
				"date_of_joining": offer.date_of_joining,
				"boarding_begins_on": today(),
			}
		)
		with self.assertRaisesRegex(refused, "starts by itself"):
			hub.insert()

	def test_no_employee_while_the_onboarding_has_not_started(self):
		_offer, hub, form = self.accepted()
		frappe.db.set_value("Employee Onboarding", hub.name, "docstatus", 2)
		check = next(c for c in eoa.setup_checks(form) if c["label"] == "Before-joining tasks done")
		self.assertFalse(check["ok"])
		self.assertIn("has not started", check["fix"])

	# -------------------------------------------------------------- the joining form
	def quiet(self):
		"""The form's own completeness checks are tested elsewhere."""
		names = ("_validate_required_documents", "_validate_earlier_pay", "_validate_candidate_submission")
		return [patch.object(eoa.EmployeeOnboardingApplication, name, lambda self: None) for name in names]

	def test_a_bank_account_changed_after_the_check_is_checked_again(self):
		_offer, _hub, form = self.accepted()
		form.db_set(
			{
				"status": "Verified",
				"pan_verified": 1,
				"aadhaar_verified": 1,
				"bank_verified": 1,
				"photo_verified": 1,
				"bank_ac_no": "111122223333",
				"ifsc_code": "SBIN0001234",
				"verified_by": HR_HEAD,
			}
		)
		doc = self.as_hr(FORM, form.name)
		doc.bank_ac_no = "999988887777"
		doc.flags.ignore_mandatory = True
		for p in self.quiet():
			p.start()
			self.addCleanup(p.stop)
		doc.save()
		self.assertEqual((doc.status, doc.bank_verified, doc.pan_verified), ("Pending Verification", 0, 1))
		self.assertFalse(doc.verified_by)

	def test_the_form_keeps_its_offer_and_makes_its_own_employee(self):
		_offer, _hub, form = self.accepted()
		other, _hub2, _form2 = self.accepted()
		for p in self.quiet():
			p.start()
			self.addCleanup(p.stop)
		doc = self.as_hr(FORM, form.name)
		doc.update({"job_offer": other.name, "linked_employee": self.manager})
		doc.save()
		self.assertEqual((doc.job_offer, doc.linked_employee), (form.job_offer, None))
		form.db_set("status", "Pending Verification")
		doc = self.as_hr(FORM, form.name)
		doc.status = "Converted"
		doc.flags.ignore_mandatory = True
		with self.assertRaisesRegex(refused, "Create Employee"):
			doc.save()

	def test_a_visitor_needs_the_link_not_the_email(self):
		_offer, _hub, form = self.accepted()

		def sent(**extra):
			frappe.set_user("Guest")
			frappe.flags.in_web_form = True
			doc = frappe.new_doc(FORM)
			doc.update({"personal_email": form.personal_email, "status": "Pending Verification", **extra})
			doc._apply_invite_token()
			return doc.job_offer

		self.assertFalse(sent())
		self.assertEqual(sent(invite_token=form.invite_token), form.job_offer)

	# ----------------------------------------------------------------- the employee
	def test_what_a_person_was_hired_through_stays(self):
		offer, _hub, _form = self.accepted()
		person = self.joins(job_offer=offer.name, job_applicant=offer.job_applicant)
		doc = frappe.get_doc("Employee", person)
		frappe.set_user(HR_HEAD)
		doc.job_offer = None
		with self.assertRaisesRegex(refused, "hired through"):
			doc.save()
		frappe.set_user("Administrator")
		with self.assertRaisesRegex(refused, "already"):
			self.joins("ZZ Tight Second", job_offer=offer.name)

	def test_a_transfer_does_not_fill_a_second_position(self):
		offer, _hub, _form = self.accepted()
		person = self.joins(job_offer=offer.name, job_applicant=offer.job_applicant)
		transfer = frappe.get_doc(
			{
				"doctype": "Employee Transfer",
				"employee": person,
				"transfer_date": today(),
				"company": self.company,
				"create_new_employee_id": 1,
				"transfer_details": [
					{
						"property": "Designation",
						"fieldname": "designation",
						"current": self.op,
						"new": self.lead,
					}
				],
			}
		).insert()
		transfer.submit()
		self.assertTrue(transfer.new_employee_id)
		self.assertEqual(offer_flow.joined_through(self.req.name), {person})

	# ---------------------------------------------------------- a loop outside hiring
	def test_a_disciplinary_action_is_deleted_though_its_grievance_names_it(self):
		if not frappe.db.exists("Grievance Type", "ZZ Tight Grievance"):
			frappe.get_doc({"doctype": "Grievance Type", "name": "ZZ Tight Grievance"}).insert()
		grievance = frappe.get_doc(
			{
				"doctype": "Employee Grievance",
				"subject": "ZZ Tight",
				"raised_by": self.sub,
				"date": today(),
				"grievance_type": "ZZ Tight Grievance",
				"grievance_against_party": "Employee",
				"grievance_against": self.manager,
				"description": "ZZ",
			}
		).insert()
		action = frappe.get_doc(
			{
				"doctype": "Disciplinary Action",
				"employee": self.manager,
				"company": self.company,
				"initiation_date": today(),
				"linked_grievance": grievance.name,
				"allegation": "ZZ",
				"allegation_summary": "ZZ",
			}
		)
		action.flags.ignore_mandatory = True
		action.insert()
		# the grievance names the action once its outcome is decided
		if not frappe.db.exists("Workflow State", "Closed"):
			frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": "Closed"}).insert()
		action.db_set({"workflow_state": "Closed", "outcome": "No Action"})
		action.save()
		self.assertEqual(
			frappe.db.get_value("Employee Grievance", grievance.name, "linked_disciplinary_action"),
			action.name,
		)
		frappe.delete_doc("Disciplinary Action", action.name)
		self.assertFalse(
			frappe.db.get_value("Employee Grievance", grievance.name, "linked_disciplinary_action")
		)
		frappe.delete_doc("Employee Grievance", grievance.name)
