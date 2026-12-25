"""The papers of an employee (hr/employee_papers.py): the fields of the Documents tab, the table
below them, who files, who opens, and what is still missing."""

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance.hr import employee_papers
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MANAGER, HiringFixtures

PERSON = "papers.person@example.com"
FORM_2 = "Signed PF Form 2"


class TestEmployeePapers(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(PERSON, ["Employee"])
		cls.person = cls.employee("ZZ Papers Person", cls.dept, cls.op, cls.manager, PERSON)
		cls.hr_person = cls.employee("ZZ Papers HR", cls.dept, cls.op, cls.manager, HR_EXEC)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("employee_papers")
		frappe.db.delete("User Permission", {"user": ("in", (HR_EXEC, HR_HEAD))})
		frappe.flags.check_employee_lock = True

	def tearDown(self):
		frappe.flags.check_employee_lock = False
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="employee_papers")
		frappe.local.request_cache.clear()

	# ------------------------------------------------------------------ helpers
	def upload(self, employee=None, private=1, user=None):
		current = frappe.session.user
		frappe.set_user(user or current)
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"zz-{frappe.generate_hash(length=8)}.txt",
				"content": frappe.generate_hash(),
				"is_private": private,
				"attached_to_doctype": "Employee" if employee else None,
				"attached_to_name": employee,
			}
		).insert(ignore_permissions=True)
		frappe.set_user(current)
		return file

	def save(self, user=HR_EXEC, employee=None, **values):
		frappe.set_user(user)
		try:
			doc = frappe.get_doc("Employee", employee or self.person)
			doc.update(values)
			doc.save()
			return frappe.get_doc("Employee", doc.name)
		finally:
			frappe.set_user("Administrator")

	def rows(self, doc, kind=FORM_2):
		return [(r.attachment, r.status) for r in doc.documents if r.document_type == kind]

	def give(self, employee, kind, url, status="Submitted"):
		"""A row the way the app writes it: on its own."""
		employee_papers.ensure_document_type(kind)
		row = frappe.get_doc(
			{
				"doctype": "Employee Document",
				"parenttype": "Employee",
				"parent": employee,
				"parentfield": "documents",
				"idx": frappe.db.count("Employee Document", {"parent": employee}) + 1,
				"document_type": kind,
				"attachment": url,
				"status": status,
			}
		)
		row.db_insert()
		return row.name

	# ------------------------------------------------------------------ filing
	def test_hr_files_a_signed_form_without_a_request(self):
		url = self.upload(self.person).file_url
		doc = self.save(signed_pf_form_2=url)
		self.assertEqual(doc.signed_pf_form_2, url)
		self.assertEqual(self.rows(doc), [(url, "Verified")])
		self.assertEqual(str(doc.documents[-1].verified_on), today())

		# a second copy is the one that counts, the first stays in the table
		again = self.upload(self.person).file_url
		doc = self.save(signed_pf_form_2=again)
		self.assertEqual(doc.signed_pf_form_2, again)
		self.assertEqual(self.rows(doc), [(url, "Verified"), (again, "Verified")])

		# nothing else gets through with it
		with self.assertRaisesRegex(frappe.ValidationError, "Request Change"):
			self.save(signed_pf_form_2=url, pan_number="ABCPK1234K")

	def test_a_copy_hr_files_answers_what_it_asked_for(self):
		self.give(self.person, FORM_2, None, status="Pending")
		url = self.upload(self.person).file_url
		self.assertEqual(self.rows(self.save(signed_pf_form_2=url)), [(url, "Verified")])

	def test_only_hr_files_and_not_their_own(self):
		url = self.upload(self.person).file_url
		for user in (PERSON, MANAGER):
			frappe.set_user(user)
			doc = frappe.get_doc("Employee", self.person)
			doc.signed_pf_form_2 = url
			doc.flags.ignore_permissions = True
			self.assertRaises((frappe.ValidationError, frappe.PermissionError), doc.save)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("Employee", self.person, "signed_pf_form_2"))
		own = self.upload(self.hr_person).file_url
		with self.assertRaises(frappe.ValidationError):
			self.save(HR_EXEC, self.hr_person, signed_pf_form_2=own)
		self.assertEqual(self.save(HR_HEAD, self.hr_person, signed_pf_form_2=own).signed_pf_form_2, own)

	def test_the_field_follows_what_the_employee_uploads_once_verified(self):
		url = self.upload(self.person, user=PERSON).file_url
		name = self.give(self.person, "Signed Appointment Letter", url)
		self.assertFalse(self.save().signed_appointment_letter)
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Employee", self.person)
		next(r for r in doc.documents if r.name == name).status = "Verified"
		doc.save()
		self.assertEqual(doc.signed_appointment_letter, url)

	def test_a_copy_is_replaced_and_not_taken_off(self):
		file = self.upload(self.person)
		self.save(signed_pf_form_2=file.file_url)
		with self.assertRaisesRegex(frappe.ValidationError, "stays on the record"):
			self.save(signed_pf_form_2=None)
		frappe.set_user(HR_EXEC)
		with self.assertRaisesRegex(frappe.ValidationError, "stays on the record"):
			frappe.delete_doc("File", file.name)
		# a file nobody filed goes
		frappe.delete_doc("File", self.upload(self.person).name)

	def test_the_papers_go_with_an_employee_who_is_deleted(self):
		wrong = self.employee("ZZ Papers Wrong", self.dept, self.op, self.manager)
		file = self.upload(wrong)
		self.save(employee=wrong, signed_pf_form_2=file.file_url)
		frappe.delete_doc("Employee", wrong, force=True)
		self.assertFalse(frappe.db.exists("Employee", wrong))
		self.assertFalse(frappe.db.exists("File", file.name))

	def test_a_public_file_or_a_link_elsewhere_is_refused(self):
		with self.assertRaisesRegex(frappe.ValidationError, "public"):
			self.save(signed_pf_form_2=self.upload(self.person, private=0).file_url)
		with self.assertRaisesRegex(frappe.ValidationError, "Upload the file"):
			self.save(signed_pf_form_2="https://example.com/a.pdf")

	def test_a_file_the_user_may_not_open_is_not_borrowed(self):
		with self.assertRaises(frappe.PermissionError):
			self.save(signed_pf_form_2=self.upload().file_url)

	def test_the_fields_are_not_asked_for_in_a_request(self):
		from indian_hrms_compliance.hr.doctype.employee_profile_change_request import (
			employee_profile_change_request as pcr,
		)

		change = {"fieldname": "signed_pf_form_2", "new_value": "/private/files/x.pdf"}
		with self.assertRaisesRegex(frappe.ValidationError, "not changed by a request"):
			pcr._grouped(frappe.get_doc("Employee", self.person), [change])

	# ------------------------------------------------------------------ who opens them
	def test_a_manager_opens_the_photo_of_the_team_and_not_the_papers(self):
		paper, photo = self.upload(self.person), self.upload(self.person)
		frappe.db.set_value("Employee", self.person, "image", photo.file_url)
		# a manager reads the record itself
		self.assertTrue(frappe.has_permission("Employee", "read", self.person, user=MANAGER))
		may = {
			user: [frappe.has_permission("File", "read", f.name, user=user) for f in (paper, photo)]
			for user in (MANAGER, PERSON, HR_EXEC)
		}
		self.assertEqual(may, {MANAGER: [False, True], PERSON: [True, True], HR_EXEC: [True, True]})

	def test_the_fields_are_private(self):
		meta = frappe.get_meta("Employee")
		levels = {field: meta.get_field(field).permlevel for field in employee_papers.PAPERS}
		self.assertEqual(set(levels.values()), {1}, levels)

	# ------------------------------------------------------------------ what is missing
	def test_what_is_missing_depends_on_who_is_covered(self):
		def due():
			return employee_papers.due({"name": self.person}).get(self.person, [])

		self.assertEqual(due(), ["signed_appointment_letter"])
		frappe.db.set_value("Employee", self.person, {"uan_number": "100200300400"})
		self.assertEqual(due(), ["signed_appointment_letter", "signed_pf_form_11", "signed_pf_form_2"])
		frappe.db.set_value("Employee", self.person, {"esic_ip_number": "1234567890"})
		self.assertIn("signed_esic_form_1", due())
		self.save(signed_appointment_letter=self.upload(self.person).file_url)
		self.assertNotIn("signed_appointment_letter", due())

		frappe.set_user(HR_EXEC)
		form = employee_papers.for_form(frappe.get_doc("Employee", self.person))
		self.assertTrue(form["may_file"])
		self.assertIn("signed_pf_form_2", form["due"])
		frappe.set_user(PERSON)
		form = employee_papers.for_form(frappe.get_doc("Employee", self.person))
		self.assertEqual((form["may_file"], form["due"]), (False, []))
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.person, "status", "Left")
		self.assertEqual(due(), [])

	# ------------------------------------------------------------------ past the form
	def test_the_latest_verified_copy_counts(self):
		new, old = "/private/files/zz-new.pdf", "/private/files/zz-old.pdf"
		employee_papers.add_papers(self.person, [{"document_type": FORM_2, "document": new}], today())
		employee_papers.add_papers(
			self.person,
			[
				{"document_type": FORM_2, "document": old},
				{"document_type": "Other", "document": "/private/files/zz-other.pdf", "notes": "Any"},
				{"document_type": FORM_2, "document": None},
			],
			add_days(today(), -30),
		)
		doc = frappe.get_doc("Employee", self.person)
		self.assertEqual(doc.signed_pf_form_2, new)
		self.assertEqual(len(doc.documents), 3)
		# filing the same papers again adds nothing
		employee_papers.add_papers(self.person, [{"document_type": FORM_2, "document": old}])
		self.assertEqual(frappe.db.count("Employee Document", {"parent": self.person}), 3)

	def test_the_offer_signed_at_the_desk_comes_with_the_joining_form(self):
		from indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application import (
			papers_of,
		)

		offer = frappe.new_doc("Job Offer")
		offer.update({"name": "ZZ-OFFER", "signed_offer": "/private/files/zz-offer.pdf"})
		offer.db_insert()
		form = frappe._dict(documents=[], consent_form=None, job_offer=offer.name)
		employee_papers.add_papers(self.person, papers_of(form))
		self.assertEqual(
			frappe.db.get_value("Employee", self.person, "signed_offer_letter"), offer.signed_offer
		)
