from itertools import pairwise

import frappe

from indian_hrms_compliance.hr.doctype.employee_policy_acknowledgement.employee_policy_acknowledgement import (
	close_pending,
)
from indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy import supersede_due_versions, version_key


def execute():
	"""HRMS Policy and Employee Policy Acknowledgement are now submitted documents. What was
	published or signed before that is submitted as it stands, so it no longer changes."""
	frappe.db.sql("update `tabHRMS Policy` set docstatus = 1 where docstatus = 0 and status != 'Draft'")
	frappe.db.sql(
		"update `tabEmployee Policy Acknowledgement` set docstatus = 1 where docstatus = 0 and status = 'Acknowledged'"
	)

	# versions of one policy published side by side: each is followed by the next
	versions = {}
	for policy in frappe.get_all(
		"HRMS Policy",
		filters={"docstatus": 1},
		fields=["name", "company", "policy_name", "version", "effective_date", "superseded_by"],
		order_by="creation asc",
	):
		key = (policy.company, " ".join(policy.policy_name.split()).lower())
		versions.setdefault(key, []).append(policy)
	for chain in versions.values():
		chain.sort(key=lambda p: version_key(p.version))
		for older, newer in pairwise(chain):
			if not older.superseded_by:
				frappe.db.set_value(
					"HRMS Policy",
					older.name,
					{"superseded_by": newer.name, "superseded_date": newer.effective_date},
					update_modified=False,
				)
				frappe.db.set_value(
					"HRMS Policy", newer.name, "supersedes", older.name, update_modified=False
				)
	supersede_due_versions()

	for policy in frappe.get_all(
		"HRMS Policy", filters={"docstatus": 1, "status": ("in", ("Superseded", "Retired"))}, pluck="name"
	):
		close_pending(policy)
