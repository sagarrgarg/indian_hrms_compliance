# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Settings clean-up: one alerts role, and the defaults a site lost.

1. Six role fields, one per digest, become `hr_alerts_role`. The role most of them named is
   kept. All of them were "HR Manager" unless a site changed one.
2. The missing-attendance role was also that digest's off switch (blank meant no digest).
   It becomes the check `missing_attendance_notify_hr`.
3. Lost defaults. These fields were seeded while they were not yet part of the form, the next
   save of the form dropped their rows, and nothing seeded them again once they became part of
   it. Switches meant to be on have read as off ever since: no compliance digest, no access
   log, employees without a UAN in the ECR. Each is set to its default only when it is empty
   or zero and no recorded change of HR Settings ever gave it a value.
4. `retirement_age` is a number now. Text such as "58 years" becomes 58.
5. Rows of fields the form no longer has are removed: the six roles, and nine settings no
   code ever read (letter head and Form 16 signatory for exit letters, three POSH values, the
   disciplinary inquiry days, a DPDP breach role, a Form 24Q designation).
"""

import json
import re
from collections import Counter

import frappe
from frappe.model import default_fields, optional_fields
from frappe.utils import cint

from indian_hrms_compliance.utils.settings import ALERTS_ROLE, field_default, seed_missing_defaults

DOCTYPE = "HR Settings"

OLD_ROLE_FIELDS = (
	"task_overdue_recipients_role",
	"policy_overdue_recipients_role",
	"grievance_overdue_recipients_role",
	"compliance_calendar_digest_recipients_role",
	"org_integrity_escalation_role",
	"missing_attendance_digest_role",
)

LOST_DEFAULTS = (
	"dpdp_enable_access_logging",
	"dpdp_access_log_throttle_seconds",
	"dpdp_purge_max_per_run",
	"pf_ecr_exclude_employees_with_no_uan",
	"compliance_calendar_upcoming_days",
	"compliance_calendar_escalation_days_after_due",
	"send_compliance_calendar_daily_digest",
	"auto_link_filings_to_calendar",
	"standing_orders_threshold_workers",
	"works_committee_threshold_workers",
	"grc_threshold_workers",
	"safety_committee_threshold_workers",
	"posh_ic_threshold_workers",
	"enable_uan_aadhaar_validation",
	"enable_monthly_labour_code_compliance_check",
	"ot_lunch_break_minutes",
	"ot_weekly_threshold_hours",
)


def execute():
	if not frappe.db.exists("DocType", DOCTYPE):
		return
	frappe.reload_doc("hr", "doctype", "hr_settings")
	meta = frappe.get_meta(DOCTYPE)
	stored = frappe.db.get_singles_dict(DOCTYPE)  # as stored, rows of removed fields included

	merge_alert_roles(stored, meta)
	restored = restore_lost_defaults(stored, meta)
	retirement_age_as_number(stored)

	remove_rows_without_a_field(meta)
	seed_missing_defaults()
	frappe.clear_cache(doctype=DOCTYPE)
	if restored:
		print(f"  HR Settings: restored the default of {len(restored)} setting(s): {', '.join(restored)}")


def remove_rows_without_a_field(meta):
	"""Values of fields the form no longer has. Nothing can read them, and the next save of
	the form would drop them anyway."""
	keep = (
		{df.fieldname for df in meta.fields}
		| set(default_fields)
		| set(optional_fields)
		| {"doctype", "_comments"}
	)
	frappe.db.delete("Singles", {"doctype": DOCTYPE, "field": ("not in", sorted(keep))})


def merge_alert_roles(stored, meta):
	if meta.has_field("hr_alerts_role") and not stored.get("hr_alerts_role"):
		roles = [stored.get(f) for f in OLD_ROLE_FIELDS if stored.get(f)]
		roles = [role for role in roles if frappe.db.exists("Role", role)]
		role = Counter(roles).most_common(1)[0][0] if roles else ALERTS_ROLE
		if frappe.db.exists("Role", role):
			frappe.db.set_single_value(DOCTYPE, "hr_alerts_role", role, update_modified=False)
		if len(set(roles)) > 1:
			print(
				f"  HR Settings: HR alerts now all go to '{role}' (they were split over {sorted(set(roles))})"
			)

	if meta.has_field("missing_attendance_notify_hr") and "missing_attendance_notify_hr" not in stored:
		switched_off = "missing_attendance_digest_role" in stored and not stored.get(
			"missing_attendance_digest_role"
		)
		frappe.db.set_single_value(
			DOCTYPE, "missing_attendance_notify_hr", 0 if switched_off else 1, update_modified=False
		)


def restore_lost_defaults(stored, meta):
	chosen = fields_given_a_value()
	restored = []
	for fieldname in LOST_DEFAULTS:
		df = meta.get_field(fieldname)
		if not df or fieldname in chosen or not is_empty(stored.get(fieldname)):
			continue
		default = field_default(df)
		if is_empty(default):
			continue
		frappe.db.set_single_value(DOCTYPE, fieldname, default, update_modified=False)
		restored.append(fieldname)
	return restored


def fields_given_a_value():
	"""Fields any recorded change of HR Settings set to, or away from, a real value.

	A change from nothing to zero is not a choice: it is what saving the form records for a
	field that had no stored value.
	"""
	chosen = set()
	for data in frappe.get_all("Version", filters={"ref_doctype": DOCTYPE}, pluck="data"):
		try:
			changed = json.loads(data or "{}").get("changed") or []
		except ValueError:
			continue
		for row in changed:
			if len(row) >= 3 and not (is_empty(row[1]) and is_empty(row[2])):
				chosen.add(row[0])
	return chosen


def is_empty(value):
	if value in (None, ""):
		return True
	if isinstance(value, (int, float)):
		return value == 0
	return bool(re.fullmatch(r"0+(\.0+)?", str(value).strip()))


def retirement_age_as_number(stored):
	raw = stored.get("retirement_age")
	if raw in (None, ""):
		return
	digits = re.search(r"\d+", str(raw))
	age = cint(digits.group()) if digits else 0
	if str(raw).strip() != str(age):
		frappe.db.set_single_value(DOCTYPE, "retirement_age", age or None, update_modified=False)
