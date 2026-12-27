# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""An approver works in the employee's company, and approval never goes in a circle
(hr/approval_lines.py)."""

import frappe
from frappe.utils import today

from indian_hrms_compliance.hr.approval_lines import circles, stands_below
from indian_hrms_compliance.hr.doctype.hrms_task.hrms_task import resolve_instance_approver
from indian_hrms_compliance.hr.doctype.leave_application.leave_application import (
	get_leave_approver_and_mandatory,
	get_mandatory_approval,
)
from indian_hrms_compliance.hr.people import user_query
from indian_hrms_compliance.hr.request_approvers import KINDS, at_the_top, check_choice, choices
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD, HiringFixtures

PEOPLE = [f"line.{letter}@example.com" for letter in "abcd"]
SISTER = "ZZ Sister Lines"
CIRCLE = "in a circle"


class TestApprovalLines(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Company", SISTER):
			frappe.get_doc(
				{
					"doctype": "Company",
					"company_name": SISTER,
					"abbr": "ZZSL",
					"default_currency": "INR",
					"country": "India",
				}
			).insert(ignore_permissions=True)
		for email in [*PEOPLE, "line.x@example.com", "line.y@example.com"]:
			cls.user(email, ["Employee"])
		# d reports to c, c to b, b to a
		above = None
		cls.line = []
		for letter, email in zip("ABCD", PEOPLE, strict=True):
			above = cls.employee(f"ZZ Line {letter}", cls.other_dept, cls.op, above, email)
			cls.line.append(above)
		cls.a, cls.b, cls.c, cls.d = cls.line

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("approval_lines")
		for switch in ("prevent_self_leave_approval", "prevent_self_expense_approval"):
			frappe.db.set_single_value("HR Settings", switch, 1)

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="approval_lines")
		frappe.clear_document_cache("HR Settings", "HR Settings")
		frappe.local.request_cache.clear()

	def save(self, employee, **values):
		doc = frappe.get_doc("Employee", employee)
		doc.update(values)
		doc.run_method("validate")
		return doc

	def refused(self, employee, **values):
		self.assertRaisesRegex(frappe.ValidationError, CIRCLE, self.save, employee, **values)

	def set_department(self, **values):
		doc = frappe.get_doc("Department", self.other_dept)
		for field, value in values.items():
			if isinstance(value, list):
				doc.set(field, [{"approver": user} for user in value])
			else:
				doc.set(field, value)
		doc.save(ignore_permissions=True)

	def in_sister(self, email, name, **extra):
		"""The record of the same person in the other company."""
		doc = frappe.new_doc("Employee")
		doc.update(
			{
				"name": f"ZZSL-{name}",
				"first_name": name,
				"employee_name": name,
				"company": SISTER,
				"status": "Active",
				"user_id": email,
				"designation": self.lead,
				"is_virtual_employee": 1,
				**extra,
			}
		)
		doc.db_insert()
		return doc.name

	def offered(self, employee, doctype="Leave Application"):
		return [choice.name for choice in choices(doctype, employee)]

	# ------------------------------------------------------------------ circles are refused
	def test_two_people_do_not_decide_about_each_other(self):
		for _field, own, _table in KINDS.values():
			with self.subTest(own):
				self.refused(self.a, **{own: self.b})

	def test_nor_over_a_longer_chain(self):
		self.refused(self.a, leave_approver=self.d)
		self.refused(self.a, reports_to=self.d)
		self.refused(self.b, reports_to=self.d)

	def test_a_chain_of_sixty_is_followed_to_its_end(self):
		last = self.d
		for n in range(60):
			doc = frappe.new_doc("Employee")
			doc.update(
				{"name": f"ZZ-LONG-{n}", "employee_name": f"ZZ {n}", "company": self.company, "status": "Active", "reports_to": last}
			)
			doc.db_insert()
			last = doc.name
		self.refused(self.a, leave_approver=last)
		from indian_hrms_compliance.overrides.org_tree import _would_cycle

		self.assertTrue(_would_cycle(self.a, last))

	def test_the_message_names_the_people(self):
		self.assertRaisesRegex(
			frappe.ValidationError, "ZZ Line A → ZZ Line C → ZZ Line B → ZZ Line A", self.save, self.a, leave_approver=self.c
		)

	def test_an_approver_above_is_fine(self):
		self.save(self.d, leave_approver=self.a, expense_approver=self.b)

	def test_leave_one_way_and_claims_the_other_between_colleagues(self):
		one = self.employee("ZZ Colleague", self.dept, self.op, None, None)
		two = self.employee("ZZ Other Colleague", self.dept, self.op, None, None, leave_approver=one)
		self.save(one, expense_approver=two)
		self.refused(one, leave_approver=two)

	def test_a_department_head_who_reports_to_a_member(self):
		self.assertRaisesRegex(frappe.ValidationError, CIRCLE, self.set_department, department_head=self.b)
		self.set_department(department_head=self.a)

	def test_a_department_approver_decides_for_nobody_above_them(self):
		self.set_department(leave_approvers=[PEOPLE[2]])
		self.assertEqual(self.offered(self.d), [PEOPLE[2]])
		self.assertEqual(self.offered(self.c), [PEOPLE[1]])
		self.assertEqual(self.offered(self.b), [PEOPLE[0]])
		self.assertNotIn(PEOPLE[2], self.offered(self.a))

	def test_the_approver_on_the_record_goes_before_a_department(self):
		"""two colleagues: one named on the other's record, the other in the department's table"""
		one = self.employee("ZZ Colleague", self.dept, self.op, None, "line.x@example.com")
		two = self.employee("ZZ Other", self.other_dept, self.op, None, "line.y@example.com", leave_approver=one)
		department = frappe.get_doc("Department", self.dept)
		department.append("leave_approvers", {"approver": "line.y@example.com"})
		department.save(ignore_permissions=True)
		self.assertEqual(self.offered(two)[0], "line.x@example.com")
		self.assertNotIn("line.y@example.com", self.offered(one))

	def test_two_approvers_of_one_department(self):
		self.set_department(leave_approvers=[PEOPLE[0], PEOPLE[1]])
		self.assertEqual(self.offered(self.d), PEOPLE[:2])
		self.assertEqual(self.offered(self.b), PEOPLE[:1])
		self.assertNotIn(PEOPLE[1], self.offered(self.a))

	def test_another_change_of_a_record_with_an_old_circle_goes_through(self):
		frappe.db.set_value("Employee", self.a, "leave_approver", self.b)
		self.save(self.a, cell_number="9876543210")
		self.save(self.a, expense_approver=None, designation=self.lead)

	# -------------------------------------------------------- a circle from before the rule
	def test_an_old_circle_is_found_and_offers_nobody_from_below(self):
		self.assertFalse([c for c in circles(self.company) if "ZZ Line" in c[1]])
		frappe.db.set_value("Employee", self.a, "leave_approver", self.c)
		found = [c for c in circles(self.company) if "ZZ Line" in c[1]]
		self.assertEqual([kind for kind, _names, _employee in found], ["Leave Application"])
		self.assertNotIn(PEOPLE[2], self.offered(self.a))
		self.assertEqual(self.offered(self.b), PEOPLE[:1])
		self.assertEqual(self.offered(self.c), PEOPLE[1:2])

	def test_hr_names_nobody_from_below_either(self):
		frappe.set_user(HR_HEAD)
		doc = frappe.new_doc("Leave Application")
		doc.update({"employee": self.a, "leave_approver": PEOPLE[3]})
		self.assertRaisesRegex(frappe.ValidationError, CIRCLE, check_choice, doc)
		doc.update({"employee": self.d, "leave_approver": PEOPLE[0]})
		check_choice(doc)

	def test_whoever_approves_pay_at_the_top_is_not_decided_on_from_below(self):
		head = frappe.db.get_value("Employee", {"user_id": HR_HEAD, "company": self.company, "status": "Active"})
		if not head:
			head = self.employee("ZZ Head of HR", self.dept, self.op, None, HR_HEAD)
		frappe.db.set_value("Employee", head, {"reports_to": None, "leave_approver": None})
		frappe.db.set_value("Employee", self.a, "reports_to", None)
		self.assertIn(HR_HEAD, self.offered(self.a))
		self.assertEqual(self.offered(head), [])
		self.assertTrue(at_the_top("Leave Application", head))
		frappe.db.set_single_value("HR Settings", "leave_approver_mandatory_in_leave_application", 1)
		self.assertFalse(get_mandatory_approval("Leave Application", head))
		self.assertTrue(get_mandatory_approval("Leave Application", self.d))
		self.assertEqual(get_leave_approver_and_mandatory(head)["is_mandatory"], 0)
		leave = frappe.new_doc("Leave Application")
		leave.employee = head
		leave.validate_leave_approver()
		leave.employee = self.d
		self.assertRaises(frappe.ValidationError, leave.validate_leave_approver)

	# --------------------------------------------------------------- people of the company only
	def test_only_people_with_a_record_in_the_company(self):
		frappe.db.set_value("Employee", self.d, "leave_approver", self.in_sister("line.x@example.com", "ZZ X"))
		self.assertEqual(self.offered(self.d), PEOPLE[2:3])

	def test_a_person_of_several_companies_stands_by_the_record_of_each(self):
		theirs = self.in_sister(PEOPLE[3], "ZZ Line D")
		boss = self.in_sister(PEOPLE[1], "ZZ Line B", designation=self.op)
		frappe.db.set_value("Employee", theirs, "reports_to", boss)
		found = choices("Leave Application", theirs)
		self.assertEqual([(c.name, c.employee) for c in found], [(PEOPLE[1], boss)])
		self.assertEqual([c.employee for c in choices("Leave Application", self.d)], [self.c])
		# b decides for d there, and d may decide for b nowhere in that company
		doc = frappe.new_doc("Leave Application")
		doc.update({"employee": boss, "leave_approver": PEOPLE[3]})
		self.assertRaisesRegex(frappe.ValidationError, CIRCLE, check_choice, doc)

	def test_hr_cannot_name_somebody_of_another_company(self):
		self.in_sister("line.y@example.com", "ZZ Y")
		frappe.set_user(HR_HEAD)
		doc = frappe.new_doc("Expense Claim")
		doc.update({"employee": self.d, "expense_approver": "line.y@example.com"})
		self.assertRaisesRegex(frappe.ValidationError, "no active employee record", check_choice, doc)

	def test_nor_can_a_department(self):
		self.assertRaisesRegex(
			frappe.ValidationError, "no active employee record", self.set_department, leave_approvers=["line.y@example.com"]
		)

	def search(self, fieldname, **filters):
		rows = user_query("User", "ZZ", "name", 0, 500, filters, "HRMS Task", fieldname)
		return {row[0]: row[2] for row in rows}

	def test_the_picker_of_an_approver(self):
		self.in_sister("line.y@example.com", "ZZ Y")
		self.in_sister(PEOPLE[0], "ZZ Line A")
		frappe.get_doc(
			{"doctype": "User Permission", "user": PEOPLE[1], "allow": "Company", "for_value": SISTER}
		).insert(ignore_permissions=True)
		there = user_query("User", "", "name", 0, 500, {"company": SISTER}, "HRMS Task", "approver_user")
		self.assertEqual({row[0]: row[2] for row in there}, {"line.y@example.com": self.lead, PEOPLE[0]: self.lead})
		# let into the company without a record: responsible for something, but approves nothing
		others = user_query("User", "", "name", 0, 500, {"company": SISTER}, "HRMS Task", "task_owner")
		self.assertIn(PEOPLE[1], [row[0] for row in others])

	def test_the_picker_before_a_company_is_filled_in(self):
		self.in_sister("line.y@example.com", "ZZ Y")
		if not frappe.db.exists("Employee", {"user_id": HR_HEAD, "status": "Active"}):
			self.employee("ZZ Head of HR", self.dept, self.op, None, HR_HEAD)
		frappe.db.delete("User Permission", {"user": HR_HEAD})
		frappe.cache.hdel("user_permissions", HR_HEAD)
		frappe.set_user(HR_HEAD)
		offered = [row[0] for row in user_query("User", "", "name", 0, 500, {}, "HRMS Task", "approver_user")]
		self.assertIn(PEOPLE[0], offered)
		self.assertNotIn("line.y@example.com", offered)

	# ---------------------------------------------------------------------- work and probation
	def test_a_task_is_not_approved_from_below(self):
		self.assertTrue(stands_below(PEOPLE[3], PEOPLE[0], self.company))
		self.assertFalse(stands_below(PEOPLE[0], PEOPLE[3], self.company))
		task = frappe._dict(requires_approval=1, approver_resolution="Specific User", approver_user=PEOPLE[3])

		def approver(employee):
			emp = frappe.db.get_value("Employee", employee, ["company", "reports_to", "user_id"], as_dict=True)
			return resolve_instance_approver(task, emp)[0]

		self.assertEqual(approver(self.b), PEOPLE[0])
		self.assertIsNone(approver(self.a))
		task.approver_user = PEOPLE[0]
		self.assertEqual(approver(self.d), PEOPLE[0])

	def test_a_probation_review_is_not_written_from_below(self):
		doc = frappe.new_doc("Probation Review")
		doc.update({"employee": self.b, "review_date": today(), "reviewer": PEOPLE[3]})
		self.assertRaisesRegex(frappe.ValidationError, "reports to them", doc._validate_reviewer)
		doc.reviewer = PEOPLE[0]
		doc._validate_reviewer()
