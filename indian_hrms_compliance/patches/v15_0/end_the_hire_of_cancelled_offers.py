import frappe

from indian_hrms_compliance.hr import offer_flow


def execute():
	"""Cancelling a Job Offer used to leave it, the applicant and the joining form as
	accepted. Those cancelled before are ended the way cancelling ends one now."""
	for name in frappe.get_all(
		"Job Offer", filters={"docstatus": 2, "status": ("in", offer_flow.HOLDING)}, pluck="name"
	):
		offer = frappe.get_doc("Job Offer", name)
		live = offer_flow.live_offer_of(offer.job_applicant)
		if live or offer_flow._employee_of(offer):
			# they joined, or were offered the job again: only this offer is over
			offer.db_set("status", "Cancelled")
			continue
		offer_flow.take_back(offer)
