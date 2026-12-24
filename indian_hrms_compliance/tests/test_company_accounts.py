# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The accounts a company gets for HR (overrides/company.py)."""

from unittest.mock import patch

import frappe

from indian_hrms_compliance.overrides.company import set_default_hr_accounts
from indian_hrms_compliance.tests.test_hiring_flow import HiringFixtures


class TestAdvanceAccount(HiringFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("company_accounts")
		self.account = frappe.db.get_value(
			"Account", {"company": self.company, "root_type": "Asset", "is_group": 0}, order_by="creation"
		)
		frappe.db.set_value("Account", self.account, "account_type", "Payable")
		frappe.db.set_value("Company", self.company, "default_employee_advance_account", self.account)
		frappe.clear_document_cache("Company", self.company)

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="company_accounts")
		frappe.clear_document_cache("Company", self.company)

	def account_type(self, entries):
		exists = frappe.db.exists
		with patch.object(
			frappe.db, "exists", lambda dt, *a, **kw: entries if dt == "GL Entry" else exists(dt, *a, **kw)
		):
			set_default_hr_accounts(frappe.get_doc("Company", self.company))
		return frappe.db.get_value("Account", self.account, "account_type")

	def test_the_advance_account_of_the_standard_chart_takes_advances(self):
		self.assertEqual(self.account_type(entries=False), "Receivable")

	def test_an_account_with_entries_is_left_to_the_accountant(self):
		self.assertEqual(self.account_type(entries=True), "Payable")
