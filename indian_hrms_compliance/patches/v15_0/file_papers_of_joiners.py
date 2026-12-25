# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

NEW_TYPES = (
	"Signed Appointment Letter",
	"ESIC e-Pehchan Card",
	"Earlier Job Tax Proof",
	"Signed Consent Page",
)


def execute():
	"""The Documents tab of the Employee. Fill its fields from the documents table of everybody,
	and bring over the files of the joining form that the table never got: the tax proof of the
	earlier job, the signed consent page and the offer signed at the desk."""
	from indian_hrms_compliance.hr.doctype.employee_document_type.employee_document_type import (
		PAPERS,
		ensure_document_type,
	)
	from indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application import (
		_attach_documents_to_employee,
		papers_of,
	)
	from indian_hrms_compliance.hr.employee_papers import add_papers, show_latest
	from indian_hrms_compliance.setup import get_custom_fields, get_paper_fields

	# the fields come with after_migrate, which is after this
	wanted = {field["fieldname"] for field in get_paper_fields()} | {"documents_section", "documents"}
	fields = [field for field in get_custom_fields()["Employee"] if field["fieldname"] in wanted]
	create_custom_fields({"Employee": fields}, ignore_validate=True)
	frappe.clear_cache(doctype="Employee")
	for kind in NEW_TYPES:
		ensure_document_type(kind)

	for name in frappe.get_all(
		"Employee Onboarding Application", filters={"linked_employee": ("is", "set")}, pluck="name"
	):
		form = frappe.get_doc("Employee Onboarding Application", name)
		if not frappe.db.exists("Employee", form.linked_employee):
			continue
		in_table = {row.document for row in form.get("documents") or []}
		papers = [paper for paper in papers_of(form) if paper["document"] not in in_table]
		if papers:
			_attach_documents_to_employee([paper["document"] for paper in papers], form.linked_employee)
			add_papers(form.linked_employee, papers, form.verified_on)

	for employee in frappe.get_all(
		"Employee Document",
		filters={
			"parenttype": "Employee",
			"parentfield": "documents",
			"document_type": ("in", list(PAPERS.values())),
		},
		pluck="parent",
		distinct=True,
	):
		show_latest(employee)

	# exit letters are always made with the settlement now
	frappe.db.delete(
		"Singles", {"doctype": "HR Settings", "field": "auto_generate_exit_letters_on_fnf_submit"}
	)
