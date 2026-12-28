# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The My Work page of the app, besides the jobs themselves: the work to accept, the returns
and documents to file or renew, the score of the month, and for a manager the notes to write."""

import frappe
from frappe import _
from frappe.utils import add_days, cint, date_diff, flt, formatdate, get_first_day, getdate, today

from indian_hrms_compliance.api import get_my_employees
from indian_hrms_compliance.hr import compliance_owner, scores, work

DAYS_AHEAD = 30


@frappe.whitelist()
def get_my_work() -> dict:
	"""The work of the user in every company, each part with the company it is for."""
	parts = {"to_accept": [], "assigned": [], "scores": [], "notes": []}
	for employee in get_my_employees():
		company = {"company": employee.company}
		parts["to_accept"] += [{**_sheet(row.name), **company} for row in work.to_accept(employee.name)]
		parts["assigned"] += [
			{**sheet, **company}
			for row in work.assigned(employee.name)
			if (sheet := _sheet(row.name))["kras"]
		]
		parts["notes"] += [{**row, **company} for row in _notes_to_write(employee.name)]
		month, fixed = _month(employee.name), _fixed(employee.name)
		if month or fixed:
			parts["scores"].append({**company, "month": month, "fixed": fixed})
	return {**parts, "due": _due(frappe.session.user)}


# ------------------------------------------------------------------- the work to accept


def _sheet(name) -> dict:
	"""An assignment as its employee reads it: each KRA with its jobs, returns and SOPs."""
	doc = frappe.get_doc(work.ASSIGNMENT, name)
	own = {row.task: flt(row.target_value) for row in doc.targets}
	return {
		"name": doc.name,
		"from_date": str(doc.from_date),
		"kras": [
			{
				"kra": row.kra,
				"title": frappe.db.get_value("KRA", row.kra, "title") or row.kra,
				"weight": flt(row.weight),
				"backup": row.backup_name,
				"jobs": _jobs(row.kra, own),
				"handles": _handles(row.kra),
				"sops": _sops(row.kra),
			}
			for row in doc.kras
		],
	}


def _jobs(kra, own) -> list:
	jobs = frappe.get_all(
		"HRMS Task",
		filters={"kra": kra, "status": "Active", "done_by": "KRA Holders"},
		fields=[
			"name",
			"task_name",
			"frequency",
			"use_cadence_schedule",
			"completion_type",
			"target_value",
			"target_period",
			"measurement_unit",
			"kpi_direction",
			"requires_approval",
		],
		order_by="task_name",
	)
	return [
		{
			"job": job.task_name,
			"often": _("Scheduled") if cint(job.use_cadence_schedule) else _(job.frequency),
			"target": own.get(job.name, flt(job.target_value))
			if job.completion_type == "Numeric Entry"
			else None,
			"at_most": job.kpi_direction == "Lower is better",
			"unit": job.measurement_unit,
			"per": _(job.target_period) if job.target_period else None,
			"checked": cint(job.requires_approval),
		}
		for job in jobs
	]


def _handles(kra) -> list:
	return [
		{"kind": row.compliance_type, "company": row.for_company}
		for row in frappe.get_all(
			"KRA Compliance Type",
			filters={"parent": kra, "parenttype": "KRA"},
			fields=["compliance_type", "for_company"],
			order_by="idx",
		)
	]


def _sops(kra) -> list:
	return frappe.get_all(
		"HRMS Policy",
		filters={"kra": kra, "kind": "SOP", "docstatus": 1, "status": "Active"},
		fields=["name", "policy_name as title", "version"],
		order_by="policy_name",
	)


# ----------------------------------------------------------------- returns and documents


def _due(user) -> list:
	"""What the user has to file, pay or renew within the next weeks, the late ones first."""
	return [
		_filing(row)
		for row in frappe.get_all(
			compliance_owner.FILING,
			filters={
				"responsible_person": user,
				"filing_status": ("in", compliance_owner.OPEN_FILING),
				"due_date": ("<=", add_days(today(), DAYS_AHEAD)),
			},
			fields=[
				"name",
				"return_type",
				"company",
				"period_label",
				"due_date",
				"linked_filing_doctype",
				"linked_filing_name",
			],
			order_by="due_date",
		)
	]


def _filing(row) -> dict:
	renewal = row.linked_filing_doctype == compliance_owner.DOCUMENT
	return {
		"name": row.name,
		"title": frappe.db.get_value(compliance_owner.DOCUMENT, row.linked_filing_name, "title")
		if renewal
		else row.return_type,
		"company": row.company,
		"period": None if renewal else row.period_label,
		"due_date": str(row.due_date),
		"days_left": date_diff(row.due_date, today()),
		"document": row.linked_filing_name if renewal else None,
	}


@frappe.whitelist()
def get_due_item(name: str) -> dict:
	"""One of them, for the page it is filed or renewed on."""
	doc = frappe.get_doc(compliance_owner.FILING, name)
	doc.check_permission("read")
	item = _filing(doc)
	item.update(
		{
			"open": doc.filing_status in compliance_owner.OPEN_FILING,
			"status": doc.filing_status,
			"filed_on": str(doc.filed_on) if doc.filed_on else None,
			"acknowledgement_number": doc.acknowledgement_number,
			"may_act": compliance_owner.may_act(doc),
			"notes": doc.notes,
		}
	)
	if item["document"]:
		document = frappe.get_doc(compliance_owner.DOCUMENT, item["document"])
		if document.has_permission("read"):
			item["now"] = {
				"number": document.document_number,
				"valid_till": str(document.valid_till) if document.valid_till else None,
				"file": document.file,
			}
	return item


# ------------------------------------------------------------------------------ scores


def _month(employee) -> dict | None:
	"""The month that runs, as it stands."""
	found = scores.month_scores([employee]).get(employee)
	if not found or not found["kras"]:
		return None
	titles = _titles(row["kra"] for row in found["kras"])
	return {
		"label": formatdate(today(), "MMMM yyyy"),
		"score": found["score"],
		"kras": [{**row, "title": titles.get(row["kra"], row["kra"])} for row in found["kras"]],
	}


def _titles(kras) -> dict:
	return dict(
		frappe.get_all(
			"KRA", filters={"name": ("in", list(kras) or [""])}, fields=["name", "title"], as_list=True
		)
	)


def _fixed(employee) -> list:
	"""The last months, with what the manager wrote."""
	return [
		{
			"name": row.name,
			"label": scores.month_label(row.month),
			"score": row.score,
			"note": row.manager_note,
		}
		for row in frappe.get_all(
			scores.RECORD,
			filters={"employee": employee},
			fields=["name", "month", "score", "manager_note"],
			order_by="month desc",
			limit=6,
		)
	]


def _notes_to_write(employee) -> list:
	"""Of the people who report to this one: the fixed months that still wait for a line."""
	return [
		{
			"name": row.name,
			"employee_name": row.employee_name,
			"label": scores.month_label(row.month),
			"score": row.score,
		}
		for row in frappe.get_all(
			scores.RECORD,
			filters={
				"manager": employee,
				"employee": ("!=", employee),
				"manager_note": ("is", "not set"),
				"month": (">=", frappe.utils.add_months(get_first_day(getdate(today())), -2)),
			},
			fields=["name", "employee_name", "month", "score"],
			order_by="month desc, employee_name",
		)
	]
