# Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, get_link_to_form

from indian_hrms_compliance.hr.doctype.appraisal_cycle.appraisal_cycle import validate_active_appraisal_cycle
from indian_hrms_compliance.hr.utils import validate_active_employee
from indian_hrms_compliance.mixins.appraisal import AppraisalMixin


HR_ROLES = {"HR Manager", "HR User", "System Manager"}


class EmployeePerformanceFeedback(Document, AppraisalMixin):
	def validate(self):
		validate_active_appraisal_cycle(self.appraisal_cycle)
		self.check_writer()

		self.validate_employee()
		self.validate_appraisal()
		self.validate_total_weightage("feedback_ratings", "Feedback Ratings")
		self.set_total_score()

	def before_cancel(self):
		self.check_writer()
		self.check_appraisal_is_open()

	def check_writer(self):
		"""It counts in somebody's score: the reviewer writes and cancels their own, and HR those
		of others. Nobody touches one about themselves."""
		user = frappe.session.user
		users = dict(
			frappe.get_all(
				"Employee",
				filters={"name": ("in", [self.employee, self.reviewer])},
				fields=["name", "user_id"],
				as_list=True,
			)
		)
		if users.get(self.employee) == user or (
			users.get(self.reviewer) != user and not HR_ROLES & set(frappe.get_roles(user))
		):
			frappe.throw(
				_("Only the reviewer or HR writes or cancels this feedback."), frappe.PermissionError
			)

	def check_appraisal_is_open(self):
		if frappe.db.get_value("Appraisal", self.appraisal, "docstatus") == 1:
			frappe.throw(
				_("Appraisal {0} is submitted: its score does not change any more.").format(self.appraisal)
			)

	def on_submit(self):
		self.update_avg_feedback_score_in_appraisal()

	def on_cancel(self):
		self.update_avg_feedback_score_in_appraisal()

	def validate_employee(self):
		if self.employee == self.reviewer:
			frappe.throw(
				_("Employees cannot give feedback to themselves. Use {0} instead: {1}").format(
					frappe.bold(_("Self Appraisal")), get_link_to_form("Appraisal", self.appraisal)
				)
			)

		validate_active_employee(self.employee)
		validate_active_employee(self.reviewer)

	def validate_appraisal(self):
		employee = frappe.db.get_value("Appraisal", self.appraisal, "employee")

		if employee != self.employee:
			frappe.throw(
				_("Appraisal {0} does not belong to Employee {1}").format(self.appraisal, self.employee)
			)
		self.check_appraisal_is_open()

	def set_total_score(self):
		total = 0
		for entry in self.feedback_ratings:
			score = flt(entry.rating) * 5 * flt(entry.per_weightage / 100)
			total += flt(score)

		self.total_score = flt(total, self.precision("total_score"))

	def update_avg_feedback_score_in_appraisal(self):
		if not self.appraisal:
			return

		appraisal = frappe.get_doc("Appraisal", self.appraisal)
		appraisal.calculate_avg_feedback_score(update=True)

	@frappe.whitelist()
	def set_feedback_criteria(self):
		if not self.appraisal:
			return

		template = frappe.db.get_value("Appraisal", self.appraisal, "appraisal_template")

		self.set("feedback_ratings", [])
		# an appraisal made from the monthly scores may have no template
		for entry in frappe.get_doc("Appraisal Template", template).rating_criteria if template else []:
			self.append(
				"feedback_ratings",
				{
					"criteria": entry.criteria,
					"per_weightage": entry.per_weightage,
				},
			)

		return self
