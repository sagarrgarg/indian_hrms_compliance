# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""New employee setup — onboarding orchestration, run by Create Employee on an
Employee Onboarding Application.

setup_new_employee(data) creates, in one go:
  1. Employee (Active) with statutory IDs, reporting manager and approvers.
  2. An enabled User login + Company-scoped User Permission (native
     create_user_permission flag adds Company + Employee permissions).
  3. Salary Structure Assignment with the applicable Income Tax Slab and this tax year's
     opening figures from an earlier employer. Submitted when it is the pay of the accepted
     offer, which the MD approved; otherwise it waits for approval (hr/salary_approval.py).
  4. Leave Policy auto-assignment fires via the Employee activation hook.

Employee, User and the salary assignment are made together or not at all: an employee
is never left without pay worked out (hr/pay_assignment.py). Shift, leave policy and
policy acknowledgements are best-effort (logged, not fatal).
Run from the Employee Setup tab of an Employee Onboarding Application
(create_employee there), so every new employee comes through an application.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_months, cint, flt, getdate

from indian_hrms_compliance.hr import approvers, salary_approval
from indian_hrms_compliance.hr.employee_lock import approved_change

ESS_ROLES = ("Employee", "Employee Self Service")
SETUP_ROLES = ("HR Manager", "HR User", "System Manager")


# Not whitelisted: the only caller is Create Employee on an Employee Onboarding
# Application (hr/joiner_gate.py), never the browser.
def setup_new_employee(data):
	frappe.only_for(SETUP_ROLES)
	if isinstance(data, str):
		data = json.loads(data)
	d = frappe._dict(data or {})

	if not d.first_name:
		frappe.throw(_("First Name is required."))
	if not d.company:
		frappe.throw(_("Company is required."))
	# Mandatory on Employee (employee_master.validate_branch_required); checked
	# here too so HR gets the message before anything is created.
	if not d.branch:
		frappe.throw(_("Branch is required."))
	# every employee but a virtual record is paid through an active salary structure
	if not d.salary_structure or flt(d.base) <= 0:
		frappe.throw(_("A salary structure and a base amount are required."))
	from indian_hrms_compliance.hr.pay_assignment import check_structure_usable

	check_structure_usable(d.salary_structure)
	if d.salary_structure:
		from indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure import (
			structure_allowed_for_branch,
		)

		if not structure_allowed_for_branch(d.salary_structure, d.branch):
			frappe.throw(
				_("Salary Structure {0} is not applicable to Branch {1}.").format(
					frappe.bold(d.salary_structure), frappe.bold(d.branch)
				)
			)
	if not d.gender:
		frappe.throw(_("Gender is required."))
	if not d.date_of_birth:
		frappe.throw(_("Date of Birth is required."))
	if not d.date_of_joining:
		frappe.throw(_("Date of Joining is required."))
	if cint(d.create_user) and not d.user_email:
		frappe.throw(_("User Email is required to create a User login."))
	if not d.leave_policy:
		frappe.throw(_("Leave Policy is required."))
	if not d.default_shift:
		frappe.throw(_("Default Shift is required."))

	log = []
	state = {"welcome_email_failed": False}

	# --- Critical path: Employee + User (atomic) ---
	# Suppress the company-default leave + blanket policy activation hooks for the
	# whole Employee insert/save: the page assigns the Leave Policy and enrols the
	# curated policy set explicitly below, so the hooks must not also fire.
	frappe.flags.in_new_employee_setup = True
	sp_core = "nes_core"
	frappe.db.savepoint(sp_core)
	try:
		emp = _create_employee(d)
		log.append(_("Employee {0} created (Active).").format(emp.name))
		if cint(d.create_user):
			user_name = _create_user(d, emp, state)
			perm = _(" + Company-scoped permission") if cint(d.create_user_permission) else ""
			log.append(_("User {0} created{1}.").format(user_name, perm))
			if state["welcome_email_failed"]:
				log.append(
					_("⚠ Welcome email could not be sent (check the sender Email Account / site encryption key).")
				)
		ssa, approved = _assign_salary(d, emp)
		log.append(
			_("Salary Structure Assignment {0} submitted.").format(ssa.name)
			if approved
			else _("⚠ Salary Structure Assignment {0} waits for approval ({1}). No pay until then.").format(
				ssa.name, approvers.named(approvers.SALARY_ASSIGNMENT)
			)
		)
	except Exception:
		try:
			frappe.db.rollback(save_point=sp_core)
		except Exception:
			pass
		frappe.log_error(title="Employee Setup: core failed", message=frappe.get_traceback())
		raise
	finally:
		frappe.flags.in_new_employee_setup = False

	# --- Best-effort: Shift Assignment (shift is assignment-based, not a field) ---
	if d.default_shift:
		sp_shift = "nes_shift"
		frappe.db.savepoint(sp_shift)
		try:
			sa_name = _assign_shift(d, emp)
			log.append(_("Shift Assignment {0} submitted.").format(sa_name))
		except Exception:
			try:
				frappe.db.rollback(save_point=sp_shift)
			except Exception:
				pass
			frappe.log_error(title="Employee Setup: shift failed", message=frappe.get_traceback())
			log.append(_("⚠ Shift Assignment failed — assign the shift manually (see Error Log)."))

	# --- Best-effort: Leave Policy Assignment (exactly what HR picked) ---
	if d.leave_policy:
		sp_leave = "nes_leave"
		frappe.db.savepoint(sp_leave)
		try:
			lpa_name = _assign_leave_policy(d, emp)
			log.append(_("Leave Policy Assignment {0} submitted.").format(lpa_name))
		except Exception:
			try:
				frappe.db.rollback(save_point=sp_leave)
			except Exception:
				pass
			frappe.log_error(title="Employee Setup: leave policy failed", message=frappe.get_traceback())
			log.append(_("⚠ Leave Policy Assignment failed — assign it manually (see Error Log)."))

	# --- Best-effort: enrol the curated company policies for acknowledgement ---
	policies = d.policies_to_ack
	if isinstance(policies, str):
		policies = json.loads(policies or "[]")
	if policies:
		sp_ack = "nes_acks"
		frappe.db.savepoint(sp_ack)
		try:
			from indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy import (
				create_acknowledgements_for_employee,
			)

			n = create_acknowledgements_for_employee(emp.name, only_policies=policies)
			log.append(
				_("Queued {0} policy acknowledgement(s).").format(n)
				if n
				else _("No new policy acknowledgements were needed.")
			)
		except Exception:
			try:
				frappe.db.rollback(save_point=sp_ack)
			except Exception:
				pass
			frappe.log_error(title="Employee Setup: policy acks failed", message=frappe.get_traceback())
			log.append(_("⚠ Policy acknowledgements failed — see Error Log."))

	# Launched from a self-service onboarding application? Close the loop.
	if d.onboarding_application:
		from indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application import (
			mark_converted,
		)

		notes = mark_converted(d.onboarding_application, emp.name)
		log.append(_("Onboarding application {0} marked Converted.").format(d.onboarding_application))
		log.extend(notes)

	frappe.db.commit()
	return {"employee": emp.name, "user": emp.user_id, "log": log}


def _create_employee(d):
	emp = frappe.new_doc("Employee")
	emp.update(
		{
			"first_name": d.first_name,
			"middle_name": d.middle_name,
			"last_name": d.last_name,
			"company": d.company,
			"department": d.department,
			"branch": d.branch,
			"designation": d.designation,
			"grade": d.grade,
			"date_of_joining": d.date_of_joining,
			"date_of_birth": d.date_of_birth,
			"gender": d.gender,
			"employment_type": d.employment_type,
			"status": "Active",
			"pan_number": d.pan_number,
			"aadhaar_number": d.aadhaar_number,
			"aadhaar_last_4": d.aadhaar_last_4 or ((d.aadhaar_number or "")[-4:] or None),
			"uan_number": d.uan_number,
			"provident_fund_account": d.provident_fund_account,
			"esic_ip_number": d.esic_ip_number,
			"bank_name": d.bank_name,
			"bank_ac_no": d.bank_ac_no,
			"ifsc_code": d.ifsc_code,
			"reports_to": d.reports_to,
			# Persist the chosen Leave Policy as the per-employee override so it
			# sticks for future Fiscal-Year grants (blank falls back to company default).
			"leave_policy": d.leave_policy,
			"leave_approver": d.leave_approver,
			"expense_approver": d.expense_approver,
			"shift_request_approver": d.shift_request_approver,
			# Shift is assignment-based, not a field: a submitted Shift Assignment is
			# created below (best-effort) so attendance/holidays resolve from the Shift
			# Type. Writing Employee.default_shift here would duplicate that source.
			# Setting job_applicant here lets the Employee after_insert cascade mark
			# the linked Job Applicant (and any Job Offer) as Accepted.
			"job_applicant": d.job_applicant or None,
			# the offer the person accepted: the requisition counts them as joined
			"job_offer": d.get("job_offer") or None,
			"job_requisition": d.get("job_requisition") or None,
			"create_user_permission": 1 if (cint(d.create_user) and cint(d.create_user_permission)) else 0,
		}
	)
	_apply_confirmation(emp, d)
	if d.user_email:
		emp.personal_email = d.user_email
		emp.prefered_contact_email = "Personal Email"
	emp.insert()
	return emp


def _apply_confirmation(emp, d):
	"""Set the employee's probation / confirmation state from the setup page.

	On probation: status field stays Active (so payroll/attendance/leave keep
	working) while confirmation_status=Probation flags it, and the expected
	confirmation date is DOJ + the chosen months (held in
	scheduled_confirmation_date, the same field the app's probation schedule
	hook uses). Otherwise, if HR supplied a Confirmation Date, mark Confirmed.
	"""
	if cint(d.place_on_probation):
		emp.confirmation_status = "Probation"
		months = cint(d.probation_months)
		if months > 0 and d.date_of_joining:
			emp.scheduled_confirmation_date = add_months(getdate(d.date_of_joining), months)
	elif d.final_confirmation_date:
		emp.confirmation_status = "Confirmed"
		emp.final_confirmation_date = getdate(d.final_confirmation_date)


def _open_again(user):
	"""Somebody who worked here before: their login was closed when they left. It opens with the
	roles of an employee only, not with the ones they left with."""
	records = frappe.get_all("Employee", filters={"user_id": user.name}, pluck="status")
	if user.enabled or not records or set(records) != {"Left"}:
		return
	user.enabled = 1
	user.set("roles", [])
	user.save(ignore_permissions=True)


def _create_user(d, emp, state):
	# HR Manager and HR User cannot create a User on their own. setup_new_employee
	# is already limited to SETUP_ROLES, and the login gets only ESS_ROLES, so the
	# User insert and the role add skip the User permission check.
	if frappe.db.exists("User", d.user_email):
		user = frappe.get_doc("User", d.user_email)
		_open_again(user)
	else:
		user = frappe.new_doc("User")
		user.update(
			{
				"email": d.user_email,
				"first_name": d.first_name,
				"middle_name": d.middle_name,
				"last_name": d.last_name,
				"enabled": 1,
				"user_type": "System User",
				"send_welcome_email": 0,  # sent best-effort after linking
				"gender": d.gender,
				"birth_date": d.date_of_birth,
			}
		)
		before = len(frappe.local.message_log)
		user.insert(ignore_permissions=True)
		# Frappe warns that the new login has no roles. ESS_ROLES are added below,
		# once the employee is linked, so that warning would only mislead HR.
		no_roles = _("Newly created user {0} has no roles enabled.").format(frappe.bold(user.name))
		frappe.local.message_log[before:] = [
			m for m in frappe.local.message_log[before:] if m.get("message") != no_roles
		]

	# Link the employee FIRST: validate_employee_role strips Employee/ESS roles
	# from any User not mapped to an Employee. Linking also adds the native
	# Company + Employee User Permissions (create_user_permission).
	emp.user_id = user.name
	with approved_change():
		emp.save()

	roles = [r for r in ESS_ROLES if frappe.db.exists("Role", r)]
	if roles:
		user.reload()
		user.flags.ignore_permissions = True
		user.add_roles(*roles)

	if cint(d.send_welcome_email):
		try:
			user.reload()
			user.send_welcome_mail_to_user()
		except Exception:
			state["welcome_email_failed"] = True
			frappe.log_error(title="Employee Setup: welcome email failed", message=frappe.get_traceback())
	return user.name


def _assign_salary(d, emp):
	from_date = d.payroll_effective_date or d.date_of_joining
	ssa = frappe.new_doc("Salary Structure Assignment")
	ssa.employee = emp.name
	ssa.salary_structure = d.salary_structure
	ssa.company = d.company
	ssa.from_date = from_date
	if d.base:
		ssa.base = flt(d.base)
	ssa.income_tax_slab = d.income_tax_slab or _default_income_tax_slab(
		d.company, from_date, frappe.get_cached_value("Salary Structure", d.salary_structure, "currency")
	)
	# salary and tax from an earlier employer since 1 April, so this year's tax is right
	ssa.taxable_earnings_till_date = flt(d.taxable_earnings_till_date)
	ssa.tax_deducted_till_date = flt(d.tax_deducted_till_date)
	ssa.insert()
	return ssa, salary_approval.assign_joiner(ssa, d.job_offer)


def _assign_shift(d, emp):
	"""Create + submit a Shift Assignment from the joining date (open-ended).

	The shift is the single source for attendance processing and holidays (via
	Shift Type.holiday_list), replacing the old Employee.default_shift field.
	"""
	sa = frappe.new_doc("Shift Assignment")
	sa.employee = emp.name
	sa.shift_type = d.default_shift
	sa.company = d.company
	sa.start_date = d.date_of_joining
	sa.status = "Active"
	sa.insert()
	sa.submit()
	return sa.name


def _assign_leave_policy(d, emp):
	"""Create + submit a Leave Policy Assignment for the policy HR picked.

	Leave Period based when a period is chosen (the controller derives the
	effective dates from it); otherwise Joining Date based (dates derived from
	the employee's DOJ). Submitting cascades into Leave Allocations.
	"""
	from indian_hrms_compliance.hr.doctype.leave_policy_assignment.leave_policy_assignment import (
		create_assignment,
	)

	data = frappe._dict(leave_policy=d.leave_policy, carry_forward=0)
	if d.leave_period:
		data.assignment_based_on = "Leave Period"
		data.leave_period = d.leave_period
	else:
		data.assignment_based_on = "Joining Date"
	assignment = create_assignment(emp.name, data)
	assignment.submit()
	return assignment.name


def _default_income_tax_slab(company, on_date, currency):
	slabs = frappe.get_all(
		"Income Tax Slab",
		filters={"docstatus": 1, "disabled": 0, "currency": currency, "effective_from": ("<=", on_date)},
		or_filters=[{"company": company}, {"company": ("in", ("", None))}],
		fields=["name", "company", "effective_from"],
		# of one year's slabs, the new regime: it applies to whoever has not chosen the old one
		order_by="effective_from desc, allow_tax_exemption asc",
	)
	if not slabs:
		return None
	for s in slabs:
		if s.company == company:
			return s.name
	return slabs[0].name


@frappe.whitelist()
def get_setup_defaults(company: str | None = None, branch: str | None = None) -> dict:
	"""Defaults the Employee Setup tab prefills: the Leave Policy of the state of
	the branch, else the company's, + Leave Period, a suggested probation length (from HR
	Settings), and the company's Active acknowledgement-requiring policies to
	offer (pre-checked) for the new joiner."""
	frappe.only_for(SETUP_ROLES)
	out = {"leave_policy": None, "leave_period": None, "probation_months": None, "policies": []}
	if not company:
		return out

	from indian_hrms_compliance.api.governance import _assert_company_in_scope
	from indian_hrms_compliance.hr.leave_period_setup import get_current_leave_period
	from indian_hrms_compliance.hr.state_rules import leave_policy_for

	_assert_company_in_scope(company)
	out["leave_policy"] = leave_policy_for(company, branch)
	# Leave period is derived from the Fiscal Year (India), not a company field.
	out["leave_period"] = get_current_leave_period()

	days = cint(frappe.db.get_single_value("HR Settings", "default_probation_period_days"))
	if days > 0:
		out["probation_months"] = max(1, round(days / 30))

	from indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy import policies_to_acknowledge

	out["policies"] = policies_to_acknowledge(company)
	return out
