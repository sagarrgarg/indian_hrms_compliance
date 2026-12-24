# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _

from indian_hrms_compliance.controllers.employee_boarding_controller import EmployeeBoardingController


class EmployeeSeparation(EmployeeBoardingController):
	def before_insert(self):
		# Retired: the Exit Request has the approval, the clearance, the last day and the
		# settlement. The existing ones can be finished; they no longer set a relieving date.
		frappe.throw(
			_("Employee Separation is now part of the Exit Request. Raise an Exit Request for {0}.").format(
				self.employee_name or self.employee
			),
			title=_("Use Exit Request"),
		)

	def validate(self):
		super().validate()

	def on_submit(self):
		super().on_submit()

	def on_update_after_submit(self):
		self.create_task_and_notify_user()

	def on_cancel(self):
		super().on_cancel()
