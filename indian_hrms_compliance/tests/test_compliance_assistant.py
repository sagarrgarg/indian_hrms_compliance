# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Settings → Compliance Assistant: the AI analysis runs on a Frappe Flow model.

Contract:
  * The analysis is one model turn on a Flow Model through Frappe Flow's own model layer
    (flow_harness, as Flow's chat calls a model; no LiteLLM, which Frappe 16.68 removed), with the
    model's id, key and base URL, and the answer lands in HR Settings.ai_remarks with last_ran
    stamped.
  * With no enabled Flow Model it says what to set up.
  * A model failure or a timeout comes back as a clear message, not a traceback.
Flow's get_model is patched: nothing reaches an AI vendor. Everything is rolled back.
"""

import asyncio
import sys
from unittest.mock import patch

from flow_harness.events import AssistantMessage, TextContent, Usage
from flow_harness.model import ProviderError

import frappe
from frappe.tests.utils import FrappeTestCase

from indian_hrms_compliance.hr import compliance_assistant as ca

MODEL = "_T HR Analysis Model"


class _FakeModel:
	"""A Flow harness model: yields the scripted events, or raises the scripted error."""

	def __init__(self, events, delay=0):
		self.events, self.delay, self.requests = events, delay, []

	async def run(self, request):
		self.requests.append(request)
		if self.delay:
			await asyncio.sleep(self.delay)
		for event in self.events:
			if isinstance(event, Exception):
				raise event
			yield event


def _reply(text):
	return _FakeModel(
		[AssistantMessage(content=[TextContent(text=text)]), Usage(input_tokens=10, output_tokens=5)]
	)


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
		model = _reply("## Compliance Gaps\n- none")
		with (
			patch.object(ca, "_flow_model", return_value=MODEL),
			patch.dict(sys.modules, {"litellm": None}),  # Frappe 16.68 has no LiteLLM
			patch("flow_harness.model.get_model", return_value=model) as get_model,
			patch("frappe.db.commit"),
		):
			out = ca.run_ai_compliance_analysis()
		kw = get_model.call_args.kwargs
		self.assertEqual(
			(get_model.call_args.args[0], kw["api_key"], kw["api_base"]),
			("openai/gpt-4o-mini", "sk-test-model-key", "https://hr-analysis.test"),
		)
		self.assertNotIn("api", kw)  # a built-in provider's model has no custom API
		self.assertIn("Indian HR & labour-law compliance advisor", model.requests[0].messages[0].content)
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
		failing = _FakeModel(
			[
				ProviderError(
					kind="auth", retryable=False, status_code=401, provider="openai", detail="invalid key"
				)
			]
		)
		with (
			patch.object(ca, "_flow_model", return_value=MODEL),
			patch("flow_harness.model.get_model", return_value=failing),
		):
			with self.assertRaises(frappe.ValidationError) as ctx:
				ca._ask_flow_model("hello")
		self.assertIn("could not answer", str(ctx.exception))
		self.assertIn("invalid key", str(ctx.exception))

	def test_an_error_turn_is_a_clear_message(self):
		errored = _FakeModel([AssistantMessage(stop_reason="error", error_message="quota exceeded"), Usage()])
		with (
			patch.object(ca, "_flow_model", return_value=MODEL),
			patch("flow_harness.model.get_model", return_value=errored),
		):
			with self.assertRaises(frappe.ValidationError) as ctx:
				ca._ask_flow_model("hello")
		self.assertIn("quota exceeded", str(ctx.exception))

	def test_a_slow_model_times_out_with_a_clear_message(self):
		with (
			patch.object(ca, "_flow_model", return_value=MODEL),
			patch.object(ca, "TIMEOUT", 0.2),
			patch("flow_harness.model.get_model", return_value=_FakeModel([], delay=2)),
		):
			with self.assertRaises(frappe.ValidationError) as ctx:
				ca._ask_flow_model("hello")
		self.assertIn("could not answer", str(ctx.exception))
