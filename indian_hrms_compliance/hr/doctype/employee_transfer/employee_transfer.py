# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.document import Document
from frappe.permissions import add_user_permission, remove_user_permission
from frappe.utils import cstr, getdate

from indian_hrms_compliance.hr.employee_lock import approved_change, check_property_rows, movable
from indian_hrms_compliance.hr.joiner_gate import approved_path
from indian_hrms_compliance.hr.utils import change_managers, update_employee_work_history
from indian_hrms_compliance.hr.virtual_employee import virtual_records_of

# what a move to another company changes besides the rows of the transfer
LEFT_BEHIND = ("date_of_joining", "reports_to", "department")


class EmployeeTransfer(Document):
	def validate(self):
		# a new Employee ID may come with another login; everything else of the person stays
		check_property_rows(self.transfer_details, may_move_login=self.create_new_employee_id)

	def before_submit(self):
		if getdate(self.transfer_date) > getdate():
			frappe.throw(
				_("Employee Transfer cannot be submitted before Transfer Date"),
				frappe.DocstatusTransitionError,
			)

	def on_submit(self):
		employee = frappe.get_doc("Employee", self.employee)
		was = {f: cstr(employee.get(f)) for f in ("user_id", *LEFT_BEHIND)}
		if self.create_new_employee_id:
			new_employee = frappe.copy_doc(employee)
			new_employee.name = None
			# hired once, on the old record: a second one would fill a second position
			new_employee.job_offer = new_employee.job_requisition = new_employee.job_applicant = None
			new_employee.employee_number = None
			new_employee = update_employee_work_history(
				new_employee, self.transfer_details, date=self.transfer_date
			)
			if self.moves_company():
				new_employee.internal_work_history = []
				self.enter_new_company(new_employee)
			# the old record ends first: a person has one live record, and one primary employer
			ended = {"relieving_date": self.transfer_date, "status": "Left"}
			if employee.user_id and not self.validate_user_in_details():
				new_employee.user_id = employee.user_id
				ended["user_id"] = ""
			employee.db_set(ended)
			# the same person moving company, not a joiner (hr/joiner_gate.py)
			with approved_path():
				new_employee.insert()
			self.db_set("new_employee_id", new_employee.name)
			was["team"] = self.hand_over_team(
				was["reports_to"] if self.moves_company() else new_employee.name
			)
			self.move_virtual_records(new_employee)
		else:
			employee = update_employee_work_history(employee, self.transfer_details, date=self.transfer_date)
			if self.moves_company():
				# a manager has reports in their own company only
				was["team"] = self.hand_over_team(was["reports_to"])
				self.enter_new_company(employee)
			with approved_change():
				employee.save()
			was["opened"] = self.open_new_company(employee)
		self.db_set("undo_details", frappe.as_json(was), update_modified=False)

	def moves_company(self) -> bool:
		return bool(self.new_company) and self.company != self.new_company

	def enter_new_company(self, employee):
		"""The manager and the department stay behind, unless the transfer names those of the
		new company."""
		employee.company = self.new_company
		employee.date_of_joining = self.transfer_date
		for field, doctype in (("reports_to", "Employee"), ("department", "Department")):
			company = employee.get(field) and frappe.db.get_value(doctype, employee.get(field), "company")
			if company and company != self.new_company:
				employee.set(field, None)

	def open_new_company(self, employee) -> bool:
		"""A login limited to its company (ERPNext does it when the login is linked) gets the new
		one too, or the person would not see their own requests there."""
		limited = {"user": employee.user_id, "allow": "Company"}
		if not (
			self.moves_company()
			and employee.user_id
			and frappe.db.exists("User Permission", limited)
			and not frappe.db.exists("User Permission", {**limited, "for_value": self.new_company})
		):
			return False
		add_user_permission("Company", self.new_company, employee.user_id, ignore_permissions=True)
		return True

	def hand_over_team(self, new_manager) -> dict:
		"""Nobody reports to a record that has left, or to somebody in another company."""
		team = frappe.get_all(
			"Employee", filters={"reports_to": self.employee, "status": "Active"}, pluck="name"
		)
		if not team:
			return {}
		if not new_manager or frappe.db.get_value("Employee", new_manager, "status") != "Active":
			frappe.throw(
				_("{0} employees still report to {1}. Give them another manager first.").format(
					len(team), self.employee_name or self.employee
				),
				title=_("Team without a manager"),
			)
		change_managers(dict.fromkeys(team, new_manager))
		return dict.fromkeys(team, new_manager)

	def move_virtual_records(self, new_employee):
		"""They stand for the person, who goes on under the new Employee ID. One in the company
		the person now really works for is not needed any more."""
		for name in virtual_records_of(self.employee):
			company = frappe.db.get_value("Employee", name, "company")
			frappe.db.set_value(
				"Employee",
				name,
				{"virtual_of": new_employee.name}
				if company != new_employee.company
				else {"status": "Left", "relieving_date": self.transfer_date},
			)

	def give_back(self, new_employee: str):
		"""The new Employee ID is being deleted, to cancel this: whoever reports to it and the
		virtual records return to the old one."""
		team = frappe.get_all(
			"Employee", filters={"reports_to": new_employee, "status": "Active"}, pluck="name"
		)
		change_managers(dict.fromkeys(team, self.employee))
		for name in virtual_records_of(new_employee, open_only=False):
			frappe.db.set_value("Employee", name, "virtual_of", self.employee)

	def on_cancel(self):
		was = frappe.parse_json(self.get("undo_details") or "{}")
		employee = frappe.get_doc("Employee", self.employee)
		if self.create_new_employee_id:
			if self.new_employee_id:
				frappe.throw(
					_("Please delete the Employee {0} to cancel this document").format(
						f"<a href='/app/Form/Employee/{self.new_employee_id}'>{self.new_employee_id}</a>"
					)
				)
			# mark the employee as active
			employee.status = "Active"
			employee.relieving_date = ""
			if was.get("user_id") and not frappe.db.exists(
				"Employee", {"user_id": was["user_id"], "status": "Active"}
			):
				employee.user_id = was["user_id"]
		else:
			with approved_change():
				employee = update_employee_work_history(
					employee, movable(self.transfer_details), date=self.transfer_date, cancel=True
				)
		if self.moves_company():
			employee.company = self.company
			for field in LEFT_BEHIND:
				if was.get(field):
					employee.set(field, was[field])
		with approved_change():
			employee.save()
		if was.get("opened"):
			remove_user_permission("Company", self.new_company, employee.user_id, ignore_permissions=True)
		change_managers(
			{
				name: self.employee
				for name, manager in (was.get("team") or {}).items()
				if frappe.db.get_value("Employee", name, "reports_to") == manager
			}
		)

	def validate_user_in_details(self):
		for item in self.transfer_details:
			if item.fieldname == "user_id" and item.new != item.current:
				return True
		return False
