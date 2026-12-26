# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""DPDP Auto-Purge Scheduler — Phase 6D.

Weekly scheduler that reads Data Retention Rule and processes records
that have aged past their retention window.

CRITICAL SAFETY DESIGN
======================
- Hard cap of HR Settings.dpdp_purge_max_per_run records per execution
  (default 50). Exceeding this just logs a warning and processes the
  first 50 — the rest are deferred to next run.
- 'Delete' action is intentionally NEVER used by the seeded rules.
  Operators must MANUALLY change action_on_expiry to 'Delete' after
  validating the 'Anonymize' behaviour for at least one cycle.
- 'Anonymize' empties the fields: a text in their place would be taken for a
  mail address, a phone number or a bank account by whatever reads them.
- 'Archive' dumps the record to /private/files/dpdp_archive/<doctype>/
  <name>.json then deletes the row.
- A submitted record (a Salary Slip, a Proof Submission) is never deleted.
- Every action is logged in Data Access Log so the audit trail survives
  even after the source record is gone.
- Empty / missing anchor_field defaults to 'creation' (always exists).
"""

import json
import os

import frappe
from frappe.model import no_value_fields
from frappe.utils import add_years, get_files_path, getdate, today
from indian_hrms_compliance.utils.jobs import on_its_own
from indian_hrms_compliance.utils.settings import hr_setting


# Fields that are SAFE to anonymise — never touched unless explicitly
# named in a Data Retention Rule with Field-Level scope. For Record-Level
# 'Anonymize' actions, we use this conservative list per doctype.
ANONYMIZE_DEFAULT_FIELDS = {
	"Employee": [
		"personal_email",
		"emergency_phone_number",
		"current_address",
		"permanent_address",
		"bio",
		"pan_number",
		"bank_ac_no",
		"ifsc_code",
	],
	"Salary Slip": [],  # archive-only — no field-level anonymise
	"Form 16": [],
	"Data Access Log": [],  # delete-only
	"Employee Tax Exemption Proof Submission": [],
	"POSH Complaint": ["incident_description", "evidence"],
}


def _hr_setting(field, default=None):
	"""A setting that cannot be read must not stop the purge."""
	try:
		return hr_setting(field, default)
	except Exception:
		return default


def _max_per_run():
	val = _hr_setting("dpdp_purge_max_per_run", 50)
	try:
		return max(1, int(val))
	except Exception:
		return 50


def run_data_retention_purge():
	"""Weekly scheduler entrypoint."""
	rules = frappe.get_all(
		"Data Retention Rule",
		filters={"is_active": 1},
		fields=[
			"name",
			"doctype_name",
			"field_or_record",
			"field_name",
			"retention_period_years",
			"anchor_field",
			"action_on_expiry",
			"applicable_when_condition",
		],
	)
	if not rules:
		return

	cap = _max_per_run()
	processed_total = 0

	for rule in rules:
		try:
			n = _apply_rule(rule, remaining_cap=max(0, cap - processed_total))
			processed_total += n
			if processed_total >= cap:
				frappe.log_error(
					title="DPDP purge: cap reached",
					message=(
						f"Reached HR Settings.dpdp_purge_max_per_run ({cap}) — "
						"remaining rules deferred to next run."
					),
				)
				break
		except Exception:
			frappe.log_error(
				title=f"DPDP purge rule failed: {rule.name}",
				message=frappe.get_traceback(),
			)


def nothing(df):
	"""What an erased field holds: no value, or 0 in a number, which the table wants."""
	return 0 if df.fieldtype in ("Check", "Currency", "Float", "Int", "Percent") else None


def erase(doctype, name, fieldnames) -> list:
	"""Empty these fields of the record; returns those that held something."""
	fields = [frappe.get_meta(doctype).get_field(f) for f in fieldnames if _has_value(doctype, f)]
	held = fields and frappe.db.get_value(doctype, name, [df.fieldname for df in fields], as_dict=True)
	gone = [df for df in fields if held and held.get(df.fieldname)]
	if gone:
		frappe.db.set_value(
			doctype, name, {df.fieldname: nothing(df) for df in gone}, update_modified=False
		)
	return [df.fieldname for df in gone]


def _has_value(doctype, fieldname) -> bool:
	"""A field of the doctype that is a column of its table: not a child table or a heading."""
	df = fieldname and frappe.get_meta(doctype).get_field(fieldname)
	return bool(df) and df.fieldtype not in no_value_fields and not df.get("is_virtual")


def _fields_of(rule) -> list:
	"""The fields the rule empties; none for a rule that takes the record away."""
	if rule.field_or_record == "Field-Level":
		names = [rule.field_name]
	elif (rule.action_on_expiry or "Anonymize") == "Anonymize":
		names = ANONYMIZE_DEFAULT_FIELDS.get(rule.doctype_name, [])
	else:
		return []
	return [name for name in names if _has_value(rule.doctype_name, name)]


def _takes_away(rule) -> bool:
	return rule.field_or_record != "Field-Level" and rule.action_on_expiry in ("Archive", "Delete")


def _apply_rule(rule, remaining_cap):
	years = int(rule.retention_period_years or 0)
	if remaining_cap <= 0 or years <= 0 or not rule.doctype_name:
		return 0
	if not frappe.db.table_exists(rule.doctype_name):
		return 0
	anchor = rule.anchor_field or "creation"
	meta = frappe.get_meta(rule.doctype_name)
	if not (meta.get_field(anchor) or anchor in ("creation", "modified")):
		frappe.log_error(
			title=f"DPDP purge: missing anchor field {anchor} on {rule.doctype_name}",
			message=f"Rule {rule.name} skipped.",
		)
		return 0

	where = [f"`{anchor}` IS NOT NULL", f"`{anchor}` < %s"]
	fields = _fields_of(rule)
	if _takes_away(rule):
		where.append("docstatus != 1")  # a submitted record is not deleted
	elif fields:
		# done already: the same records would use the run up every week
		where.append("(" + " OR ".join(f"IFNULL(`{field}`, '') NOT IN ('', '0')" for field in fields) + ")")
	else:
		return 0
	if rule.applicable_when_condition:
		where.append("({})".format(rule.applicable_when_condition.replace("%", "%%")))
	rows = frappe.db.sql(
		f"""
		SELECT name FROM `tab{rule.doctype_name}`
		WHERE {" AND ".join(where)}
		ORDER BY `{anchor}`
		LIMIT {int(min(remaining_cap, _max_per_run()))}
		""",
		(add_years(getdate(today()), -years),),
		pluck=True,
	)

	processed = 0
	for name in rows:
		with on_its_own(f"DPDP purge of {rule.doctype_name} {name}") as record:
			_process_record(rule, name, fields)
		processed += not record.failed
	# also when nothing matched: it proves the rule ran
	frappe.db.set_value(
		"Data Retention Rule", rule.name, "last_purged_on", today(), update_modified=False
	)
	return processed


def _process_record(rule, name, fields):
	doctype = rule.doctype_name
	if doctype == "Employee":
		subject = name
	elif frappe.get_meta(doctype).has_field("employee"):
		subject = frappe.db.get_value(doctype, name, "employee")
	else:
		subject = None

	if _takes_away(rule):
		if rule.action_on_expiry == "Archive":
			_archive(doctype, name)
		else:
			_delete(doctype, name)
		done = "(record archived+deleted)" if rule.action_on_expiry == "Archive" else "(record deleted)"
	else:
		done = ", ".join(erase(doctype, name, fields))
	if doctype == "Data Access Log":
		return  # an entry for each entry taken away would keep the log as long as it was

	from indian_hrms_compliance.overrides.dpdp_access_logger import log_field_access

	log_field_access(
		subject_doctype=doctype,
		subject_record=name,
		subject_employee=subject,
		field_accessed=done[:140],
		access_type="Read",
		request_context=f"DPDP Retention Purge ({rule.action_on_expiry or 'Anonymize'}): {rule.name}",
	)


def _delete(doctype, name):
	# permanently: Frappe keeps a copy of whatever else is deleted, with all its data
	frappe.delete_doc(doctype, name, ignore_permissions=True, force=True, delete_permanently=True)


def _archive(doctype, name):
	folder = os.path.join(get_files_path(is_private=True), "dpdp_archive", doctype.replace(" ", "_"))
	os.makedirs(folder, exist_ok=True)
	path = os.path.join(folder, f"{name.replace('/', '-')}.json")
	payload = frappe.get_doc(doctype, name).as_dict()
	with open(path, "w") as f:
		json.dump(payload, f, default=str, indent=2)
	try:
		_delete(doctype, name)
	except Exception:
		os.remove(path)  # the record stays, so its copy goes
		raise
