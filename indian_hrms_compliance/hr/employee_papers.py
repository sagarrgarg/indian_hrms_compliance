# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The papers of an employee: a field for each on the Documents tab, and the table below them.

The table (Employee.documents) is the record. A field shows the latest verified copy of its
kind, wherever it came from: the joining form, an upload in the app that HR verified, or HR
putting a file in the field, which files it in the table as verified. An older copy stays in
the table.

HR files a paper without a change request, because it proves what is on the record and changes
none of it. Nobody files their own, and a copy that was given is replaced, not taken off.
"""

import frappe
from frappe import _
from frappe.utils import cint, cstr, getdate, today

from indian_hrms_compliance.hr import employee_lock
from indian_hrms_compliance.hr.doctype.employee_document.employee_document import HR_ROLES
from indian_hrms_compliance.hr.doctype.employee_document_type.employee_document_type import (
	PAPERS,
	ensure_document_type,
)

TABLE = "Employee Document"
# HR asked for these or sent them back: a copy HR files answers them, as an upload in the app does
OPEN_STATUSES = ("Pending", "Rejected")
APPOINTMENT = "signed_appointment_letter"
PF_FORMS = ("signed_pf_form_11", "signed_pf_form_2")
ESI_FORMS = ("signed_esic_form_1",)


def may_file(employee) -> bool:
	"""Whether the user puts papers on this employee's record: HR, but not on their own."""
	user = frappe.session.user
	return bool(HR_ROLES & set(frappe.get_roles(user))) and cstr(employee.get("user_id")) != user


# ---------------------------------------------------------------------------- the fields


def keep_papers(doc, method=None):
	"""Employee validate, after the table is checked: file what HR put in a field, then let
	every field show the latest verified copy."""
	before = doc.get_doc_before_save()
	for field, kind in PAPERS.items():
		if not doc.meta.has_field(field):
			continue
		was, now = before.get(field) if before else None, doc.get(field)
		if now and now != was:
			if not (may_file(doc) or employee_lock.is_approved()):
				frappe.throw(_("Only HR files the papers of an employee."), frappe.PermissionError)
			check_file(now)
			file_in_table(doc, kind, now)
		elif was and not now and latest(doc.get("documents"), kind) and not employee_lock.is_approved():
			refuse_removal(kind)
		doc.set(field, latest(doc.get("documents"), kind))


def refuse_removal(kind: str):
	frappe.throw(
		_("{0} stays on the record. Upload the right copy in its place.").format(_(kind)),
		title=_("Not removed"),
	)


def check_file(url: str):
	"""A file of this site, private, which the user may open."""
	files = frappe.get_all("File", filters={"file_url": url}, fields=["name", "is_private"])
	if not files:
		frappe.throw(_("Upload the file here. A link to another place is not kept."), title=_("No such file"))
	if not any(file.is_private for file in files):
		frappe.throw(
			_("This file is public: anyone with its address can open it. Upload it again as private."),
			title=_("Public file"),
		)
	if not any(frappe.get_doc("File", file.name).has_permission("read") for file in files):
		frappe.throw(_("You cannot open this file."), frappe.PermissionError)


def file_in_table(doc, kind: str, url: str):
	kind = ensure_document_type(kind)
	rows = doc.get("documents") or []
	row = next((r for r in rows if r.document_type == kind and r.status in OPEN_STATUSES), None)
	if not row:
		row = doc.append("documents", {"document_type": kind})
	row.update({"attachment": url, "status": "Verified", "verified_on": today(), "remarks": None})


def latest(rows, kind: str) -> str | None:
	"""The copy that counts: the one verified last."""
	verified = [r for r in rows or [] if r.document_type == kind and r.status == "Verified" and r.attachment]
	if not verified:
		return None
	return max(verified, key=lambda r: (getdate(r.verified_on or "1900-01-01"), cint(r.idx))).attachment


# ---------------------------------------------------------------------------- past the form


def add_papers(employee: str, papers, verified_on=None):
	"""File papers HR has verified elsewhere, as the joining form does: [{document_type,
	document, notes}]. The rows are written on their own, because saving the Employee would run
	what follows an activation once more. A copy that is there already is left alone."""
	if not frappe.get_meta("Employee").has_field("documents"):
		return  # sync_custom_fields has not run on this site yet
	parent = {"parent": employee, "parenttype": "Employee", "parentfield": "documents"}
	there = {
		(row.document_type, row.attachment)
		for row in frappe.get_all(TABLE, filters=parent, fields=["document_type", "attachment"])
	}
	idx = frappe.db.count(TABLE, parent)
	for paper in papers:
		if not paper.get("document"):
			continue
		kind = ensure_document_type(paper.get("document_type") or "Other")
		if (kind, paper["document"]) in there:
			continue
		there.add((kind, paper["document"]))
		idx += 1
		frappe.get_doc(
			{
				"doctype": TABLE,
				**parent,
				"idx": idx,
				"document_type": kind,
				"attachment": paper["document"],
				"status": "Verified",
				"verified_on": getdate(verified_on or today()),
				"remarks": paper.get("notes"),
			}
		).db_insert()
	show_latest(employee)


def show_latest(employee: str):
	"""Bring the fields in line with the table, without a save."""
	meta = frappe.get_meta("Employee")
	rows = frappe.get_all(
		TABLE,
		filters={"parent": employee, "parenttype": "Employee", "parentfield": "documents"},
		fields=["idx", "document_type", "attachment", "status", "verified_on"],
	)
	values = {field: latest(rows, kind) for field, kind in PAPERS.items() if meta.has_field(field)}
	if values:
		frappe.db.set_value("Employee", employee, values, update_modified=False)


def guard_file(doc, method=None):
	"""File on_trash. The Clear button of a field, and the cross in the sidebar, delete the file
	first and save the form after: a copy on the record is not taken from under it."""
	if doc.attached_to_doctype != "Employee" or not employee_lock.locked():
		return
	kind = frappe.db.get_value(
		TABLE,
		{"parent": doc.attached_to_name, "parenttype": "Employee", "attachment": doc.file_url},
		"document_type",
	)
	if kind:
		refuse_removal(kind)


# ---------------------------------------------------------------------------- what is missing


def due(filters=None) -> dict:
	"""{employee: [field]} of the signed papers still missing for people who work here: the
	appointment letter of everybody, the PF forms and the ESIC form of whoever is covered. The
	offer is not asked for: one accepted on the link has no signed copy, and the appointment
	letter takes its place."""
	from indian_hrms_compliance.hr.statutory_ids import without_esi_number, without_uan
	from indian_hrms_compliance.overrides.employee_master import exclude_virtual

	wanted = (APPOINTMENT, *PF_FORMS, *ESI_FORMS)
	meta = frappe.get_meta("Employee")
	if not all(meta.has_field(field) for field in wanted):
		return {}
	people = frappe.get_all(
		"Employee",
		filters=exclude_virtual({"status": "Active", "date_of_joining": ("<=", today()), **(filters or {})}),
		fields=["name", "uan_number", "esic_ip_number", *wanted],
	)
	pf, esi = without_uan(filters), without_esi_number(filters)
	out = {}
	for person in people:
		fields = [APPOINTMENT]
		if cstr(person.uan_number).strip() or person.name in pf:
			fields += PF_FORMS
		if cstr(person.esic_ip_number).strip() or person.name in esi:
			fields += ESI_FORMS
		missing = [field for field in fields if not person.get(field)]
		if missing:
			out[person.name] = missing
	return out


def for_form(employee) -> dict:
	"""What the Documents tab of the form needs: the fields, whether the user files papers here,
	and what is still missing."""
	filing = may_file(employee)
	return {
		"fields": list(PAPERS),
		"may_file": filing,
		"due": due({"name": employee.name}).get(employee.name, []) if filing else [],
	}
