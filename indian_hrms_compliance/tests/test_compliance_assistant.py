# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Settings → Compliance Assistant: the AI analysis runs on a Frappe Flow model.

Contract:
  * The analysis is one LiteLLM completion on a Flow Model (its model id, key and base URL),
    and the answer lands in HR Settings.ai_remarks with last_ran stamped.
  * With no enabled Flow Model it says what to set up.
  * A model failure comes back as a clear message, not a traceback.
LiteLLM is patched: nothing reaches an AI vendor. Everything is rolled back.
"""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from indian_hrms_compliance.hr import compliance_assistant as ca

MODEL = "_T HR Analysis Model"


def _reply(text):
	return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class TestComplianceAssistantAI(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		if not frappe.db.exists("DocType", "Flow Model"):
			self.skipTest("Frappe Flow is not on this site (Frappe < 16.65)")
		if not frappe.db.exists("Flow Provider", "openai"):
			frappe.get_doc(
				{
					"doctype": "Flow Provider",
					"provider": "openai",
					"api_key": "sk-test-not-a-real-key",
					"enabled": 1,
				}
			).insert(ignore_permissions=True)
		if not frappe.db.exists("Flow Model", MODEL):
			frappe.get_doc(
				{
					"doctype": "Flow Model",
					"title": MODEL,
					"model_id": "openai/gpt-4o-mini",
					"enabled": 1,
					"base_url": "https://hr-analysis.test",
					"api_key": "sk-test-model-key",
				}
			).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.db.rollback()

	def test_the_analysis_runs_on_a_flow_model_and_is_saved(self):
		with (
			patch.object(ca, "_flow_model", return_value=MODEL),
			patch("litellm.completion", return_value=_reply("## Compliance Gaps\n- none")) as completion,
			patch("frappe.db.commit"),
		):
			out = ca.run_ai_compliance_analysis()
		kw = completion.call_args.kwargs
		self.assertEqual(
			(kw["model"], kw["api_key"], kw["api_base"]),
			("openai/gpt-4o-mini", "sk-test-model-key", "https://hr-analysis.test"),
		)
		self.assertIn("Indian HR & labour-law compliance advisor", kw["messages"][0]["content"])
		self.assertEqual(
			frappe.db.get_single_value("HR Settings", "ai_remarks"), "## Compliance Gaps\n- none"
		)
		self.assertEqual(str(frappe.db.get_single_value("HR Settings", "last_ran")), str(out["last_ran"]))

	def test_with_no_enabled_model_it_says_what_to_set_up(self):
		frappe.db.sql("UPDATE `tabFlow Model` SET enabled = 0")
		with self.assertRaises(frappe.ValidationError) as ctx:
			ca._flow_model()
		self.assertIn("Flow Provider", str(ctx.exception))

	def test_an_enabled_chat_model_is_picked(self):
		frappe.db.sql("UPDATE `tabFlow Model` SET enabled = 0 WHERE name != %s", MODEL)
		self.assertEqual(ca._flow_model(), MODEL)

	def test_a_model_failure_is_a_clear_message(self):
		with (
			patch.object(ca, "_flow_model", return_value=MODEL),
			patch("litellm.completion", side_effect=RuntimeError("401 invalid key")),
		):
			with self.assertRaises(frappe.ValidationError) as ctx:
				ca._ask_flow_model("hello")
		self.assertIn("could not answer", str(ctx.exception))
		self.assertIn("401 invalid key", str(ctx.exception))
