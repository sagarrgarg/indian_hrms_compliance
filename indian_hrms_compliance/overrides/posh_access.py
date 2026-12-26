# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""POSH Complaint strict access control.

Implements the confidentiality of Sec 16 of the POSH Act, 2013. A complaint is open to

- the complainant and the respondent (once the committee has linked their record), to read.
  The respondent of an anonymous complaint does not open the record, which names whoever filed
  it: the app shows them what is alleged (api.get_posh_complaint_detail),
- the serving members of its Internal Committee, to read and to work on.

A member who is a party to the complaint does not sit on it: they see it as that party does,
and a member the complaint names is not told of it by the committee's notices. HR Manager
and HR User have no access to a complaint: they get the numbers of the POSH Annual Report.

Administrator sees everything; a future hardening could remove that for production.

Wired via hooks.py permission_query_conditions and has_permission.
"""

import re

import frappe
from frappe.utils import getdate, today

# what a party may do with a complaint once it is filed; the committee writes the record
PARTY_MAY = (None, "read", "select", "print", "create")


def _employees_of(user: str) -> list[dict]:
	return frappe.get_all("Employee", filters={"user_id": user}, fields=["name", "employee_name"])


def committees_of(user: str) -> list[str]:
	"""The committees this user serves on today. A member is known by their Employee record, not
	by a role."""
	employees = [e.name for e in _employees_of(user)]
	if not employees:
		return []
	day = getdate(today())
	rows = frappe.get_all(
		"POSH IC Member",
		filters={"parenttype": "POSH Internal Committee", "employee": ["in", employees], "is_active": 1},
		fields=["parent", "tenure_from", "tenure_to"],
	)
	return sorted(
		{
			row.parent
			for row in rows
			if not (row.tenure_from and getdate(row.tenure_from) > day)
			and not (row.tenure_to and getdate(row.tenure_to) < day)
		}
	)


def _words(text) -> str:
	words = re.findall(r"[^\W_]+", (text or "").lower())
	return f" {' '.join(words)} "


def is_party(doc, user: str) -> bool:
	"""The complainant, the linked respondent, or somebody whose ID or full name is what the
	complainant typed as the respondent."""
	typed = _words(doc.accused)
	return any(
		employee.name in (doc.complainant, doc.accused_employee_link)
		or _words(employee.name) in typed
		or (_words(employee.employee_name).strip() and _words(employee.employee_name) in typed)
		for employee in _employees_of(user)
	)


def sits_on(doc, user: str) -> bool:
	return bool(doc.internal_committee) and (
		doc.internal_committee in committees_of(user) and not is_party(doc, user)
	)


def posh_complaint_query(user=None):
	"""permission_query_conditions hook: the same rule for lists and reports."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	employees = _employees_of(user)
	if not employees:
		return "1=0"

	def among(field, values):
		return f"`tabPOSH Complaint`.{field} in ({', '.join(frappe.db.escape(v) for v in values)})"

	mine = [e.name for e in employees]
	clauses = [
		among("complainant", mine),
		f"({among('accused_employee_link', mine)} and `tabPOSH Complaint`.anonymous = 0)",
	]
	committees = committees_of(user)
	if committees:
		filed = frappe.get_all(
			"POSH Complaint",
			filters={"internal_committee": ["in", committees]},
			fields=["name", "complainant", "accused", "accused_employee_link"],
		)
		clause = among("internal_committee", committees)
		recused = [row.name for row in filed if is_party(row, user)]
		if recused:
			clause = f"({clause} and not {among('name', recused)})"
		clauses.append(clause)
	return "(" + " or ".join(clauses) + ")"


def posh_complaint_has_permission(doc, user=None, ptype=None):
	"""has_permission hook for one complaint."""
	user = user or frappe.session.user
	if user == "Administrator" or sits_on(doc, user):
		return True
	mine = [e.name for e in _employees_of(user)]
	if doc.complainant in mine or (is_respondent(doc, user) and not doc.anonymous):
		return ptype in PARTY_MAY
	return False


def is_respondent(doc, user: str) -> bool:
	"""Whether the committee linked the user's record as the respondent."""
	return bool(doc.accused_employee_link) and any(
		employee.name == doc.accused_employee_link for employee in _employees_of(user)
	)


def drop_workflow_action(doc, method=None):
	"""Workflow Action after_insert. Frappe lists open workflow steps to everybody with a role
	that may take them, with the login of whoever saved the document: that would tell all staff
	that a complaint or a grievance was filed, and by whom. Those who work on it get a ToDo."""
	if doc.reference_doctype in ("POSH Complaint", "Employee Grievance"):
		frappe.db.delete("Workflow Action Permitted Role", {"parent": doc.name})
		frappe.db.delete("Workflow Action", {"name": doc.name})
