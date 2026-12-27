# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who may be picked as the approver of leave, claims and shift requests, and that nobody
decides about themselves (hr/request_approvers.py)."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance import api
from indian_hrms_compliance.hr.doctype.department_approver.department_approver import get_approvers
from indian_hrms_compliance.hr.request_approvers import (
	KINDS,
	check_choice,
	choices,
	forbid_own_decision,
	self_approval_barred,
)
from indian_hrms_compliance.overrides.grievance_workflow import _resolve_workflow_recipients
from indian_hrms_compliance.tests.test_hiring_flow import (
	HR_EXEC,
	HR_HEAD,
	MANAGER,
	OTHER_MANAGER,
	HiringFixtures,
)

ASKER = "asker@example.com"
DEPT_APPROVER = "asker.dept@example.com"


class TestRequestApprovers(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for email in (ASKER, DEPT_APPROVER):
			cls.user(email, ["Employee"])
		frappe.get_doc("User", MANAGER).add_roles("Employee")
		cls.asker = cls.employee("ZZ Asker", cls.dept, cls.op, cls.manager, ASKER)
		cls.employee("ZZ Dept Approver", cls.other_dept, cls.op, None, DEPT_APPROVER)
		cls.hr_person = cls.employee("ZZ HR Person", cls.dept, cls.op, None, HR_EXEC)
		frappe.db.set_value(
			"HR Settings", "HR Settings", {"prevent_self_leave_approval": 1, "prevent_self_expense_approval": 1}
		)
		frappe.clear_document_cache("HR Settings", "HR Settings")

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("request_approvers")

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="request_approvers")
		frappe.clear_document_cache("HR Settings", "HR Settings")
		frappe.local.request_cache.clear()

	def names(self, doctype="Leave Application", employee=None):
		return [c.name for c in choices(doctype, employee or self.asker)]

	def department_approver(self, user, table="leave_approvers"):
		department = frappe.get_doc("Department", self.dept)
		department.append(table, {"approver": user})
		department.save(ignore_permissions=True)

	def request(self, doctype, approver, employee=None):
		doc = frappe.new_doc(doctype)
		doc.update({"employee": employee or self.asker, KINDS[doctype][0]: approver})
		return doc

	# ------------------------------------------------------------- the choices
	def test_the_approver_on_the_record_comes_first_then_the_department(self):
		self.department_approver(DEPT_APPROVER)
		frappe.db.set_value("Employee", self.asker, "leave_approver", self.outsider)
		self.assertEqual(self.names(), [OTHER_MANAGER, DEPT_APPROVER])

	def test_the_manager_when_nobody_is_set(self):
		for doctype in KINDS:
			with self.subTest(doctype):
				self.assertEqual(self.names(doctype), [MANAGER])

	def test_hr_when_there_is_no_manager_either(self):
		self.employee("ZZ Head of HR", self.other_dept, self.op, None, HR_HEAD)
		frappe.db.set_value("Employee", self.asker, "reports_to", None)
		self.assertIn(HR_HEAD, self.names())

	def test_the_person_who_asks_is_never_a_choice(self):
		frappe.db.set_value("Employee", self.asker, "leave_approver", self.asker)
		self.department_approver(ASKER)
		self.assertEqual(self.names(), [MANAGER])
		frappe.db.set_single_value("HR Settings", "prevent_self_leave_approval", 0)
		self.assertIn(ASKER, self.names())
		self.assertTrue(self_approval_barred("Shift Request"))

	def test_a_disabled_login_is_not_a_choice(self):
		self.department_approver(DEPT_APPROVER)
		frappe.db.set_value("User", DEPT_APPROVER, "enabled", 0)
		self.assertEqual(self.names(), [MANAGER])

	def test_the_same_choices_on_the_desk_and_in_the_app(self):
		self.department_approver(DEPT_APPROVER)
		args = {"employee": self.asker, "doctype": "Leave Application"}
		self.assertEqual([r[0] for r in get_approvers("User", "", "name", 0, 20, args)], self.names())
		self.assertEqual(get_approvers("User", "nobody like this", "name", 0, 20, args), [])
		frappe.set_user(ASKER)
		details = api.get_leave_approval_details(self.asker)
		self.assertEqual(details["leave_approver"], DEPT_APPROVER)
		self.assertEqual([a.name for a in details["department_approvers"]], [DEPT_APPROVER])

	def test_the_choices_of_somebody_else_are_not_shown(self):
		frappe.set_user(ASKER)
		for function in (
			api.get_leave_approval_details,
			api.get_expense_approval_details,
			api.get_shift_request_approvers,
		):
			with self.subTest(function.__name__):
				self.assertRaises(frappe.PermissionError, function, self.outsider)

	# --------------------------------------------------------------- the check
	def test_ones_own_choices_need_no_right_to_the_employee_list(self):
		"""Without them the app has nothing to offer in the field."""
		frappe.set_user(ASKER)
		with patch.object(frappe, "has_permission", side_effect=frappe.PermissionError):
			shown = api.get_leave_approval_details(self.asker)["department_approvers"]
			self.assertRaises(frappe.PermissionError, api.get_leave_approval_details, self.outsider)
		self.assertEqual([row.name for row in shown], [MANAGER])

	def test_an_employee_cannot_name_an_approver_of_their_own(self):
		frappe.set_user(ASKER)
		for doctype in KINDS:
			with self.subTest(doctype):
				self.assertRaisesRegex(
					frappe.ValidationError, "does not approve", check_choice, self.request(doctype, OTHER_MANAGER)
				)
				self.assertRaisesRegex(
					frappe.ValidationError, "their own request", check_choice, self.request(doctype, ASKER)
				)
				check_choice(self.request(doctype, MANAGER))

	def test_hr_may_name_somebody_else_but_not_the_person(self):
		frappe.set_user(HR_HEAD)
		check_choice(self.request("Expense Claim", OTHER_MANAGER))
		self.assertRaisesRegex(
			frappe.ValidationError, "their own request", check_choice, self.request("Expense Claim", ASKER)
		)

	def test_the_three_documents_check_it_when_saved(self):
		frappe.set_user(ASKER)
		leave = self.request("Leave Application", OTHER_MANAGER)
		leave.update({"from_date": today(), "to_date": today(), "leave_type": self.unpaid(), "company": self.company})
		self.assertRaisesRegex(frappe.ValidationError, "does not approve", leave.insert)
		claim = self.request("Expense Claim", OTHER_MANAGER)
		claim.company = self.company
		self.assertRaisesRegex(frappe.ValidationError, "does not approve", claim.run_method, "validate")
		shift = self.request("Shift Request", OTHER_MANAGER)
		self.assertRaisesRegex(frappe.ValidationError, "does not approve", shift.validate_approver)

	def test_a_shift_request_without_an_approver_takes_the_usual_one(self):
		shift = self.request("Shift Request", None)
		shift.validate_approver()
		self.assertEqual(shift.approver, MANAGER)

	@staticmethod
	def unpaid():
		name = "ZZ Unpaid Leave"
		if not frappe.db.exists("Leave Type", name):
			frappe.get_doc({"doctype": "Leave Type", "leave_type_name": name, "is_lwp": 1}).insert(
				ignore_permissions=True
			)
		return name

	# ------------------------------------------------------- nobody decides about themselves
	def test_nobody_submits_what_is_about_themselves(self):
		for doctype in ("Attendance Request", "Leave Encashment", "Employee Promotion", "Salary Structure Assignment"):
			with self.subTest(doctype):
				doc = frappe.new_doc(doctype)
				doc.employee = self.hr_person
				frappe.set_user(HR_EXEC)
				self.assertRaises(frappe.PermissionError, forbid_own_decision, doc)
				frappe.set_user(HR_HEAD)
				forbid_own_decision(doc)
				guards = frappe.get_doc_hooks().get(doctype, {}).get("before_submit", [])
				self.assertIn("indian_hrms_compliance.hr.request_approvers.forbid_own_decision", guards)

	def test_the_app_refuses_ones_own_request_and_does_not_list_it(self):
		doc = frappe.get_doc(
			{
				"doctype": "Attendance Request",
				"employee": self.hr_person,
				"company": self.company,
				"from_date": add_days(today(), -1),
				"to_date": add_days(today(), -1),
				"reason": "On Duty",
			}
		)
		doc.flags.ignore_validate = True
		doc.insert(ignore_permissions=True)
		frappe.set_user(HR_EXEC)
		self.assertRaisesRegex(frappe.PermissionError, "your own request", api._validate_approver, doc)
		self.assertNotIn(doc.name, [i["name"] for i in api.get_pending_approvals()])
		frappe.set_user(HR_HEAD)
		api._validate_approver(doc)
		self.assertIn(doc.name, [i["name"] for i in api.get_pending_approvals()])

	def test_whom_a_grievance_names_does_not_decide_it(self):
		if not frappe.db.exists("Grievance Type", "ZZ Named"):
			frappe.get_doc({"doctype": "Grievance Type", "__newname": "ZZ Named"}).insert()
		doc = frappe.get_doc(
			{
				"doctype": "Employee Grievance",
				"subject": "ZZ about HR",
				"raised_by": self.asker,
				"employee_responsible": self.hr_person,
				"date": today(),
				"status": "Open",
				"grievance_type": "ZZ Named",
				"description": "text",
				"grievance_against_party": "Company",
				"grievance_against": self.company,
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		# HR sees everybody's
		frappe.db.delete("User Permission", {"user": HR_EXEC})
		frappe.cache.hdel("user_permissions", HR_EXEC)
		frappe.set_user(HR_EXEC)
		self.assertRaises(frappe.PermissionError, api._validate_approver, doc)
		self.assertRaises(frappe.PermissionError, forbid_own_decision, doc)
		self.assertNotIn(doc.name, [r["name"] for r in api._pending_grievance_approvals(HR_EXEC)])
		self.assertIn(doc.name, [r["name"] for r in api._pending_grievance_approvals(HR_HEAD)])
		doc = frappe.get_doc("Employee Grievance", doc.name)
		doc.employee_responsible = None
		self.assertRaisesRegex(frappe.PermissionError, "names you", doc.save)
		self.assertRaisesRegex(frappe.PermissionError, "names you", frappe.delete_doc, doc.doctype, doc.name)
		# nor is it sent to them for review
		doc.reload()
		for state in ("Manager Review", "HR Review"):
			self.assertNotIn(HR_EXEC, _resolve_workflow_recipients(doc, state))
		doc.employee_responsible = frappe.db.get_value("Employee", {"user_id": MANAGER}, "name")
		to_whom = _resolve_workflow_recipients(doc, "Manager Review")
		self.assertNotIn(MANAGER, to_whom)
		self.assertIn(HR_HEAD, to_whom)
		frappe.set_user(HR_HEAD)
		api._validate_approver(doc)

	def test_ones_own_claim_is_refused_even_as_the_named_approver(self):
		claim = self.request("Expense Claim", ASKER)
		frappe.set_user(ASKER)
		self.assertRaises(frappe.PermissionError, api._validate_approver, claim)
		frappe.set_user("Administrator")
		frappe.db.set_single_value("HR Settings", "prevent_self_expense_approval", 0)
		frappe.set_user(ASKER)
		api._validate_approver(claim)

	def test_hr_of_one_company_does_not_decide_for_another(self):
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		if not other:
			self.skipTest("one company only")
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Company", "for_value": other}
		).insert(ignore_permissions=True)
		doc = frappe.new_doc("Attendance Request")
		doc.update({"employee": self.asker, "company": self.company})
		frappe.set_user(HR_HEAD)
		self.assertRaisesRegex(frappe.PermissionError, "do not look after", api._validate_approver, doc)
		people = api._attendance_employee_universe({"scope": "all"}, None)
		self.assertNotIn(self.company, {p.company for p in people})

	# ------------------------------------------------------------------ the patch
	def test_an_approver_keeps_the_requests_that_wait_for_them(self):
		from indian_hrms_compliance.patches.v15_0.send_own_requests_to_another_approver import execute

		claim = self.request("Expense Claim", OTHER_MANAGER)
		claim.company = self.company
		claim.flags.ignore_validate = claim.flags.ignore_mandatory = True
		claim.insert(ignore_permissions=True)
		frappe.db.delete("DocShare", {"share_name": claim.name})
		execute()
		shared = frappe.get_all("DocShare", {"share_name": claim.name}, ["user", "submit"])
		self.assertEqual([(s.user, s.submit) for s in shared], [(OTHER_MANAGER, 1)])
		self.assertEqual(frappe.db.get_value("Expense Claim", claim.name, "expense_approver"), OTHER_MANAGER)

	def test_waiting_requests_of_the_approver_themselves_move_on(self):
		from indian_hrms_compliance.patches.v15_0.send_own_requests_to_another_approver import execute

		claim = self.request("Expense Claim", ASKER)
		claim.company = self.company
		claim.flags.ignore_validate = claim.flags.ignore_mandatory = True
		claim.insert(ignore_permissions=True)
		execute()
		self.assertEqual(frappe.db.get_value("Expense Claim", claim.name, "expense_approver"), MANAGER)
