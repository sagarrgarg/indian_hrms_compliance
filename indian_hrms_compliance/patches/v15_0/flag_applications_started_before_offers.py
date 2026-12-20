import frappe


def execute():
	"""A joining form now comes only from an accepted Job Offer. The forms made before
	that keep their way: flagged, they may still become an employee without an offer."""
	if not frappe.db.has_column("Employee Onboarding Application", "legacy_no_offer"):
		return
	frappe.db.sql(
		"""update `tabEmployee Onboarding Application`
		set legacy_no_offer = 1
		where ifnull(job_offer, '') = ''"""
	)
