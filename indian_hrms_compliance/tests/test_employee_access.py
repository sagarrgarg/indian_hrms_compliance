# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What an employee, a manager and HR see of other people's records (hr/employee_access.py)."""

from unittest.mock import patch

import frappe
from frappe.permissions import get_role_permissions
from frappe.utils import today

from indian_hrms_compliance.api import bounce_task, file_grievance, get_my_profile_details
from indian_hrms_compliance.hr import employee_access
from indian_hrms_compliance.hr.employee_records import OWN, TEAM
from indian_hrms_compliance.overrides.employee_master import get_timeline_data
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MANAGER, HiringFixtures

STAFF = "access.staff@example.com"
OUTSIDE = "access.outside@example.com"


class TestEmployeeAccess(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for email in (STAFF, OUTSIDE):
			cls.user(email, ["Employee"])
		frappe.get_doc("User", MANAGER).add_roles("Employee")
		cls.staff = cls.employee("ZZ Staff", cls.dept, cls.op, cls.manager, STAFF, create_user_permission=0)
		cls.outside = cls.employee("ZZ Outside", cls.other_dept, cls.op, None, OUTSIDE, create_user_permission=0)
		# the gap: logins that no User Permission limits
		frappe.db.delete("User Permission", {"user": ("in", (STAFF, OUTSIDE, MANAGER))})

	def setUp(self):
		super().setUp()
		frappe.clear_cache(doctype="Employee")
		frappe.db.savepoint("employee_access")
		self.forget()

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="employee_access")
		frappe.clear_cache(doctype="Employee")
		frappe.cache.hdel("user_permissions", STAFF)

	def forget(self):
		frappe.local.request_cache.clear()

	def as_user(self, user):
		frappe.set_user(user)
		self.forget()

	def attendance(self, employee, **values):
		return frappe.get_doc(
			{"doctype": "Attendance", "employee": employee, "attendance_date": today(), "status": "Present", **values}
		)

	def limit_to(self, user, company):
		frappe.db.delete("User Permission", {"user": user})
		frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Company", "for_value": company}
		).insert(ignore_permissions=True)

	def test_hr_of_another_company_does_not_write_about_people_here(self):
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		self.limit_to(HR_HEAD, other)
		self.as_user(HR_HEAD)
		# the company left out: Frappe has nothing to check it against
		self.assertRaisesRegex(frappe.PermissionError, "look after", self.attendance(self.staff).insert)
		frappe.set_user("Administrator")
		self.limit_to(HR_HEAD, self.company)
		self.as_user(HR_HEAD)
		doc = self.attendance(self.staff).insert()
		# nor is a record of one's own company moved to them
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.outside, "company", other)
		self.as_user(HR_HEAD)
		doc.employee = self.outside
		self.assertRaisesRegex(frappe.PermissionError, "look after", doc.save)

	def test_nor_asks_for_a_post_here(self):
		self.limit_to(HR_HEAD, frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name"))
		self.as_user(HR_HEAD)
		with self.assertRaisesRegex(frappe.PermissionError, "look after"):
			self.requisition(reports_to=self.manager, designation=self.op)

	def test_what_the_server_makes_itself_is_not_held_up(self):
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		self.limit_to(HR_HEAD, other)
		self.as_user(HR_HEAD)
		self.assertTrue(self.attendance(self.staff).insert(ignore_permissions=True).name)

	def grievance(self, employee, **extra):
		doc = frappe.get_doc(
			{
				"doctype": "Employee Grievance",
				"subject": "ZZ grievance",
				"raised_by": employee,
				"date": today(),
				"status": "Open",
				"grievance_type": self.grievance_type(),
				"description": "text",
				"grievance_against_party": "Company",
				"grievance_against": self.company,
				**extra,
			}
		)
		return doc.insert(ignore_permissions=True, ignore_mandatory=True)

	@staticmethod
	def grievance_type():
		name = "ZZ Access Type"
		if not frappe.db.exists("Grievance Type", name):
			frappe.get_doc({"doctype": "Grievance Type", "name": name, "__newname": name}).insert(
				ignore_permissions=True
			)
		return name

	def notice(self, to_user):
		return frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": to_user,
				"from_user": "Administrator",
				"message": "ZZ notice",
			}
		).insert(ignore_permissions=True)

	# --------------------------------------------------------------- the lists
	def test_every_record_named_here_has_its_field(self):
		for doctype, field in {**OWN, **TEAM}.items():
			with self.subTest(doctype):
				self.assertTrue(field == "name" or frappe.get_meta(doctype).has_field(field))

	def test_a_login_without_a_user_permission_sees_itself_only(self):
		self.as_user(STAFF)
		self.assertEqual(frappe.get_list("Employee", pluck="name"), [self.staff])
		self.assertTrue(frappe.has_permission("Employee", doc=self.staff))
		self.assertFalse(frappe.has_permission("Employee", doc=self.outside))
		self.assertFalse(frappe.has_permission("Employee", doc=self.manager))

	def test_a_manager_sees_the_team_and_nobody_else(self):
		self.as_user(MANAGER)
		self.assertEqual(
			set(frappe.get_list("Employee", pluck="name", limit=0)),
			{self.manager, self.sub, self.sub2, self.staff},
		)
		self.assertFalse(frappe.has_permission("Employee", doc=self.outside))

	def test_whom_a_user_permission_names_is_seen_too(self):
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": STAFF,
				"allow": "Employee",
				"for_value": self.outside,
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)
		self.as_user(STAFF)
		self.assertIn(self.outside, employee_access.seen("Attendance", STAFF))
		self.assertNotIn(self.outside, employee_access.seen("Salary Slip", STAFF))

	def test_the_payslip_of_a_team_member_is_not_for_the_manager(self):
		slip = frappe.new_doc("Salary Slip")
		slip.update({"employee": self.sub, "company": self.company})
		self.assertFalse(employee_access.has_permission(slip, "read", MANAGER))
		slip.employee = self.manager
		self.assertTrue(employee_access.has_permission(slip, "read", MANAGER))
		self.assertIn(self.manager, employee_access.query_conditions(MANAGER, "Salary Slip"))
		self.assertNotIn(f"'{self.sub}'", employee_access.query_conditions(MANAGER, "Salary Slip"))

	def test_hr_is_not_limited(self):
		for user in (HR_HEAD, HR_EXEC, "Administrator"):
			with self.subTest(user):
				self.forget()
				for doctype in ("Employee", "Salary Slip", "Attendance", "Employee Grievance"):
					self.assertEqual(employee_access.query_conditions(user, doctype), "")

	def test_accounts_see_the_claims_and_advances_they_pay(self):
		frappe.get_doc("User", OUTSIDE).add_roles("Accounts User")
		self.forget()
		for doctype in ("Expense Claim", "Employee Advance"):
			self.assertEqual(employee_access.query_conditions(OUTSIDE, doctype), "", doctype)
			self.assertNotEqual(employee_access.query_conditions(STAFF, doctype), "", doctype)
		self.assertNotEqual(employee_access.query_conditions(OUTSIDE, "Leave Application"), "")

	def test_a_person_without_an_employee_record_sees_nothing(self):
		self.user("access.none@example.com", [])
		for doctype in ("Employee", "Salary Slip", "Attendance"):
			self.assertEqual(employee_access.query_conditions("access.none@example.com", doctype), "1=0")

	# --------------------------------------------------------------- grievances
	def test_a_grievance_is_for_its_raiser_and_not_the_manager(self):
		doc = self.grievance(self.staff)
		self.as_user(MANAGER)
		self.assertFalse(frappe.has_permission("Employee Grievance", doc=doc))
		self.assertFalse(frappe.has_permission("Employee Grievance", "delete", doc=doc))
		self.assertEqual(frappe.get_list("Employee Grievance", {"name": doc.name}), [])
		self.as_user(STAFF)
		self.assertTrue(frappe.has_permission("Employee Grievance", doc=doc))

	def test_the_manager_a_grievance_is_sent_to_can_open_it(self):
		from indian_hrms_compliance.overrides.grievance_workflow import let_reviewer_open

		doc = self.grievance(self.staff)
		let_reviewer_open(doc.name, MANAGER)
		self.as_user(MANAGER)
		self.assertTrue(frappe.has_permission("Employee Grievance", "write", doc=doc))
		self.assertEqual(len(frappe.get_list("Employee Grievance", {"name": doc.name})), 1)

	def test_a_grievance_being_looked_into_is_not_deleted_by_its_raiser(self):
		doc = self.grievance(self.staff)
		frappe.db.set_value("Employee Grievance", doc.name, "status", "Investigated")
		self.as_user(STAFF)
		self.assertRaisesRegex(
			frappe.PermissionError,
			"stays on record",
			frappe.delete_doc,
			"Employee Grievance",
			doc.name,
			ignore_permissions=True,
		)

	# ------------------------------------------------------------ notifications
	def test_a_notification_is_for_the_person_it_was_sent_to(self):
		mine, theirs = self.notice(STAFF), self.notice(MANAGER)
		self.as_user(STAFF)
		seen = frappe.get_list("PWA Notification", pluck="name", limit=0)
		self.assertIn(mine.name, seen)
		self.assertNotIn(theirs.name, seen)
		for user in (STAFF, HR_HEAD):
			self.assertFalse(frappe.has_permission("PWA Notification", doc=theirs, user=user))

	# ----------------------------------------------------------- private fields
	def test_bank_and_identity_fields_are_a_level_up(self):
		meta = frappe.get_meta("Employee")
		for fieldname in employee_access.PRIVATE_FIELDS:
			field = meta.get_field(fieldname)
			if field:
				self.assertTrue(field.permlevel, fieldname)

	def test_a_manager_does_not_read_them_and_hr_does(self):
		frappe.db.set_value("Employee", self.sub, {"bank_ac_no": "000111222", "pan_number": "ABCDE1234F"})
		self.as_user(MANAGER)
		row = frappe.get_list("Employee", {"name": self.sub}, ["name", "department", "bank_ac_no"])[0]
		self.assertEqual(row.department, self.dept)
		self.assertIsNone(row.get("bank_ac_no"))
		doc = frappe.get_doc("Employee", self.sub)
		doc.apply_fieldlevel_read_permissions()
		self.assertFalse(doc.get("bank_ac_no") or doc.get("pan_number"))
		for user in (HR_HEAD, HR_EXEC):
			self.as_user(user)
			doc = frappe.get_doc("Employee", self.sub)
			doc.apply_fieldlevel_read_permissions()
			self.assertEqual((doc.bank_ac_no, doc.pan_number), ("000111222", "ABCDE1234F"))
			self.assertIn(1, doc.get_permlevel_access("write"))

	def test_the_patch_gives_the_level_to_roles_that_worked_with_the_record(self):
		from frappe.permissions import add_permission

		role = "ZZ Access Auditor"
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role}).insert()
		add_permission("Employee", role)
		employee_access.let_hr_see_private_fields()
		self.assertTrue(
			frappe.db.exists("Custom DocPerm", {"parent": "Employee", "role": role, "permlevel": 1, "read": 1})
		)
		self.assertFalse(
			frappe.db.exists("Custom DocPerm", {"parent": "Employee", "role": "Employee", "permlevel": 1})
		)
		self.assertTrue(get_role_permissions("Employee", HR_HEAD).get("read"))

	# ------------------------------------------------------- what Frappe fills in by itself
	def test_no_other_person_on_a_form_is_filled_in_as_oneself(self):
		"""Frappe puts the one Employee a login is limited to into every empty Employee link. On
		whose record it is, that is right; on any other link it names the wrong person."""
		whose = {"employee", "raised_by", "referrer", "complainant"}
		for doctype in frappe.get_all("DocType", {"istable": 0, "issingle": 0, "module": "HR"}, pluck="name"):
			meta = frappe.get_meta(doctype)
			if not any(p.role == "Employee" and p.create for p in meta.permissions):
				continue
			for field in meta.get("fields", {"fieldtype": "Link", "options": "Employee"}):
				if field.fieldname not in whose:
					self.assertTrue(field.ignore_user_permissions, f"{doctype}.{field.fieldname}")

	def test_a_grievance_does_not_blame_the_person_who_filed_it(self):
		frappe.get_doc(
			{"doctype": "User Permission", "user": STAFF, "allow": "Employee", "for_value": self.staff}
		).insert(ignore_permissions=True)
		self.as_user(STAFF)
		name = file_grievance("ZZ", frappe.db.get_value("Grievance Type", {}, "name"), "What happened")["name"]
		self.assertIsNone(frappe.db.get_value("Employee Grievance", name, "employee_responsible"))

	def test_the_clean_up_keeps_who_did_a_task_that_waits_for_approval(self):
		from indian_hrms_compliance.patches.v15_0.clear_people_named_by_mistake import execute

		for name, done_on in (("ZZ-OPEN", None), ("ZZ-DONE", today())):
			frappe.get_doc(
				{
					"doctype": "Goal",
					"name": name,
					"goal_name": name,
					"employee": self.staff,
					"status": "In Progress",
					"performed_by": self.outside,
					"submitted_at": done_on,
				}
			).db_insert()
		execute()
		self.assertIsNone(frappe.db.get_value("Goal", "ZZ-OPEN", "performed_by"))
		self.assertEqual(frappe.db.get_value("Goal", "ZZ-DONE", "performed_by"), self.outside)

	# ------------------------------------------------------------------ the app
	def test_a_person_reads_their_own_bank_account_in_the_app(self):
		"""The fields are a level up on the Employee; the Profile asks for one's own only."""
		frappe.db.set_value("Employee", self.staff, "bank_ac_no", "111122223333")
		self.as_user(STAFF)
		mine = get_my_profile_details()
		self.assertEqual((mine["name"], mine["bank_ac_no"]), (self.staff, "111122223333"))

	def test_a_finished_task_is_not_bounced_back(self):
		def goal(name, employee, **extra):
			frappe.get_doc(
				{"doctype": "Goal", "name": name, "goal_name": name, "employee": employee, **extra}
			).db_insert()

		goal("ZZ-PARENT", self.manager)
		goal("ZZ-TASK", self.staff, goal_type="Task Instance", accountable_parent="ZZ-PARENT")
		self.as_user(STAFF)
		with patch.object(frappe.db, "commit"):
			for status in ("Completed", "Closed"):
				frappe.db.set_value("Goal", "ZZ-TASK", "status", status)
				self.assertRaises(frappe.ValidationError, bounce_task, "ZZ-TASK", "Not mine")
			frappe.db.set_value("Goal", "ZZ-TASK", "status", "Pending")
			bounce_task("ZZ-TASK", "Not mine")
		self.assertEqual(frappe.db.get_value("Goal", "ZZ-TASK", "employee"), self.manager)

	def test_the_attendance_dates_on_the_form_are_not_for_everybody(self):
		self.as_user(OUTSIDE)
		self.assertRaises(frappe.PermissionError, get_timeline_data, "Employee", self.staff)
