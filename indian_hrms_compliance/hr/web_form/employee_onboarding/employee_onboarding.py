import frappe
from frappe import _

HR_ROLES = ("HR Manager", "HR User", "System Manager")


def get_context(context):
	"""The joining form opens only from the link HR sent: an accepted offer's, or one
	sent before offers were required. A plain public visit sees a note, not the form."""
	from indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application import (
		_resolve_invite_draft,
		_verify_invite_token,
	)

	# Prefill the hidden invite token from the URL (?invite_token=...) so the
	# submission is matched to the draft HR made.
	token = frappe.form_dict.get("invite_token")
	if token:
		context.invite_token = token
	if set(HR_ROLES) & set(frappe.get_roles()):
		return
	# an expired link says so (raised here)
	if token and (_resolve_invite_draft(token, throw_on_expired=True) or _verify_invite_token(token)):
		return
	frappe.throw(
		_("The joining form opens from the link HR sent you. Ask HR for a new one if yours is lost."),
		frappe.PermissionError,
		title=_("Link needed"),
	)
