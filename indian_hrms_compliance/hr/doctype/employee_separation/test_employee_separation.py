# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate


class TestEmployeeSeparation(FrappeTestCase):
	def test_a_new_one_points_to_the_exit_request(self):
		separation = frappe.new_doc("Employee Separation")
		separation.employee = frappe.db.get_value("Employee", {"status": "Active"})
		separation.boarding_begins_on = getdate()
		self.assertRaisesRegex(frappe.ValidationError, "Exit Request", separation.insert)
