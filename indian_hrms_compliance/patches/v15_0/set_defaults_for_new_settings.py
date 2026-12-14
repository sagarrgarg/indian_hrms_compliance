"""Store the defaults of settings added for the HRMS review items.

Frappe does not apply a new field's default to a Single that already exists, so
the forms showed these as blank or off, while the code read a blank draft-payment
setting as on. Only fields with no stored value are set."""

import frappe

FIELDS = {
	"HR Settings": (
		"create_payment_entry_on_approval",
		"missing_attendance_notify_employee",
		"missing_attendance_notify_reporting_manager",
		"missing_attendance_digest_role",
	),
	"Payroll Settings": ("arrear_payout_validity",),
}


def execute():
	for doctype, fieldnames in FIELDS.items():
		meta = frappe.get_meta(doctype)
		stored = frappe.db.get_singles_dict(doctype)
		for fieldname in fieldnames:
			df = meta.get_field(fieldname)
			if not df or df.default in (None, "") or stored.get(fieldname) not in (None, ""):
				continue
			frappe.db.set_single_value(doctype, fieldname, df.default)
