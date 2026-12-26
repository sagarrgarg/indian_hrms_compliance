# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Settings: the one reader, the defaults stored at migrate, and the clean-up patch.

A Single stores one row per field. These tests work on those rows directly, because the
difference between "no row", "an empty row" and "a row holding 0" is the whole subject.
"""

import json
import unittest

import frappe

from indian_hrms_compliance.patches.v15_0 import migrate_hr_settings_alert_role_and_lost_defaults as patch
from indian_hrms_compliance.utils.settings import (
	field_default,
	hr_alerts_role,
	hr_setting,
	seed_missing_defaults,
)

HR = "HR Settings"


def row(fieldname, doctype=HR):
	"""The stored value, or "<no row>"."""
	values = frappe.db.sql(
		"select value from `tabSingles` where doctype = %s and field = %s", (doctype, fieldname)
	)
	return values[0][0] if values else "<no row>"


def drop(fieldname, doctype=HR):
	frappe.db.delete("Singles", {"doctype": doctype, "field": fieldname})
	frappe.db.value_cache.pop(doctype, None)


def store(fieldname, value, doctype=HR):
	frappe.db.set_single_value(doctype, fieldname, value, update_modified=False)


def record_change(fieldname, old, new):
	frappe.get_doc(
		{
			"doctype": "Version",
			"ref_doctype": HR,
			"docname": HR,
			"data": json.dumps({"changed": [[fieldname, old, new]]}),
		}
	).insert(ignore_permissions=True)


class SettingsCase(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.db.rollback()
		frappe.db.value_cache.pop(HR, None)
		frappe.db.value_cache.pop("Payroll Settings", None)


class TestReader(SettingsCase):
	def test_a_stored_value_wins(self):
		store("compliance_calendar_upcoming_days", 12)
		self.assertEqual(hr_setting("compliance_calendar_upcoming_days", 7), 12)

	def test_a_stored_zero_is_a_choice(self):
		store("send_compliance_calendar_daily_digest", 0)
		self.assertEqual(hr_setting("send_compliance_calendar_daily_digest", 1), 0)

	def test_an_empty_value_gives_the_callers_default_first(self):
		store("default_pt_state", None)
		self.assertEqual(hr_setting("default_pt_state", "Delhi"), "Delhi")
		self.assertIsNone(hr_setting("default_pt_state"))

	def test_an_empty_value_gives_the_forms_default(self):
		store("wage_code_enforcement", "")
		self.assertEqual(hr_setting("wage_code_enforcement"), "HARD")
		store("hr_alerts_role", None)
		self.assertEqual(hr_alerts_role(), "HR Manager")

	def test_a_field_the_site_does_not_have(self):
		self.assertEqual(hr_setting("no_such_setting", 5), 5)
		self.assertIsNone(hr_setting("no_such_setting"))

	def test_the_alerts_role_is_the_one_stored(self):
		store("hr_alerts_role", "HR User")
		self.assertEqual(hr_alerts_role(), "HR User")

	def test_a_default_comes_in_the_fields_own_type(self):
		meta = frappe.get_meta(HR)
		self.assertEqual(field_default(meta.get_field("send_compliance_calendar_daily_digest")), 1)
		self.assertEqual(field_default(meta.get_field("pf_eps_rate_pct")), 8.33)
		self.assertEqual(field_default(meta.get_field("wage_code_enforcement")), "HARD")
		self.assertIsNone(field_default(meta.get_field("default_pt_state")))

	def test_no_module_keeps_its_own_copy_of_the_defaults(self):
		"""Rates and ceilings come from the form definition, the one place they are written."""
		from indian_hrms_compliance.overrides.esi_generator import esi_settings
		from indian_hrms_compliance.overrides.pf_ecr_generator import pf_settings

		for fieldname in (
			"esi_wage_ceiling",
			"esi_employee_rate_pct",
			"pf_eps_rate_pct",
			"pf_admin_charges_min",
		):
			drop(fieldname)
		seed_missing_defaults()
		self.assertEqual(esi_settings()["esi_wage_ceiling"], 21000)
		self.assertEqual(esi_settings()["esi_employee_rate_pct"], 0.75)
		self.assertEqual(pf_settings()["pf_eps_rate_pct"], 8.33)
		self.assertEqual(pf_settings()["pf_admin_charges_min"], 500)


class TestSeeder(SettingsCase):
	def test_a_field_never_saved_gets_its_default(self):
		for fieldname in (
			"send_compliance_calendar_daily_digest",
			"ot_lunch_break_minutes",
			"hr_alerts_role",
		):
			drop(fieldname)
		self.assertEqual(frappe.db.get_single_value(HR, "send_compliance_calendar_daily_digest"), 0)
		seed_missing_defaults()
		self.assertEqual(row("send_compliance_calendar_daily_digest"), "1")
		self.assertEqual(row("ot_lunch_break_minutes"), "60")
		self.assertEqual(row("hr_alerts_role"), "HR Manager")
		self.assertEqual(frappe.db.get_single_value(HR, "send_compliance_calendar_daily_digest"), 1)

	def test_a_switch_turned_off_stays_off(self):
		store("send_compliance_calendar_daily_digest", 0)
		store("email_salary_slip_to_employee", 0, "Payroll Settings")
		seed_missing_defaults()
		self.assertEqual(row("send_compliance_calendar_daily_digest"), "0")
		self.assertEqual(row("email_salary_slip_to_employee", "Payroll Settings"), "0")

	def test_a_value_cleared_on_purpose_stays_empty(self):
		store("hr_alerts_role", None)
		seed_missing_defaults()
		self.assertIsNone(row("hr_alerts_role"))

	def test_saving_the_form_leaves_a_row_for_every_field(self):
		"""The rule the seeder stands on: after a save, no field is without a row."""
		doc = frappe.get_doc(HR)
		doc.flags.ignore_mandatory = True
		doc.save(ignore_permissions=True)
		stored = frappe.db.get_singles_dict(HR)
		missing = [
			df.fieldname
			for df in frappe.get_meta(HR).fields
			if df.fieldtype
			not in ("Section Break", "Column Break", "Tab Break", "HTML", "Button", "Table", "Table MultiSelect")
			and df.fieldname not in stored
		]
		self.assertEqual(missing, [])

	def test_payroll_settings_are_seeded_too(self):
		drop("daily_wages_fraction_for_half_day", "Payroll Settings")
		seed_missing_defaults()
		self.assertEqual(row("daily_wages_fraction_for_half_day", "Payroll Settings"), "0.5")

	def test_seeding_twice_changes_nothing(self):
		seed_missing_defaults()
		before = dict(frappe.db.get_singles_dict(HR))
		seed_missing_defaults()
		self.assertEqual(dict(frappe.db.get_singles_dict(HR)), before)


class TestCleanUpPatch(SettingsCase):
	def damaged(self):
		"""A site as production was found: switches that are on by default stored as 0."""
		for fieldname in patch.LOST_DEFAULTS:
			store(fieldname, 0)
		frappe.db.delete("Version", {"ref_doctype": HR})

	def test_lost_defaults_come_back(self):
		self.damaged()
		patch.execute()
		meta = frappe.get_meta(HR)
		for fieldname in patch.LOST_DEFAULTS:
			self.assertEqual(
				frappe.db.get_single_value(HR, fieldname), field_default(meta.get_field(fieldname)), fieldname
			)
		self.assertEqual(frappe.db.get_single_value(HR, "send_compliance_calendar_daily_digest"), 1)
		self.assertEqual(frappe.db.get_single_value(HR, "ot_lunch_break_minutes"), 60)

	def test_a_switch_somebody_turned_off_is_left_off(self):
		self.damaged()
		record_change("send_compliance_calendar_daily_digest", 1, 0)
		record_change("ot_lunch_break_minutes", "60", "0")
		patch.execute()
		self.assertEqual(frappe.db.get_single_value(HR, "send_compliance_calendar_daily_digest"), 0)
		self.assertEqual(frappe.db.get_single_value(HR, "ot_lunch_break_minutes"), 0)
		self.assertEqual(frappe.db.get_single_value(HR, "auto_link_filings_to_calendar"), 1)

	def test_saving_an_unseeded_field_is_not_a_choice(self):
		"""Saving the form records nothing -> 0 for a field that had no value."""
		self.damaged()
		record_change("grc_threshold_workers", None, 0)
		record_change("enable_uan_aadhaar_validation", "", "0")
		patch.execute()
		self.assertEqual(frappe.db.get_single_value(HR, "grc_threshold_workers"), 20)
		self.assertEqual(frappe.db.get_single_value(HR, "enable_uan_aadhaar_validation"), 1)

	def test_a_value_somebody_set_is_kept(self):
		self.damaged()
		store("compliance_calendar_upcoming_days", 14)
		store("ot_weekly_threshold_hours", 54)
		patch.execute()
		self.assertEqual(frappe.db.get_single_value(HR, "compliance_calendar_upcoming_days"), 14)
		self.assertEqual(frappe.db.get_single_value(HR, "ot_weekly_threshold_hours"), 54)

	def test_only_the_named_fields_are_touched(self):
		"""Birthday reminders are on by default too, but nothing says this site lost them."""
		self.damaged()
		store("send_birthday_reminders", 0)
		store("backdated_attendance_approval_months", 0)
		patch.execute()
		self.assertEqual(frappe.db.get_single_value(HR, "send_birthday_reminders"), 0)
		self.assertEqual(frappe.db.get_single_value(HR, "backdated_attendance_approval_months"), 0)

	def test_six_roles_become_one(self):
		drop("hr_alerts_role")
		for fieldname in patch.OLD_ROLE_FIELDS:
			store(fieldname, "HR User")
		store("org_integrity_escalation_role", "System Manager")
		patch.execute()
		self.assertEqual(hr_alerts_role(), "HR User")
		for fieldname in patch.OLD_ROLE_FIELDS:
			self.assertEqual(row(fieldname), "<no row>")

	def test_a_role_already_chosen_is_kept(self):
		store("hr_alerts_role", "System Manager")
		store("task_overdue_recipients_role", "HR User")
		patch.execute()
		self.assertEqual(hr_alerts_role(), "System Manager")

	def test_a_role_that_no_longer_exists_does_not_win(self):
		drop("hr_alerts_role")
		for fieldname in patch.OLD_ROLE_FIELDS:
			store(fieldname, "A Role Nobody Has")
		patch.execute()
		self.assertEqual(hr_alerts_role(), "HR Manager")

	def test_a_blank_digest_role_meant_no_digest(self):
		drop("missing_attendance_notify_hr")
		store("missing_attendance_digest_role", "")
		patch.execute()
		self.assertEqual(frappe.db.get_single_value(HR, "missing_attendance_notify_hr"), 0)

		drop("missing_attendance_notify_hr")
		store("missing_attendance_digest_role", "HR Manager")
		patch.execute()
		self.assertEqual(frappe.db.get_single_value(HR, "missing_attendance_notify_hr"), 1)

		drop("missing_attendance_notify_hr")  # a site that never had the old field
		patch.execute()
		self.assertEqual(frappe.db.get_single_value(HR, "missing_attendance_notify_hr"), 1)

	def test_retirement_age_becomes_a_number(self):
		for raw, expected in (("58 years", 58), ("60", 60), (" 58 ", 58), ("sixty", 0)):
			store("retirement_age", raw)
			patch.execute()
			self.assertEqual(frappe.db.get_single_value(HR, "retirement_age"), expected, raw)

	def test_values_of_removed_fields_go(self):
		store("posh_statutory_sla_days", 90)
		store("pf_wage_ceiling", 15000)
		patch.execute()
		self.assertEqual(row("posh_statutory_sla_days"), "<no row>")
		self.assertEqual(row("pf_wage_ceiling"), "<no row>")
		self.assertNotEqual(row("modified"), "<no row>")
		self.assertNotEqual(row("pf_eps_rate_pct"), "<no row>")

	def test_running_it_twice_changes_nothing(self):
		self.damaged()
		patch.execute()
		before = dict(frappe.db.get_singles_dict(HR))
		patch.execute()
		self.assertEqual(dict(frappe.db.get_singles_dict(HR)), before)


class TestWhoGetsTheDigests(SettingsCase):
	def test_every_hr_digest_reads_the_one_role(self):
		from indian_hrms_compliance.hr import missing_attendance
		from indian_hrms_compliance.hr.doctype.org_integrity_finding import org_integrity_finding
		from indian_hrms_compliance.overrides import compliance_calendar

		store("hr_alerts_role", "HR User")
		self.assertEqual(org_integrity_finding._escalation_role(), "HR User")
		holders = set(
			frappe.get_all("Has Role", filters={"role": "HR User", "parenttype": "User"}, pluck="parent")
		)
		self.assertTrue(set(compliance_calendar._hr_role_users(None)) <= holders)

		store("missing_attendance_notify_hr", 0)
		self.assertEqual(missing_attendance.get_settings().notify_hr, 0)
		store("missing_attendance_notify_hr", 1)
		self.assertEqual(missing_attendance.get_settings().notify_hr, 1)

	def test_no_code_reads_a_removed_field(self):
		"""Every HR Settings field named in a reader call exists in the form."""
		import re
		from pathlib import Path

		meta = frappe.get_meta(HR)
		app = Path(frappe.get_app_path("indian_hrms_compliance"))
		call = re.compile(
			r"""(?:_hr_setting|hr_setting|_setting)\(\s*["']([a-z0-9_]+)["']"""
			r"""|get_single_value\(\s*["']HR Settings["']\s*,\s*["']([a-z0-9_]+)["']"""
		)
		# Read only when a site has added it: the statutory ceiling can be raised there
		# before the app is.
		optional = {"gratuity_ceiling"}
		unknown = set()
		for path in app.rglob("*.py"):
			if "patches" in path.parts or path.name.startswith("test_"):
				continue
			for found in call.findall(path.read_text(errors="ignore")):
				fieldname = found[0] or found[1]
				if fieldname not in optional and not meta.get_field(fieldname):
					unknown.add(f"{path.relative_to(app)}: {fieldname}")
		self.assertEqual(sorted(unknown), [])
