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
itself runs in the browser (public/face/face_check.js) and is tested there; the
URL it is loaded from is tested here.
"""

import base64
import io
import os
import tempfile
import urllib.parse
from unittest.mock import patch

import frappe
from frappe.utils import add_months, getdate, now_datetime

from indian_hrms_compliance.boot import extend_bootinfo
from indian_hrms_compliance.hr import joiner_gate, self_photo
from indian_hrms_compliance.hr.doctype.employee_onboarding_application import (
	employee_onboarding_application as eoa,
)
from indian_hrms_compliance.hr.doctype.employee_profile_change_request import (
	employee_profile_change_request as pcr,
)
from indian_hrms_compliance.hr.phone_punch import PhonePunchError, guard_checkin
from indian_hrms_compliance.tests.legacy_forms import legacy, legacy_draft
from indian_hrms_compliance.tests.pay_fixture import active_structure
from indian_hrms_compliance.tests.utils import HRMSTestSuite

BRANCH = "ZZ OB Branch"
SHIFT = "ZZ OB Shift"
PHOTO_USER = "ob.photo@example.com"
OTHER_USER = "ob.other@example.com"
HR_USER = "ob.hr@example.com"
SM_USER = "ob.sm@example.com"
CONSENT_PAGE = "/private/files/ob-signed-consent.pdf"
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
		for email in (PHOTO_USER, OTHER_USER, HR_USER, SM_USER):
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
		# System Manager has no Employee rights of its own: the create right comes
		# from an HR role, the gate lets only a System Manager use it directly
		frappe.get_doc("User", SM_USER).add_roles("System Manager", "HR Manager")
		cls.structure = active_structure(cls.company)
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
		"""A candidate's own submission through the web form, with everything the
		form asks for (an HR Draft when status="Draft" is passed)."""
		email = extra.pop("personal_email", f"ob.{frappe.generate_hash(length=6)}@example.com")
		frappe.flags.in_web_form = extra.get("status") != "Draft"
		try:
			return self._application(email, **extra)
		finally:
			frappe.flags.in_web_form = False

	def _application(self, email, **extra):
		return legacy(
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
				"salary_structure": self.structure,
				"earlier_pay_this_year": "No",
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
		# the candidate is not told whose number it is, HR is
		with self.assertRaisesRegex(frappe.ValidationError, "ask HR about your form"):
			self.application()
		with self.assertRaisesRegex(frappe.ValidationError, "already used by Employee"):
			self.application(status="Draft")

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

	def test_every_file_of_the_form_is_on_the_employee(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		def upload(name):
			file = {"doctype": "File", "file_name": f"{name}.txt", "content": frappe.generate_hash(), "is_private": 1}
			return frappe.get_doc(file).insert(ignore_permissions=True).file_url

		kinds = ("Aadhaar Card", "PAN Card", "Cancelled Cheque / Passbook", "Signed PF Form 2", "Other")
		files = {kind: upload(f"ob-{i}") for i, kind in enumerate(kinds)}
		form_12b, consent = upload("ob-form12b"), upload("ob-consent")
		app = self.ready(
			self.application(documents=[{"document_type": k, "document": url} for k, url in files.items()])
		)
		frappe.db.set_value(app.doctype, app.name, {"earlier_pay_proof": form_12b, "consent_form": consent})
		with patch("frappe.db.commit"):
			emp = frappe.get_doc("Employee", eoa.create_employee(app.name)["employee"])
		self.assertEqual(
			(emp.aadhaar_copy, emp.pan_copy, emp.bank_proof_copy, emp.signed_pf_form_2),
			tuple(files.values())[:4],
		)
		self.assertEqual(emp.earlier_tax_proof, form_12b)
		self.assertEqual(emp.signed_consent_page, consent)
		table = {row.document_type: (row.attachment, row.status) for row in emp.documents}
		self.assertEqual(table["Other"], (files["Other"], "Verified"))
		self.assertEqual(len(emp.documents), 7)
		attached = frappe.get_all(
			"File", filters={"attached_to_doctype": "Employee", "attached_to_name": emp.name}, pluck="file_url"
		)
		self.assertEqual({row.attachment for row in emp.documents} - set(attached), set())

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
		# Create Employee opened the gate for its own insert only
		frappe.set_user(HR_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "hiring chain"):
			self.new_employee("ZZ OB After").insert()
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

	# ------------------------------------------- a joiner only through the application

	def new_employee(self, first_name, **extra):
		return frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": first_name,
				"company": self.company,
				"branch": BRANCH,
				"date_of_birth": "1992-03-03",
				"date_of_joining": "2026-12-01",
				"gender": self.gender,
				"status": "Active",
				"create_user_permission": 0,
				**extra,
			}
		)

	def test_hr_cannot_add_an_employee_directly(self):
		frappe.set_user(HR_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "hiring chain"):
			self.new_employee("ZZ OB Direct").insert()
		# nor by Data Import
		frappe.flags.in_import = True
		try:
			with self.assertRaisesRegex(frappe.ValidationError, "hiring chain"):
				self.new_employee("ZZ OB Imported").insert()
		finally:
			frappe.flags.in_import = False

	def test_a_system_manager_can_add_one_directly(self):
		# for setup, repair and a bulk import
		frappe.set_user(SM_USER)
		name = self.new_employee("ZZ OB Direct SM").insert().name
		self.assertTrue(frappe.db.exists("Employee", name))

	def test_the_desk_offers_add_employee_only_to_a_system_manager(self):
		def boot(user):
			info = frappe._dict(
				user=frappe._dict(
					name=user,
					can_create=["Employee", "ToDo"],
					can_import=["Employee", "ToDo"],
					in_create=["Employee"],
				)
			)
			extend_bootinfo(info)
			return info.user

		hr = boot(HR_USER)
		self.assertNotIn("Employee", hr.can_create + hr.can_import + hr.in_create)
		self.assertEqual(hr.can_create, ["ToDo"])
		sm = boot(SM_USER)
		self.assertIn("Employee", sm.can_create)
		self.assertIn("Employee", sm.can_import)

	def test_an_employee_transfer_to_a_new_id_still_works(self):
		# the same person moving company, not a joiner
		frappe.set_user(HR_USER)
		transfer = frappe.get_doc(
			{
				"doctype": "Employee Transfer",
				"employee": self.other_emp,
				"create_new_employee_id": 1,
				"transfer_date": getdate(),
				"transfer_details": [
					{"property": "Branch", "current": BRANCH, "new": BRANCH, "fieldname": "branch"}
				],
			}
		).insert()
		transfer.submit()
		self.assertTrue(frappe.db.exists("Employee", transfer.new_employee_id))
		self.assertFalse(frappe.flags.get(joiner_gate.FLAG))

	def test_hr_cannot_save_a_walk_in_without_the_signed_consent_page(self):
		frappe.set_user(HR_USER)
		with self.assertRaisesRegex(frappe.ValidationError, "consent page"):
			self._application("ob.desk@example.com", dpdp_consent=0)
		app = self._application(
			"ob.desk@example.com", dpdp_consent=0, consent_in_person=1, consent_form=CONSENT_PAGE
		)
		self.assertEqual((app.dpdp_consent, app.consent_taken_by), (1, HR_USER))

	def test_a_walk_in_goes_for_verification_with_the_signed_consent_page(self):
		frappe.set_user(HR_USER)
		app = self.application(status="Draft", dpdp_consent=0)
		with self.assertRaisesRegex(frappe.ValidationError, "consent page"):
			eoa.send_for_verification(app.name)
		app.reload()
		app.update({"consent_in_person": 1, "consent_form": CONSENT_PAGE})
		app.save()
		self.assertEqual(eoa.send_for_verification(app.name), "Pending Verification")
		app.reload()
		self.assertEqual(app.status, "Pending Verification")
		self.assertEqual((app.dpdp_consent, app.consent_taken_by), (1, HR_USER))
		self.assertTrue(app.consent_timestamp and app.submitted_on)
		with self.assertRaisesRegex(frappe.ValidationError, "Only a Draft"):
			eoa.send_for_verification(app.name)

	def test_a_walk_in_needs_the_photo_and_the_form_details(self):
		frappe.set_user(HR_USER)
		app = self.application(
			status="Draft",
			dpdp_consent=0,
			gender=None,
			photo=None,
			consent_in_person=1,
			consent_form=CONSENT_PAGE,
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Gender, Photo"):
			eoa.send_for_verification(app.name)
		self.assertEqual(frappe.db.get_value(app.doctype, app.name, "status"), "Draft")

	def test_a_draft_goes_for_verification_only_through_the_button(self):
		frappe.set_user(HR_USER)
		app = self.application(status="Draft", consent_in_person=1, consent_form=CONSENT_PAGE)
		app.status = "Pending Verification"
		with self.assertRaisesRegex(frappe.ValidationError, "Send for Verification"):
			app.save()

	def test_the_invite_keeps_what_hr_set_on_the_draft(self):
		legacy_draft("ob.invited@example.com", self.company, self.designation)
		out = eoa.generate_invite_link_full(
			first_name="Onboard",
			personal_email="ob.invited@example.com",
			target_company=self.company,
			target_designation=self.designation,
		)
		draft = frappe.get_doc("Employee Onboarding Application", out["draft"])
		draft.update(
			{"target_branch": BRANCH, "reports_to": self.manager, "date_of_joining": "2026-12-15", "base": 21000}
		)
		draft.save()
		token = urllib.parse.parse_qs(urllib.parse.urlparse(out["url"]).query)["invite_token"][0]
		app = self.application(personal_email="ob.invited@example.com", invite_token=token, target_branch=None)
		self.assertEqual(app.invited, 1)
		self.assertEqual(
			(app.target_branch, app.reports_to, str(app.date_of_joining), app.base),
			(BRANCH, self.manager, "2026-12-15", 21000),
		)
		self.assertFalse(frappe.db.exists("Employee Onboarding Application", draft.name))

	def test_the_consent_page_prints_the_candidate_safely(self):
		app = self.application(status="Draft", first_name="Asha<b>X</b>", last_name="Rao")
		html = frappe.get_print(app.doctype, app.name, "Onboarding Consent")
		self.assertIn("Consent to Collect and Use Personal Data", html)
		self.assertIn("Asha&lt;b&gt;X&lt;/b&gt; Rao", html)
		self.assertNotIn("<b>X</b>", html)

	# --------------------------------------------------------------- face check files

	def test_the_face_check_is_loaded_from_a_versioned_js_url(self):
		# .js, not .mjs: Frappe Cloud serves .mjs with a type browsers refuse
		url = self_photo.face_check_url()
		path, _, query = url.partition("?")
		self.assertEqual(path, "/assets/indian_hrms_compliance/face/face_check.js")
		self.assertRegex(query, r"^v=[0-9a-f]{12}$")
		self.assertFalse([f for f in self_photo.FACE_FILES if f.endswith(".mjs")])
		self.assertEqual(self_photo.FACE_FILES[0], "face_check.js")
		# the candidate's form loads it before any login
		self.assertIn(self_photo.get_face_check_url, frappe.guest_methods)
		frappe.set_user("Guest")
		self.assertEqual(self_photo.get_face_check_url(), url)

	def test_the_face_check_version_changes_with_its_files(self):
		with tempfile.TemporaryDirectory() as folder:
			for name in self_photo.FACE_FILES:
				with open(os.path.join(folder, name), "wb") as f:
					f.write(name.encode())
			with patch.object(self_photo.frappe, "get_app_path", return_value=folder):
				first = self_photo.face_check_version()
				self.assertEqual(self_photo.face_check_version(), first)
				with open(os.path.join(folder, "vision_wasm_internal.wasm"), "wb") as f:
					f.write(b"a newer runtime")
				second = self_photo.face_check_version()
				self.assertNotEqual(second, first)
				with open(os.path.join(folder, "face_check.js"), "wb") as f:
					f.write(b"a newer check")
				self.assertNotIn(self_photo.face_check_version(), (first, second))

	def test_the_face_check_keeps_what_phones_need(self):
		# tested in iOS (WebKit) and Android (Chromium) browsers; these guard
		# what broke there
		path = frappe.get_app_path("indian_hrms_compliance", "public", "face", "face_check.js")
		with open(path, encoding="utf-8") as f:
			code = "\n".join(line.split("//")[0] for line in f.read().splitlines())
		# Chrome's img.decode() refuses big camera photos after a few
		self.assertNotIn(".decode(", code)
		# phones without WebAssembly SIMD are told so, not left waiting
		self.assertIn("export function isSupported()", code)
		self.assertIn('if (!isSupported()) return result("unsupported")', code)

	def test_no_loader_imports_an_mjs_module(self):
		# every place that loads the check asks the server for its URL
		app = frappe.get_app_path("indian_hrms_compliance")
		roots = [app, os.path.join(os.path.dirname(app), "frontend", "src")]
		found = []
		for root in roots:
			for dirpath, dirnames, filenames in os.walk(root):
				dirnames[:] = [d for d in dirnames if d not in ("node_modules", "tests", "frontend")]
				for name in filenames:
					if not name.endswith((".js", ".vue", ".json", ".py", ".html")):
						continue
					with open(os.path.join(dirpath, name), encoding="utf-8", errors="ignore") as f:
						text = f.read()
					if "face_check.mjs" in text or "vision_bundle.mjs" in text:
						found.append(os.path.relpath(os.path.join(dirpath, name), root))
		self.assertEqual(found, [])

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
		# the approval is what makes the new photo the checked one
		frappe.db.set_value("Employee", self.photo_emp, "self_photo_checked", 0)
		frappe.get_doc("User", HR_USER).add_roles("Employee Change Approver")
		frappe.set_user(HR_USER)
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
