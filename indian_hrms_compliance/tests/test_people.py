# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""People are chosen and shown by name and designation, never by login (hr/people.py)."""

import re

import frappe
from frappe.desk.search import search_widget

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import people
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
