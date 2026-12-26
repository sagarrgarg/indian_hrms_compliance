# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Settings > Approvals: which roles approve what (hr/approvers.py), and the approval of a
pay grant or an advance (hr/pay_approval.py)."""

import frappe
from frappe.utils import today

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import approvers, pay_approval
from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import allowed_actions, decide
from indian_hrms_compliance.overrides.employee_master import get_form_settings
from indian_hrms_compliance.payroll.doctype.additional_salary.additional_salary import (
	approve_additional_salary,
	reject_additional_salary,
	submit_for_approval,
)
from indian_hrms_compliance.tests.test_hiring_flow import (
	HR_EXEC,
	HR_HEAD,
	MANAGER,
	MD,
	HiringFixtures,
)

SETTINGS = "HR Settings"
SYSTEM = "approve.system@example.com"
NEW_ROLE = "ZZ Plant Head"
HEAD_OF_PLANT = "approve.plant@example.com"


class ApproverFixtures(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Role", NEW_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": NEW_ROLE}).insert()
		cls.user(SYSTEM, ["System Manager"])
		cls.user(HEAD_OF_PLANT, [NEW_ROLE])
		cls.hr_exec = cls.employee("ZZ Exec", cls.dept, cls.op, cls.manager, HR_EXEC)
		# HR looks after everybody
		frappe.db.delete("User Permission", {"user": HR_EXEC})

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("approvers")

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="approvers")
		frappe.cache.delete_key("roles")  # a role taken from somebody in a test is there again
		frappe.clear_document_cache(SETTINGS, SETTINGS)
		frappe.clear_cache(doctype="Job Requisition")

	def choose(self, approval, *roles):
		doc = frappe.get_doc(SETTINGS)
		doc.set(approval, [{"role": role} for role in roles])
		doc.flags.ignore_mandatory = True
		doc.save(ignore_permissions=True)
		return doc


class TestApproverRoles(ApproverFixtures):
	def test_hr_settings_is_for_a_system_manager_only(self):
		for user in (HR_HEAD, HR_EXEC, MD):
			for ptype in ("read", "write"):
				self.assertFalse(frappe.has_permission(SETTINGS, ptype, user=user), (user, ptype))
		self.assertTrue(frappe.has_permission(SETTINGS, "write", user=SYSTEM))

	def test_every_approval_is_filled_in(self):
		doc = frappe.get_doc(SETTINGS)
		for approval in approvers.DEFAULTS:
			with self.subTest(approval):
				field = doc.meta.get_field(approval)
				self.assertEqual((field.fieldtype, field.options), ("Table MultiSelect", "HR Approver Role"))
				self.assertTrue(doc.get(approval))
				self.assertEqual(tuple(r.role for r in doc.get(approval)), approvers.roles(approval))

	def test_an_emptied_list_goes_back_to_the_usual_roles(self):
		doc = self.choose(approvers.HIRING_FINAL)
		self.assertEqual([row.role for row in doc.get(approvers.HIRING_FINAL)], ["Hiring Approver"])
		self.assertEqual(approvers.roles(approvers.HIRING_FINAL), ("Hiring Approver",))
		frappe.db.delete("HR Approver Role", {"parentfield": approvers.PAY})
		frappe.clear_document_cache("HR Settings", "HR Settings")
		self.assertEqual(approvers.roles(approvers.PAY), ("HR Manager", "HR User"))

	def test_a_role_that_everybody_holds_is_refused(self):
		for role in ("Employee", "All", "Desk User"):
			if frappe.db.exists("Role", role):
				self.assertRaisesRegex(
					frappe.ValidationError, "held by everybody", self.choose, approvers.PAY, role
				)

	def test_a_role_that_everybody_holds_does_not_count_when_written_past_the_form(self):
		frappe.get_doc(
			{
				"doctype": "HR Approver Role",
				"parent": SETTINGS,
				"parenttype": SETTINGS,
				"parentfield": approvers.HR_EXIT,
				"role": "Employee",
			}
		).insert(ignore_permissions=True)
		self.assertNotIn("Employee", approvers.roles(approvers.HR_EXIT))

	def test_a_disabled_role_is_refused(self):
		frappe.db.set_value("Role", NEW_ROLE, "disabled", 1)
		self.assertRaisesRegex(frappe.ValidationError, "disabled", self.choose, approvers.PAY, NEW_ROLE)

	def test_the_same_role_twice_is_kept_once(self):
		self.choose(approvers.PAY, "HR Manager", "HR Manager")
		self.assertEqual(approvers.roles(approvers.PAY), ("HR Manager",))

	def test_another_role_approves_and_may_open_what_it_approves(self):
		doc = self.raised()
		self.choose(approvers.HIRING_FIRST, NEW_ROLE)
		self.assertTrue(frappe.has_permission("Job Requisition", doc=doc, user=HEAD_OF_PLANT))
		frappe.set_user(HR_HEAD)
		self.assertRaises(frappe.PermissionError, decide, doc.name, "approve")
		frappe.set_user(HEAD_OF_PLANT)
		self.assertIn("approve", allowed_actions(frappe.get_doc("Job Requisition", doc.name)))
		decide(doc.name, "approve")
		doc.reload()
		self.assertEqual((doc.status, doc.hr_approver), ("Waiting for MD", HEAD_OF_PLANT))

	def test_administrator_has_the_role_but_was_not_given_it(self):
		self.assertTrue(approvers.holds(approvers.EMPLOYEE_CHANGE, "Administrator"))
		self.assertFalse(approvers.was_given(approvers.EMPLOYEE_CHANGE, "Administrator"))
		self.assertNotIn("Administrator", approvers.holders(*approvers.DEFAULTS))

	def test_the_seed_does_not_touch_a_choice(self):
		self.choose(approvers.PAY, NEW_ROLE)
		approvers.seed()
		self.assertEqual(approvers.roles(approvers.PAY), (NEW_ROLE,))

	def test_the_seed_lets_its_roles_read_where_the_site_has_its_own_permissions(self):
		def may_read():
			return frappe.db.exists(
				"Custom DocPerm", {"parent": "Exit Request", "role": "Hiring Approver", "permlevel": 0, "read": 1}
			)

		frappe.db.delete("Custom DocPerm", {"parent": "Exit Request"})
		frappe.get_doc(
			{
				"doctype": "Custom DocPerm",
				"parent": "Exit Request",
				"parenttype": "DocType",
				"parentfield": "permissions",
				"role": "HR Manager",
				"read": 1,
				"write": 1,
			}
		).insert(ignore_permissions=True)
		self.assertFalse(may_read())
		frappe.db.delete("HR Approver Role", {"parentfield": approvers.HR_EXIT})
		frappe.clear_document_cache("HR Settings", "HR Settings")
		approvers.seed()
		self.assertEqual(approvers.roles(approvers.HR_EXIT), ("HR Manager", "Hiring Approver"))
		self.assertTrue(may_read())

	def test_the_old_attendance_role_moves_to_its_list(self):
		from indian_hrms_compliance.patches.v15_0.close_hr_settings_to_system_managers import (
			OLD_FIELD,
			execute,
		)

		frappe.db.delete("HR Approver Role", {"parentfield": approvers.OLD_ATTENDANCE})
		frappe.clear_document_cache("HR Settings", "HR Settings")
		frappe.db.sql(
			"insert into tabSingles (doctype, field, value) values (%s, %s, %s)",
			(SETTINGS, OLD_FIELD["field"], NEW_ROLE),
		)
		execute()
		self.assertEqual(approvers.roles(approvers.OLD_ATTENDANCE), (NEW_ROLE,))
		self.assertFalse(frappe.db.get_value("Singles", OLD_FIELD, "value", order_by=None))

	def test_the_employee_form_works_without_hr_settings(self):
		frappe.set_user(HR_HEAD)
		self.assertIsInstance(get_form_settings(), dict)


class TestPayApproval(ApproverFixtures):
	"""Grace days need no salary structure, so they stand for every grant here."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for email in ("pay.two@example.com",):
			cls.user(email, ["HR Manager"])

	def grant(self, employee=None, by=HR_EXEC, **fields):
		frappe.set_user(by)
		doc = frappe.get_doc(
			{
				"doctype": "Additional Salary",
				"employee": employee or self.sub,
				"company": self.company,
				"payroll_date": today(),
				"grace_days": 1,
				"currency": "INR",
				**fields,
			}
		)
		return doc.insert(ignore_permissions=True)

	def asked(self, **kwargs):
		doc = self.grant(**kwargs)
		submit_for_approval(doc.name)
		doc.reload()
		return doc

	def test_a_grant_starts_as_a_draft_however_it_is_made(self):
		doc = self.grant(approval_status="Approved", approved_by=HR_HEAD)
		self.assertEqual((doc.approval_status, doc.approved_by), ("Draft", None))
		self.assertRaisesRegex(frappe.ValidationError, "must be Approved", doc.submit)

	def test_the_approval_is_not_typed_in(self):
		doc = self.grant()
		doc.approval_status = "Approved"
		self.assertRaisesRegex(frappe.PermissionError, "not by editing", doc.save, ignore_permissions=True)

	def test_another_person_approves(self):
		doc = self.asked()
		self.assertEqual(doc.approval_status, pay_approval.WAITING)
		self.assertRaisesRegex(frappe.PermissionError, "You raised this", approve_additional_salary, doc.name)
		frappe.set_user(HR_HEAD)
		approve_additional_salary(doc.name)
		doc.reload()
		self.assertEqual((doc.docstatus, doc.approval_status, doc.approved_by), (1, "Approved", HR_HEAD))

	def test_a_system_manager_is_not_an_approver(self):
		doc = self.asked()
		frappe.set_user(SYSTEM)
		self.assertRaises(frappe.PermissionError, approve_additional_salary, doc.name)

	def test_nobody_approves_what_is_for_themselves(self):
		doc = self.asked(employee=self.hr_exec, by=HR_HEAD)
		# they hold the role, so their manager was named
		self.assertEqual(doc.approver, MANAGER)
		frappe.set_user(HR_EXEC)
		self.assertRaisesRegex(frappe.PermissionError, "for yourself", approve_additional_salary, doc.name)
		frappe.set_user("pay.two@example.com")
		self.assertRaises(frappe.PermissionError, approve_additional_salary, doc.name)
		frappe.set_user(MANAGER)
		approve_additional_salary(doc.name)
		self.assertEqual(frappe.db.get_value("Additional Salary", doc.name, "docstatus"), 1)

	def test_the_approver_does_not_change_what_was_asked(self):
		doc = self.asked()
		frappe.set_user(HR_HEAD)
		doc = frappe.get_doc("Additional Salary", doc.name)
		doc.grace_days = 5
		self.assertRaisesRegex(frappe.PermissionError, "waits for an approval", doc.save, ignore_permissions=True)
		reject_additional_salary(doc.name, "One day is enough")
		self.assertEqual(frappe.db.get_value("Additional Salary", doc.name, "approval_status"), "Rejected")

	def test_who_raised_it_is_not_rewritten(self):
		doc = self.asked(by="pay.two@example.com")
		frappe.set_user("pay.two@example.com")
		doc = frappe.get_doc("Additional Salary", doc.name)
		# what a PUT to the API does
		doc.update({"owner": HR_HEAD})
		self.assertRaises(frappe.CannotChangeConstantError, doc.save, ignore_permissions=True)
		self.assertRaisesRegex(frappe.PermissionError, "You raised this", approve_additional_salary, doc.name)

	def test_whoever_changes_it_and_sends_it_again_does_not_approve_it(self):
		doc = self.asked()
		frappe.set_user("pay.two@example.com")
		reject_additional_salary(doc.name, "Three days")
		doc = frappe.get_doc("Additional Salary", doc.name)
		doc.grace_days = 3
		doc.save(ignore_permissions=True)
		submit_for_approval(doc.name)
		self.assertRaisesRegex(frappe.PermissionError, "You sent this", approve_additional_salary, doc.name)
		listed = [r["name"] for r in api._pending_additional_salary_approvals("pay.two@example.com")]
		self.assertNotIn(doc.name, listed)
		self.assertIn(doc.name, [r["name"] for r in api._pending_additional_salary_approvals(HR_HEAD)])
		doc.reload()
		doc.sent_by = HR_EXEC
		self.assertRaises(frappe.PermissionError, doc.save, ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		approve_additional_salary(doc.name)
		self.assertEqual(frappe.db.get_value("Additional Salary", doc.name, "docstatus"), 1)

	def test_a_reference_typed_by_hand_approves_nothing(self):
		source = frappe.get_doc(
			{"doctype": "Leave Encashment", "name": "ZZ-ENC-1", "employee": self.sub, "docstatus": 1}
		)
		source.db_insert()
		doc = self.grant(ref_doctype="Leave Encashment", ref_docname=source.name)
		self.assertEqual(doc.approval_status, "Draft")
		# the document that works the amount out marks what it makes
		doc = frappe.copy_doc(doc)
		doc.flags.made_by_source = True
		self.assertEqual(doc.insert(ignore_permissions=True).approval_status, "Approved")

	def test_nobody_stops_what_is_for_themselves(self):
		doc = self.asked(employee=self.hr_exec, by=HR_HEAD)
		frappe.set_user(MANAGER)
		approve_additional_salary(doc.name)
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Additional Salary", doc.name)
		doc.disabled = 1
		self.assertRaisesRegex(frappe.PermissionError, "about yourself", doc.save, ignore_permissions=True)
		doc.reload()
		doc.flags.ignore_permissions = True
		self.assertRaisesRegex(frappe.PermissionError, "about yourself", doc.cancel)
		frappe.set_user(HR_HEAD)
		doc = frappe.get_doc("Additional Salary", doc.name)
		doc.flags.ignore_permissions = True
		doc.cancel()

	def test_the_roles_are_those_of_the_setting(self):
		self.choose(approvers.PAY, NEW_ROLE)
		doc = self.asked()
		frappe.set_user(HR_HEAD)
		self.assertRaises(frappe.PermissionError, approve_additional_salary, doc.name)
		frappe.set_user(HEAD_OF_PLANT)
		approve_additional_salary(doc.name)
		self.assertEqual(frappe.db.get_value("Additional Salary", doc.name, "approved_by"), HEAD_OF_PLANT)

	def test_an_advance_follows_the_same_rules(self):
		from indian_hrms_compliance.api import _validate_approver

		account = frappe.db.get_value("Company", self.company, "default_employee_advance_account")
		if account:
			frappe.db.set_value("Account", account, "account_type", "Receivable")
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc(
			{
				"doctype": "Employee Advance",
				"employee": self.sub,
				"company": self.company,
				"posting_date": today(),
				"purpose": "Medical",
				"advance_amount": 1000,
				"currency": "INR",
				"exchange_rate": 1,
				"approval_status": "Approved",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		self.assertEqual(doc.approval_status, pay_approval.WAITING)
		self.assertRaisesRegex(frappe.PermissionError, "You raised this", _validate_approver, doc)
		frappe.set_user(HR_HEAD)
		_validate_approver(doc)
		doc.advance_amount = 9000
		self.assertRaisesRegex(frappe.PermissionError, "waits for an approval", doc.save, ignore_permissions=True)
