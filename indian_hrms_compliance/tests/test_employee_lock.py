"""An employee's record changes only through a request that someone else approves.

- A save by hand is refused for every role and by every way in: the form, one value through
  the API, a row of a table on its own, an import. HR still reviews documents on the form.
- Personal and bank fields: the employee asks and the HR Head or the Director approves, or HR
  asks and the employee approves. Job and statutory fields: HR asks, the HR Head or the
  Director approves. Nobody approves what they raised, nor their own record, but the MD.
- An employee without a settled login is replaced by the HR Head or the Director, with a
  letter signed by the employee.
- The MD changes and approves personal and bank fields without the employee, who is told.
- A bank change needs its proof, reaches draft payslips only, and leaves no full account
  number on the closed request.
- Transfer and Promotion carry no personal, bank or login field.
"""

import json
import os
from unittest.mock import patch

import frappe
from frappe.utils import add_days, now_datetime

from indian_hrms_compliance.hr import employee_lock
from indian_hrms_compliance.hr.doctype.employee_profile_change_request import (
	employee_profile_change_request as pcr,
)
from indian_hrms_compliance.payroll.utils import pay_to
from indian_hrms_compliance.tests.utils import HRMSTestSuite

BRANCH = "ZZ Lock Branch"
HR = "lock.hr@example.com"
HR_TWO = "lock.hr2@example.com"
HEAD = "lock.head@example.com"
DIRECTOR = "lock.director@example.com"
MD = "lock.md@example.com"
PERSON = "lock.person@example.com"
OTHER = "lock.other@example.com"
DOCTYPE = "Employee Profile Change Request"
ACCOUNT = {"bank_name": "New Bank", "bank_ac_no": "555566667777", "ifsc_code": "HDFC0001234"}


def _first(doctype, filters=None):
	return frappe.db.get_value(doctype, filters or {}, "name", order_by="creation asc")


class TestEmployeeLock(HRMSTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.company = _first("Company")
		cls.gender = _first("Gender")
		cls.designations = frappe.get_all("Designation", pluck="name", limit=2, order_by="creation")
		if not frappe.db.exists("Branch", BRANCH):
			frappe.get_doc({"doctype": "Branch", "branch": BRANCH}).insert(ignore_permissions=True)
		for email, roles in (
			(HR, ("HR Manager", "HR User")),
			(HR_TWO, ("HR Manager", "HR User")),
			(HEAD, ("HR Manager", "HR User", "Employee Change Approver")),
			(DIRECTOR, ("Employee Change Approver",)),
			(MD, ("HR Manager", "HR User", "Employee Change Approver", "Hiring Approver")),
			(PERSON, ("Employee",)),
			(OTHER, ("Employee",)),
		):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
					}
				).insert(ignore_permissions=True)
			frappe.get_doc("User", email).add_roles(*roles)

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("employee_lock")
		self.emp = self.employee(
			"ZZ Lock Person",
			user_id=PERSON,
			bank_name="Old Bank",
			bank_ac_no="111122223333",
			ifsc_code="SBIN0001234",
			salary_mode="Bank",
		)
		self.settle_login(self.emp)
		frappe.flags.check_employee_lock = True

	def tearDown(self):
		frappe.flags.check_employee_lock = False
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="employee_lock")

	# ------------------------------------------------------------------ helpers
	def employee(self, first_name, **extra):
		"""Made the way the fixtures of every suite are: the gate for new employees is off."""
		user, frappe.session.user = frappe.session.user, "Administrator"
		try:
			return self._employee(first_name, **extra)
		finally:
			frappe.session.user = user

	def _employee(self, first_name, **extra):
		return (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": first_name,
					"company": self.company,
					"branch": BRANCH,
					"date_of_birth": "1990-05-08",
					"date_of_joining": "2024-01-01",
					"gender": self.gender,
					"designation": self.designations[0],
					"status": "Active",
					"create_user_permission": 0,
					**extra,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def settle_login(self, employee, days=60):
		frappe.db.set_value("Employee", employee, "login_linked_on", add_days(now_datetime(), -days))

	def paper(self, name="cheque.txt"):
		return (
			frappe.get_doc(
				{"doctype": "File", "file_name": name, "content": frappe.generate_hash(), "is_private": 0}
			)
			.insert(ignore_permissions=True)
			.file_url
		)

	def by_employee(self, values=None, user=PERSON, **kw):
		frappe.set_user(user)
		values = values or {"blood_group": "B+"}
		if "bank_ac_no" in values:
			kw.setdefault("proof", self.paper())
		with patch.object(pcr, "_get_current_employee_for_user", return_value=self.emp):
			return pcr.submit_profile_change_request(
				[{"fieldname": f, "new_value": v} for f, v in values.items()], **kw
			)["name"]

	def screen(self, employee=None, **values):
		doc = frappe.get_doc("Employee", employee or self.emp)
		doc.update(values)
		return json.loads(frappe.as_json(doc))

	def by_hr(self, values, user=HR, employee=None, **kw):
		frappe.set_user(user)
		if "bank_ac_no" in values:
			kw.setdefault("proof", self.paper())
		kw.setdefault("reason", "Asked by the employee at the desk")
		return pcr.request_change(self.screen(employee, **values), **kw)

	def approve(self, name, user):
		frappe.set_user(user)
		return pcr.approve_profile_change_request(name)

	def value(self, field, employee=None):
		return frappe.db.get_value("Employee", employee or self.emp, field)

	def refused(self, fn, *args, says=None, exc=frappe.ValidationError, **kw):
		with self.assertRaises(exc) as caught:
			fn(*args, **kw)
		if says:
			self.assertIn(says, str(caught.exception))

	# ------------------------------------------------------------------ the lock
	# ------------------------------------------------------------ an address is not a name
	def names_are_checked(self):
		frappe.flags.check_names = True
		self.addCleanup(frappe.flags.pop, "check_names", None)

	def test_an_address_is_not_taken_as_a_name(self):
		self.names_are_checked()
		for field in ("first_name", "last_name"):
			with self.subTest(field=field), self.assertRaisesRegex(frappe.ValidationError, "not an email address"):
				self.by_hr({field: "zz.person@example.com"})
		with self.assertRaisesRegex(frappe.ValidationError, "not an email address"):
			self.employee("zz.new@example.com")
		self.assertTrue(self.by_hr({"last_name": "Person-Shah"}))

	def test_a_name_from_before_does_not_stop_other_changes(self):
		frappe.db.set_value("Employee", self.emp, {"first_name": PERSON, "employee_name": PERSON, "last_name": None})
		self.names_are_checked()
		self.assertTrue(self.by_hr({"blood_group": "B+"}))
		frappe.set_user("Administrator")
		frappe.flags.check_employee_lock = False
		doc = frappe.get_doc("Employee", self.emp)
		doc.blood_group = "A+"
		doc.save()
		self.assertEqual(frappe.db.get_value("Employee", self.emp, "blood_group"), "A+")

	def test_an_onboarding_form_and_an_applicant_have_names(self):
		self.names_are_checked()
		form = frappe.new_doc("Employee Onboarding Application")
		form.first_name = "zz.new@example.com"
		# the hook alone: a form without an accepted offer is refused before it
		(hook,) = frappe.get_hooks("doc_events")["Employee Onboarding Application"]["validate"]
		with self.assertRaisesRegex(frappe.ValidationError, "not an email address"):
			frappe.get_attr(hook)(form)
		applicant = frappe.new_doc("Job Applicant")
		applicant.update({"applicant_name": "zz.new@example.com", "email_id": "zz.new@example.com"})
		applicant.run_method("validate")
		self.assertEqual(applicant.applicant_name, "Zz New")

	def test_no_role_saves_an_employee_by_hand(self):
		for user in ("Administrator", HEAD, HR):
			frappe.set_user(user)
			doc = frappe.get_doc("Employee", self.emp)
			doc.bank_ac_no = "999900001111"
			self.refused(doc.save, says="Request Change")
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Employee", self.emp)
		doc.designation = self.designations[1]
		doc.flags.ignore_permissions = doc.flags.ignore_validate = True
		self.refused(doc.save, says="Designation")
		self.assertEqual(self.value("bank_ac_no"), "111122223333")

	def test_a_save_that_changes_nothing_passes(self):
		frappe.set_user(HR)
		frappe.get_doc("Employee", self.emp).save()

	def test_the_api_does_not_go_round_it(self):
		frappe.set_user(HR)
		self.refused(frappe.client.set_value, "Employee", self.emp, "bank_ac_no", "999900001111")
		self.refused(frappe.client.save, self.screen(cell_number="9876500000"))
		row = {
			"doctype": "Employee Education",
			"parenttype": "Employee",
			"parentfield": "education",
			"parent": self.emp,
			"school_univ": "Typed in",
		}
		self.refused(frappe.client.insert, dict(row))
		self.refused(frappe.client.insert, {**row, "doctype": "Employee Family Member", "parentfield": "family_members"})

	def test_a_stored_row_is_not_changed_or_removed_on_its_own(self):
		with employee_lock.approved_change():
			doc = frappe.get_doc("Employee", self.emp)
			doc.append("education", {"school_univ": "First School"})
			doc.save()
		row = doc.education[0]
		self.refused(frappe.client.set_value, row.doctype, row.name, "school_univ", "Another")
		self.refused(frappe.delete_doc, row.doctype, row.name)

	def test_a_row_is_not_moved_off_the_employee(self):
		family = frappe.get_doc(
			{
				"doctype": "Employee Family Member",
				"parent": self.emp,
				"parenttype": "Employee",
				"parentfield": "family_members",
				"relation": "Spouse",
			}
		)
		family.db_insert()
		row = frappe.get_doc("Employee Family Member", family.name)
		row.update({"parent": "ZZ-FORM", "parenttype": "Employee Onboarding Application"})
		self.refused(employee_lock.guard_row, self.loaded(row), says="Request Change")

	def loaded(self, doc):
		doc.load_doc_before_save()
		return doc

	def test_employees_are_not_merged_and_hr_gives_no_new_id(self):
		other = self.employee("ZZ Lock Other")
		frappe.set_user(HR)
		self.refused(frappe.rename_doc, "Employee", self.emp, other, merge=True, says="not merged")
		self.refused(frappe.rename_doc, "Employee", self.emp, "ZZ-NEW-ID", exc=frappe.PermissionError)
		frappe.set_user("Administrator")
		self.refused(frappe.rename_doc, "Employee", self.emp, other, merge=True, says="not merged")
		employee_lock.guard_rename(frappe.get_doc("Employee", self.emp), "before_rename", self.emp, "ZZ-NEW-ID", False)

	def test_a_value_frappe_fetches_is_not_a_change_by_hand(self):
		centre = _first("Cost Center", {"is_group": 0, "company": self.company})
		department = frappe.get_doc(
			{"doctype": "Department", "department_name": "ZZ Lock Fetch", "company": self.company}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Employee", self.emp, "department", department.name)
		frappe.db.set_value("Department", department.name, "payroll_cost_center", centre)
		frappe.set_user(HR)
		doc = frappe.get_doc("Employee", self.emp)
		doc.append("documents", {"document_type": _first("Employee Document Type"), "status": "Pending"})
		doc.save()
		self.assertEqual(self.value("payroll_cost_center"), centre)
		# the same value put in place of another one is a change
		frappe.db.set_value("Employee", self.emp, "payroll_cost_center", "ZZ Other Centre")
		doc = frappe.get_doc("Employee", self.emp)
		doc.payroll_cost_center = centre
		self.refused(doc.save, says="Request Change")

	def test_an_import_is_refused(self):
		frappe.set_user("Administrator")
		manager = self.employee("ZZ Lock Manager")
		frappe.flags.in_import = True
		try:
			doc = frappe.get_doc("Employee", self.emp)
			doc.reports_to = manager
			self.refused(doc.save, says="Reports to")
		finally:
			frappe.flags.in_import = False

	def test_hr_reviews_documents_but_does_not_give_them(self):
		kind = _first("Employee Document Type") or "PAN Card"
		frappe.set_user(HR)
		doc = frappe.get_doc("Employee", self.emp)
		doc.append("documents", {"document_type": kind, "status": "Pending"})
		doc.save()  # asked for
		frappe.db.set_value(
			"Employee Document", doc.documents[0].name, {"attachment": "/private/files/a.pdf", "status": "Submitted"}
		)
		doc.reload()
		doc.documents[0].status = "Verified"
		doc.save()
		doc.reload()
		doc.documents[0].attachment = "/private/files/other.pdf"
		self.refused(doc.save)
		doc.reload()
		doc.documents = []
		self.refused(doc.save)

	def test_nobody_reviews_their_own_documents(self):
		own = self.employee("ZZ Lock HR Two", user_id=HR_TWO)
		frappe.set_user(HR_TWO)
		doc = frappe.get_doc("Employee", own)
		doc.append("documents", {"document_type": _first("Employee Document Type") or "PAN Card", "status": "Pending"})
		self.refused(doc.save)

	# ------------------------------------------------------------------ who approves
	def test_the_employee_asks_and_the_other_side_approves(self):
		name = self.by_employee()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "waits_for"), pcr.THE_APPROVER)
		self.refused(self.approve, name, PERSON, exc=frappe.PermissionError)
		self.refused(self.approve, name, HR, exc=frappe.PermissionError)
		self.refused(self.approve, name, "Administrator", exc=frappe.PermissionError)
		self.approve(name, DIRECTOR)
		self.assertEqual(self.value("blood_group"), "B+")

	def test_hr_asks_and_the_employee_approves(self):
		raised = self.by_hr({"cell_number": "9876500001"})
		self.assertEqual(raised[0]["waits_for"], pcr.THE_EMPLOYEE)
		name = raised[0]["name"]
		for user in (HR, HR_TWO, HEAD, DIRECTOR):
			self.refused(self.approve, name, user, exc=frappe.PermissionError)
		self.assertNotEqual(self.value("cell_number"), "9876500001")
		self.approve(name, PERSON)
		self.assertEqual(self.value("cell_number"), "9876500001")

	def test_another_employee_neither_sees_nor_decides(self):
		name = self.by_hr({"cell_number": "9876500001"})[0]["name"]
		self.employee("ZZ Lock Other", user_id=OTHER)
		self.refused(self.approve, name, OTHER, exc=frappe.PermissionError)
		self.refused(pcr.get_request_review, name, exc=frappe.PermissionError)
		self.assertFalse(frappe.get_list(DOCTYPE, filters={"name": name}))
		frappe.set_user(PERSON)
		self.assertTrue(frappe.get_list(DOCTYPE, filters={"name": name}))

	def test_job_fields_go_to_the_head_or_the_director(self):
		raised = self.by_hr({"designation": self.designations[1], "cell_number": "9876500002"})
		groups = {
			frappe.db.get_value(DOCTYPE, r["name"], "change_group"): r["name"] for r in raised
		}
		self.assertEqual(set(groups), {pcr.PERSON, pcr.JOB})
		job = groups[pcr.JOB]
		self.refused(self.approve, job, PERSON, exc=frappe.PermissionError)
		self.refused(self.approve, job, HR_TWO, exc=frappe.PermissionError)
		self.approve(job, HEAD)
		self.assertEqual(self.value("designation"), self.designations[1])
		self.assertNotEqual(self.value("cell_number"), "9876500002")

	def test_the_head_does_not_approve_what_the_head_raised(self):
		name = self.by_hr({"designation": self.designations[1]}, user=HEAD)[0]["name"]
		self.refused(self.approve, name, HEAD, exc=frappe.PermissionError, says="You raised")
		self.approve(name, DIRECTOR)

	def test_nobody_approves_their_own_record(self):
		own = self.employee("ZZ Lock Head", user_id=HEAD)
		self.settle_login(own)
		# HR's own personal details: the employee side is themselves, so the approver decides
		mine = self.by_hr({"cell_number": "9876500003"}, user=HEAD, employee=own)[0]
		self.assertEqual(mine["waits_for"], pcr.THE_APPROVER)
		self.refused(self.approve, mine["name"], HEAD, exc=frappe.PermissionError)
		job = self.by_hr({"designation": self.designations[1]}, employee=own)[0]["name"]
		self.refused(self.approve, job, HEAD, exc=frappe.PermissionError, says="own record")
		self.approve(job, DIRECTOR)

	def test_the_md_approves_what_the_md_raised(self):
		name = self.by_hr({"designation": self.designations[1]}, user=MD)[0]["name"]
		self.approve(name, MD)
		self.assertEqual(self.value("designation"), self.designations[1])

	def test_the_md_approves_changes_of_the_own_record(self):
		own = self.employee("ZZ Lock MD", user_id=MD)
		self.settle_login(own)
		job = self.by_hr({"attendance_not_tracked": 1}, user=MD, employee=own)[0]["name"]
		self.approve(job, MD)
		self.assertEqual(self.value("attendance_not_tracked", own), 1)
		# a new bank account of one's own still needs its proof
		self.refused(self.by_hr, ACCOUNT, user=MD, employee=own, proof=None, says="cheque")
		bank = self.by_hr(ACCOUNT, user=MD, employee=own)[0]["name"]
		self.approve(bank, MD)
		self.assertEqual(self.value("bank_ac_no", own), ACCOUNT["bank_ac_no"])

	def test_the_md_changes_personal_and_bank_details_without_the_employee(self):
		raised = self.by_hr({"cell_number": "9876500004"}, user=MD)[0]
		self.assertEqual(raised["waits_for"], pcr.THE_APPROVER)
		self.approve(raised["name"], MD)
		self.assertEqual(self.value("cell_number"), "9876500004")
		# a new account still needs its proof, and no letter signed by the employee
		self.refused(self.by_hr, ACCOUNT, user=MD, proof=None, says="cheque")
		bank = self.by_hr(ACCOUNT, user=MD)[0]["name"]
		self.approve(bank, MD)
		self.assertEqual(self.value("bank_ac_no"), ACCOUNT["bank_ac_no"])

	def test_the_md_decides_what_waits_for_the_employee(self):
		name = self.by_hr(ACCOUNT)[0]["name"]
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "waits_for"), pcr.THE_EMPLOYEE)
		for user in (HEAD, DIRECTOR):
			self.refused(self.approve, name, user, exc=frappe.PermissionError)
		told = []
		with patch.object(pcr, "_tell", side_effect=lambda users, *a, **kw: told.append(set(users))):
			self.approve(name, MD)
		self.assertEqual(self.value("bank_ac_no"), ACCOUNT["bank_ac_no"])
		self.assertTrue(any(PERSON in users for users in told))
		again = self.by_hr({"cell_number": "9876500005"})[0]["name"]
		self.approve(again, PERSON)  # the employee may still answer

	def test_the_hr_head_approves_what_the_md_raised(self):
		name = self.by_hr({"cell_number": "9876500006"}, user=MD)[0]["name"]
		self.refused(self.approve, name, PERSON, exc=frappe.PermissionError)
		self.approve(name, HEAD)
		self.assertEqual(self.value("cell_number"), "9876500006")

	def test_the_md_needs_the_approver_role_too(self):
		frappe.get_doc("User", MD).remove_roles("Employee Change Approver")
		name = self.by_hr({"designation": self.designations[1]}, user=MD)[0]["name"]
		self.refused(self.approve, name, MD, exc=frappe.PermissionError, says="Employee Change Approver")

	def test_a_change_of_the_mds_record_waits_in_the_mds_inbox(self):
		from indian_hrms_compliance.api import _pending_profile_change_approvals

		own = self.employee("ZZ Lock MD", user_id=MD)
		told = []
		with patch.object(pcr, "_tell", side_effect=lambda users, message, *a, **kw: told.append((set(users), message))):
			name = self.by_hr({"designation": self.designations[1]}, employee=own)[0]["name"]
		messages = [message for users, message in told if MD in users]
		self.assertEqual(len(messages), 1)
		self.assertIn("waits for your approval", messages[0])
		frappe.set_user(MD)
		self.assertIn(name, {r["name"] for r in _pending_profile_change_approvals(MD)})

	def test_the_employee_does_not_ask_for_job_fields(self):
		self.refused(self.by_employee, {"designation": self.designations[1]})
		self.refused(self.by_employee, {"uan_number": "100123456789"})

	def test_the_approver_must_see_the_company(self):
		name = self.by_employee()
		with patch.object(frappe, "has_permission", return_value=False):
			frappe.set_user(HEAD)
			self.assertIn("do not let you see", pcr.why_not(frappe.get_doc(DOCTYPE, name)))

	def test_who_is_told(self):
		told = []
		with patch.object(pcr, "_tell", side_effect=lambda users, message, doc, desk=False: told.append((set(users), desk))):
			self.by_hr({"cell_number": "9876500001"})
			self.by_employee()
		(employee, desk), (heads, on_desk) = told[0], told[1]
		self.assertEqual((employee, desk), ({PERSON}, False))
		self.assertTrue({HEAD, DIRECTOR} <= heads and on_desk)
		# the MD, who may decide it in the place of the employee, is told so
		self.assertEqual(told[2], ({MD}, True))
		self.assertTrue({HEAD, DIRECTOR} <= told[3][0])

	# ------------------------------------------------------------------ the login
	def test_a_login_linked_just_now_does_not_approve(self):
		self.settle_login(self.emp, days=5)
		self.refused(self.by_hr, ACCOUNT, says="less than 30 days")
		name = self.by_hr(ACCOUNT, signed_letter=self.as_user(HR, "letter.txt"))[0]
		self.assertEqual(name["waits_for"], pcr.THE_APPROVER)
		self.refused(self.approve, name["name"], PERSON, exc=frappe.PermissionError)
		self.refused(self.approve, name["name"], HR, exc=frappe.PermissionError)
		self.approve(name["name"], HEAD)
		self.assertEqual(self.value("bank_ac_no"), ACCOUNT["bank_ac_no"])

	def as_user(self, user, name):
		frappe.set_user(user)
		return self.paper(name)

	def test_a_login_moved_after_the_request_does_not_approve(self):
		name = self.by_hr(ACCOUNT)[0]["name"]
		frappe.set_user("Administrator")
		with employee_lock.approved_change():
			doc = frappe.get_doc("Employee", self.emp)
			doc.user_id = OTHER
			doc.save()
		self.assertEqual(self.value("login_linked_user"), OTHER)
		self.refused(self.approve, name, OTHER, exc=frappe.PermissionError)
		# now the letter is missing, so the head cannot approve either until it is there
		self.refused(self.approve, name, HEAD, says="letter")
		frappe.set_user(HR)
		pcr.attach_papers(name, signed_letter=self.paper("letter.txt"))
		self.approve(name, HEAD)

	def test_a_login_moved_on_the_database_does_not_approve(self):
		name = self.by_hr(ACCOUNT)[0]["name"]
		frappe.db.set_value("Employee", self.emp, "user_id", OTHER)
		self.refused(self.approve, name, OTHER, exc=frappe.PermissionError)

	def test_a_login_moved_past_the_lock_starts_its_thirty_days(self):
		frappe.db.set_value("Employee", self.emp, "user_id", OTHER)
		employee_lock.report_unapproved_accounts()
		self.assertEqual(self.value("login_linked_user"), OTHER)
		self.assertIn("less than 30 days", pcr.why_employee_cannot_decide(pcr._employee(self.emp)))
		self.settle_login(self.emp)
		self.assertIsNone(pcr.why_employee_cannot_decide(pcr._employee(self.emp)))

	def test_an_impersonated_login_does_not_approve(self):
		theirs = self.by_hr({"cell_number": "9876500001"})[0]["name"]
		mine = self.by_employee()
		for user, name in ((PERSON, theirs), (HEAD, mine)):
			frappe.set_user(user)
			had = frappe.session.data
			frappe.session.data = frappe._dict(impersonated_by="Administrator")
			try:
				self.refused(pcr.approve_profile_change_request, name, exc=frappe.PermissionError)
			finally:
				frappe.session.data = had

	def test_who_left_is_decided_by_the_head_with_a_letter(self):
		frappe.db.set_value("Employee", self.emp, {"status": "Left", "relieving_date": "2026-01-01"})
		self.refused(self.by_hr, ACCOUNT, says="has left")

	# ------------------------------------------------------------------ the request
	def test_a_bank_account_needs_its_proof(self):
		self.refused(self.by_employee, ACCOUNT, proof=None, says="cheque")
		self.refused(self.by_hr, ACCOUNT, proof=None, says="cheque")

	def test_the_proof_is_ones_own_upload_and_becomes_private(self):
		theirs = self.as_user(OTHER, "theirs.txt")
		self.refused(self.by_employee, ACCOUNT, proof=theirs, says="Upload the file again")
		name = self.by_employee(ACCOUNT)
		file = frappe.db.get_value(
			"File", {"attached_to_doctype": DOCTYPE, "attached_to_name": name}, ["file_url", "is_private"], as_dict=True
		)
		self.assertEqual(file.is_private, 1)
		self.assertEqual(file.file_url, frappe.db.get_value(DOCTYPE, name, "proof"))

	def test_a_public_proof_leaves_the_public_folder(self):
		url = self.as_user(PERSON, "zz-public.txt")
		path = frappe.get_site_path("public", url.lstrip("/"))
		self.assertTrue(os.path.exists(path))
		with patch.object(frappe.local.db, "after_commit") as committed:
			self.by_employee(ACCOUNT, proof=url)
		for call in committed.add.call_args_list:
			if "file" in str(call.args[0]).lower() or getattr(call.args[0], "func", None) is pcr._off_the_disk:
				call.args[0]()
		self.assertFalse(os.path.exists(path))

	def test_the_papers_stay_with_the_request(self):
		name = self.by_hr(ACCOUNT)[0]["name"]
		file = frappe.db.get_value("File", {"attached_to_doctype": DOCTYPE, "attached_to_name": name})
		for user in (HR, "Administrator"):
			frappe.set_user(user)
			self.refused(frappe.delete_doc, "File", file, says="stays with it")
			doc = frappe.get_doc("File", file)
			doc.update({"attached_to_doctype": "Employee", "attached_to_name": self.emp})
			self.refused(doc.save, says="stays with it")
		self.approve(name, PERSON)
		frappe.set_user(HR)
		self.refused(frappe.delete_doc, "File", file, says="stays with it")

	def test_a_proof_with_a_name_already_taken(self):
		frappe.get_doc(
			{"doctype": "File", "file_name": "zz-same.txt", "content": "someone else's", "is_private": 1}
		).insert()
		name = self.by_employee(ACCOUNT, proof=self.as_user(PERSON, "zz-same.txt"))
		stored = frappe.get_doc("File", {"file_url": frappe.db.get_value(DOCTYPE, name, "proof")})
		self.assertEqual(stored.is_private, 1)
		self.assertNotEqual(stored.get_content(), "someone else's")

	def test_a_request_is_not_edited_or_made_by_hand(self):
		name = self.by_employee()
		frappe.set_user("Administrator")
		doc = frappe.get_doc(DOCTYPE, name)
		doc.status = "Approved"
		self.refused(doc.save)
		doc.reload()
		doc.changes[0].new_value = "O+"
		self.refused(doc.save)
		self.refused(frappe.client.insert, {"doctype": DOCTYPE, "employee": self.emp, "status": "Approved"})
		self.refused(frappe.delete_doc, DOCTYPE, name)

	def test_a_row_of_a_request_is_not_changed_on_its_own(self):
		name = self.by_employee(ACCOUNT)
		row = frappe.db.get_value("Employee Profile Change Item", {"parent": name, "fieldname": "bank_ac_no"})
		for user in (HR, "Administrator"):
			frappe.set_user(user)
			self.refused(
				frappe.client.set_value,
				"Employee Profile Change Item",
				row,
				"new_value",
				"999900001111",
				exc=Exception,
			)
		self.assertEqual(frappe.db.get_value("Employee Profile Change Item", row, "new_value"), ACCOUNT["bank_ac_no"])

	def test_a_field_waits_in_one_request(self):
		name = self.by_employee()
		self.refused(self.by_employee, says="already waits")
		self.refused(self.by_hr, {"blood_group": "O+"}, says="already waits")
		frappe.set_user(HR)
		self.refused(pcr.withdraw_profile_change_request, name, exc=frappe.PermissionError)
		frappe.set_user(PERSON)
		pcr.withdraw_profile_change_request(name)
		self.by_employee()

	def test_a_wrong_value_is_refused_when_asked(self):
		self.refused(self.by_employee, {"pan_number": "WRONG"})
		self.refused(self.by_hr, {"reports_to": self.emp})
		self.assertFalse(frappe.db.exists(DOCTYPE, {"employee": self.emp}))

	def test_a_record_changed_in_the_meantime_is_asked_again(self):
		name = self.by_employee({"blood_group": "B+"})
		frappe.db.set_value("Employee", self.emp, "blood_group", "O-")
		self.refused(self.approve, name, HEAD, says="changed after")
		self.assertEqual(self.value("blood_group"), "O-")
		pcr.reject_profile_change_request(name, "Ask again")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "status"), "Rejected")

	def test_an_account_changed_in_the_meantime_is_asked_again(self):
		name = self.by_employee(ACCOUNT)
		frappe.db.set_value("Employee", self.emp, "bank_ac_no", "999900001111")
		self.refused(self.approve, name, HEAD, says="changed after")

	def test_a_stale_screen_is_refused(self):
		frappe.set_user(HR)
		screen = self.screen(cell_number="9876500009")
		screen["modified"] = "2020-01-01 00:00:00"
		self.refused(pcr.request_change, screen, reason="x", says="Reload")

	def test_a_field_closed_to_the_user_is_no_wish_to_clear_it(self):
		"""Without permission level 1 the bank fields are not on the screen at all."""
		frappe.set_user(HR)
		screen = self.screen(cell_number="9876500009")
		for field in ("bank_name", "bank_ac_no", "ifsc_code"):
			screen.pop(field)
		with patch.object(
			type(frappe.get_doc("Employee", self.emp)),
			"has_permlevel_access_to",
			lambda doc, field, df=None, permission_type="read": field not in ("bank_name", "bank_ac_no", "ifsc_code"),
		):
			asked = [row["label"] for part in pcr.preview_change(screen) for row in part["changes"]]
		self.assertEqual(asked, ["Mobile"])

	def test_a_tick_and_a_number_that_were_empty(self):
		name = self.by_hr({"differently_abled": 1})[0]["name"]
		self.approve(name, PERSON)
		self.assertEqual(self.value("differently_abled"), 1)
		change = pcr.get_request_review(name)["changes"][0]
		self.assertEqual((change["current"], change["new"]), ("No", "Yes"))
		name = self.by_hr({"notice_number_of_days": 45})[0]["name"]
		self.approve(name, HEAD)
		self.assertEqual(self.value("notice_number_of_days"), 45)

	def test_a_table_is_approved_in_another_language(self):
		self.by_family_row("Spouse")
		name = self.by_family_row("Father")
		with patch.object(pcr, "table_text", return_value="the same rows in another language"):
			self.approve(name, HEAD)
		self.assertEqual(
			frappe.get_all("Employee Family Member", {"parent": self.emp}, pluck="relation"), ["Father"]
		)

	def by_family_row(self, relation):
		"""One family row on the record; for "Father", a request that changes it to that."""
		if relation == "Spouse":
			frappe.get_doc(
				{
					"doctype": "Employee Family Member",
					"parent": self.emp,
					"parenttype": "Employee",
					"parentfield": "family_members",
					"idx": 1,
					"member_name": "ZZ Relative",
					"relation": relation,
				}
			).db_insert()
			return None
		rows = [row.as_dict() for row in frappe.get_doc("Employee", self.emp).family_members]
		rows[0]["relation"] = relation
		frappe.set_user(PERSON)
		with patch.object(pcr, "_get_current_employee_for_user", return_value=self.emp):
			return pcr.submit_profile_change_request([{"fieldname": "family_members", "rows": rows}])["name"]

	def test_a_closed_request_holds_no_full_number(self):
		numbers = {"passport_number": "Z1234567", "iban": "GB33BUKB20201555555555"}
		name = self.by_hr(numbers)[0]["name"]
		self.approve(name, PERSON)
		kept = [row.new_value for row in frappe.get_doc(DOCTYPE, name).changes]
		self.assertEqual(sorted(kept), ["...4567", "...5555"])
		self.assertEqual(self.value("passport_number"), "Z1234567")

	def test_a_field_can_be_cleared(self):
		frappe.db.set_value("Employee", self.emp, "bio", "Old text")
		name = self.by_hr({"bio": ""})[0]["name"]
		self.approve(name, PERSON)
		self.assertFalse(self.value("bio"))

	def test_family_and_education_rows(self):
		frappe.set_user(HR)
		screen = self.screen()
		screen["education"] = [{"doctype": "Employee Education", "school_univ": "ZZ School", "qualification": "BA"}]
		name = pcr.request_change(screen, reason="From the certificates")[0]["name"]
		self.assertFalse(frappe.db.exists("Employee Education", {"parent": self.emp}))
		self.approve(name, PERSON)
		doc = frappe.get_doc("Employee", self.emp)
		self.assertEqual([r.school_univ for r in doc.education], ["ZZ School"])
		kept = doc.education[0].name
		frappe.set_user(PERSON)
		with patch.object(pcr, "_get_current_employee_for_user", return_value=self.emp):
			name = pcr.submit_profile_change_request(
				[
					{
						"fieldname": "education",
						"rows": [{"name": kept, "school_univ": "ZZ School", "qualification": "MA"}, {"school_univ": "Two"}],
					}
				]
			)["name"]
		self.approve(name, HEAD)
		doc = frappe.get_doc("Employee", self.emp)
		self.assertEqual([(r.school_univ, r.qualification) for r in doc.education], [("ZZ School", "MA"), ("Two", None)])
		self.assertEqual(doc.education[0].name, kept)

	def test_an_old_error_on_the_record_does_not_hold_up_another_field(self):
		frappe.db.set_value("Employee", self.emp, "date_of_joining", "1980-01-01")  # before the birth date
		name = self.by_employee({"blood_group": "AB+"})
		self.approve(name, HEAD)
		self.assertEqual(self.value("blood_group"), "AB+")

	def test_an_old_error_does_not_hide_a_new_one(self):
		frappe.db.set_value("Employee", self.emp, "date_of_joining", "1980-01-01")
		self.refused(self.by_hr, {"reports_to": self.emp})
		name = self.by_hr({"last_name": "Renamed"})[0]["name"]
		self.approve(name, PERSON)
		self.assertEqual(self.value("employee_name"), "ZZ Lock Person Renamed")

	def test_one_person_on_two_records_stays_one_person(self):
		company = frappe.db.get_value("Company", {"name": ("!=", self.company)})
		frappe.flags.check_employee_lock = False
		second = self.employee("ZZ Lock Person", user_id=PERSON, company=company)
		frappe.flags.check_employee_lock = True
		name = self.by_employee({"pan_number": "ABCPE1234F"})
		self.approve(name, HEAD)
		self.assertEqual([self.value("pan_number"), self.value("pan_number", second)], ["ABCPE1234F"] * 2)

	def test_a_request_is_handed_over_when_the_employee_leaves(self):
		name = self.by_hr({"cell_number": "9876500001"})[0]["name"]
		pcr.hand_over_open_requests()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "waits_for"), pcr.THE_EMPLOYEE)
		frappe.db.set_value("Employee", self.emp, "status", "Left")
		pcr.hand_over_open_requests()
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "waits_for"), pcr.THE_APPROVER)

	# ------------------------------------------------------------------ the account
	def test_the_approved_account_is_kept_and_the_request_forgets_it(self):
		name = self.by_employee(ACCOUNT)
		self.approve(name, HEAD)
		self.assertEqual(self.value("bank_ac_no"), ACCOUNT["bank_ac_no"])
		self.assertNotIn(self.emp, employee_lock.unapproved_accounts())
		doc = frappe.get_doc(DOCTYPE, name)
		self.assertEqual({r.fieldname: r.old_value for r in doc.changes}["bank_ac_no"], "...3333")
		self.assertEqual({r.fieldname: r.new_value for r in doc.changes}["bank_ac_no"], "...7777")
		versions = frappe.get_all("Version", filters={"docname": name}, pluck="data")
		self.assertFalse([v for v in versions if ACCOUNT["bank_ac_no"] in v])
		self.assertTrue(
			[
				v
				for v in frappe.get_all("Version", filters={"docname": self.emp}, pluck="data")
				if ACCOUNT["ifsc_code"] in v
			]
		)

	def test_an_account_written_on_the_database_is_reported(self):
		self.assertNotIn(self.emp, employee_lock.unapproved_accounts())
		frappe.db.set_value("Employee", self.emp, "bank_ac_no", "999900001111")
		self.assertIn(self.emp, employee_lock.unapproved_accounts())

	def test_the_approver_is_warned(self):
		self.employee("ZZ Lock Same Account", bank_ac_no=ACCOUNT["bank_ac_no"])
		name = self.by_employee(ACCOUNT)
		frappe.set_user(HEAD)
		review = pcr.get_request_review(name)
		self.assertTrue(review["can_decide"])
		self.assertIn("ZZ Lock Same Account", review["warnings"][0])
		current = {c["fieldname"]: c["current"] for c in review["changes"]}
		self.assertEqual(current["bank_ac_no"], "...3333")

	def test_an_employee_is_not_told_whose_number_it_is(self):
		self.employee(
			"ZZ Lock Same", user_id=OTHER, bank_ac_no=ACCOUNT["bank_ac_no"], pan_number="ZZLPK1234K"
		)
		name = self.by_employee(ACCOUNT)
		self.assertNotIn("Same", " ".join(pcr.get_request_review(name)["warnings"]))
		frappe.set_user(HEAD)
		self.assertIn("ZZ Lock Same", " ".join(pcr.get_request_review(name)["warnings"]))
		with self.assertRaises(frappe.ValidationError) as caught:
			self.by_employee({"pan_number": "ZZLPK1234K"})
		self.assertIn("already on another", str(caught.exception))
		self.assertNotIn(OTHER, str(caught.exception))

	def test_draft_payslips_take_the_account_and_submitted_ones_keep_theirs(self):
		slips = {}
		for docstatus in (0, 1):
			slip = frappe.new_doc("Salary Slip")
			slip.update(
				{
					"employee": self.emp,
					"company": self.company,
					"docstatus": docstatus,
					"bank_name": "Old Bank",
					"bank_account_no": "111122223333",
					"ifsc_code": "SBIN0001234",
				}
			)
			slip.name = f"ZZ-LOCK-SLIP-{docstatus}"
			slip.db_insert()
			slips[docstatus] = slip.name
		self.approve(self.by_employee(ACCOUNT), HEAD)
		got = {
			d: frappe.db.get_value("Salary Slip", n, ["bank_account_no", "ifsc_code"]) for d, n in slips.items()
		}
		self.assertEqual(got[0], (ACCOUNT["bank_ac_no"], ACCOUNT["ifsc_code"]))
		self.assertEqual(got[1], ("111122223333", "SBIN0001234"))

	def test_a_report_never_mixes_two_accounts(self):
		employee = {"bank_name": "New", "bank_ac_no": "2", "ifsc_code": "NEW0"}
		self.assertEqual(
			pay_to({"bank_name": "Old", "bank_account_no": "1", "ifsc_code": None}, employee),
			{"bank_name": "Old", "account_no": "1", "ifsc": ""},
		)
		self.assertEqual(pay_to({}, employee)["ifsc"], "NEW0")

	def test_a_bank_account_of_an_employee_is_the_approved_one(self):
		bank = _first("Bank") or frappe.get_doc({"doctype": "Bank", "bank_name": "ZZ Bank"}).insert().name
		doc = frappe.get_doc(
			{
				"doctype": "Bank Account",
				"account_name": "ZZ Lock",
				"bank": bank,
				"party_type": "Employee",
				"party": self.emp,
				"bank_account_no": "999900001111",
			}
		)
		self.refused(doc.insert, says="approved bank account")
		doc.bank_account_no = "111122223333"
		doc.insert()
		self.approve(self.by_employee(ACCOUNT), HEAD)
		self.assertEqual(frappe.db.get_value("Bank Account", doc.name, "disabled"), 1)

	# ------------------------------------------------------------------ other ways in
	def test_a_transfer_carries_no_personal_or_bank_field(self):
		row = frappe._dict(fieldname="bank_ac_no", property="Bank A/C No.")
		login = frappe._dict(fieldname="user_id", property="User ID")
		place = frappe._dict(fieldname="branch", property="Branch")
		self.refused(employee_lock.check_property_rows, [row, place], says="Bank A/C No.")
		self.refused(employee_lock.check_property_rows, [login])
		employee_lock.check_property_rows([login, place], may_move_login=True)
		self.assertEqual(employee_lock.movable([row, place]), [place])
		self.assertIn("bank_ac_no", employee_lock.not_by_transfer(1))
		self.assertNotIn("user_id", employee_lock.not_by_transfer(1))

	def test_a_promotion_still_changes_the_post(self):
		frappe.set_user("Administrator")
		promotion = frappe.get_doc(
			{
				"doctype": "Employee Promotion",
				"employee": self.emp,
				"company": self.company,
				"promotion_date": frappe.utils.today(),
				"promotion_details": [
					{
						"property": "Designation",
						"fieldname": "designation",
						"current": self.designations[0],
						"new": self.designations[1],
					}
				],
			}
		).insert()
		promotion.submit()
		self.assertEqual(self.value("designation"), self.designations[1])
		promotion.cancel()
		self.assertEqual(self.value("designation"), self.designations[0])

	def test_a_department_head_asks_for_another_manager(self):
		from indian_hrms_compliance.overrides import org_tree

		head = self.employee("ZZ Lock Dept Head", user_id=OTHER)
		new = self.employee("ZZ Lock New Manager")
		department = frappe.get_doc(
			{"doctype": "Department", "department_name": "ZZ Lock Dept", "company": self.company}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Department", department.name, "department_head", head)
		frappe.db.set_value("Employee", new, "department", department.name)
		frappe.db.set_value("Employee", self.emp, {"department": department.name, "reports_to": head})
		frappe.set_user(OTHER)
		out = org_tree.set_reports_to(self.emp, new)
		self.assertEqual(self.value("reports_to"), head)
		self.assertEqual(frappe.db.get_value(DOCTYPE, out["request"], "raised_side"), pcr.BY_HEAD)
		self.refused(self.approve, out["request"], OTHER, exc=frappe.PermissionError)
		self.approve(out["request"], HEAD)
		self.assertEqual(self.value("reports_to"), new)

	def test_the_inbox_shows_a_request_to_who_decides_it(self):
		from indian_hrms_compliance.api import _pending_profile_change_approvals

		mine = self.by_employee(ACCOUNT)
		theirs = self.by_hr({"cell_number": "9876500001"})[0]["name"]
		seen = {}
		for user in (HEAD, DIRECTOR, HR, PERSON):
			frappe.set_user(user)
			seen[user] = {r["name"] for r in _pending_profile_change_approvals(user)} & {mine, theirs}
		self.assertEqual(seen, {HEAD: {mine}, DIRECTOR: {mine}, HR: set(), PERSON: {theirs}})

	def test_the_app_shows_the_employee_what_hr_asks(self):
		self.by_hr({"cell_number": "9876500001"})
		mine = self.by_employee()
		frappe.set_user(PERSON)
		with patch.object(pcr, "_get_current_employee_for_user", return_value=self.emp):
			rows = {r["name"]: r for r in pcr.get_my_profile_change_requests()}
			fields = {f["fieldname"]: f for f in pcr.get_my_profile_editable_fields()}
		self.assertTrue(rows[mine]["mine"])
		self.assertNotIn("to_approve", rows[mine])
		card = next(r["to_approve"] for r in rows.values() if not r["mine"])
		self.assertEqual(card["changes"][0]["new"], "9876500001")
		self.assertEqual(fields["bank_ac_no"]["current"], "...3333")
		self.assertEqual(fields["bank_ac_no"]["needs_proof"], 1)
		self.assertIn("school_univ", [c["fieldname"] for c in fields["education"]["columns"]])
		self.assertNotIn("uan_number", fields)

	def test_an_employee_made_by_mistake_is_deleted_with_its_requests(self):
		name = self.by_employee()
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.emp, "user_id", None)
		frappe.delete_doc("Employee", self.emp, force=True)
		self.assertFalse(frappe.db.exists(DOCTYPE, name))
