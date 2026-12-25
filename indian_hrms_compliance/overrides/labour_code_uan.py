# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""UAN / Aadhaar seeding validator — SS Code Sec 142.

Wired into Employee.validate (additive) in hooks.py.
"""

import frappe
from frappe import _
from frappe.utils import date_diff, getdate, today
from indian_hrms_compliance.utils.settings import hr_setting as _hr_setting


def validate_uan_aadhaar_linking(doc, method=None):
	"""SS Code Sec 142 — UAN must be linked to Aadhaar for active employees.

	Soft warning (msgprint) rather than throw — we don't want to block
	Employee saves over a documentation requirement.
	"""
	if not int(_hr_setting("enable_uan_aadhaar_validation", 1)):
		return

	# UAN custom field is set up in Phase 1; if not present, exit cleanly.
	uan = getattr(doc, "uan_number", None)
	if not uan:
		return

	# If the seeding field isn't on this site yet (code deployed ahead of the
	# migrate that provisions it via setup.get_custom_fields), stay silent —
	# nagging the user to "update UAN Aadhaar Seeding Status" when there is no
	# such field to update is just noise. It self-heals on the next migrate.
	if not frappe.get_meta("Employee").get_field("uan_seeding_status"):
		return

	status = getattr(doc, "uan_seeding_status", None) or "Not Seeded"
	if status != "Not Seeded":
		return

	if (doc.status or "Active") != "Active":
		return

	# once, when it comes up: not at every paper HR files on the record
	if not doc.is_new() and not any(
		doc.has_value_changed(field) for field in ("uan_number", "uan_seeding_status", "status")
	):
		return

	# Only warn after the employee has been on the rolls for >30 days
	doj = doc.date_of_joining
	if not doj:
		return
	try:
		tenure_days = date_diff(today(), getdate(doj))
	except Exception:
		return
	if tenure_days < 30:
		return

	frappe.msgprint(
		_(
			"UAN {0} is set but not yet seeded with Aadhaar — required under SS Code Sec 142. "
			"Please update <b>UAN Aadhaar Seeding Status</b> once the seeding is confirmed."
		).format(uan),
		title=_("UAN Aadhaar Linking"),
		indicator="orange",
	)
