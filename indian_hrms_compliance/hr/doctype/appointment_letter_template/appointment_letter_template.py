# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import escape_html


class AppointmentLetterTemplate(Document):
	def on_update(self):
		if self.is_default:
			frappe.db.set_value(
				"Appointment Letter Template",
				{"name": ("!=", self.name), "is_default": 1},
				"is_default",
				0,
				update_modified=False,
			)


def get_default_letter_body() -> str:
	path = frappe.get_app_path(
		"indian_hrms_compliance", "hr", "doctype", "appointment_letter_template", "default_letter_body.html"
	)
	body = "".join(line.strip() for line in frappe.read_file(path).splitlines())
	return f'<div class="ql-editor read-mode">{body}</div>'


def get_default_template() -> str | None:
	return frappe.db.get_value("Appointment Letter Template", {"is_default": 1})


def create_default_template() -> None:
	if get_default_template():
		return

	template_name = _("Standard Appointment Letter")
	if frappe.db.exists("Appointment Letter Template", template_name):
		frappe.db.set_value("Appointment Letter Template", template_name, "is_default", 1)
		return

	frappe.get_doc(
		{
			"doctype": "Appointment Letter Template",
			"template_name": template_name,
			"is_default": 1,
			"letter_body": get_default_letter_body(),
		}
	).insert(ignore_permissions=True)


def get_standard_letter_body(template: dict) -> str:
	"""Letter body for the app's standard letter templates (exit and warning
	letters): the introduction and closing as paragraphs around the HTML terms.
	Placeholders such as {{ doc.applicant_name }} are filled in at print time."""
	body = _paragraphs(template["introduction"]) + template["terms_html"] + _paragraphs(template["closing_notes"])
	return f'<div class="ql-editor read-mode">{body}</div>'


def _paragraphs(text: str | None) -> str:
	return "".join(
		f"<p>{escape_html(part).replace(chr(10), '<br>')}</p>" for part in (text or "").split("\n\n") if part
	)
