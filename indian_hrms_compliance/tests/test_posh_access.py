# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who may see a POSH complaint and work on it (overrides/posh_access.py)."""

import frappe
from frappe.model.workflow import apply_workflow
from frappe.utils import add_days, today

from indian_hrms_compliance.api import file_posh_complaint, get_posh_complaint_detail
from indian_hrms_compliance.overrides.posh_workflow import setup_posh_workflow
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD, MANAGER, OTHER_MANAGER, HiringFixtures

FILER = "posh.filer@example.com"
RESPONDENT = "posh.respondent@example.com"


class TestPOSHAccess(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for email in (FILER, RESPONDENT):
			cls.user(email, ["Employee"])
		for email in (MANAGER, OTHER_MANAGER):
			frappe.get_doc("User", email).add_roles("Employee")
		cls.filer = cls.employee("ZZ POSH Filer", cls.dept, cls.op, cls.manager, FILER)
		cls.respondent = cls.employee("ZZ POSH Respondent", cls.dept, cls.op, cls.manager, RESPONDENT)
		cls.company = frappe.db.get_value("Employee", cls.filer, "company")
		frappe.db.set_value("POSH Internal Committee", {"company": cls.company}, "status", "Dissolved")
		cls.member = frappe.db.get_value("Employee", {"user_id": MANAGER}, "name")
		cls.other_member = frappe.db.get_value("Employee", {"user_id": OTHER_MANAGER}, "name")

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("posh")
		self.committee = frappe.get_doc(
			{
				"doctype": "POSH Internal Committee",
				"company": self.company,
				"status": "Active",
				"constitution_date": today(),
				"send_complaint_alerts": 1,
				"members": [
					{"employee": self.member, "role": "Presiding Officer", "is_active": 1},
					{"employee": self.other_member, "role": "Member", "is_active": 1},
				],
			}
		).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="posh")

	def complaint(self, accused="Somebody From Stores", anonymous=1):
		frappe.set_user(FILER)
		name = file_posh_complaint(accused, today(), "What happened", anonymous=anonymous)["name"]
		frappe.set_user("Administrator")
		return frappe.get_doc("POSH Complaint", name)

	def told(self, complaint):
		return set(
			frappe.get_all(
				"PWA Notification", filters={"reference_document_name": complaint.name}, pluck="to_user"
			)
		)

	def may(self, user, ptype, doc):
		return bool(frappe.has_permission("POSH Complaint", ptype, doc=doc.name, user=user))

	def listed(self, user):
		frappe.set_user(user)
		try:
			return frappe.get_list("POSH Complaint", pluck="name")
		finally:
			frappe.set_user("Administrator")

	def test_the_committee_reads_and_writes(self):
		doc = self.complaint()
		self.assertEqual(self.told(doc), {MANAGER, OTHER_MANAGER})
		for user in (MANAGER, OTHER_MANAGER):
			self.assertTrue(self.may(user, "read", doc))
			self.assertTrue(self.may(user, "write", doc))
			self.assertIn(doc.name, self.listed(user))

	def test_the_complainant_reads_and_does_not_rewrite(self):
		doc = self.complaint()
		self.assertTrue(self.may(FILER, "read", doc))
		self.assertFalse(self.may(FILER, "write", doc))
		frappe.set_user(FILER)
		doc = frappe.get_doc("POSH Complaint", doc.name)
		doc.workflow_state = "Closed"
		self.assertRaises(frappe.PermissionError, doc.save)

	def test_the_respondent_reads_once_linked_and_never_writes(self):
		doc = self.complaint(anonymous=0)
		self.assertFalse(self.may(RESPONDENT, "read", doc))
		doc.db_set("accused_employee_link", self.respondent)
		self.assertTrue(self.may(RESPONDENT, "read", doc))
		self.assertIn(doc.name, self.listed(RESPONDENT))
		self.assertFalse(self.may(RESPONDENT, "write", doc))

	def test_the_respondent_does_not_open_an_anonymous_one(self):
		# the record names the complainant and holds the login that filed it
		doc = self.complaint(anonymous=1)
		doc.db_set("accused_employee_link", self.respondent)
		self.assertFalse(self.may(RESPONDENT, "read", doc))
		self.assertNotIn(doc.name, self.listed(RESPONDENT))
		# in the app they read what they have to answer, without a name
		frappe.set_user(RESPONDENT)
		shown = get_posh_complaint_detail(doc.name)
		self.assertEqual(shown["incident_description"], "What happened")
		self.assertIsNone(shown["complainant"])
		self.assertNotIn(FILER, str(shown))

	def test_a_member_without_an_hr_role_takes_it_to_the_end(self):
		setup_posh_workflow()
		doc = self.complaint()
		frappe.set_user(FILER)
		self.assertRaises(
			(frappe.PermissionError, frappe.ValidationError),
			apply_workflow,
			frappe.get_doc("POSH Complaint", doc.name),
			"Acknowledge Receipt",
		)
		frappe.set_user(MANAGER)
		for action in ("Acknowledge Receipt", "Begin Inquiry"):
			doc = apply_workflow(frappe.get_doc("POSH Complaint", doc.name), action)
		self.assertEqual(doc.workflow_state, "Inquiry")
		frappe.set_user("Administrator")
		# everybody with the role of a step reads its Workflow Action, with the login of the filer
		self.assertFalse(frappe.db.exists("Workflow Action", {"reference_name": doc.name}))

	def test_a_member_who_is_named_does_not_sit_on_it(self):
		name = frappe.db.get_value("Employee", self.other_member, "employee_name")
		for typed in (self.other_member, name.upper(), f"{name}, Stores"):
			doc = self.complaint(accused=typed)
			self.assertEqual(self.told(doc), {MANAGER}, typed)
			self.assertFalse(self.may(OTHER_MANAGER, "read", doc), typed)
			self.assertNotIn(doc.name, self.listed(OTHER_MANAGER))
			self.assertIn(doc.name, self.listed(MANAGER))

	def test_a_complaint_that_no_member_can_take_is_not_left_alone(self):
		names = [frappe.db.get_value("Employee", e, "employee_name") for e in (self.member, self.other_member)]
		doc = self.complaint(accused=" and ".join(names))
		self.assertFalse(self.told(doc))
		notices = frappe.get_all(
			"PWA Notification", {"reference_document_name": self.committee.name}, ["to_user", "message"]
		)
		self.assertIn(HR_HEAD, [n.to_user for n in notices])
		for notice in notices:
			self.assertNotIn(doc.name, notice.message)
			self.assertFalse([name for name in names if name in notice.message])

	def test_a_member_whose_term_ended_sees_nothing(self):
		doc = self.complaint()
		row = self.committee.members[1]
		row.db_set({"tenure_from": add_days(today(), -400), "tenure_to": add_days(today(), -1)})
		self.assertFalse(self.may(OTHER_MANAGER, "read", doc))
		self.assertNotIn(doc.name, self.listed(OTHER_MANAGER))

	def test_the_app_shows_the_committee_a_masked_name(self):
		doc = self.complaint()
		frappe.set_user(MANAGER)
		shown = get_posh_complaint_detail(doc.name)
		self.assertEqual(shown["accused"], "Somebody From Stores")
		self.assertEqual(shown["complainant"], doc.complainant_name_masked)
		self.assertNotIn(frappe.db.get_value("Employee", self.filer, "employee_name"), str(shown))
		frappe.set_user(FILER)
		self.assertIsNone(get_posh_complaint_detail(doc.name)["complainant"])
