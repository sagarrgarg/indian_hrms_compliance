# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe.utils import cstr

from indian_hrms_compliance.hr.employee_lock import start_from_today
from indian_hrms_compliance.setup import seed_hiring_roles, sync_custom_fields


def execute():
	"""An Employee is changed only by an approved request from here on (hr/employee_lock.py).

	- today's logins and bank accounts are the starting point later changes are compared with;
	- payslips get the IFSC of the account they hold, when that is still the employee's;
	- requests already waiting are the employees' own: they go to the HR Head or Director;
	- family and education can be asked for in the app, unless the list was changed by hand.
	"""
	seed_hiring_roles()
	sync_custom_fields()
	start_from_today()
	give_payslips_their_ifsc()
	sort_waiting_requests()
	offer_family_and_education()


def give_payslips_their_ifsc():
	accounts = {
		e.name: e
		for e in frappe.get_all(
			"Employee", filters={"ifsc_code": ("is", "set")}, fields=["name", "bank_ac_no", "ifsc_code"]
		)
	}
	slips = frappe.get_all(
		"Salary Slip",
		filters={"docstatus": ("<", 2), "ifsc_code": ("is", "not set"), "bank_account_no": ("is", "set")},
		fields=["name", "employee", "bank_account_no"],
	)
	for slip in slips:
		account = accounts.get(slip.employee)
		if account and cstr(slip.bank_account_no).strip() == cstr(account.bank_ac_no).strip():
			frappe.db.set_value("Salary Slip", slip.name, "ifsc_code", account.ifsc_code, update_modified=False)


def sort_waiting_requests():
	from indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request import (
		BY_EMPLOYEE,
		JOB,
		PERSON,
		THE_APPROVER,
		group_of,
	)

	for request in frappe.get_all(
		"Employee Profile Change Request",
		filters={"status": "Submitted", "waits_for": ("is", "not set")},
		fields=["name", "owner"],
	):
		fields = frappe.get_all(
			"Employee Profile Change Item", filters={"parent": request.name}, pluck="fieldname"
		)
		frappe.db.set_value(
			"Employee Profile Change Request",
			request.name,
			{
				"raised_by": request.owner,
				"raised_side": BY_EMPLOYEE,
				"change_group": JOB if all(group_of(f) == JOB for f in fields) else PERSON,
				"waits_for": THE_APPROVER,
			},
			update_modified=False,
		)


def offer_family_and_education():
	from indian_hrms_compliance.patches.v15_0.nativize_hr_settings_seed import DEFAULT_EDITABLE_TEXT

	field = "self_editable_employee_fields"
	listed = frappe.db.get_single_value("HR Settings", field) or ""
	if listed.split() == DEFAULT_EDITABLE_TEXT.split():
		listed = f"{listed.rstrip()}\n\n# Family and education\nfamily_members\neducation\n"
		frappe.db.set_single_value("HR Settings", field, listed, update_modified=False)
