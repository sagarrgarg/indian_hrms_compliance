# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Saving an employee (overrides/employee_master.py): what ERPNext does on every save, without
emptying the memory of the whole site and without saving a login that has not changed."""

import inspect
import re

import frappe

from erpnext.setup.doctype.employee.employee import Employee

from indian_hrms_compliance.hr.employee_lock import approved_change
from indian_hrms_compliance.tests.test_hiring_flow import HiringFixtures

LOGIN = "save.anna@example.com"


class TestEmployeeSave(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(LOGIN, ["Employee"])
		cls.boss = cls.employee("ZZ Save Boss", cls.dept, cls.op)
		cls.anna = cls.employee("ZZ Save Anna", cls.dept, cls.op, cls.boss, LOGIN)

	def save(self, **values):
		doc = frappe.get_doc("Employee", self.anna)
		doc.update(values)
		with approved_change():
			doc.save(ignore_permissions=True)
		return doc

	def test_erpnext_has_no_step_that_is_missing_here(self):
		"""When this fails, ERPNext does something new after a save: add it to EmployeeMaster."""
		done = set(re.findall(r"^\s+(?:self|frappe)\.(\w+)\(", inspect.getsource(Employee.on_update), re.M))
		self.assertLessEqual(
			done,
			{
				"update_nsm_model",
				"clear_cache",
				"update_user",
				"update_user_permissions",
				"update_user_status",
				"reset_employee_emails_cache",
			},
		)

	def test_the_memory_of_the_site_survives(self):
		frappe.cache.set_value("zz_employee_save", "kept")
		self.addCleanup(frappe.cache.delete_value, "zz_employee_save")
		self.save(bio="ZZ")
		self.assertEqual(frappe.cache.get_value("zz_employee_save"), "kept")

	def test_a_new_manager_is_known_at_once(self):
		def cached():
			return frappe.cache.hget("user_permissions", LOGIN)

		frappe.cache.hset("user_permissions", LOGIN, {"zz": 1})
		self.save(bio="ZZ again")
		self.assertEqual(cached(), {"zz": 1})
		self.save(reports_to=None)
		self.assertIsNone(cached())

	def test_the_login_is_saved_only_when_it_is_behind(self):
		def modified():
			return frappe.db.get_value("User", LOGIN, "modified")

		self.save(bio="ZZ one")
		before = modified()
		self.save(bio="ZZ two")
		self.assertEqual(modified(), before)
		self.save(date_of_birth="1991-06-09")
		self.assertEqual(str(frappe.db.get_value("User", LOGIN, "birth_date")), "1991-06-09")
		# the role was taken away by hand: it comes back
		frappe.db.delete("Has Role", {"parent": LOGIN, "role": "Employee"})
		self.save(bio="ZZ three")
		self.assertTrue(frappe.db.exists("Has Role", {"parent": LOGIN, "role": "Employee"}))
