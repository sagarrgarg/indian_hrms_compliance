"""Test helpers that the test modules ported from Frappe HR v16 import.

Frappe HR v16 bases its tests on erpnext.tests.utils.ERPNextTestSuite, which ERPNext v15
does not have. This app runs on v15 and v16, so the ported tests use FrappeTestCase,
which both versions ship, and build their own data.
"""

import frappe
from frappe.tests.utils import FrappeTestCase


class HRMSTestSuite(FrappeTestCase):
	pass


def make_user(email: str, role: str = "HR Manager") -> str:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
			}
		).insert()
	frappe.get_doc("User", email).add_roles(role)
	return email


def make_company_restricted_user(email: str, company: str, role: str = "HR Manager") -> str:
	make_user(email, role)
	if not frappe.db.exists("User Permission", {"user": email, "allow": "Company", "for_value": company}):
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": email,
				"allow": "Company",
				"for_value": company,
				"apply_to_all_doctypes": 1,
			}
		).insert()
	return email
