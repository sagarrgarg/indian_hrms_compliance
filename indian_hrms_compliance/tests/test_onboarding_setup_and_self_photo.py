"""Onboarding: the employee is created from the application, and every employee's
photo shows their own face.

The Employee Setup tab of an Employee Onboarding Application holds what the
employee needs (joining date, branch, reporting, shift, pay, leave, login), and
Create Employee makes the employee only when every setup check passes. A
candidate must give PAN, the bank account, IFSC and a photo; an Aadhaar already
used by an employee is refused; Converted is set only by Create Employee; a
rejection is emailed to the candidate; the old New Employee Setup page is gone.

Self photo (HR Settings "Self photo required in the app"): the app asks for a
photo until the employee's photo is checked; the first photo is used at once, a
later one goes through HR as a profile change request; a photo changed any other
way must be taken again; a phone punch waits for the photo. The one-face check
itself runs in the browser (public/face/face_check.mjs) and is tested there.
"""

import base64
import io
from unittest.mock import patch

import frappe
from frappe.utils import add_months, getdate, now_datetime

from indian_hrms_compliance.hr import self_photo
from indian_hrms_compliance.hr.doctype.employee_onboarding_application import (
	employee_onboarding_application as eoa,
)
from indian_hrms_compliance.hr.doctype.employee_profile_change_request import (
	employee_profile_change_request as pcr,
)
from indian_hrms_compliance.hr.phone_punch import PhonePunchError, guard_checkin
from indian_hrms_compliance.tests.utils import HRMSTestSuite

BRANCH = "ZZ OB Branch"
SHIFT = "ZZ OB Shift"
PHOTO_USER = "ob.photo@example.com"
OTHER_USER = "ob.other@example.com"
HR_USER = "ob.hr@example.com"
AADHAAR = "999999990019"


def _jpeg(colour=(200, 160, 140)) -> str:
	from PIL import Image

	buf = io.BytesIO()
	Image.new("RGB", (64, 64), colour).save(buf, format="JPEG")
	return base64.b64encode(buf.getvalue()).decode()


def _first(doctype, filters=None):
	return frappe.db.get_value(doctype, filters or {}, "name", order_by="creation asc")


class TestOnboardingSetupAndSelfPhoto(HRMSTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.company = _first("Company")
		cls.gender = _first("Gender")
		cls.designation = _first("Designation")
		if not frappe.db.exists("Branch", BRANCH):
			frappe.get_doc({"doctype": "Branch", "branch": BRANCH}).insert(ignore_permissions=True)
		if not frappe.db.exists("Shift Type", SHIFT):
			frappe.get_doc(
				{"doctype": "Shift Type", "name": SHIFT, "start_time": "09:00:00", "end_time": "18:00:00"}
			).insert(ignore_permissions=True)
		cls.leave_policy = _first("Leave Policy", {"docstatus": 1})
		for email in (PHOTO_USER, OTHER_USER, HR_USER):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
					}
				).insert(ignore_permissions=True)
			frappe.get_doc("User", email).add_roles("Employee")
		# HR as most offices set it up: HR Manager and HR User, not System Manager
		frappe.get_doc("User", HR_USER).add_roles("HR Manager", "HR User")
		cls.manager = cls.employee("ZZ OB Manager")
		cls.photo_emp = cls.employee("ZZ OB Photo", user_id=PHOTO_USER)
		cls.other_emp = cls.employee("ZZ OB Other", user_id=OTHER_USER)

	def setUp(self):
		frappe.db.savepoint("onboarding_photo")
		frappe.flags.mute_emails = False

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="onboarding_photo")

	@classmethod
	def employee(cls, first_name, **extra):
		return (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": first_name,
					"company": cls.company,
					"branch": BRANCH,
					"date_of_birth": "1990-05-08",
					"date_of_joining": "2024-01-01",
					"gender": cls.gender,
					"status": "Active",
					"create_user_permission": 0,
					**extra,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def application(self, **extra):
		"""A candidate's own submission, with everything the form asks for."""
		email = extra.pop("personal_email", f"ob.{frappe.generate_hash(length=6)}@example.com")
		return frappe.get_doc(
			{
				"doctype": "Employee Onboarding Application",
				"first_name": "Onboard",
				"last_name": "Candidate",
				"personal_email": email,
				"mobile_no": "9876543210",
				"date_of_birth": "1996-02-02",
				"gender": self.gender,
				"pan_number": "OBCPK1234K",
				"aadhaar_number": AADHAAR,
				"bank_ac_no": "123456789012",
				"ifsc_code": "HDFC0001234",
				"photo": "/private/files/ob-photo.jpg",
				"father_spouse_relation": "Father",
				"father_or_spouse_name": "Test Father",
				"has_previous_pf": "No",
				"is_international_worker": "No",
				"prior_employment": "Fresher",
				"dpdp_consent": 1,
				"status": "Pending Verification",
				"target_company": self.company,
				"target_designation": self.designation,
				"documents": [{"document_type": "Aadhaar Card", "document": "/files/ob-aadhaar.pdf"}],
				**extra,
			}
		).insert(ignore_permissions=True)

	def ready(self, app, **extra):
		"""Fill the Employee Setup tab and verify the application."""
		app.update(
			{
				"pan_verified": 1,
				"aadhaar_verified": 1,
				"bank_verified": 1,
				"photo_verified": 1,
				"status": "Verified",
				"target_branch": BRANCH,
				"date_of_joining": "2026-12-01",
				"reports_to": self.manager,
				"shift_type": SHIFT,
				"salary_structure": "ZZ OB Structure",
				"base": 25000,
				"leave_policy": self.leave_policy,
				"create_user": 0,
				"send_welcome_email": 0,
				**extra,
			}
		)
		# the salary structure link is not needed to exist for these checks
		app.flags.ignore_links = True
		app.save(ignore_permissions=True)
		return app

	# ------------------------------------------------------------- application

	def test_a_candidate_must_give_pan_bank_and_photo(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Photo"):
			self.application(photo=None)
		with self.assertRaisesRegex(frappe.ValidationError, "PAN.*Bank Account Number.*IFSC Code"):
			self.application(pan_number=None, bank_ac_no=None, ifsc_code=None)
		# an HR draft is staged before the candidate fills anything
		draft = self.application(status="Draft", photo=None, pan_number=None, bank_ac_no=None, ifsc_code=None)
		self.assertEqual(draft.status, "Draft")

	def test_an_aadhaar_already_used_by_an_employee_is_refused(self):
		frappe.db.set_value("Employee", self.manager, "aadhaar_number", AADHAAR)
		with self.assertRaisesRegex(frappe.ValidationError, "already used by Employee"):
			self.application()

	def test_converted_is_set_only_by_create_employee(self):
		app = self.application()
		app.status = "Converted"
		with self.assertRaisesRegex(frappe.ValidationError, "Create Employee"):
			app.save(ignore_permissions=True)
		app.reload()
		frappe.db.set_value(app.doctype, app.name, {"status": "Converted", "linked_employee": self.manager})
		app.reload()
		app.status = "Pending Verification"
		with self.assertRaisesRegex(frappe.ValidationError, "already Converted"):
			app.save(ignore_permissions=True)

	def test_a_rejection_is_emailed_to_the_candidate(self):
		app = self.application(personal_email="ob.rejected@example.com")
		app.status = "Rejected"
		app.rejection_reason = "ZZ the PAN copy is unreadable"
		with patch("frappe.sendmail") as sendmail:
			app.save(ignore_permissions=True)
		sendmail.assert_called_once()
		sent = sendmail.call_args.kwargs
		self.assertEqual(sent["recipients"], ["ob.rejected@example.com"])
		self.assertIn("ZZ the PAN copy is unreadable", sent["message"])
		self.assertEqual((sent["reference_doctype"], sent["reference_name"]), (app.doctype, app.name))
		# saving it again does not email again
		with patch("frappe.sendmail") as sendmail:
			app.save(ignore_permissions=True)
		sendmail.assert_not_called()

	def test_a_rejection_stands_without_an_email_account(self):
		app = self.application()
		app.status = "Rejected"
		app.rejection_reason = "ZZ duplicate"
		with patch("frappe.sendmail", side_effect=frappe.OutgoingEmailError("no account")):
			app.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value(app.doctype, app.name, "status"), "Rejected")

	def test_setup_checks_list_what_is_missing(self):
		app = self.application()
		out = eoa.get_setup_checks(app.name)
		self.assertFalse(out["ready"])
		missing = {c["label"] for c in out["checks"] if not c["ok"]}
		for label in ("Application Verified", "Date of joining", "Reports to", "Shift", "Leave policy"):
			self.assertIn(label, missing)
		with self.assertRaisesRegex(frappe.ValidationError, "Fix these first"):
			eoa.create_employee(app.name)
		self.ready(app)
		self.assertTrue(eoa.get_setup_checks(app.name)["ready"])

	def test_create_employee_makes_the_employee_from_the_application(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		app = self.ready(self.application(), probation_months=6)
		with patch("frappe.db.commit"):
			out = eoa.create_employee(app.name)
		emp = frappe.get_doc("Employee", out["employee"])
		self.assertEqual(emp.branch, BRANCH)
		self.assertEqual(emp.reports_to, self.manager)
		self.assertEqual(emp.pan_number, "OBCPK1234K")
		self.assertEqual(emp.confirmation_status, "Probation")
		self.assertEqual(getdate(emp.scheduled_confirmation_date), add_months(getdate("2026-12-01"), 6))
		self.assertFalse(emp.final_confirmation_date)
		self.assertTrue(
			frappe.db.exists("Shift Assignment", {"employee": emp.name, "shift_type": SHIFT, "docstatus": 1})
		)
		# the photo HR ticked as clear is the employee's checked photo
		self.assertEqual(emp.image, "/private/files/ob-photo.jpg")
		self.assertEqual(emp.self_photo_checked, 1)
		app.reload()
		self.assertEqual(app.status, "Converted")
		self.assertEqual(app.linked_employee, emp.name)
		with self.assertRaisesRegex(frappe.ValidationError, "already Converted"):
			eoa.create_employee(app.name)

	def test_hr_without_system_manager_creates_the_login(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		self.assertNotIn("System Manager", frappe.get_roles(HR_USER))
		app = self.ready(self.application(personal_email="ob.joiner.login@example.com"), create_user=1)
		frappe.set_user(HR_USER)
		frappe.local.message_log = []
		with patch("frappe.db.commit"):
			out = eoa.create_employee(app.name)
		frappe.set_user("Administrator")
		# no "has no roles" warning: the roles are added in the same step
		self.assertFalse([m for m in frappe.local.message_log if "has no roles" in str(m)])
		self.assertEqual(
			frappe.db.get_value("Employee", out["employee"], "user_id"), "ob.joiner.login@example.com"
		)
		roles = set(frappe.get_roles("ob.joiner.login@example.com"))
		self.assertIn("Employee", roles)
		# the login gets the employee app roles and nothing more
		self.assertFalse(roles & {"System Manager", "HR Manager", "HR User"})

	def test_hr_links_a_login_that_already_exists(self):
		# a returning employee may still have a login, with no roles left
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		frappe.get_doc(
			{
				"doctype": "User",
				"email": "ob.rejoin@example.com",
				"first_name": "Rejoin",
				"send_welcome_email": 0,
			}
		).insert(ignore_permissions=True)
		app = self.ready(self.application(personal_email="ob.rejoin@example.com"), create_user=1)
		frappe.set_user(HR_USER)
		with patch("frappe.db.commit"):
			out = eoa.create_employee(app.name)
		frappe.set_user("Administrator")
		self.assertEqual(out["user"], "ob.rejoin@example.com")
		self.assertIn("Employee", frappe.get_roles("ob.rejoin@example.com"))

	def test_no_probation_confirms_on_the_joining_date(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		app = self.ready(self.application(), probation_months=0)
		with patch("frappe.db.commit"):
			out = eoa.create_employee(app.name)
		emp = frappe.get_doc("Employee", out["employee"])
		# never the day the candidate sent the form
		self.assertEqual(emp.confirmation_status, "Confirmed")
		self.assertEqual(getdate(emp.final_confirmation_date), getdate("2026-12-01"))

	def test_the_setup_page_is_gone(self):
		self.assertFalse(frappe.db.exists("Page", "new-employee-setup"))
		self.assertFalse(hasattr(eoa, "get_application_for_setup"))
		self.assertFalse(hasattr(eoa, "generate_invite_link"))
		self.assertFalse(hasattr(eoa, "resend_invite_link"))

	# --------------------------------------------------------------- self photo

	def require_photo(self, on=True):
		frappe.db.set_single_value("HR Settings", "self_photo_required", 1 if on else 0)

	def test_the_app_asks_for_a_photo_only_when_required(self):
		self.require_photo(False)
		frappe.set_user(PHOTO_USER)
		self.assertFalse(self_photo.get_self_photo_state()["needed"])
		frappe.set_user("Administrator")
		self.require_photo()
		frappe.set_user(PHOTO_USER)
		state = self_photo.get_self_photo_state()
		self.assertTrue(state["needed"])
		self.assertEqual(state["employee"], self.photo_emp)

	def test_the_first_photo_is_used_and_a_second_is_refused(self):
		self.require_photo()
		frappe.set_user(PHOTO_USER)
		out = self_photo.save_self_photo(_jpeg())
		emp = frappe.db.get_value("Employee", self.photo_emp, ["image", "self_photo_checked"], as_dict=True)
		self.assertEqual(emp.image, out["image"])
		self.assertEqual(emp.self_photo_checked, 1)
		self.assertEqual(frappe.db.get_value("User", PHOTO_USER, "user_image"), out["image"])
		self.assertTrue(
			frappe.db.exists(
				"File", {"file_url": out["image"], "attached_to_doctype": "Employee", "is_private": 1}
			)
		)
		self.assertFalse(self_photo.get_self_photo_state()["needed"])
		with self.assertRaisesRegex(frappe.ValidationError, "already in"):
			self_photo.save_self_photo(_jpeg((10, 20, 30)))

	def test_a_file_that_is_not_a_photo_is_refused(self):
		frappe.set_user(PHOTO_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "not a photo"):
			self_photo.save_self_photo(base64.b64encode(b"not an image at all").decode())

	def test_a_photo_changed_another_way_must_be_taken_again(self):
		frappe.set_user(PHOTO_USER)
		self_photo.save_self_photo(_jpeg())
		frappe.set_user("Administrator")
		emp = frappe.get_doc("Employee", self.photo_emp)
		emp.image = "/files/some-other-photo.jpg"
		emp.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Employee", self.photo_emp, "self_photo_checked"), 0)
		self.require_photo()
		frappe.set_user(PHOTO_USER)
		self.assertTrue(self_photo.get_self_photo_state()["needed"])

	def test_a_photo_on_file_with_one_face_is_accepted(self):
		frappe.db.set_value(
			"Employee", self.photo_emp, {"image": "/files/hr-photo.jpg", "self_photo_checked": 0}
		)
		frappe.set_user(PHOTO_USER)
		self.assertEqual(self_photo.accept_current_photo()["accepted"], [self.photo_emp])
		self.assertEqual(frappe.db.get_value("Employee", self.photo_emp, "self_photo_checked"), 1)

	def test_a_new_photo_goes_through_hr(self):
		frappe.set_user(PHOTO_USER)
		self_photo.save_self_photo(_jpeg())
		new_url = self_photo.upload_photo_for_change(_jpeg((90, 60, 40)))["file_url"]
		# a file that was not uploaded for this employee is refused
		with self.assertRaisesRegex(frappe.ValidationError, "Take the new photo in the app"):
			pcr.submit_profile_change_request([{"fieldname": "image", "new_value": "/files/anything.jpg"}])
		req = pcr.submit_profile_change_request([{"fieldname": "image", "new_value": new_url}])
		self.assertNotEqual(frappe.db.get_value("Employee", self.photo_emp, "image"), new_url)
		frappe.set_user("Administrator")
		# HR's approval is what makes the new photo the checked one
		frappe.db.set_value("Employee", self.photo_emp, "self_photo_checked", 0)
		pcr.approve_profile_change_request(req["name"])
		emp = frappe.db.get_value("Employee", self.photo_emp, ["image", "self_photo_checked"], as_dict=True)
		self.assertEqual(emp.image, new_url)
		self.assertEqual(emp.self_photo_checked, 1)

	def test_a_phone_punch_waits_for_the_photo(self):
		self.require_photo()
		frappe.set_user(PHOTO_USER)
		punch = frappe.new_doc("Employee Checkin")
		punch.update({"employee": self.photo_emp, "log_type": "IN", "time": now_datetime()})
		with self.assertRaisesRegex(PhonePunchError, "Add your photo first"):
			guard_checkin(punch)
		self_photo.save_self_photo(_jpeg())
		# with the photo in, the punch goes on to the next rule (this person has no shift)
		with self.assertRaises(PhonePunchError) as caught:
			guard_checkin(punch)
		self.assertNotIn("Add your photo first", str(caught.exception))
