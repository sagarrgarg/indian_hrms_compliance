# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A new employee comes only through the hiring chain: an approved Job Requisition, its
Job Opening, a Job Applicant, an accepted Job Offer, and the joining form (Employee
Onboarding Application) whose Create Employee makes the Employee. A walk-in is a Job
Applicant with source Walk In whose offer is accepted in person.

Nobody else adds an Employee: not from the Employee list, a link field, Duplicate,
Data Import or the API. A System Manager may still add one directly, for setup,
repair or a bulk import, but only against an approved Job Requisition with an open
position (the Employee's Job Requisition field), so every person fills a position.

Approved paths open the gate for their own insert (approved_path): Create Employee on
the joining form, an Employee Transfer that gives the person a new Employee ID in
another company, and a virtual record of an existing employee.
"""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import cint, get_link_to_form

from indian_hrms_compliance.hr.employee_lock import is_approved

DIRECT_ADD_ROLE = "System Manager"
FLAG = "employee_insert_approved"


def may_add_directly(user: str | None = None) -> bool:
	return DIRECT_ADD_ROLE in frappe.get_roles(user or frappe.session.user)


@contextmanager
def approved_path():
	"""Let the inserts inside this block through (Create Employee, Employee Transfer)."""
	previous = frappe.flags.get(FLAG)
	frappe.flags[FLAG] = True
	try:
		yield
	finally:
		frappe.flags[FLAG] = previous


def guard_employee_insert(doc, method=None):
	"""Employee before_insert: refuse an employee that skipped the hiring chain."""
	if frappe.flags.get(FLAG):
		return
	# site install, migration and the setup wizard make their own records
	if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
		return
	if frappe.flags.in_setup_wizard:
		return
	if may_add_directly():
		check_direct_add(doc)
		return
	frappe.throw(
		_(
			"A new employee comes through the hiring chain: an approved Job Requisition, a Job Applicant "
			"(source Walk In for a walk-in), an accepted Job Offer, then Create Employee on the joining "
			"form. Only a System Manager adds an employee directly, against an approved requisition."
		),
		title=_("Use the hiring chain"),
	)


HIRED_THROUGH = ("job_offer", "job_requisition", "job_applicant")


def keep_hired_through(doc, method=None):
	"""Employee validate: which offer, requisition and applicant a person came through stays:
	it says which position they fill. A System Manager may correct it. One offer makes one
	employee, whoever adds them."""
	other = doc.get("job_offer") and frappe.db.get_value(
		"Employee", {"job_offer": doc.job_offer, "name": ("!=", doc.name or "")}, "name"
	)
	if other:
		frappe.throw(
			_("{0} joined on Job Offer {1} already.").format(
				get_link_to_form("Employee", other), doc.job_offer
			),
			title=_("Offer is taken"),
		)
	before = None if doc.is_new() else doc.get_doc_before_save()
	# an approved request was raised by a System Manager (hr/employee_lock.py)
	if not before or may_add_directly() or is_approved():
		return
	changed = [
		f
		for f in HIRED_THROUGH
		if (before.get(f) or "") != (doc.get(f) or "") and (before.get(f) or f != "job_applicant")
	]
	if changed:
		frappe.throw(
			_("{0} of an employee does not change: it is what they were hired through.").format(
				", ".join(_(doc.meta.get_label(f)) for f in changed)
			)
		)


def check_direct_add(doc):
	"""A System Manager's direct add fills a position of an approved Job Requisition."""
	# the test suites (this app's and ERPNext's) add their people as Administrator
	if frappe.flags.in_test and not frappe.flags.get("check_direct_add"):
		return
	from indian_hrms_compliance.hr.offer_flow import check_requisition_open, joined_through, offers_holding

	if not doc.get("job_requisition"):
		frappe.throw(
			_(
				"Set the Job Requisition this person fills. A System Manager adds an employee directly "
				"only against an approved requisition with an open position."
			),
			title=_("Requisition needed"),
		)
	req = frappe.get_doc("Job Requisition", doc.job_requisition)
	check_requisition_open(req)
	positions = cint(req.no_of_positions)
	joined = len(joined_through(req.name))
	holding = len(offers_holding(req.name))
	if joined + holding >= positions:
		frappe.throw(
			_("All {0} positions of Job Requisition {1} are taken: {2} joined and {3} offers out.").format(
				positions, req.name, joined, holding
			),
			title=_("No position left"),
		)


def hide_direct_add(bootinfo):
	"""Take Employee out of what the desk offers to create or import, so the
	Employee list, link fields and Duplicate show no Add for this user."""
	user = bootinfo.get("user")
	if not user or user.get("name") in (None, "Guest") or may_add_directly(user.get("name")):
		return
	for key in ("can_create", "can_import", "in_create"):
		if isinstance(user.get(key), list) and "Employee" in user[key]:
			user[key] = [dt for dt in user[key] if dt != "Employee"]
