# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class EmployeeDocumentType(Document):
	pass


# The documents an Indian employer keeps: identity and statutory IDs, and the papers onboarding
# collects (the Employee Onboarding Document types). Seeded once; HR edits or adds to the list.
STANDARD_DOCUMENT_TYPES = (
	{"document_type": "PAN Card", "has_number": 1, "is_required": 1},
	{"document_type": "Aadhaar Card", "has_number": 1, "is_required": 1},
	{"document_type": "Passport", "has_number": 1, "has_expiry": 1},
	{"document_type": "Driving Licence", "has_number": 1, "has_expiry": 1},
	{"document_type": "Voter ID", "has_number": 1},
	{"document_type": "Address Proof"},
	{"document_type": "Cancelled Cheque / Passbook"},
	{"document_type": "Education Certificate"},
	{"document_type": "Relieving Letter", "description": "From the previous employer"},
	{"document_type": "Previous Payslip", "description": "From the previous employer"},
	{"document_type": "Signed Offer Letter"},
	{"document_type": "Signed Appointment Letter"},
	{"document_type": "Signed PF Form 11"},
	{"document_type": "Signed PF Form 2"},
	{"document_type": "Signed ESIC Form 1"},
	{"document_type": "ESIC e-Pehchan Card"},
	{
		"document_type": "Earlier Job Tax Proof",
		"description": "Form 12B, Form 16 or the last payslip of a job earlier in the tax year",
	},
	{"document_type": "Signed Consent Page"},
	{"document_type": "Other"},
)

# The papers with a field of their own on the Employee (hr/employee_papers.py): the field and
# the document type whose latest verified copy it shows.
PAPERS = {
	"signed_offer_letter": "Signed Offer Letter",
	"signed_appointment_letter": "Signed Appointment Letter",
	"signed_pf_form_11": "Signed PF Form 11",
	"signed_pf_form_2": "Signed PF Form 2",
	"signed_esic_form_1": "Signed ESIC Form 1",
	"esic_card_copy": "ESIC e-Pehchan Card",
	"pan_copy": "PAN Card",
	"aadhaar_copy": "Aadhaar Card",
	"bank_proof_copy": "Cancelled Cheque / Passbook",
	"address_proof_copy": "Address Proof",
	"education_certificate_copy": "Education Certificate",
	"earlier_relieving_letter": "Relieving Letter",
	"earlier_payslip": "Previous Payslip",
	"earlier_tax_proof": "Earlier Job Tax Proof",
	"signed_consent_page": "Signed Consent Page",
}


def ensure_document_type(document_type: str) -> str:
	"""The Employee Document Type of this name, created if missing (onboarding names its documents
	with a fixed list, which HR may have trimmed)."""
	if not frappe.db.exists("Employee Document Type", document_type):
		spec = next((t for t in STANDARD_DOCUMENT_TYPES if t["document_type"] == document_type), None)
		frappe.get_doc(
			{"doctype": "Employee Document Type", **(spec or {"document_type": document_type})}
		).insert(ignore_permissions=True)
	return document_type
