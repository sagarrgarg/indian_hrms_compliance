# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe


EXTENDED_LETTER_TYPE_OPTIONS = (
	"Appointment\nConfirmation\nProbation Extension\nRelease\n"
	"Relieving Letter\nExperience Letter\nService Certificate\nOther"
)

# The heading is printed by the Employee Letter print format now. An unedited copy
# of a template seeded with the old text is recognised by it.
LEGACY_INTRODUCTIONS = {
	"Service Certificate Template": (
		"SERVICE CERTIFICATE\n\nThis is to certify that {{ doc.applicant_name }} "
		"(Employee ID: {{ doc.employee }}) was a bona-fide employee of "
		"{{ doc.company }}. Their last working day with the organisation was "
		"{{ doc.appointment_date }}."
	),
}

EXIT_LETTER_TEMPLATES = [
	{
		"name": "Relieving Letter Template",
		"letter_type": "Relieving Letter",
		"introduction": (
			"This is to confirm that {{ doc.applicant_name }}, "
			"Employee ID {{ doc.employee }}, has been relieved from the "
			"services of {{ doc.company }} effective {{ doc.appointment_date }}. "
			"The employee was working with us in the capacity of their last held "
			"designation since their date of joining."
		),
		"terms_html": (
			"<p>All dues, including final salary, leave encashment, and other "
			"applicable settlements, have been processed as per the Full and Final "
			"Statement issued separately.</p>"
			"<p>We thank the employee for their service and wish them success in "
			"their future endeavours.</p>"
		),
		"closing_notes": (
			"For {{ doc.company }}\n\n\nAuthorised Signatory\nHuman Resources"
		),
	},
	{
		"name": "Experience Letter Template",
		"letter_type": "Experience Letter",
		"introduction": (
			"This is to certify that {{ doc.applicant_name }} was employed with "
			"{{ doc.company }}, and was relieved on {{ doc.appointment_date }}. "
			"During their tenure, the employee demonstrated professionalism and "
			"contributed to the responsibilities assigned to them."
		),
		"terms_html": (
			"<p>The employee is hereby issued this Experience Letter as documentary "
			"evidence of their employment with the company.</p>"
			"<p>We wish them the very best in their future career.</p>"
		),
		"closing_notes": (
			"For {{ doc.company }}\n\n\nAuthorised Signatory\nHuman Resources"
		),
	},
	{
		"name": "Service Certificate Template",
		"letter_type": "Service Certificate",
		"introduction": (
			"This is to certify that {{ doc.applicant_name }} "
			"(Employee ID: {{ doc.employee }}) was a bona-fide employee of "
			"{{ doc.company }}. Their last working day with the organisation was "
			"{{ doc.appointment_date }}."
		),
		"terms_html": (
			"<p>The employee discharged their duties and responsibilities to "
			"the satisfaction of the management throughout their tenure with us.</p>"
			"<p>This certificate is issued upon request and reflects the official "
			"service record on file.</p>"
		),
		"closing_notes": (
			"For {{ doc.company }}\n\n\nAuthorised Signatory\nHuman Resources"
		),
	},
]


def execute():
	"""Phase 4 Stage 6 — extend Appointment Letter / Template letter_type
	options to include the three exit letter types, add employee +
	full_and_final_statement linkage fields, and seed default templates."""

	# 1) Extend letter_type Select options on both Appointment Letter and
	# Appointment Letter Template. Custom Field options are stored as a
	# string — we replace it in place.
	for dt in ("Appointment Letter", "Appointment Letter Template"):
		cf = frappe.db.exists("Custom Field", {"dt": dt, "fieldname": "letter_type"})
		if cf:
			frappe.db.set_value("Custom Field", cf, "options", EXTENDED_LETTER_TYPE_OPTIONS)
	print(f"  Extended letter_type options to include exit letter types")

	# The employee link is a standard Appointment Letter field since Frappe HR v16;
	# full_and_final_statement and the templates come from setup.py (after_migrate).
