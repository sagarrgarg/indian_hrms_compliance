# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The sync with a company's ERP, as far as one site can show it. The exchange itself is tested with two sites
in the app HRMS Client (two_sites/)."""

import json
from unittest.mock import patch

import frappe

from indian_hrms_compliance.erp_sync import claims, connections, messages, names, salary, wire
from indian_hrms_compliance.tests.utils import HRMSTestSuite

HRMS, ERP = "https://hrms.example.com", "https://erp.example.com"


class TestErpSync(HRMSTestSuite):
	def signed(self, body=b"{}"):
		private, public = wire.new_key_pair()
		return public, wire.sign_request(private, public, "/x", HRMS, ERP, body)

	def accepted(self, public, headers, path="/x", hrms=HRMS, erp=ERP, body=b"{}"):
		return wire.request_is_signed(
			public, path, hrms, erp, headers[wire.TIME], headers[wire.NONCE], body, headers[wire.SIGNATURE]
		)

	def test_a_signature_holds_for_one_request_only(self):
		public, headers = self.signed()
		self.assertTrue(self.accepted(public, headers))
		self.assertFalse(self.accepted(public, headers, path="/y"))
		self.assertFalse(self.accepted(public, headers, hrms="https://other.example.com"))
		self.assertFalse(self.accepted(public, headers, erp="https://other.example.com"))
		self.assertFalse(self.accepted(public, headers, body=b'{"a": 1}'))
		self.assertFalse(self.accepted(wire.new_key_pair()[1], headers))

	def test_a_reply_answers_one_request(self):
		private, public = wire.new_key_pair()
		reply = wire.sign_reply(private, "a" * 32, {"n": 1})
		self.assertEqual(wire.open_reply(public, "a" * 32, reply), {"n": 1})
		self.assertRaises(wire.WireError, wire.open_reply, public, "b" * 32, reply)
		reply["payload"] = json.dumps({"n": 2})
		self.assertRaises(wire.WireError, wire.open_reply, public, "a" * 32, reply)

	def test_an_address_is_https_and_nothing_more(self):
		self.assertEqual(wire.clean_url("HTTPS://ERP.example.com:443/"), ERP)
		for wrong in ("http://erp.example.com", "https://u:p@erp.example.com", "https://erp.example.com/app", "erp"):
			self.assertRaises(wire.WireError, wire.clean_url, wrong)

	def test_a_site_that_is_not_migrated_works_as_before(self):
		with patch.object(frappe.db, "table_exists", return_value=False), patch.object(
			messages, "send"
		) as send:
			connections.link_of.clear_cache() if hasattr(connections.link_of, "clear_cache") else None
			self.assertIsNone(connections.link_of("ZZ No Such Company"))
			salary.slip_changed(frappe._dict(payroll_entry="ZZ", company="ZZ"))
			messages.clear_old()
			send.assert_not_called()
		with patch.object(frappe.db, "has_column", return_value=False):
			self.assertFalse(claims.is_paid_in_erp("ZZ"))

	def test_only_the_abbreviation_is_left_out_of_a_name(self):
		self.assertEqual(names.short("Salary - ZZ", "ZZ"), "Salary")
		self.assertEqual(names.short("Salary - ZZ", "Z"), "Salary - ZZ")
		self.assertEqual(names.short("Salary - ZZ", None), "Salary - ZZ")

	def test_amounts_are_sent_to_the_paisa(self):
		self.assertEqual([salary.rupees(p) for p in (0, 5, 123456, -105)], ["0.00", "0.05", "1234.56", "-1.05"])

	def test_a_claim_of_a_company_without_a_link_is_left_alone(self):
		claim = frappe._dict(company="ZZ No Such Company", approval_status="Approved", docstatus=1)
		with patch.object(messages, "send") as send:
			for event in ("before_submit", "on_submit", "before_cancel", "on_cancel", "on_trash"):
				getattr(claims, event)(claim)
			send.assert_not_called()
		self.assertFalse(claim.paid_in_erp)
