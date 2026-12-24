# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who decides, changes and clears an exit (hr/doctype/exit_request/exit_request.py)."""

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import approvers
from indian_hrms_compliance.hr.doctype.exit_request import exit_request as exits
from indian_hrms_compliance.hr.doctype.exit_request.exit_request import set_clearance
from indian_hrms_compliance.hr.request_approvers import forbid_own_decision
from indian_hrms_compliance.tests.test_hiring_flow import (
	HR_EXEC,
	HR_HEAD,
	MANAGER,
	OTHER_MANAGER,
	HiringFixtures,
)

LEAVER = "exit.rules.leaver@example.com"
DIRECTOR = "exit.rules.director@example.com"
ROLE = "ZZ Exit Director"


class TestExitRules(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(LEAVER, ["Employee"])
		cls.user(DIRECTOR, ["Employee"])
		cls.leaver = cls.employee("ZZ Exit Leaver", cls.dept, cls.op, cls.manager, LEAVER)
		cls.hr_person = cls.employee("ZZ Exit HR", cls.dept, cls.op, cls.manager, HR_EXEC)
		for employee in (cls.leaver, cls.hr_person):
			frappe.db.set_value("Employee", employee, "notice_number_of_days", 30)
		frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert(ignore_if_duplicate=True)
		frappe.get_doc("User", DIRECTOR).add_roles(ROLE)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("exit_rules")
		# HR sees everybody: their own User Permission would limit them to their record
		frappe.db.delete("User Permission", {"user": ("in", (HR_EXEC, HR_HEAD))})

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="exit_rules")
		frappe.clear_document_cache("HR Settings", "HR Settings")
		frappe.local.request_cache.clear()

	def exit_of(self, employee, user=None, **values):
		frappe.set_user(user or "Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Exit Request",
				"request_type": "Resignation",
				"employee": employee,
				"reason_category": "Better Opportunity",
				"submission_date": today(),
				**values,
			}
		).insert()
		return doc

	def resigned(self, employee=None, user=LEAVER):
		doc = self.exit_of(employee or self.leaver, user)
		doc.request_approval()
		frappe.set_user("Administrator")
		return doc.name

	def approve(self, name, user):
		frappe.set_user(user)
		try:
			return frappe.get_doc("Exit Request", name).approve()
		finally:
			frappe.set_user("Administrator")

	def only(self, *roles):
		"""HR Settings: these roles approve exits."""
		settings = frappe.get_doc("HR Settings")
		settings.set(approvers.EXIT, [{"role": role} for role in roles])
		settings.flags.ignore_mandatory = True
		settings.save(ignore_permissions=True)

	# ------------------------------------------------------------------ who decides
	def test_the_setting_says_who_decides_besides_the_manager(self):
		self.only(ROLE)
		name = self.resigned()
		for user in (HR_HEAD, OTHER_MANAGER):
			self.assertRaises(frappe.PermissionError, self.approve, name, user)
		self.assertIn(name, [i["name"] for i in api._pending_resignation_approvals(DIRECTOR)])
		self.assertNotIn(name, [i["name"] for i in api._pending_resignation_approvals(HR_HEAD)])
		self.approve(name, DIRECTOR)
		self.assertEqual(frappe.db.get_value("Exit Request", name, "status"), "Approved")

	def test_the_manager_decides_whatever_the_setting_says(self):
		self.only(ROLE)
		name = self.resigned()
		frappe.set_user(MANAGER)
		api._validate_approver(frappe.get_doc("Exit Request", name))
		self.approve(name, MANAGER)
		self.assertEqual(frappe.db.get_value("Exit Request", name, "status"), "Approved")

	def test_the_form_shows_the_buttons_to_who_may_decide(self):
		name = self.resigned()
		for user, may in ((HR_HEAD, True), (MANAGER, True), (LEAVER, False), (OTHER_MANAGER, False)):
			frappe.set_user(user)
			self.assertEqual(frappe.get_doc("Exit Request", name).may_decide(), may, user)

	def test_hr_limited_to_another_company_does_not_decide(self):
		name = self.resigned()
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Company", "for_value": other}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		doc = frappe.get_doc("Exit Request", name)
		self.assertRaises(frappe.PermissionError, api._validate_approver, doc)
		# nor from the form
		for act in (exits.approve, exits.withdraw, exits.settle):
			self.assertRaises(frappe.PermissionError, act, name)
		self.assertEqual(frappe.db.get_value("Exit Request", name, "status"), "Pending Approval")

	def test_hr_of_another_company_does_not_read_how_it_goes(self):
		name = self.resigned()
		frappe.set_user(HR_HEAD)
		exits.get_exit_progress(name)
		frappe.set_user("Administrator")
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Company", "for_value": other}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		self.assertRaises(frappe.PermissionError, exits.get_exit_progress, name)

	def test_with_no_manager_the_exit_approvers_are_told(self):
		self.only(ROLE)
		frappe.db.set_value("Employee", self.leaver, "reports_to", None)
		name = self.resigned()
		told = frappe.get_all("PWA Notification", {"reference_document_name": name}, pluck="to_user")
		self.assertEqual(told, [DIRECTOR])

	# ------------------------------------------------------------------ one's own exit
	def test_hr_resigns_like_anybody_else(self):
		frappe.set_user(HR_EXEC)
		with self.assertRaises(frappe.PermissionError):
			self.exit_of(self.hr_person, HR_EXEC, request_type="Retirement")
		doc = self.exit_of(
			self.hr_person,
			HR_EXEC,
			notice_required_days=2,
			intended_last_working_date=add_days(today(), 5),
			notice_disposition="Waived",
			no_dues_items=[{"clearance_area": "IT", "status": "Cleared", "blocking": 1}],
		)
		self.assertEqual(doc.notice_required_days, 30)
		self.assertEqual(doc.notice_disposition, "Short Notice (recovery)")
		self.assertFalse(doc.no_dues_items)

	def test_hr_does_not_change_or_call_off_their_own_approved_exit(self):
		name = self.resigned(self.hr_person, HR_EXEC)
		self.assertRaises(frappe.PermissionError, self.approve, name, HR_EXEC)
		self.approve(name, HR_HEAD)
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Exit Request", name)
		doc.intended_last_working_date = add_days(today(), 3)
		self.assertRaises(frappe.PermissionError, doc.save)
		doc = frappe.get_doc("Exit Request", name)
		self.assertRaises(frappe.PermissionError, doc.withdraw, "Changed my mind")
		frappe.set_user(HR_HEAD)
		frappe.get_doc("Exit Request", name).withdraw("They stay")
		self.assertEqual(frappe.db.get_value("Exit Request", name, "status"), "Withdrawn")

	def test_an_exit_is_not_turned_into_somebody_elses(self):
		name = self.resigned(self.hr_person, HR_EXEC)
		self.approve(name, HR_HEAD)
		for user in (HR_EXEC, HR_HEAD):
			frappe.set_user(user)
			doc = frappe.get_doc("Exit Request", name)
			doc.employee = self.leaver
			self.assertRaisesRegex(frappe.ValidationError, "is for", doc.save)
		self.assertFalse(frappe.db.get_value("Employee", self.leaver, "relieving_date"))

	def test_an_exit_that_was_sent_is_not_deleted(self):
		name = self.resigned(self.hr_person, HR_EXEC)
		self.approve(name, HR_HEAD)
		frappe.set_user(HR_HEAD)
		self.assertRaisesRegex(frappe.ValidationError, "stays on record", frappe.delete_doc, "Exit Request", name)
		draft = self.exit_of(self.leaver, HR_HEAD)
		frappe.delete_doc("Exit Request", draft.name)
		self.assertFalse(frappe.db.exists("Exit Request", draft.name))

	def test_nobody_clears_themselves(self):
		name = self.resigned(self.hr_person, HR_EXEC)
		self.approve(name, HR_HEAD)
		doc = frappe.get_doc("Exit Request", name)
		doc.set(
			"no_dues_items", [{"clearance_area": "HR", "clearance_owner": HR_EXEC, "status": "Pending", "blocking": 1}]
		)
		doc.save()
		row = doc.no_dues_items[0].name
		frappe.set_user(HR_EXEC)
		self.assertRaises(frappe.PermissionError, set_clearance, name, row, "Cleared")
		frappe.set_user(HR_HEAD)
		self.assertEqual(set_clearance(name, row, "Cleared"), "Cleared")

	def test_a_template_row_of_the_leaver_goes_to_their_manager(self):
		frappe.db.delete("Employee Separation Template")
		frappe.get_doc(
			{
				"doctype": "Employee Separation Template",
				"company": self.company,
				"default_no_dues_items": [
					{"clearance_area": "IT", "clearance_owner": LEAVER, "blocking": 1},
					{"clearance_area": "Finance", "clearance_owner": HR_HEAD, "blocking": 1},
				],
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		name = self.resigned()
		self.approve(name, HR_HEAD)
		owners = {r.clearance_area: r.clearance_owner for r in frappe.get_doc("Exit Request", name).no_dues_items}
		self.assertEqual(owners, {"IT": MANAGER, "Finance": HR_HEAD})

	def test_nobody_submits_their_own_settlement(self):
		doc = frappe.new_doc("Full and Final Statement")
		doc.employee = self.hr_person
		frappe.set_user(HR_EXEC)
		self.assertRaises(frappe.PermissionError, forbid_own_decision, doc)
		guards = frappe.get_doc_hooks()["Full and Final Statement"]["before_submit"]
		self.assertIn("indian_hrms_compliance.hr.request_approvers.forbid_own_decision", guards)
