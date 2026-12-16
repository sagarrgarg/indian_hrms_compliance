# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Command Centre: how a figure is narrowed to a company and a branch, and what its link carries.

A figure and the list it opens share one set of filters, so these rules decide both.
"""

import unittest
from datetime import date, datetime
from unittest.mock import patch

import frappe

from indian_hrms_compliance.api import command_centre
from indian_hrms_compliance.api.command_centre import (
	NOBODY,
	TONE_ORDER,
	_plain,
	_where,
	_without_unused,
	list_route,
	names_route,
)


def scope(company_filter=None, branch=None, employees=None):
	return frappe._dict(company_filter=company_filter, branch=branch, employees=employees)


class TestNarrowing(unittest.TestCase):
	def test_nothing_chosen_leaves_the_filters_alone(self):
		self.assertEqual(_where(scope(), {"status": "Open"}), {"status": "Open"})

	def test_a_company_is_added_under_the_documents_own_field(self):
		self.assertEqual(
			_where(scope("Acme", employees=["E1"]), {"status": "Open"}), {"status": "Open", "company": "Acme"}
		)
		self.assertEqual(
			_where(scope("Acme", employees=["E1"]), {}, company="target_company", employee=None),
			{"target_company": "Acme"},
		)

	def test_a_user_limited_to_some_companies_gets_them_as_a_list(self):
		limited = scope(("in", ["Acme", "Beta"]), employees=["E1"])
		self.assertEqual(_where(limited, {}), {"company": ("in", ["Acme", "Beta"])})

	def test_a_branch_uses_the_branch_field_where_the_document_has_one(self):
		chosen = scope("Acme", branch="Delhi", employees=["E1", "E2"])
		self.assertEqual(
			_where(chosen, {}, employee=None, branch="branch"), {"company": "Acme", "branch": "Delhi"}
		)

	def test_a_branch_narrows_other_documents_to_its_employees(self):
		chosen = scope("Acme", branch="Delhi", employees=["E1", "E2"])
		self.assertEqual(_where(chosen, {}), {"company": "Acme", "employee": ("in", ["E1", "E2"])})
		self.assertEqual(
			_where(chosen, {}, employee="raised_by"), {"company": "Acme", "raised_by": ("in", ["E1", "E2"])}
		)

	def test_a_document_without_a_company_is_narrowed_to_the_employees_in_view(self):
		self.assertEqual(
			_where(scope("Acme", employees=["E1"]), {}, company=None), {"employee": ("in", ["E1"])}
		)
		# with nothing chosen there is nothing to narrow by
		self.assertEqual(_where(scope(), {}, company=None), {})

	def test_a_company_level_document_ignores_the_branch(self):
		chosen = scope("Acme", branch="Delhi", employees=["E1"])
		self.assertEqual(
			_where(chosen, {"filing_status": "Pending"}, employee=None),
			{"filing_status": "Pending", "company": "Acme"},
		)

	def test_an_empty_branch_matches_nobody(self):
		chosen = scope("Acme", branch="Nowhere", employees=NOBODY)
		self.assertEqual(_where(chosen, {})["employee"], ("in", NOBODY))


class TestLinks(unittest.TestCase):
	def test_filters_travel_as_plain_json(self):
		route = list_route(
			"Leave Application",
			{
				"docstatus": 0,
				"from_date": ("between", [date(2026, 12, 1), date(2026, 12, 31)]),
				"status": ("in", ("Open", "Approved")),
			},
		)
		self.assertEqual(
			route,
			{
				"type": "List",
				"doctype": "Leave Application",
				"filters": {
					"docstatus": 0,
					"from_date": ["between", ["2026-12-01", "2026-12-31"]],
					"status": ["in", ["Open", "Approved"]],
				},
			},
		)

	def test_a_set_worked_out_in_code_travels_as_names(self):
		self.assertEqual(
			names_route("Employee", {"E2", "E1"}),
			{"type": "Names", "doctype": "Employee", "names": ["E1", "E2"]},
		)

	def test_plain_keeps_numbers_and_text(self):
		self.assertEqual(_plain(("<", 2)), ["<", 2])
		self.assertEqual(_plain("Active"), "Active")

	def test_urgent_rows_come_first(self):
		tones = ["blue", "amber", "red", "amber"]
		self.assertEqual(
			sorted(tones, key=lambda tone: TONE_ORDER.get(tone, 3)), ["red", "amber", "amber", "blue"]
		)


class TestUnusedFeatures(unittest.TestCase):
	def tile(self, doctype, count, **more):
		return {
			"label": doctype,
			"value": count,
			"count": count,
			"route": list_route(doctype, {"status": "Open"}),
			**more,
		}

	def test_a_zero_on_a_feature_never_used_becomes_one_line(self):
		section = {
			"tiles": [
				self.tile("Job Applicant", 0),
				self.tile("Job Applicant", 0),
				self.tile("Employee", 0),
				self.tile("Job Offer", 3),
			]
		}
		# the answers a site would give: only Job Applicant holds no rows at all
		in_use = {"Job Applicant": False, "Employee": True, "Job Offer": True}
		out = _without_unused(section, in_use)
		self.assertEqual([t["label"] for t in out["tiles"]], ["Employee", "Job Offer"])
		self.assertEqual([u["label"] for u in out["unused"]], ["Job Applicant"])
		self.assertEqual(
			out["unused"][0]["route"], {"type": "List", "doctype": "Job Applicant", "filters": {}}
		)

	def test_a_figure_that_links_elsewhere_always_stays(self):
		section = {
			"tiles": [{"label": "Paid", "value": 0, "route": {"type": "Page", "page": "payroll-control"}}]
		}
		out = _without_unused(section, {})
		self.assertEqual(len(out["tiles"]), 1)
		self.assertEqual(out["unused"], [])


class TestChecksNotEnforced(unittest.TestCase):
	"""While the statutory checks on pay do not refuse a save, the waiting list says so:
	a level lowered to get one case through is otherwise forgotten."""

	LOWERED = datetime(2026, 12, 16, 13, 42, 5)

	def row(self, level, versions=None, let_through=22):
		actions, asked = [], {}
		read = frappe.get_all

		def get_all(doctype, *args, **how):
			if doctype != "Version":
				# what formatting a date reads on a cold cache
				return read(doctype, *args, **how)
			asked["versions"] = (doctype, how)
			return (
				[frappe._dict(creation=self.LOWERED, owner="hr@example.com")]
				if versions is None
				else versions
			)

		def count(doctype, filters):
			asked["count"] = (doctype, filters)
			return let_through

		with (
			patch.object(command_centre, "enforcement_level", lambda: level),
			patch.object(command_centre, "_count", count),
			patch.object(command_centre, "get_fullname", lambda user: "Asha Rao"),
			patch.object(frappe, "get_all", get_all),
		):
			command_centre._checks_not_enforced(actions)
		return actions, asked

	def test_hard_adds_nothing_and_reads_nothing(self):
		self.assertEqual(self.row("HARD"), ([], {}))

	def test_switched_off_is_urgent_and_counts_what_went_through(self):
		actions, asked = self.row("OFF")
		self.assertEqual(len(actions), 1)
		row = actions[0]
		self.assertEqual(row["label"], "Statutory checks on pay are switched off")
		self.assertEqual((row["tone"], row["count"]), ("red", 22))
		since = {"severity": "HARD", "creation": (">=", self.LOWERED)}
		self.assertEqual(asked["count"], ("Salary Structure Validation Log", since))
		self.assertEqual(row["route"], list_route("Salary Structure Validation Log", since))
		self.assertIn("Asha Rao", row["hint"])
		self.assertIn("HR Settings", row["hint"])

	def test_the_figure_opens_the_rows_it_counted(self):
		actions, _asked = self.row("OFF")
		self.assertEqual(
			actions[0]["route"]["filters"],
			{"severity": "HARD", "creation": [">=", "2026-12-16 13:42:05"]},
		)

	def test_only_warning_is_less_urgent(self):
		actions, _asked = self.row("WARN")
		self.assertEqual(actions[0]["label"], "Statutory checks on pay only warn")
		self.assertEqual(actions[0]["tone"], "amber")

	def test_the_row_stays_when_nothing_went_through_yet(self):
		actions, _asked = self.row("OFF", let_through=0)
		self.assertEqual([row["count"] for row in actions], [0])

	def test_who_lowered_it_is_the_last_recorded_change_of_the_setting(self):
		_actions, asked = self.row("OFF")
		doctype, how = asked["versions"]
		self.assertEqual(doctype, "Version")
		self.assertEqual(
			how["filters"],
			{
				"ref_doctype": "HR Settings",
				"docname": "HR Settings",
				"data": ("like", '%"wage_code_enforcement"%'),
			},
		)
		self.assertEqual((how["order_by"], how["limit"]), ("creation desc", 1))

	def test_the_row_is_on_the_waiting_list_of_the_page(self):
		with patch.object(command_centre, "enforcement_level", lambda: "OFF"):
			waiting = command_centre._actions(command_centre.get_scope())
		rows = [row for row in waiting if row["label"] == "Statutory checks on pay are switched off"]
		self.assertEqual(len(rows), 1)
		# urgent rows lead the list
		self.assertEqual(waiting[0]["tone"], "red")

	def test_a_change_nobody_recorded_counts_every_row(self):
		actions, asked = self.row("OFF", versions=[])
		self.assertEqual(asked["count"], ("Salary Structure Validation Log", {"severity": "HARD"}))
		self.assertNotIn("Asha Rao", actions[0]["hint"])
		self.assertIn("HR Settings", actions[0]["hint"])
