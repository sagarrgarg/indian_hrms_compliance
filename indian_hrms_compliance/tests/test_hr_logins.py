# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR is not kept to their own Employee record (hr/hr_logins.py)."""

import frappe

from indian_hrms_compliance.hr import hr_logins
from indian_hrms_compliance.hr.employee_lock import approved_change
from indian_hrms_compliance.hr.virtual_employee import create_virtual_record
from indian_hrms_compliance.tests.test_work import WorkFixtures
from indian_hrms_compliance.tests.utils import HRMSTestSuite

LIMIT = "User Permission"
HEAD, CLERK = "zz.hr.head@example.com", "zz.clerk@example.com"


class TestHRLogins(WorkFixtures, HRMSTestSuite):
	def setUp(self):
		super().setUp()
		self.user(HEAD, ["Employee", "HR User", "HR Manager"])
		self.user(CLERK, ["Employee"])
		self.user("zz.free@example.com", ["Employee"])

	def record(self, user):
		return self.employee(f"ZZ {user[3:8]}", self.dept, self.title, self.manager, user, create_user_permission=1)

	def limits(self, user, allow):
		return sorted(frappe.get_all(LIMIT, filters={"user": user, "allow": allow}, pluck="for_value"))

	def sees(self, user, employee):
		frappe.clear_cache(user=user)
		listed = employee in frappe.get_list("Employee", pluck="name", limit=0, user=user)
		self.assertEqual(listed, bool(frappe.has_permission("Employee", "read", doc=employee, user=user)))
		return listed

	def test_hr_sees_the_others_of_the_company(self):
		head, clerk = self.record(HEAD), self.record(CLERK)
		self.assertEqual((self.limits(HEAD, "Employee"), self.limits(HEAD, "Company")), ([], [self.company]))
		self.assertTrue(self.sees(HEAD, self.anna) and self.sees(HEAD, head))
		# an employee stays with their own
		self.assertEqual(self.limits(CLERK, "Employee"), [clerk])
		self.assertFalse(self.sees(CLERK, self.anna))

	def test_a_virtual_record_takes_nothing_away(self):
		head, other = self.record(HEAD), self.other_company()
		virtual = create_virtual_record(head, other, self.title)
		self.assertEqual(self.limits(HEAD, "Employee"), [])
		self.assertEqual(self.limits(HEAD, "Company"), sorted([self.company, other]))
		self.assertTrue(self.sees(HEAD, self.anna) and self.sees(HEAD, virtual))

	def test_hr_of_all_companies_stays_so(self):
		head = self.record(HEAD)
		frappe.db.delete(LIMIT, {"user": HEAD})
		create_virtual_record(head, self.other_company(), self.title)
		self.assertEqual((self.limits(HEAD, "Company"), self.limits(HEAD, "Employee")), ([], []))
		self.assertTrue(self.sees(HEAD, self.anna))

	def test_who_becomes_hr_later(self):
		self.record(CLERK)
		self.assertFalse(self.sees(CLERK, self.anna))
		frappe.get_doc("User", CLERK).add_roles("HR User")
		self.assertEqual((self.limits(CLERK, "Employee"), self.limits(CLERK, "Company")), ([], [self.company]))
		self.assertTrue(self.sees(CLERK, self.anna))

	def test_the_patch_and_a_limit_somebody_chose(self):
		head = self.record(HEAD)
		self.record(CLERK)
		limit = {"doctype": LIMIT, "user": HEAD, "allow": "Employee", "apply_to_all_doctypes": 1}
		frappe.get_doc({**limit, "for_value": head}).insert()
		hr_logins.lift_all()
		self.assertEqual((self.limits(HEAD, "Employee"), len(self.limits(CLERK, "Employee"))), ([], 1))
		for employee in (head, self.bina):
			frappe.get_doc({**limit, "for_value": employee}).insert()
		hr_logins.lift_all()
		self.assertEqual(self.limits(HEAD, "Employee"), sorted([head, self.bina]))
		self.assertFalse(self.sees(HEAD, self.anna))

	def test_the_login_of_an_hr_record_can_change(self):
		head = frappe.get_doc("Employee", self.record(HEAD))
		head.user_id = CLERK
		with approved_change():
			head.save(ignore_permissions=True)
		self.assertEqual((self.limits(HEAD, "Employee"), self.limits(CLERK, "Employee")), ([], [head.name]))

	def test_the_login_of_an_hr_record_can_be_taken_off(self):
		head = frappe.get_doc("Employee", self.record(HEAD))
		head.user_id = None
		with approved_change():
			head.save(ignore_permissions=True)
		self.assertFalse(frappe.db.get_value("Employee", head.name, "user_id"))

	def test_all_records_of_a_person_or_none(self):
		limited, free = self.record(CLERK), self.employee(
			"ZZ Free", self.dept, self.title, self.manager, "zz.free@example.com", create_user_permission=0
		)
		one, two = (create_virtual_record(name, self.other_company(), self.title) for name in (limited, free))
		self.assertEqual(self.limits(CLERK, "Employee"), sorted([limited, one]))
		self.assertTrue(self.sees(CLERK, limited) and self.sees(CLERK, one))
		self.assertEqual(self.limits("zz.free@example.com", "Employee"), [])
		# as it was left on sites: a limit on the virtual record only
		frappe.db.delete(LIMIT, {"user": CLERK, "for_value": ("in", (limited, self.company))})
		self.assertFalse(self.sees(CLERK, limited))
		hr_logins.keep_all_together()
		self.assertTrue(self.sees(CLERK, limited))
		self.assertEqual(self.limits(CLERK, "Company"), sorted([self.company, self.other_company()]))
		self.assertFalse(self.sees(CLERK, self.anna))
