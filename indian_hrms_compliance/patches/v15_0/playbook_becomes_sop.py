# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The Playbook becomes an HRMS Policy of the kind SOP: a published one changes only through
a new version, and whoever holds its KRA is asked to sign it.

Every playbook is carried over with its steps, copy and comments, and the jobs show it as
before. A playbook without a company, used in several, becomes one SOP in each. Nobody is
asked to sign what they already work by; the next version asks them."""

import frappe
from frappe.utils import cstr, getdate

SOP = "HRMS Policy"
LONGEST = 140  # characters of a name


def execute():
	if not frappe.db.table_exists("Playbook"):
		return
	for playbook in frappe.db.sql("SELECT * FROM `tabPlaybook` ORDER BY creation", as_dict=True):
		carry_over(playbook)
	# the tables stay in the database, as Frappe leaves them
	for doctype in ("Playbook", "Playbook Step"):
		frappe.delete_doc("DocType", doctype, ignore_missing=True, force=True)


def carry_over(playbook):
	jobs = frappe.db.sql(
		"SELECT name, kra, company FROM `tabHRMS Task` WHERE playbook = %s ORDER BY creation",
		playbook.name,
		as_dict=True,
	)
	company_of = {
		kra: frappe.db.get_value("KRA", kra, "company")
		for kra in {playbook.kra, *(job.kra for job in jobs)}
		if kra
	}
	companies = [playbook.company] if playbook.company else [job.company for job in jobs]
	companies = list(dict.fromkeys(filter(None, companies))) or [
		company_of.get(playbook.kra)
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.db.get_value("Company", {}, "name")
	]
	made = {}
	for company in filter(None, companies):
		kra = next(
			(
				kra
				for kra in (playbook.kra, *(job.kra for job in jobs))
				if kra and company_of.get(kra) == company
			),
			None,
		)
		made[company] = make_sop(playbook, company, kra)
	if not made:
		return
	first = next(iter(made.values()))
	for job in jobs:
		frappe.db.set_value(
			"HRMS Task", job.name, "playbook", made.get(job.company, first), update_modified=False
		)
	for doctype, kind, name in (
		("File", "attached_to_doctype", "attached_to_name"),
		("Comment", "reference_doctype", "reference_name"),
	):
		frappe.db.sql(
			f"UPDATE `tab{doctype}` SET {kind} = %s, {name} = %s WHERE {kind} = 'Playbook' AND {name} = %s",
			(SOP, first, playbook.name),
		)


def make_sop(playbook, company, kra) -> str:
	version = f"{playbook.version or 1}.0"
	title = " ".join(cstr(playbook.title or playbook.name).split())
	title = title[: LONGEST - len(f"{company}//{version}") - len(" (SOP)")]
	if frappe.db.exists(SOP, {"company": company, "policy_name": title, "kind": "Policy"}):
		title += " (SOP)"  # a policy has the name already
	name = f"{company}/{title}/{version}"
	if frappe.db.exists(SOP, name):
		return name

	published = playbook.status != "Draft"
	retired = playbook.status == "Retired"
	steps = frappe.db.sql(
		"SELECT step_text, is_control_point, expected_evidence FROM `tabPlaybook Step` WHERE parent = %s ORDER BY idx",
		playbook.name,
		as_dict=True,
	)
	doc = frappe.get_doc(
		{
			"doctype": SOP,
			"name": name,
			"owner": playbook.owner,
			"creation": playbook.creation,
			"modified": playbook.modified,
			"modified_by": playbook.modified_by,
			"docstatus": 1 if published else 0,
			"kind": "SOP",
			"policy_name": title,
			"company": company,
			"kra": kra,
			"version": version,
			"status": "Retired" if retired else "Active" if published else "Draft",
			"effective_date": getdate(playbook.creation) if published else None,
			"requires_acknowledgement": 0 if published else 1,
			"acknowledgement_due_days": 7,
			"policy_owner": playbook.dri and frappe.db.get_value("Employee", playbook.dri, "user_id"),
			"attachment": playbook.reference_attachment,
			"retired_on": getdate(playbook.modified) if retired else None,
			"retired_reason": "Retired before SOPs had versions." if retired else None,
			"steps": [{**step, "docstatus": 1 if published else 0} for step in steps],
		}
	)
	doc.db_insert()
	for step in doc.steps:
		step.parent = name
		step.db_insert()
	return name
