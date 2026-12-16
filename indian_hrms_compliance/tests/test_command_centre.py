# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Command Centre: how a figure is narrowed to a company and a branch, and what its link carries.

A figure and the list it opens share one set of filters, so these rules decide both.
"""

import unittest
from datetime import date

import frappe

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
