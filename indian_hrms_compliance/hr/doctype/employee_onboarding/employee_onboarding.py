# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _

from indian_hrms_compliance.controllers.employee_boarding_controller import EmployeeBoardingController
from indian_hrms_compliance.hr import onboarding_hub


# kept here for code that imports it from the doctype
IncompleteTaskError = onboarding_hub.IncompleteTaskError


class EmployeeOnboarding(EmployeeBoardingController):
	def validate(self):
		super().validate()
		onboarding_hub.check_offer(self)
		self.set_employee()
		self.validate_duplicate_employee_onboarding()

	def set_employee(self):
		if not self.employee:
			self.employee = frappe.db.get_value("Employee", {"job_applicant": self.job_applicant}, "name")

	def validate_duplicate_employee_onboarding(self):
		emp_onboarding = frappe.db.exists(
			"Employee Onboarding", {"job_applicant": self.job_applicant, "docstatus": ("!=", 2)}
		)
		if emp_onboarding and emp_onboarding != self.name:
			frappe.throw(
				_("Employee Onboarding: {0} already exists for Job Applicant: {1}").format(
					frappe.bold(emp_onboarding), frappe.bold(self.job_applicant)
				)
			)

	def on_submit(self):
		"""Frappe HR starts the project on the joining date; tasks before the joining date
		then break ERPNext's rule that a task starts within its project. Here the project
		starts when the onboarding does."""
		project = frappe.get_doc(
			{
				"doctype": "Project",
				"project_name": _(self.doctype) + " : " + self.job_applicant,
				"expected_start_date": self.boarding_begins_on or self.date_of_joining,
				"department": self.department,
				"company": self.company,
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		self.db_set("project", project.name)
		self.db_set("boarding_status", "Pending")
		self.reload()
		self.create_task_and_notify_user()

	def on_update_after_submit(self):
		self.create_task_and_notify_user()

	def create_task_and_notify_user(self):
		# each task goes to whoever its row's rule finds for this hire (hr/onboarding_hub.py)
		onboarding_hub.create_tasks(self)

	def get_holiday_list(self):
		"""Before the employee exists: the company's holiday list, if it has one. Without
		one the task dates are not moved off holidays."""
		if self.employee:
			return super().get_holiday_list()
		return self.holiday_list

	def before_cancel(self):
		onboarding_hub.check_may_cancel(self)

	def on_cancel(self):
		super().on_cancel()

	def on_trash(self):
		onboarding_hub.release_form(self)

	@frappe.whitelist()
	def mark_onboarding_as_completed(self):
		for activity in self.activities:
			frappe.db.set_value("Task", activity.task, "status", "Completed")
		frappe.db.set_value("Project", self.project, "status", "Completed")
		self.boarding_status = "Completed"
		self.save()

