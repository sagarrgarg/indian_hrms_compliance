# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.utils import add_days, now_datetime, today

from erpnext.setup.doctype.employee.test_employee import make_employee

from indian_hrms_compliance.tests.utils import HRMSTestSuite


class TestFullandFinalStatement(HRMSTestSuite):
	def setUp(self):
		# one leaver per test: what a test hands out stays with its own employee
		self.employee = make_employee(
			f"{self._testMethodName[:40]}@fnf.example.com",
			company="_Test Company",
			relieving_date=add_days(today(), 30),
		)
		self.movement = create_asset_movement(self.employee)
		self.fnf = create_full_and_final_statement(self.employee)

	def test_a_new_statement_lists_the_asset_held_and_no_blank_lines(self):
		# what is owed either way is listed when it exists: nothing here
		self.assertEqual([row.component for row in self.fnf.payables], [])
		self.assertEqual([row.component for row in self.fnf.receivables], [])
		self.assertEqual([asset.reference for asset in self.fnf.assets_allocated], [self.movement])

	def recover(self):
		"""The asset is not coming back, and 50,000 more is taken for a shortage."""
		self.fnf.append("receivables", {"component": "Shortage", "amount": 50000, "account": "Debtors - _TC"})
		self.fnf.assets_allocated[0].action = "Recover Cost"
		self.fnf.assets_allocated[0].account = "_Test Fixed Asset - _TC"
		self.fnf.save()

	def test_asset_cost(self):
		self.recover()

		self.assertEqual(self.fnf.assets_allocated[0].actual_cost, 100000.0)
		self.assertEqual(self.fnf.assets_allocated[0].cost, 100000.0)
		self.assertEqual(self.fnf.total_asset_recovery_cost, 100000.0)
		self.assertEqual(self.fnf.total_receivable_amount, 150000.0)
		self.assertEqual(self.fnf.net_payable(), -150000.0)

	def test_journal_entry(self):
		self.recover()

		jv = self.fnf.create_journal_entry()

		self.assertEqual(jv.accounts[0].credit_in_account_currency, 50000.0)
		self.assertEqual(jv.accounts[1].credit_in_account_currency, 100000.0)
		# the shortage is on a receivable account and names the employee; the asset's
		# cost is on an account that takes no party
		self.assertEqual((jv.accounts[0].party_type, jv.accounts[0].party), ("Employee", self.employee))
		self.assertFalse(jv.accounts[1].party_type or jv.accounts[1].party)

		# the employee owes the balance: it comes in through the bank
		debit_entry = jv.accounts[-1]
		self.assertEqual(debit_entry.debit_in_account_currency, 150000.0)
		self.assertEqual(debit_entry.reference_type, "Full and Final Statement")
		self.assertEqual(debit_entry.reference_name, self.fnf.name)
		self.assertEqual(jv.get("full_and_final_statement"), self.fnf.name)

	def test_an_asset_not_returned_stops_the_submission(self):
		for row in [*self.fnf.payables, *self.fnf.receivables]:
			row.status = "Settled"
		self.fnf.save()
		with self.assertRaises(frappe.ValidationError) as refused:
			self.fnf.submit()
		self.assertIn("returned before submission", str(refused.exception))

	def test_the_recovered_cost_is_settled_with_the_statement(self):
		self.recover()
		for row in self.fnf.receivables:
			row.status = "Settled"
		self.fnf.save()
		self.fnf.submit()
		self.assertEqual(self.fnf.status, "Unpaid")

		jv = self.fnf.create_journal_entry()
		jv.accounts[-1].account = "_Test Bank - _TC"
		jv.cheque_no = "FNF-ASSET-001"
		jv.cheque_date = today()
		jv.insert()
		jv.submit()

		self.fnf.reload()
		self.assertEqual(self.fnf.status, "Paid")

	def test_journal_entry_party_for_receivable_and_payable_accounts(self):
		self.fnf.append("payables", {"component": "Salary", "account": "Creditors - _TC", "amount": 1000})
		self.fnf.append("receivables", {"component": "Recovery", "account": "Debtors - _TC", "amount": 500})

		jv = self.fnf.create_journal_entry()

		self.assertEqual((jv.accounts[0].party_type, jv.accounts[0].party), ("Employee", self.employee))
		self.assertEqual((jv.accounts[1].party_type, jv.accounts[1].party), ("Employee", self.employee))


def create_full_and_final_statement(employee):
	fnf = frappe.new_doc("Full and Final Statement")
	fnf.employee = employee
	fnf.transaction_date = today()
	fnf.save()
	return fnf


def create_asset_movement(employee):
	asset_name = create_asset()
	movement = frappe.new_doc("Asset Movement")
	movement.company = "_Test Company"
	movement.purpose = "Issue"
	movement.transaction_date = now_datetime()

	movement.append("assets", {"asset": asset_name, "to_employee": employee})

	movement.save()
	movement.submit()
	return movement.name


def create_asset():
	"""An asset the company already owns, worth 100,000. It is not bought through a
	purchase receipt: that needs ERPNext's own test items, which a site with India
	Compliance refuses for want of GST details."""
	from erpnext.assets.doctype.asset.test_asset import create_asset as make_asset
	from erpnext.assets.doctype.asset.test_asset import create_asset_category

	if not frappe.db.exists("Location", "Test Location"):
		frappe.get_doc({"doctype": "Location", "location_name": "Test Location"}).insert()
	if not frappe.db.exists("Asset Category", "Computers"):
		create_asset_category()
	if not frappe.db.exists("Item", "Macbook Pro"):
		item = {
			"doctype": "Item",
			"item_code": "Macbook Pro",
			"item_name": "Macbook Pro",
			"asset_category": "Computers",
			"item_group": "All Item Groups",
			"stock_uom": "Nos",
			"is_stock_item": 0,
			"is_fixed_asset": 1,
			"auto_create_assets": 1,
			"asset_naming_series": frappe.get_meta("Asset")
			.get_field("naming_series")
			.options.splitlines()[0],
		}
		if frappe.get_meta("Item").has_field("gst_hsn_code"):
			item["gst_hsn_code"] = frappe.db.get_value("GST HSN Code", {}, "name")
		frappe.get_doc(item).insert()

	asset = make_asset(submit=1, available_for_use_date=today(), purchase_date=today())
	return asset.name
