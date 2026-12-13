"""Frappe HR v16 letter body: Appointment Letter and its Template keep one editable
`letter_body` (with placeholders) instead of introduction + terms table + closing.

Ported from hrms v16 (move_appointment_letter_terms_to_letter_body) with two changes
for this app:
- term descriptions that are already HTML (the exit and warning letter templates
  seed them as HTML) are kept as HTML, not escaped into visible tags;
- the app's own seeded templates, when still unedited, get the standard letter body
  (setup.seed_letter_templates), and a letter whose text is still the template's
  takes the template's new body, so letters made before the move print in full.
"""

import frappe
from frappe.utils import escape_html

TERMS_TABLE = "Appointment Letter content"


def execute():
	if not frappe.db.table_exists(TERMS_TABLE):
		return

	template_bodies = move("Appointment Letter Template", standard_bodies=get_unedited_standard_bodies())
	move("Appointment Letter", template_bodies=template_bodies)


def move(doctype: str, standard_bodies=None, template_bodies=None) -> dict:
	"""Fill letter_body where empty. Returns {name: (introduction, body)}."""
	moved = {}
	if not frappe.db.has_column(doctype, "introduction"):
		return moved

	table = frappe.qb.DocType(doctype)
	fields = [table.name, table.introduction]
	if frappe.db.has_column(doctype, "closing_notes"):
		fields.append(table.closing_notes)
	if frappe.db.has_column(doctype, "appointment_letter_template"):
		fields.append(table.appointment_letter_template)

	for row in (
		frappe.qb.from_(table)
		.select(*fields)
		.where(table.letter_body.isnull() | (table.letter_body == ""))
		.run(as_dict=True)
	):
		terms = get_terms(doctype, row.name)
		body = (standard_bodies or {}).get(row.name) or get_template_copy_body(row, terms, template_bodies)
		if not body:
			body = get_letter_body(row.introduction, terms, row.get("closing_notes"))
		if body:
			frappe.db.set_value(doctype, row.name, "letter_body", body, update_modified=False)
		moved[row.name] = (row.introduction, body)

	return moved


def get_unedited_standard_bodies() -> dict:
	"""{template name: new body} for the app's seeded templates still as seeded."""
	from indian_hrms_compliance.hr.doctype.appointment_letter_template.appointment_letter_template import (
		get_standard_letter_body,
	)
	from indian_hrms_compliance.patches.v15_0.add_exit_letter_types import (
		EXIT_LETTER_TEMPLATES,
		LEGACY_INTRODUCTIONS,
	)
	from indian_hrms_compliance.patches.v15_0.add_warning_letter_type import (
		LEGACY_WARNING_INTRODUCTION,
		WARNING_LETTER_TEMPLATE,
	)

	seeded = {t["name"]: (t, LEGACY_INTRODUCTIONS.get(t["name"], t["introduction"])) for t in EXIT_LETTER_TEMPLATES}
	seeded[WARNING_LETTER_TEMPLATE["name"]] = (WARNING_LETTER_TEMPLATE, LEGACY_WARNING_INTRODUCTION)

	bodies = {}
	for name, (template, introduction) in seeded.items():
		row = frappe.db.get_value(
			"Appointment Letter Template", name, ["introduction", "closing_notes"], as_dict=True
		)
		terms = get_terms("Appointment Letter Template", name)
		if (
			row
			and (row.introduction or "") == introduction
			and (row.closing_notes or "") == template["closing_notes"]
			and [t.description for t in terms] == [template["terms_html"]]
		):
			bodies[name] = get_standard_letter_body(template)
	return bodies


def get_template_copy_body(row, terms, template_bodies) -> str | None:
	"""A letter whose text is still its template's (exit letters were made with only
	the template's introduction) takes the template's new body."""
	template = (template_bodies or {}).get(row.get("appointment_letter_template"))
	if not template or terms or row.get("closing_notes"):
		return None
	introduction, body = template
	return body if (row.introduction or "") == (introduction or "") else None


def get_terms(parenttype: str, parent: str) -> list[dict]:
	terms = frappe.qb.DocType(TERMS_TABLE)
	return (
		frappe.qb.from_(terms)
		.select(terms.title, terms.description)
		.where((terms.parenttype == parenttype) & (terms.parent == parent))
		.orderby(terms.idx)
		.run(as_dict=True)
	)


def get_letter_body(introduction: str | None, terms: list[dict], closing_notes: str | None) -> str:
	clauses = "".join(get_clause(term) for term in terms)
	body = (
		get_paragraph(introduction)
		+ (f"<ol>{clauses}</ol>" if clauses else "")
		+ get_paragraph(closing_notes)
	)
	return f'<div class="ql-editor read-mode">{body}</div>' if body else ""


def get_clause(term: dict) -> str:
	title = f"<strong>{escape_html(term.title)}:</strong> " if term.title else ""
	return (
		'<li data-list="ordered"><span class="ql-ui" contenteditable="false"></span>'
		f"{title}{to_html(term.description)}</li>"
	)


def get_paragraph(text: str | None) -> str:
	return f"<p>{to_html(text)}</p>" if text else ""


def to_html(text: str | None) -> str:
	text = text or ""
	if is_html(text):
		return text
	return escape_html(text).replace("\n", "<br>")


def is_html(text: str) -> bool:
	return text.lstrip().startswith("<") and ">" in text
