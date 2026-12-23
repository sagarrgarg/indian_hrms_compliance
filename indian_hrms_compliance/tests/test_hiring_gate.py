"""The hiring chain is the only way in: a joining form comes from an accepted Job Offer,
Create Employee needs that offer with a free position, a System Manager's direct add
needs an approved requisition with an open position, and forms started before offers
were required finish the old way, flagged."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance.hr import offer_flow
from indian_hrms_compliance.hr.doctype.employee_onboarding_application import (
	employee_onboarding_application as eoa,
)
from indian_hrms_compliance.hr.joiner_gate import approved_path
from indian_hrms_compliance.hr.web_form.employee_onboarding import employee_onboarding as joining_page
from indian_hrms_compliance.tests.legacy_forms import legacy
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC
from indian_hrms_compliance.tests.test_offer_flow import BRANCH, OfferFixtures


class TestHiringGate(OfferFixtures):
	def tearDown(self):
		frappe.flags.check_direct_add = False
		frappe.form_dict.pop("invite_token", None)
		super().tearDown()

	# ------------------------------------------------------------------ builders
	def form(self, **fields):
		return frappe.get_doc(
			{
				"doctype": "Employee Onboarding Application",
				"status": "Draft",
				"first_name": "ZZ Gate",
				"personal_email": f"zz.{frappe.generate_hash(length=6)}@example.com",
				"target_company": self.company,
				"target_designation": self.op,
				**fields,
			}
		)

	def accepted_form(self):
		offer = self.offer(submit=True)
		offer_flow.accept(offer, "In Person")
		offer.reload()
		return offer, offer_flow.open_application_of(offer)

	@staticmethod
	def shift():
		name = "ZZ Gate Shift"
		if not frappe.db.exists("Shift Type", name):
			frappe.get_doc(
				{"doctype": "Shift Type", "name": name, "start_time": "09:00:00", "end_time": "18:00:00"}
			).insert(ignore_permissions=True)
		return name

	def offer_row(self, app):
		return eoa.setup_checks(app)[0]

	def person(self, name, **extra):
		return frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": name,
				"company": self.company,
				"branch": BRANCH,
				"date_of_birth": "1992-03-03",
				"date_of_joining": today(),
				"gender": self.gender,
				"status": "Active",
				"create_user_permission": 0,
				**extra,
			}
		)

	# --------------------------------------------------------- the joining form
	def test_hr_cannot_start_a_joining_form_without_an_offer(self):
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(frappe.ValidationError, "comes from an accepted Job Offer"):
			self.form().insert()

	def test_a_public_submission_without_the_link_is_refused(self):
		frappe.set_user("Guest")
		frappe.flags.in_web_form = True
		with self.assertRaisesRegex(frappe.ValidationError, "link HR sent you"):
			self.form(status="Pending Verification", dpdp_consent=1).insert(ignore_permissions=True)

	def test_only_an_accepted_offer_opens_a_form(self):
		offer = self.offer(submit=True)
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(frappe.ValidationError, "is not accepted"):
			self.form(job_offer=offer.name).insert()

	def test_the_flag_is_never_set_or_cleared_by_hand(self):
		_offer, app = self.accepted_form()
		app.legacy_no_offer = 1
		app.save()
		self.assertEqual(app.legacy_no_offer, 0)
		old = legacy(self.form()).insert(ignore_permissions=True)
		self.assertEqual(old.legacy_no_offer, 1)
		old.legacy_no_offer = 0
		old.save()
		self.assertEqual(old.legacy_no_offer, 1)

	def test_a_link_signed_before_the_drafts_still_works(self):
		token = eoa._build_v2_token(
			{
				"e": "zz.v2@example.com",
				"x": str(add_days(today(), 5)),
				"f": "Old",
				"c": self.company,
				"d": self.op,
			}
		)
		app = self.form(personal_email="zz.v2@example.com", invite_token=token).insert(
			ignore_permissions=True
		)
		self.assertEqual((app.invited, app.legacy_no_offer), (1, 1))

	def test_invites_come_from_an_offer(self):
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(frappe.ValidationError, "from their accepted Job Offer"):
			eoa.generate_invite_link_full(
				first_name="New",
				personal_email="zz.new.invite@example.com",
				target_company=self.company,
				target_designation=self.op,
			)
		frappe.set_user("Administrator")
		offer, app = self.accepted_form()
		frappe.set_user(HR_EXEC)
		out = eoa.generate_invite_link_full(
			first_name="Renamed",
			personal_email=app.personal_email,
			target_company=self.company,
			target_designation=self.op,
		)
		self.assertEqual(out["draft"], app.name)
		self.assertEqual(frappe.db.get_value(app.doctype, app.name, "job_offer"), offer.name)

	def test_the_public_page_needs_a_live_link(self):
		frappe.set_user("Guest")
		with self.assertRaisesRegex(frappe.PermissionError, "link HR sent you"):
			joining_page.get_context(frappe._dict())
		frappe.form_dict.invite_token = "z" * 48
		with self.assertRaises(frappe.PermissionError):
			joining_page.get_context(frappe._dict())
		frappe.set_user("Administrator")
		_offer, app = self.accepted_form()
		frappe.set_user("Guest")
		frappe.form_dict.invite_token = app.invite_token
		context = frappe._dict()
		joining_page.get_context(context)
		self.assertEqual(context.invite_token, app.invite_token)
		# HR may open the page to look at it
		frappe.set_user(HR_EXEC)
		frappe.form_dict.pop("invite_token", None)
		joining_page.get_context(frappe._dict())

	# ---------------------------------------------------------- create employee
	def test_create_employee_needs_the_accepted_offer_with_a_free_position(self):
		offer, app = self.accepted_form()
		row = self.offer_row(app)
		self.assertEqual((row["label"], row["ok"]), ("Accepted job offer with a free position", True))
		# the one position, filled by someone added against the requisition
		self.person("ZZ Gate Filler", job_requisition=self.req.name).insert(ignore_permissions=True)
		row = self.offer_row(app)
		self.assertFalse(row["ok"])
		self.assertIn("All 1 positions", row["fix"])
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(frappe.ValidationError, "All 1 positions"):
			eoa.create_employee(app.name)
		frappe.set_user("Administrator")
		# an offer no longer accepted
		frappe.db.set_value("Job Offer", offer.name, "status", "Did Not Join")
		self.assertIn("only an accepted offer", self.offer_row(app)["fix"])

	def test_a_form_started_before_offers_joins_flagged(self):
		app = legacy(self.form()).insert(ignore_permissions=True)
		row = self.offer_row(app)
		self.assertTrue(row["ok"])
		self.assertIn("started before offers were required", row["label"])
		frappe.db.set_value(app.doctype, app.name, "legacy_no_offer", 0)
		app.reload()
		self.assertFalse(self.offer_row(app)["ok"])

	def test_the_employee_fills_the_offers_position(self):
		policy = frappe.db.get_value("Leave Policy", {"docstatus": 1}, "name")
		if not policy:
			self.skipTest("A submitted Leave Policy is needed.")
		offer, app = self.accepted_form()
		app.db_set(
			{
				"target_branch": BRANCH,
				"last_name": "Joiner",
				"date_of_birth": "1996-02-02",
				"gender": self.gender,
				"leave_policy": policy,
				"shift_type": self.shift(),
			}
		)
		with patch.object(eoa, "setup_checks", return_value=[]), patch("frappe.db.commit"):
			out = eoa.create_employee(app.name)
		self.assertEqual(
			frappe.db.get_value("Employee", out["employee"], ["job_offer", "job_requisition"]),
			(offer.name, self.req.name),
		)
		self.assertIn(out["employee"], offer_flow.joined_through(self.req.name))

	# ------------------------------------------------------- direct add, by a System Manager
	def test_a_system_manager_adds_directly_only_against_an_open_requisition(self):
		# the test suites add their people freely; this test asks for the check
		frappe.flags.check_direct_add = True
		with self.assertRaisesRegex(frappe.ValidationError, "Set the Job Requisition"):
			self.person("ZZ Gate SM 1").insert()
		raised = self.raised()
		with self.assertRaisesRegex(frappe.ValidationError, "Open & Approved"):
			self.person("ZZ Gate SM 2", job_requisition=raised.name).insert()
		name = self.person("ZZ Gate SM 3", job_requisition=self.req.name).insert().name
		self.assertIn(name, offer_flow.joined_through(self.req.name))
		# the person filled its only position, so the requisition is closed
		self.assertEqual(frappe.db.get_value("Job Requisition", self.req.name, "status"), "Filled")
		with self.assertRaisesRegex(frappe.ValidationError, "Filled"):
			self.person("ZZ Gate SM 4", job_requisition=self.req.name).insert()
		# an offer out holds a position too
		other = self.approved(no_of_positions=1)
		self.offer(applicant=self.applicant(req=other), submit=True)
		with self.assertRaisesRegex(frappe.ValidationError, "0 joined and 1 offers out"):
			self.person("ZZ Gate SM 5", job_requisition=other.name).insert()
		# a transfer or a virtual record is an existing person, not a joiner
		with approved_path():
			self.person("ZZ Gate Transfer").insert()

	def test_the_employee_list_has_no_add_joiner(self):
		self.assertNotIn(
			"Employee", frappe.get_hooks("doctype_list_js", app_name="indian_hrms_compliance") or {}
		)
