# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _, bold
from frappe.model.document import Document

from indian_hrms_compliance.hr.employee_access import as_employee_only


class EmployeeGrievance(Document):
	def validate(self):
		self.refuse_whom_it_names()

	def refuse_whom_it_names(self):
		"""Somebody in HR, or a manager it was sent to, does not work on a grievance about
		themselves: not even to take their own name out of it."""
		before = self.get_doc_before_save() or (None if self.is_new() else self)
		named = before and before.employee_responsible
		if (
			named
			and named != before.raised_by
			and frappe.db.get_value("Employee", named, "user_id") == frappe.session.user
		):
			frappe.throw(
				_("This grievance names you, so someone else looks into it."),
				frappe.PermissionError,
				title=_("Not Permitted"),
			)

	def on_trash(self):
		self.refuse_whom_it_names()
		if self.status != "Open" and as_employee_only(self.doctype, frappe.session.user):
			frappe.throw(_("This grievance is being looked into, so it stays on record."), frappe.PermissionError)

	def on_submit(self):
		if self.status not in ["Invalid", "Resolved"]:
			frappe.throw(
				_("Only Employee Grievance with status {0} or {1} can be submitted").format(
					bold(_("Invalid")), bold(_("Resolved"))
				)
			)
