# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Draft payment for an approved Expense Claim or Employee Advance (HR Settings >
Create Draft Payment Entry on Approval).

When the approved request is submitted, a draft Payment Entry (or a Journal Entry
where Accounts Settings pays through journal entries) is created against it, so
accounts only has to check and submit it. Approval never fails because of it: if
the draft cannot be made, the request gets a comment saying why."""

import frappe
from frappe import _
from frappe.utils import flt, get_link_to_form


def is_enabled() -> bool:
	if not frappe.get_meta("HR Settings").has_field("create_payment_entry_on_approval"):
		return False
	value = frappe.db.get_single_value("HR Settings", "create_payment_entry_on_approval")
	return value is None or bool(frappe.utils.cint(value))


def create_draft_payment(doc):
	"""Called from on_submit of Expense Claim and Employee Advance."""
	if not is_enabled() or not needs_payment(doc) or payment_exists(doc):
		return

	try:
		frappe.db.savepoint("draft_payment_on_approval")
		payment = build_payment(doc)
		payment.flags.ignore_permissions = True
		payment.insert(ignore_permissions=True)
		doc.add_comment(
			"Info",
			_("Draft {0} {1} created for the payment.").format(
				_(payment.doctype), get_link_to_form(payment.doctype, payment.name)
			),
		)
	except Exception as error:
		frappe.db.rollback(save_point="draft_payment_on_approval")
		frappe.clear_messages()
		doc.add_comment(
			"Info",
			_("No draft payment was created: {0}").format(frappe.utils.escape_html(str(error) or type(error).__name__)),
		)


def needs_payment(doc) -> bool:
	if doc.doctype == "Expense Claim":
		if doc.get("is_paid") or doc.get("approval_status") != "Approved":
			return False
		from indian_hrms_compliance.hr.doctype.expense_claim.expense_claim import get_outstanding_amount_for_claim

		return flt(get_outstanding_amount_for_claim(doc)) > 0
	if doc.doctype == "Employee Advance":
		return flt(doc.advance_amount) - flt(doc.paid_amount) > 0
	return False


def payment_exists(doc) -> bool:
	"""A payment or journal entry (not cancelled) already points at the request."""
	if frappe.db.exists(
		"Payment Entry Reference",
		{"reference_doctype": doc.doctype, "reference_name": doc.name, "docstatus": ("!=", 2)},
	):
		return True
	return bool(
		frappe.db.exists(
			"Journal Entry Account",
			{"reference_type": doc.doctype, "reference_name": doc.name, "docstatus": ("!=", 2)},
		)
	)


def build_payment(doc):
	if frappe.db.get_single_value("Accounts Settings", "make_payment_via_journal_entry"):
		if doc.doctype == "Expense Claim":
			from indian_hrms_compliance.hr.doctype.expense_claim.expense_claim import make_bank_entry
		else:
			from indian_hrms_compliance.hr.doctype.employee_advance.employee_advance import make_bank_entry
		return frappe.get_doc(make_bank_entry(doc.doctype, doc.name))

	from indian_hrms_compliance.overrides.employee_payment_entry import get_payment_entry_for_employee

	return get_payment_entry_for_employee(doc.doctype, doc.name)
