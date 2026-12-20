"""Joining forms started before job offers were required, for tests about everything else
on the form (checks, consent, tokens, rate limits, pay). A form now comes from an accepted
Job Offer; these carry the flag the patch gives the old ones (legacy_no_offer)."""

import frappe


def legacy(values):
	"""An unsaved form (from a dict) flagged as started before offers were required."""
	doc = frappe.get_doc(values) if isinstance(values, dict) else values
	doc.flags.started_before_offers = True
	return doc


def legacy_draft(email, company, designation, first_name="Candidate"):
	"""HR's Draft for the email, as an invite before offers left it; an invite link
	refreshes it."""
	return legacy(
		{
			"doctype": "Employee Onboarding Application",
			"status": "Draft",
			"first_name": first_name,
			"personal_email": email,
			"target_company": company,
			"target_designation": designation,
		}
	).insert(ignore_permissions=True)
