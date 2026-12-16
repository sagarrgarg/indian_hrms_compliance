"""Test helpers that the test modules ported from Frappe HR v16 import.

Frappe HR v16 bases its tests on erpnext.tests.utils.ERPNextTestSuite, which ERPNext v15
does not have. This app runs on v15 and v16, so the ported tests use FrappeTestCase,
which both versions ship, and build their own data.
"""

import frappe
from frappe.tests.utils import FrappeTestCase, change_settings


TEST_BRANCH = "_Test Branch"


class HRMSTestSuite(FrappeTestCase):
	# Frappe HR's base class carries it; the ported modules call it from there
	change_settings = staticmethod(change_settings)

	@classmethod
	def setUpClass(cls):
		# Registered first, so it runs last: once the class is rolled back, the cache
		# would still hold the default and the setting written below.
		cls.addClassCleanup(frappe.clear_cache)
		super().setUpClass()
		give_new_employees_a_branch()
		# The salary structures these modules build come from Frappe HR and are not
		# laid out to the Indian wage code; the validator has tests of its own.
		frappe.db.set_single_value("HR Settings", "wage_code_enforcement", "OFF")


def give_new_employees_a_branch():
	"""This app asks every active employee for a Branch, and the employee builders of
	ERPNext and Frappe HR set none. A site default fills it in for them, as it does
	on a site that has one branch. Rolled back with the test class."""
	if not frappe.db.exists("Branch", TEST_BRANCH):
		frappe.get_doc({"doctype": "Branch", "branch": TEST_BRANCH}).insert()
	frappe.defaults.set_global_default("branch", TEST_BRANCH)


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
