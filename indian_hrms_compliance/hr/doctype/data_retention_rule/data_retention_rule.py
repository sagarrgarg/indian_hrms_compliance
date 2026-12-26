# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Data Retention Rule — drives the weekly DPDP purge scheduler.

Phase 6D. Per DPDP Sec 8(7) — Data Fiduciary must erase personal data
when the purpose has been served, UNLESS retention is required by law.
The HR-default of 8 years (Companies Act 2013 + Income Tax Act records
retention) is encoded as the global default; per-doctype rules can
override.
"""

import frappe
from frappe import _
from frappe.model.document import Document


class DataRetentionRule(Document):
	def validate(self):
		if self.field_or_record == "Field-Level" and not self.field_name:
			frappe.throw(_("Field Name is required for Field-Level scope."))
		if (self.retention_period_years or 0) <= 0:
			frappe.throw(_("Retention Period (Years) must be positive."))
		if self.applicable_when_condition and ";" in self.applicable_when_condition:
			frappe.throw(_("SQL WHERE fragment must not contain ';'."))
		if self.doctype_name:
			self.validate_reach()

	def validate_reach(self):
		"""The rule runs as the system, past every permission: it is for the records of people,
		and what it selects by SQL is written by a System Manager."""
		meta = frappe.get_meta(self.doctype_name)
		if meta.module not in ("HR", "Payroll") and self.doctype_name != "Employee":
			frappe.throw(_("A retention rule is for a record of HR or Payroll, or for the Employee."))
		if self.field_or_record == "Field-Level" and not meta.has_field(self.field_name):
			frappe.throw(_("{0} has no field {1}.").format(_(self.doctype_name), self.field_name))
		if (
			self.applicable_when_condition
			and self.has_value_changed("applicable_when_condition")
			and "System Manager" not in frappe.get_roles()
		):
			frappe.throw(_("Only a System Manager writes the SQL condition."), frappe.PermissionError)
		if (
			meta.is_submittable
			and self.field_or_record != "Field-Level"
			and self.action_on_expiry in ("Archive", "Delete")
		):
			frappe.msgprint(
				_("Submitted records of {0} are kept: only drafts and cancelled ones are taken away.").format(
					_(self.doctype_name)
				),
				alert=True,
			)
