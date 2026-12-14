# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""One row per employee with the identity and statutory details HR files and
audits against: code, name, birth and joining dates, father or spouse name,
location (branch), UAN and ESI numbers."""

import frappe
from frappe import _

from indian_hrms_compliance.hr.day_counts import get_employees

# (fieldname, label, fieldtype, options, width); custom fields are skipped on a
# site that does not have them yet.
COLUMNS = (
	("name", _("Employee Code"), "Link", "Employee", 130),
	("employee_name", _("Employee Name"), "Data", None, 180),
	("gender", _("Gender"), "Data", None, 80),
	("date_of_birth", _("Date of Birth"), "Date", None, 110),
	("date_of_joining", _("Date of Joining"), "Date", None, 110),
	("father_spouse_relation", _("Relation"), "Data", None, 90),
	("father_or_husband_name", _("Relation Name"), "Data", None, 170),
	("branch", _("Location (Branch)"), "Link", "Branch", 140),
	("department", _("Department"), "Link", "Department", 140),
	("designation", _("Designation"), "Link", "Designation", 140),
	("uan_number", _("UAN No."), "Data", None, 130),
	("esic_ip_number", _("ESI No."), "Data", None, 130),
	("status", _("Status"), "Data", None, 80),
	("relieving_date", _("Relieving Date"), "Date", None, 110),
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	meta = frappe.get_meta("Employee")
	columns = [
		{"fieldname": f, "label": label, "fieldtype": ft, "options": opts, "width": width}
		for f, label, ft, opts, width in COLUMNS
		if f in ("name", "status") or meta.has_field(f)
	]
	data = get_employees(
		filters,
		[c["fieldname"] for c in columns],
		include_virtual=bool(filters.get("include_virtual_employees")),
	)
	return columns, data
