"""Job offers (hr/offer_flow.py): every offer is for an approved requisition, the candidate
answers on a private link, and an accepted offer leads to the joining form.

- An offer is made to an applicant of an approved requisition's opening, and takes the
  company, designation, department and reporting from the requisition.
- It is sent with an active salary structure, pay, a joining date and a valid-till date,
  and only while a position is free: offers out plus people joined stay within the
  positions asked for. A declined, lapsed or did-not-join offer frees its position.
- Pay above the band needs the HR Head and then the MD; below the band is fine.
- The link shows the offer and accepts or declines it, without a login. Accepting makes
  the joining form with what the offer fixed; the candidate's own submission keeps it.
- A walk-in accepts in person with the signed offer. Unanswered offers lapse.
- The employee made from the joining form carries the offer and fills the requisition.
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate, today

from indian_hrms_compliance.hr import offer_flow, onboarding_hub
from indian_hrms_compliance.hr.doctype.employee_onboarding_application import (
	employee_onboarding_application as eoa,
)
from indian_hrms_compliance.tests.pay_fixture import active_structure
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MD, HiringFixtures

BRANCH = "ZZ Offer Branch"
AADHAAR = "999999990019"


class OfferFixtures(HiringFixtures):
	"""An approved requisition with one position, and builders for its applicants and offers."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Branch", BRANCH):
			frappe.get_doc({"doctype": "Branch", "branch": BRANCH}).insert(ignore_permissions=True)
		cls.structure = active_structure(cls.company)
		cls.gender = frappe.db.get_value("Gender", {}, "name", order_by="creation asc")

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("offer_flow")
		self.req = self.approved(no_of_positions=1)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.flags.in_web_form = False
		frappe.db.rollback(save_point="offer_flow")

	# ------------------------------------------------------------------ builders
	def applicant(self, name="ZZ Offer Candidate", req=None, **extra):
		req = req or self.req
		return frappe.get_doc(
			{
				"doctype": "Job Applicant",
				"applicant_name": name,
				"email_id": f"zz.{frappe.generate_hash(length=6)}@example.com",
				"phone_number": "9876500011",
				"job_title": req.job_opening,
				**extra,
			}
		).insert(ignore_permissions=True)

	def offer(self, applicant=None, submit=False, **extra):
		applicant = applicant or self.applicant()
		doc = frappe.get_doc(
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
				**extra,
			}
		).insert(ignore_permissions=True)
		if submit:
			doc.submit()
		return doc

	def band(self, upper):
		frappe.db.set_value(
			"Job Opening", self.req.job_opening, {"upper_range": upper, "salary_per": "Month"}
		)

class TestOfferFlow(OfferFixtures):
	# -------------------------------------------------------- the requisition
	def test_an_offer_needs_an_applicant_of_an_approved_requisition(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Job Applicant"):
			frappe.get_doc(
				{
					"doctype": "Job Offer",
					"applicant_name": "ZZ Nobody",
					"applicant_email": "zz.nobody@example.com",
					"company": self.company,
					"offer_date": today(),
					"designation": self.op,
				}
			).insert(ignore_permissions=True)
		# an opening made by hand, without a requisition
		loose = frappe.get_doc(
			{
				"doctype": "Job Opening",
				"job_title": "ZZ Loose Opening",
				"designation": self.op,
				"company": self.company,
				"status": "Open",
			}
		)
		loose.flags.ignore_mandatory = True
		loose.flags.approved_requisition = True
		loose.insert(ignore_permissions=True)
		stray = frappe.get_doc(
			{
				"doctype": "Job Applicant",
				"applicant_name": "ZZ Stray",
				"email_id": "zz.stray@example.com",
				"job_title": loose.name,
			}
		).insert(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "not raised from a job requisition"):
			self.offer(stray)
		# a requisition on hold takes no offers
		applicant = self.applicant()
		frappe.db.set_value("Job Requisition", self.req.name, "status", "On Hold")
		with self.assertRaisesRegex(frappe.ValidationError, "Open & Approved"):
			self.offer(applicant)

	def test_the_requisition_fixes_the_place(self):
		offer = self.offer(department=self.other_dept, reports_to=self.outsider, designation=self.lead)
		self.assertEqual(offer.job_requisition, self.req.name)
		self.assertEqual(
			(offer.designation, offer.department, offer.reports_to), (self.op, self.dept, self.sub)
		)

	# ------------------------------------------------------- before sending
	def test_an_offer_is_sent_with_pay_dates_and_an_active_structure(self):
		offer = self.offer(date_of_joining=None)
		with self.assertRaisesRegex(frappe.ValidationError, "Date of Joining"):
			offer.submit()
		offer.reload()
		offer.update({"date_of_joining": add_days(today(), 10), "offer_valid_till": add_days(today(), -1)})
		offer.save(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "in the past"):
			offer.submit()
		offer.reload()
		offer.offer_valid_till = add_days(today(), 5)
		offer.save(ignore_permissions=True)
		frappe.db.set_value("Salary Structure", self.structure, "is_active", "No")
		with self.assertRaisesRegex(frappe.ValidationError, "is not active"):
			offer.submit()
		frappe.db.set_value("Salary Structure", self.structure, "is_active", "Yes")
		offer.reload()
		offer.submit()
		self.assertEqual(len(offer.response_token or ""), 48)
		self.assertEqual(offer.status, "Ready to Send")

	def test_offers_stay_within_the_positions(self):
		first = self.offer(submit=True)
		second = self.offer()
		with self.assertRaisesRegex(frappe.ValidationError, "positions"):
			second.submit()
		# a declined offer frees the position
		offer_flow.decline(first, "ZZ took another job")
		second.reload()
		second.submit()
		third = self.offer()
		with self.assertRaisesRegex(frappe.ValidationError, "positions"):
			third.submit()
		# so does a lapsed one
		frappe.db.set_value("Job Offer", second.name, "offer_valid_till", add_days(today(), -1))
		offer_flow.lapse_offers()
		self.assertEqual(frappe.db.get_value("Job Offer", second.name, "status"), "Lapsed")
		third.reload()
		third.submit()
		# and one accepted by someone who did not join
		offer_flow.accept(third, "In Person")
		fourth = self.offer()
		with self.assertRaisesRegex(frappe.ValidationError, "positions"):
			fourth.submit()
		third.reload()
		offer_flow.mark_did_not_join(third.name, "ZZ no show")
		fourth.reload()
		fourth.submit()

	def test_someone_who_joined_holds_the_position(self):
		self.req = self.approved(no_of_positions=2)
		joined = self.applicant()
		self.employee("ZZ Joined", self.dept, self.op, self.sub, job_applicant=joined.name)
		self.offer(submit=True)
		with self.assertRaisesRegex(frappe.ValidationError, "1 joined and 1 offers out"):
			self.offer().submit()

	def test_an_offer_whose_person_joined_holds_no_second_position(self):
		self.req = self.approved(no_of_positions=2)
		first = self.offer(submit=True)
		offer_flow.accept(first, "In Person")
		self.employee("ZZ Joined By Offer", self.dept, self.op, self.sub, job_offer=first.name)
		# one joined, nothing out: the second position is free
		self.offer().submit()

	# ------------------------------------------------------------- pay band
	def test_pay_above_the_band_needs_the_hr_head_then_the_md(self):
		self.band(15000)
		offer = self.offer(base=20000)
		self.assertEqual((offer.above_band, offer.band_ceiling), (1, 15000))
		with self.assertRaisesRegex(frappe.ValidationError, "Waiting for the HR Head"):
			offer.submit()
		# the MD cannot go first, nor can an HR executive approve
		frappe.set_user(MD)
		with self.assertRaisesRegex(frappe.ValidationError, "HR Head approves first"):
			offer_flow.approve_above_band(offer.name)
		frappe.set_user(HR_EXEC)
		with self.assertRaises(frappe.PermissionError):
			offer_flow.approve_above_band(offer.name)
		frappe.set_user(HR_HEAD)
		offer_flow.approve_above_band(offer.name)
		frappe.set_user("Administrator")
		offer.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "Waiting for the MD"):
			offer.submit()
		frappe.set_user(MD)
		offer_flow.approve_above_band(offer.name)
		frappe.set_user(HR_EXEC)
		offer.reload()
		offer.submit()
		self.assertEqual(offer.docstatus, 1)

	def test_a_change_of_pay_takes_back_the_approval(self):
		self.band(15000)
		offer = self.offer(base=20000)
		frappe.set_user(HR_HEAD)
		offer_flow.approve_above_band(offer.name)
		frappe.set_user("Administrator")
		offer.reload()
		offer.base = 22000
		offer.save(ignore_permissions=True)
		self.assertFalse(offer.band_approved_by)

	def test_below_the_band_and_the_requisition_fallback(self):
		self.band(50000)
		low = self.offer(base=8000)
		self.assertEqual(low.above_band, 0)
		low.submit()
		# no upper range on the opening: the requisition's expected pay a month is the band
		offer_flow.decline(low, "")
		self.band(0)
		frappe.db.set_value("Job Requisition", self.req.name, "expected_compensation", 12000)
		high = self.offer(base=20000)
		self.assertEqual((high.above_band, high.band_ceiling), (1, 12000))

	# --------------------------------------------------------------- the link
	def test_the_candidate_accepts_on_the_link_without_a_login(self):
		offer = self.offer(submit=True)
		self.assertIn("/offer?token=", offer_flow.link_of(offer))
		self.assertIsNone(offer_flow.offer_of_token("x" * 48))
		frappe.set_user("Guest")
		view = offer_flow.candidate_view(offer_flow.offer_of_token(offer.response_token))
		self.assertTrue(view["can_answer"])
		self.assertEqual(view["designation"], self.op)
		self.assertTrue(any(r["total"] for r in view["rows"]))
		out = offer_flow.answer_offer(offer.response_token, "accept")
		self.assertEqual(out["status"], "Accepted")
		self.assertIn("/onboarding/new?invite_token=", out["url"])
		with self.assertRaisesRegex(frappe.ValidationError, "already answered"):
			offer_flow.answer_offer(offer.response_token, "decline")
		frappe.set_user("Administrator")
		offer.reload()
		self.assertEqual((offer.status, offer.response_via), ("Accepted", "On the Link"))
		self.assertEqual(frappe.db.get_value("Job Applicant", offer.job_applicant, "status"), "Accepted")
		app = offer_flow.open_application_of(offer)
		self.assertEqual(
			(app.status, app.job_offer, app.target_company, app.target_designation, app.target_department),
			("Draft", offer.name, self.company, self.op, self.dept),
		)
		self.assertEqual((app.salary_structure, app.base), (self.structure, 20000))
		self.assertEqual(getdate(app.date_of_joining), getdate(offer.date_of_joining))
		self.assertEqual((app.personal_email, app.mobile_no), (offer.applicant_email, "9876500011"))
		# the page shows the way to the form
		self.assertTrue(offer_flow.candidate_view(offer)["joining_form"])

	def test_a_copied_link_marks_the_offer_sent(self):
		draft = self.offer()
		offer = self.offer(applicant=self.applicant("ZZ Second"))
		self.req.db_set("no_of_positions", 2)
		offer.submit()
		self.assertEqual(offer.status, "Ready to Send")
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			offer_flow.mark_sent(offer.name)
		frappe.set_user(HR_EXEC)
		offer_flow.mark_sent(offer.name)
		offer_flow.mark_sent(draft.name)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Job Offer", offer.name, "status"), "Awaiting Response")
		self.assertEqual(frappe.db.get_value("Job Offer", draft.name, "status"), "Draft")
		# still answerable once sent
		frappe.set_user("Guest")
		self.assertEqual(offer_flow.answer_offer(offer.response_token, "decline")["status"], "Rejected")

	def test_the_candidate_declines_and_a_bad_link_is_refused(self):
		offer = self.offer(submit=True)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			offer_flow.answer_offer("y" * 48, "accept")
		offer_flow.answer_offer(offer.response_token, "decline", "ZZ the commute is long")
		frappe.set_user("Administrator")
		offer.reload()
		self.assertEqual((offer.status, offer.outcome_reason), ("Rejected", "ZZ the commute is long"))
		self.assertEqual(frappe.db.get_value("Job Applicant", offer.job_applicant, "status"), "Rejected")
		self.assertIsNone(offer_flow.open_application_of(offer))

	def test_an_offer_past_its_date_lapses_and_cannot_be_answered(self):
		offer = self.offer(submit=True)
		# the last day still counts
		frappe.db.set_value("Job Offer", offer.name, "offer_valid_till", today())
		offer_flow.lapse_offers()
		offer.reload()
		self.assertTrue(offer_flow.candidate_view(offer)["can_answer"])
		frappe.db.set_value("Job Offer", offer.name, "offer_valid_till", add_days(today(), -1))
		frappe.set_user("Guest")
		with self.assertRaisesRegex(frappe.ValidationError, "ran out"):
			offer_flow.answer_offer(offer.response_token, "accept")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Job Offer", offer.name, "status"), "Lapsed")

	def test_the_page_shows_nothing_without_a_good_token(self):
		from indian_hrms_compliance.www import offer as page

		offer = self.offer(submit=True)
		frappe.set_user("Guest")
		for token, found in (("", False), ("z" * 48, False), (offer.response_token, True)):
			frappe.form_dict.token = token
			with patch("frappe.db.commit"), patch("frappe.sessions.get_csrf_token", return_value="t"):
				context = page.get_context(frappe._dict())
			self.assertEqual(bool(context.offer), found, token)
		frappe.form_dict.pop("token", None)

	# ------------------------------------------------------- the joining form
	def test_the_candidates_form_keeps_what_the_offer_fixed(self):
		offer = self.offer(submit=True)
		offer_flow.accept(offer, "On the Link")
		draft = offer_flow.open_application_of(offer)
		frappe.set_user("Guest")
		frappe.flags.in_web_form = True
		submitted = frappe.get_doc(
			{
				"doctype": "Employee Onboarding Application",
				"invite_token": draft.invite_token,
				"first_name": "Asha",
				"last_name": "As On Pan",
				"personal_email": "zz.changed@example.com",
				"mobile_no": "9000000001",
				"target_company": frappe.db.get_value("Company", {"name": ("!=", self.company)}),
				"date_of_birth": "1996-02-02",
				"gender": self.gender,
				"pan_number": "OFRPK1234K",
				"aadhaar_number": AADHAAR,
				"bank_ac_no": "123456789012",
				"ifsc_code": "HDFC0001234",
				"photo": "/private/files/zz-offer-photo.jpg",
				"father_spouse_relation": "Father",
				"father_or_spouse_name": "Test Father",
				"has_previous_pf": "No",
				"is_international_worker": "No",
				"prior_employment": "Fresher",
				"dpdp_consent": 1,
				"status": "Pending Verification",
				"documents": [{"document_type": "Aadhaar Card", "document": "/files/zz-offer-aadhaar.pdf"}],
			}
		).insert(ignore_permissions=True)
		frappe.flags.in_web_form = False
		frappe.set_user("Administrator")
		self.assertEqual(submitted.job_offer, offer.name)
		self.assertEqual(
			(submitted.personal_email, submitted.mobile_no, submitted.target_company),
			(offer.applicant_email, "9876500011", self.company),
		)
		# the name is the candidate's, as on their PAN
		self.assertEqual((submitted.first_name, submitted.last_name), ("Asha", "As On Pan"))
		self.assertEqual((submitted.salary_structure, submitted.base), (self.structure, 20000))
		# the offer's onboarding follows the form that replaced the draft
		hub = onboarding_hub.hub_of(offer.name)
		self.assertTrue(hub)
		self.assertEqual(submitted.employee_onboarding, hub)
		self.assertEqual(
			frappe.db.get_value("Employee Onboarding", hub, "onboarding_application"), submitted.name
		)
		self.assertFalse(frappe.db.exists("Employee Onboarding Application", draft.name))

	def test_hr_starts_the_joining_form_only_for_an_accepted_offer(self):
		offer = self.offer(submit=True)
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(frappe.ValidationError, "accepted"):
			eoa.start_onboarding_from_offer(offer.name)
		frappe.set_user("Administrator")
		offer_flow.accept(offer, "In Person")
		frappe.set_user(HR_EXEC)
		name = eoa.start_onboarding_from_offer(offer.name)
		# the open form again, not a second one
		self.assertEqual(eoa.start_onboarding_from_offer(offer.name), name)
		self.assertEqual(
			frappe.db.get_value("Employee Onboarding Application", name, "job_offer"), offer.name
		)

	# ------------------------------------------------------------ HR's answers
	def test_a_walk_in_accepts_in_person_with_the_signed_offer(self):
		offer = self.offer(submit=True)
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(frappe.ValidationError, "signed"):
			offer_flow.accept_in_person(offer.name, "")
		signed = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "zz-signed-offer.txt",
				"content": b"signed by the candidate",
				"is_private": 0,
			}
		).insert(ignore_permissions=True)
		out = offer_flow.accept_in_person(offer.name, signed.file_url)
		frappe.set_user("Administrator")
		offer.reload()
		# a public upload is moved to the private files, and the offer names it there
		signed.reload()
		self.assertTrue(signed.file_url.startswith("/private/files/"), signed.file_url)
		self.assertEqual(
			(offer.status, offer.response_via, offer.signed_offer), ("Accepted", "In Person", signed.file_url)
		)
		self.assertTrue(out["url"])
		self.assertEqual(
			frappe.db.get_value(
				"File", signed.name, ["attached_to_doctype", "attached_to_name", "is_private"]
			),
			("Job Offer", offer.name, 1),
		)
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(frappe.ValidationError, "Say why"):
			offer_flow.mark_did_not_join(offer.name, " ")
		with patch("frappe.sendmail") as sendmail:
			offer_flow.mark_did_not_join(offer.name, "ZZ stayed at the old job")
		sendmail.assert_not_called()
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Job Offer", offer.name, "status"), "Did Not Join")
		self.assertEqual(
			frappe.db.get_value("Employee Onboarding Application", out["application"], "status"), "Rejected"
		)

	def test_the_joiner_carries_the_offer_and_fills_the_requisition(self):
		offer = self.offer(submit=True)
		offer_flow.accept(offer, "On the Link")
		# joined through the offer alone (no applicant on the employee)
		self.employee("ZZ Offer Joiner", self.dept, self.op, self.sub, job_offer=offer.name)
		self.req.reload()
		self.assertEqual(self.req.status, "Filled")
		self.assertEqual(frappe.db.get_value("Job Opening", self.req.job_opening, "status"), "Closed")
