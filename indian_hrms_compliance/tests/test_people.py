# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""People are chosen and shown by name and designation, never by login (hr/people.py)."""

import re

import frappe
from frappe.desk.search import search_widget

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import people
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD
from indian_hrms_compliance.tests.test_work import ANNA, BINA, CARL, WorkFixtures

SEARCH = "frappe.desk.search.search_link"
FIELD = {"reference_doctype": "Company Document", "link_fieldname": "responsible_person"}


class TestPeople(WorkFixtures):
	def search(self, txt="", **kwargs):
		"""As the desk asks, through the method that answers for Frappe's own."""
		method = frappe.get_attr(frappe.override_whitelisted_method(SEARCH))
		return frappe.call(method, doctype="User", txt=txt, page_length=50, **{**FIELD, **kwargs})

	def here(self, txt="", **kwargs):
		return {r["value"]: r for r in self.search(txt, filters={"company": self.company}, **kwargs)}

	def test_a_name_and_a_designation_and_no_address(self):
		row = self.here()[ANNA]
		self.assertEqual(row["label"], frappe.db.get_value("User", ANNA, "full_name"))
		self.assertEqual(row["description"], frappe.db.get_value("Employee", self.anna, "designation"))
		for shown in self.here().values():
			self.assertNotRegex(f"{shown['label']} {shown['description']}", r"\S@\S")

	def test_only_active_people_of_the_company_who_can_sign_in(self):
		self.assertLessEqual({ANNA, BINA, CARL}, set(self.here()))
		self.assertNotIn(ANNA, [r["value"] for r in self.search(filters={"company": self.other_company()})])
		frappe.db.set_value("User", BINA, "enabled", 0)
		frappe.db.set_value("Employee", self.carl, "status", "Left")
		found = self.here()
		self.assertIn(ANNA, found)
		self.assertNotIn(BINA, found)
		self.assertNotIn(CARL, found)
		self.assertNotIn("Administrator", found)

	def test_the_company_of_the_employee_of_the_document(self):
		by_employee = [r["value"] for r in self.search(filters={"employee": self.anna})]
		self.assertEqual(sorted(by_employee), sorted(self.here()))

	def test_found_by_name_designation_or_number_not_by_address(self):
		name = frappe.db.get_value("User", ANNA, "full_name")
		for txt in (name[:6], self.anna):
			self.assertIn(ANNA, self.here(txt))
		self.assertEqual(self.here("@example"), {})

	def test_the_desk_accepts_the_chosen_person_and_refuses_one_of_another_company(self):
		try:
			from frappe.client import validate_link_and_fetch
		except ImportError:  # Frappe 15 does not ask again
			return

		def accepted(company):
			return validate_link_and_fetch("User", ANNA, filters={"company": company}, **FIELD)

		self.assertEqual(accepted(self.company).get("name"), ANNA)
		self.assertFalse(accepted(self.other_company()))

	def test_two_of_one_name_and_post_are_told_apart_by_their_number(self):
		frappe.db.set_value("User", BINA, "full_name", frappe.db.get_value("User", ANNA, "full_name"))
		frappe.db.set_value(
			"Employee", self.bina, "designation", frappe.db.get_value("Employee", self.anna, "designation")
		)
		found = self.here()
		self.assertIn(self.anna, found[ANNA]["description"])
		self.assertIn(self.bina, found[BINA]["description"])
		self.assertNotIn(self.carl, found[CARL]["description"])

	def test_a_name_that_is_an_address_gives_way_to_the_employees(self):
		frappe.db.set_value("User", ANNA, "full_name", ANNA)
		name = frappe.db.get_value("Employee", self.anna, "employee_name")
		self.assertEqual(self.here()[ANNA]["label"], name)
		self.assertEqual(api.get_person(ANNA)["full_name"], name)
		# and if that is an address as well, there is no name to show
		frappe.db.set_value("Employee", self.anna, "employee_name", ANNA)
		for shown in (self.here()[ANNA]["label"], api.get_person(ANNA)["full_name"], people.name_of(ANNA)):
			self.assertEqual(shown, "Name not available")

	def test_the_user_id_of_an_employee_shows_the_login(self):
		rows = self.search(ANNA, reference_doctype="Employee", link_fieldname="user_id")
		self.assertIn(ANNA, next(r for r in rows if r["value"] == ANNA)["description"])
		self.assertTrue(people.shows_login("User Permission", "user"))
		self.assertFalse(people.shows_login("Employee Boarding Activity", "user"))
		self.assertFalse(people.shows_login(None, "user"))

	def test_the_login_is_for_whoever_may_change_the_record(self):
		asked = {"reference_doctype": "Employee", "link_fieldname": "user_id"}
		frappe.set_user(HR_HEAD)
		self.assertIn(ANNA, next(r for r in self.search(ANNA, **asked) if r["value"] == ANNA)["description"])
		frappe.set_user(ANNA)
		for asked_for in (asked, {"reference_doctype": "User Permission", "link_fieldname": "user"}):
			rows = self.search(**asked_for)
			self.assertTrue(rows)
			for row in rows:
				self.assertNotIn(row["value"], f"{row['label']} {row['description']}")

	def test_outside_hr_everybody_is_found_and_still_no_address(self):
		rows = self.search(reference_doctype="ToDo", link_fieldname="allocated_to")
		self.assertGreater(len(rows), len(self.here()))
		for row in rows:
			self.assertNotIn(row["value"], row["description"])

	def test_a_search_of_anything_else_is_frappes(self):
		method = frappe.get_attr(frappe.override_whitelisted_method(SEARCH))
		from frappe.desk.search import search_link

		args = {"doctype": "Company", "txt": self.company[:4], "page_length": 5}
		self.assertEqual(frappe.call(method, **args), frappe.call(search_link, **args))

	def test_somebody_who_may_not_list_logins_gets_none(self):
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			search_widget("User", "", filters={"company": self.company}, reference_doctype="Company Document")

	def test_no_list_has_a_column_of_addresses(self):
		modules = frappe.get_all("Module Def", {"app_name": people.APP}, pluck="name")
		for doctype in frappe.get_all("DocType", {"module": ("in", modules), "istable": 0}, pluck="name"):
			meta = frappe.get_meta(doctype)
			shown = {f.fieldname for f in meta.fields if f.in_list_view and f.options == "Email"}
			shown |= {f.fieldname for f in meta.fields if f.in_list_view and "email" in f.fieldname}
			self.assertFalse(shown, doctype)
			self.assertNotIn("email", meta.title_field or "", doctype)

	def test_links_to_a_user_show_the_name(self):
		self.assertTrue(frappe.get_meta("User").show_title_field_in_link)
		self.assertEqual(frappe.get_meta("User").title_field, "full_name")

	def test_a_site_keeps_its_own_search_fields_of_the_employee(self):
		from indian_hrms_compliance.setup import apply_property_setters

		where = {"doc_type": "Employee", "property": "search_fields"}
		frappe.db.set_value("Property Setter", where, "value", "employee_name,branch")
		apply_property_setters()
		self.assertEqual(frappe.db.get_value("Property Setter", where, "value"), "employee_name,branch")

	def test_the_app_is_told_a_name_and_a_designation(self):
		person = api.get_person(ANNA)
		self.assertEqual(set(person), {"full_name", "designation", "image"})
		self.assertEqual(person["full_name"], frappe.db.get_value("User", ANNA, "full_name"))
		self.assertEqual(api.get_person("nobody@example.com"), {})


class TestNoLoginsInText(WorkFixtures):
	"""Messages, comments and hints name people, not logins."""

	ADDRESS = re.compile(r"\S+@\S+\.\w+")

	def test_who_can_decide_a_grant(self):
		from indian_hrms_compliance.hr import pay_approval

		doc = frappe._dict(employee=self.anna, owner=BINA, approver=CARL)
		self.assertNotRegex(pay_approval.why_not(doc, "Administrator"), self.ADDRESS)

	def test_pending_no_dues(self):
		from indian_hrms_compliance.overrides.employee_separation_no_dues import (
			block_submit_if_no_dues_pending,
		)

		item = frappe._dict(blocking=1, status="Pending", clearance_area="IT", clearance_owner=ANNA)
		with self.assertRaises(frappe.ValidationError) as refused:
			block_submit_if_no_dues_pending(frappe._dict(no_dues_items=[item]))
		self.assertNotRegex(str(refused.exception), self.ADDRESS)

	# ------------------------------------------------- names that were addresses
	def test_a_name_made_from_an_address(self):
		for address, name in (
			("ravi.kumar12@example.com", "Ravi Kumar"),
			("zz_new-person+hr@example.com", "Zz New Person Hr"),
			("4411@example.com", "Name not available"),
			("Ravi Kumar (rk7@example.com)", "Ravi Kumar"),
			("Ravi rk7@example.com", "Ravi"),
			("ravi@example.com Kumar", "Ravi Kumar"),
			("ravi.kumar@example.com Kumar", "Ravi Kumar"),
			("", "Name not available"),
		):
			self.assertEqual(people.name_from_address(address), name)

	def test_a_login_made_from_an_address_alone_gets_a_name(self):
		frappe.flags.check_names = True
		self.addCleanup(frappe.flags.pop, "check_names", None)

		def saved(email):
			doc = frappe.get_doc("User", email) if frappe.db.exists("User", email) else frappe.new_doc("User")
			doc.update({"email": email, "first_name": email, "last_name": None, "send_welcome_email": 0})
			doc.save(ignore_permissions=True)
			return doc.first_name, doc.full_name

		self.assertEqual(saved("zz.fresh.login@example.com"), ("Zz Fresh Login", "Zz Fresh Login"))
		anna = frappe.db.get_value("Employee", self.anna, "employee_name")
		self.assertEqual(saved(ANNA), (anna, anna))

	def test_the_name_of_a_record_that_begins_with_the_address(self):
		from indian_hrms_compliance.patches.v15_0.names_for_addresses import name_of

		row = frappe._dict(name="ZZ", first_name="ravi@example.com", last_name="Kumar", full_name="x@y")
		self.assertEqual(name_of(row, "Ravi Shankar Kumar"), "Ravi Shankar Kumar")
		self.assertEqual(name_of(row, None, "ravi@example.com"), "Ravi Kumar")
		row = frappe._dict(name="ZZ", first_name="Ravi", last_name="ravi@example.com", full_name="x@y")
		self.assertEqual(name_of(row, "Somebody Else"), "Ravi")
		self.assertEqual(name_of(frappe._dict(name="ZZ", first_name=None, full_name="a.b@example.com")), "A B")

	def test_names_saved_as_addresses_are_replaced_everywhere(self):
		"""The patch: the login's name for the employee, the employee's for the login, else one made
		from the address; and in the documents that hold a copy."""
		from indian_hrms_compliance.patches.v15_0 import names_for_addresses

		def name(doctype, record, field):
			return frappe.db.get_value(doctype, record, field)

		as_address = {"first_name": ANNA, "middle_name": None, "last_name": None, "employee_name": ANNA}
		frappe.db.set_value("Employee", self.anna, as_address)
		frappe.db.set_value("User", BINA, {"first_name": BINA, "last_name": None, "full_name": BINA})
		frappe.db.set_value("Employee", self.carl, {**as_address, "first_name": CARL, "employee_name": CARL})
		frappe.db.set_value("User", CARL, {"first_name": CARL, "last_name": None, "full_name": CARL})
		login, bina = name("User", ANNA, "full_name"), name("Employee", self.bina, "employee_name")
		self.assertNotIn("@", login + bina)
		slip = frappe.new_doc("Salary Slip")
		slip.update({"employee": self.anna, "employee_name": ANNA, "docstatus": 1})
		slip.name = "ZZ-NAMED-SLIP"
		slip.db_insert()
		applicant = frappe.new_doc("Job Applicant")
		applicant.update({"applicant_name": "zz.asha@example.com", "email_id": "zz.asha@example.com"})
		applicant.name = "ZZ-NAMED"
		applicant.db_insert()

		letter = frappe.new_doc("Appointment Letter")  # of an employee, without an applicant
		letter.applicant_name = CARL
		letter.name = "ZZ-NAMED-LETTER"
		letter.db_insert()

		# a name in another app that is of neither an employee, nor a login, nor an applicant
		fields = list(names_for_addresses.name_fields())
		self.assertIn(("Salary Slip", "employee_name", "employee", "employee_name"), fields)
		modules = set(frappe.get_module_list("indian_hrms_compliance"))
		for doctype, field, link, _source in fields:
			if not link:
				self.assertIn(frappe.db.get_value("DocType", doctype, "module"), modules, (doctype, field))

		names_for_addresses.execute()

		self.assertEqual(name("Employee", self.anna, "employee_name"), login)
		self.assertEqual(name("Salary Slip", slip.name, "employee_name"), login)
		self.assertEqual(name("User", BINA, "full_name"), bina)
		made = people.name_from_address(CARL)
		self.assertEqual(name("Employee", self.carl, "employee_name"), made)
		self.assertEqual(name("User", CARL, "full_name"), made)
		self.assertEqual(name("Job Applicant", applicant.name, "applicant_name"), "Zz Asha")
		self.assertEqual(name("Appointment Letter", letter.name, "applicant_name"), made)
		for record, told in ((self.anna, 1), (self.bina, 0)):
			said = {"reference_doctype": "Employee", "reference_name": record, "content": ("like", "%was an email address%")}
			self.assertEqual(frappe.db.count("Comment", said), told)
		# nothing is left, so a second run changes nothing
		with self.assertRaises(StopIteration):
			next(iter(names_for_addresses.holding("Employee", (*names_for_addresses.PARTS, "employee_name"))))
