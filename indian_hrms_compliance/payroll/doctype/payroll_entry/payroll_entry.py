# Copyright (c) 2017, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json

from dateutil.relativedelta import relativedelta

import frappe
from frappe import _
from frappe.desk.reportview import get_match_cond
from frappe.model.document import Document
from frappe.query_builder.functions import Coalesce, Count, Sum
from frappe.utils import (
	DATE_FORMAT,
	add_days,
	add_to_date,
	cint,
	comma_and,
	cstr,
	date_diff,
	flt,
	get_first_day,
	get_link_to_form,
	getdate,
	strip_html,
)

import erpnext
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
	get_accounting_dimensions,
)
from erpnext.accounts.utils import get_fiscal_year

from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip_loan_utils import if_lending_app_installed
from indian_hrms_compliance.payroll.doctype.salary_withholding.salary_withholding import link_bank_entry_in_salary_withholdings
from indian_hrms_compliance.utils.holiday_list import (
	clip_holiday_list_ranges,
	get_holiday_list_ranges_for_employees,
	get_holidays_in_ranges_map,
)


class PayrollEntry(Document):
	def autoname(self):
		"""Name as PE-{company abbr}-{FY}-#### (e.g. PE-GGIL-27-0001; FY = 2-digit end year).

		Frappe naming can't derive a company's abbreviation from the company field,
		so build the key here with the abbr, then let make_autoname resolve the
		.FY. token (via the naming hook) and the per-(company, FY) counter. A
		custom autoname Property Setter, if present, wins — this is the default.
		"""
		if frappe.db.exists("Property Setter", {"doc_type": "Payroll Entry", "property": "autoname"}):
			return
		from frappe.model.naming import make_autoname

		abbr = (frappe.get_cached_value("Company", self.company, "abbr") if self.company else None) or (
			self.company or ""
		)
		# Name as {company abbr}/{FY2}/{MM}/#### based on the run's period. Any
		# failure falls back to the previous PE-{abbr}-{FY}-#### scheme so the run
		# can always be named.
		try:
			from indian_hrms_compliance.utils.naming import fy_short

			d = getdate(self.start_date or self.posting_date)
			self.name = make_autoname(f"{abbr}/{fy_short(d)}/{d.strftime('%m')}/.#.")
		except Exception:
			frappe.log_error(title="Payroll Entry autoname fallback", message=frappe.get_traceback())
			self.name = make_autoname(f"PE-{abbr}-.FY.-.####.", doc=self)

	def onload(self):
		if self.docstatus != 1:
			return

		# what the buttons go by: a run may have both, when a slip could not be submitted
		slips = {"payroll_entry": self.name}
		self.set_onload("submitted_ss", bool(frappe.db.exists("Salary Slip", {**slips, "docstatus": 1})))
		self.set_onload("draft_ss", bool(frappe.db.exists("Salary Slip", {**slips, "docstatus": 0})))

	def validate(self):
		self.number_of_employees = len(self.employees)
		self.set_status()

	def set_status(self, status=None, update=False):
		if not status:
			status = {0: "Draft", 1: "Submitted", 2: "Cancelled"}[self.docstatus or 0]

		if update:
			self.db_set("status", status)
		else:
			self.status = status

	def before_submit(self):
		self.validate_existing_salary_slips()
		self.validate_payroll_payable_account()
		if self.get_employees_with_unmarked_attendance():
			frappe.throw(_("Cannot submit. Attendance is not marked for some employees."))

	def on_submit(self):
		self.set_status(update=True, status="Submitted")
		self.create_salary_slips()

	def validate_existing_salary_slips(self):
		if not self.employees:
			return

		SalarySlip = frappe.qb.DocType("Salary Slip")
		existing_salary_slips = (
			frappe.qb.from_(SalarySlip)
			.select(SalarySlip.employee, SalarySlip.name)
			.where(
				(SalarySlip.employee.isin([emp.employee for emp in self.employees]))
				& same_pay_period(
					SalarySlip,
					self.start_date,
					self.end_date,
					None if self.salary_slip_based_on_timesheet else self.payroll_frequency,
				)
				& (SalarySlip.docstatus != 2)
			)
		).run(as_dict=True)

		if len(existing_salary_slips):
			msg = _("Salary Slip already exists for {0} for the given dates").format(
				comma_and([frappe.bold(d.employee) for d in existing_salary_slips])
			)
			msg += "<br><br>"
			msg += _("Reference: {0}").format(
				comma_and([get_link_to_form("Salary Slip", d.name) for d in existing_salary_slips])
			)
			frappe.throw(
				msg,
				title=_("Duplicate Entry"),
			)

	def validate_payroll_payable_account(self):
		if frappe.db.get_value("Account", self.payroll_payable_account, "account_type"):
			frappe.throw(
				_(
					"Account type cannot be set for payroll payable account {0}, please remove and try again"
				).format(frappe.bold(get_link_to_form("Account", self.payroll_payable_account)))
			)

	def on_discard(self):
		# Frappe v16's Discard sets docstatus 2 on a draft; keep status in step (v15 never calls this)
		self.db_set("status", "Cancelled")

	def on_cancel(self):
		self.ignore_linked_doctypes = ("GL Entry", "Salary Slip", "Journal Entry")

		self.delete_linked_salary_slips()
		self.cancel_linked_journal_entries()

		# reset flags & update status
		self.db_set("salary_slips_created", 0)
		self.db_set("salary_slips_submitted", 0)
		self.set_status(update=True, status="Cancelled")
		self.db_set("error_message", "")

	def cancel(self):
		if len(self.get_linked_salary_slips()) > 50:
			msg = _("Payroll Entry cancellation is queued. It may take a few minutes")
			msg += "<br>"
			msg += _(
				"In case of any error during this background process, the system will add a comment about the error on this Payroll Entry and revert to the Submitted status"
			)
			frappe.msgprint(
				msg,
				indicator="blue",
				title=_("Cancellation Queued"),
			)
			self.queue_action("cancel", timeout=3000)
		else:
			self._cancel()

	def delete_linked_salary_slips(self):
		salary_slips = self.get_linked_salary_slips()

		# cancel & delete salary slips
		for salary_slip in salary_slips:
			if salary_slip.docstatus == 1:
				frappe.get_doc("Salary Slip", salary_slip.name).cancel()
			frappe.delete_doc("Salary Slip", salary_slip.name)

	def cancel_linked_journal_entries(self):
		journal_entries = frappe.get_all(
			"Journal Entry Account",
			{"reference_type": self.doctype, "reference_name": self.name, "docstatus": 1},
			pluck="parent",
			distinct=True,
		)

		# cancel Journal Entries
		for je in journal_entries:
			journal_entry_payment_ledgers = frappe.get_all(
				"Payment Ledger Entry",
				{"voucher_type": "Journal Entry", "voucher_no": je, "docstatus": 1},
				distinct=True,
			)
			# cancel linked payment ledger entry
			for pl in journal_entry_payment_ledgers:
				payment_ledger_entry = frappe.get_doc("Payment Ledger Entry", pl)
				payment_ledger_entry.flags.ignore_permissions = True
				payment_ledger_entry.cancel()

			journal_entry = frappe.get_doc("Journal Entry", je)
			journal_entry.flags.ignore_permissions = True
			journal_entry.cancel()

	def cancel_linked_payment_ledger_entries(self):
		payment_ledgers = frappe.get_all(
			"Payment Ledger Entry",
			{"against_voucher_type": self.doctype, "against_voucher_no": self.name, "docstatus": 1},
			distinct=True,
		)

		# cancel payment ledger entry
		for pl in payment_ledgers:
			payment_ledger_entry = frappe.get_doc("Payment Ledger Entry", pl)
			payment_ledger_entry.flags.ignore_permissions = True
			payment_ledger_entry.cancel()

	def get_linked_salary_slips(self):
		return frappe.get_all("Salary Slip", {"payroll_entry": self.name}, ["name", "docstatus"])

	def make_filters(self):
		filters = frappe._dict(
			company=self.company,
			branch=self.branch,
			department=self.department,
			designation=self.designation,
			grade=self.grade,
			currency=self.currency,
			start_date=self.start_date,
			end_date=self.end_date,
			payroll_payable_account=self.payroll_payable_account,
			salary_slip_based_on_timesheet=self.salary_slip_based_on_timesheet,
		)

		if not self.salary_slip_based_on_timesheet:
			filters.update(dict(payroll_frequency=self.payroll_frequency))

		return filters

	@frappe.whitelist()
	def fill_employee_details(self):
		filters = self.make_filters()
		employees = get_employee_list(filters=filters, as_dict=True, ignore_match_conditions=True)
		self.set("employees", [])

		if not employees:
			error_msg = _(
				"No employees found for the mentioned criteria:<br>Company: {0}<br> Currency: {1}<br>Payroll Payable Account: {2}"
			).format(
				frappe.bold(self.company),
				frappe.bold(self.currency),
				frappe.bold(self.payroll_payable_account),
			)
			if self.branch:
				error_msg += "<br>" + _("Branch: {0}").format(frappe.bold(self.branch))
			if self.department:
				error_msg += "<br>" + _("Department: {0}").format(frappe.bold(self.department))
			if self.designation:
				error_msg += "<br>" + _("Designation: {0}").format(frappe.bold(self.designation))
			if self.start_date:
				error_msg += "<br>" + _("Start date: {0}").format(frappe.bold(self.start_date))
			if self.end_date:
				error_msg += "<br>" + _("End date: {0}").format(frappe.bold(self.end_date))
			frappe.throw(error_msg, title=_("No employees found"))

		self.set("employees", employees)
		self.number_of_employees = len(self.employees)
		self.update_employees_with_withheld_salaries()

		return self.get_employees_with_unmarked_attendance()

	def update_employees_with_withheld_salaries(self):
		withheld_salaries = get_salary_withholdings(self.start_date, self.end_date, pluck="employee")

		for employee in self.employees:
			if employee.employee in withheld_salaries:
				employee.is_salary_withheld = 1

	def validate_employees_still_active(self, employees):
		"""An employee made Inactive after being added to this entry fails slip
		creation for the whole batch, and the error names only the first one. Name
		them all before anything is queued."""
		if not employees:
			return
		inactive = frappe.get_all(
			"Employee", filters={"name": ("in", employees), "status": "Inactive"}, pluck="name"
		)
		if inactive:
			frappe.throw(
				_(
					"These employees are now Inactive, so no salary slip can be made for them: {0}. "
					"Remove them from the Employees table, or set them Active, then create the slips again."
				).format(", ".join(get_link_to_form("Employee", e) for e in sorted(inactive))),
				title=_("Inactive Employees"),
			)

	@frappe.whitelist()
	def create_salary_slips(self):
		"""
		Creates salary slip for selected employees if already not created
		"""
		self.check_permission("write")
		if self.docstatus != 1:
			frappe.throw(_("Salary slips are made when the Payroll Entry is submitted."))
		employees = [emp.employee for emp in self.employees]
		self.validate_employees_still_active(employees)

		if employees:
			# Auto-recover Employee Advances: schedule the recovery deductions BEFORE
			# the slips are built so each slip picks up its installment — no manual
			# "Schedule Salary Recovery" click per advance. Idempotent + defensive.
			try:
				from indian_hrms_compliance.hr.doctype.employee_advance.employee_advance import (
					ensure_recoveries_scheduled,
				)

				ensure_recoveries_scheduled(employees, self.company, get_first_day(self.start_date))
			except Exception:
				frappe.log_error(
					title="Auto advance-recovery scheduling failed", message=frappe.get_traceback()
				)

			args = frappe._dict(
				{
					"salary_slip_based_on_timesheet": self.salary_slip_based_on_timesheet,
					"payroll_frequency": self.payroll_frequency,
					"start_date": self.start_date,
					"end_date": self.end_date,
					"company": self.company,
					"posting_date": self.posting_date,
					"deduct_tax_for_unsubmitted_tax_exemption_proof": self.deduct_tax_for_unsubmitted_tax_exemption_proof,
					"payroll_entry": self.name,
					"exchange_rate": self.exchange_rate,
					"currency": self.currency,
				}
			)
			if len(employees) > 30 or frappe.flags.enqueue_payroll_entry:
				self.db_set("status", "Queued")
				frappe.enqueue(
					create_salary_slips_for_employees,
					timeout=3000,
					employees=employees,
					args=args,
					publish_progress=False,
				)
				frappe.msgprint(
					_("Salary Slip creation is queued. It may take a few minutes"),
					alert=True,
					indicator="blue",
				)
			else:
				create_salary_slips_for_employees(employees, args, publish_progress=False)
				# since this method is called via frm.call this doc needs to be updated manually
				self.reload()

	@frappe.whitelist()
	def schedule_advance_recoveries(self):
		"""Manual trigger (button) to schedule Advance Recovery deductions for every
		employee in this run whose advance opted into salary recovery. Same logic that
		runs automatically on Create Salary Slips — exposed for on-demand use. If slips
		already exist, they must be recreated to pick up freshly-scheduled recoveries."""
		self.check_permission("write")
		from indian_hrms_compliance.hr.doctype.employee_advance.employee_advance import (
			ensure_recoveries_scheduled,
		)

		employees = [emp.employee for emp in self.employees]
		scheduled = ensure_recoveries_scheduled(employees, self.company, get_first_day(self.start_date))
		if scheduled:
			frappe.msgprint(
				_("Scheduled advance recovery for {0} advance(s). Recreate the salary slips so the deductions appear.").format(
					len(scheduled)
				),
				indicator="green",
				alert=True,
			)
		else:
			frappe.msgprint(_("No pending advance recoveries to schedule."), indicator="blue", alert=True)
		return scheduled

	@frappe.whitelist()
	def refresh_salary_slips(self):
		"""Delete this run's DRAFT salary slips and rebuild them, so they reflect
		changes made AFTER the slips were first created — corrected attendance,
		newly-scheduled Employee Advance recoveries, or added/edited Additional
		Salary. A draft slip is a point-in-time snapshot and does NOT auto-recompute
		when those inputs change; this button rebuilds it. SUBMITTED slips are never
		touched.

		Safety: the rebuild runs synchronously in THIS transaction via
		create_salary_slips_for_employees, which rolls back on any failure — and
		that rollback also undoes the deletes below, so a failed rebuild leaves the
		original drafts intact. We deliberately do NOT commit the deletes ourselves."""
		self.check_permission("write")
		draft = frappe.get_all(
			"Salary Slip",
			filters={"payroll_entry": self.name, "docstatus": 0},
			fields=["name", "employee"],
		)
		if not draft:
			frappe.msgprint(_("No draft salary slips to update."), indicator="blue", alert=True)
			return {"refreshed": 0}

		employees = [d.employee for d in draft]
		args = frappe._dict(
			{
				"salary_slip_based_on_timesheet": self.salary_slip_based_on_timesheet,
				"payroll_frequency": self.payroll_frequency,
				"start_date": self.start_date,
				"end_date": self.end_date,
				"company": self.company,
				"posting_date": self.posting_date,
				"deduct_tax_for_unsubmitted_tax_exemption_proof": self.deduct_tax_for_unsubmitted_tax_exemption_proof,
				"payroll_entry": self.name,
				"exchange_rate": self.exchange_rate,
				"currency": self.currency,
			}
		)

		# Delete + rebuild as ONE uncommitted unit: nothing is committed until the
		# rebuild succeeds (create_salary_slips_for_employees commits in its finally).
		# If the delete OR the rebuild throws, we roll back — restoring every original
		# draft — and report. So the run is never left half-rebuilt or emptied.
		failed = False
		try:
			for d in draft:
				frappe.delete_doc("Salary Slip", d.name, force=True, ignore_permissions=True)

			# Re-run advance-recovery auto-scheduling so any newly-eligible advance is
			# picked up by the rebuilt slips. Best-effort — never blocks the rebuild.
			try:
				from indian_hrms_compliance.hr.doctype.employee_advance.employee_advance import (
					ensure_recoveries_scheduled,
				)

				ensure_recoveries_scheduled(employees, self.company, get_first_day(self.start_date))
			except Exception:
				frappe.log_error(
					title="Auto advance-recovery scheduling failed (refresh)", message=frappe.get_traceback()
				)

			create_salary_slips_for_employees(employees, args, publish_progress=False)
		except Exception:
			frappe.db.rollback()
			failed = True

		# create_salary_slips_for_employees can also swallow a failure (rolls back +
		# flags the entry Failed) instead of re-raising — cover that path too.
		self.reload()
		if failed or self.status == "Failed":
			frappe.throw(
				_(
					"Could not rebuild the salary slips — your original drafts were kept. "
					"Check the Error Log and the employees' Salary Structure Assignments."
				)
			)
		frappe.msgprint(
			_("Updated {0} draft salary slip(s) with the latest attendance, advances and additional salary.").format(
				len(employees)
			),
			indicator="green",
			alert=True,
		)
		return {"refreshed": len(employees)}

	def get_sal_slip_list(self, ss_status, as_dict=False):
		"""
		Returns list of salary slips based on selected criteria
		"""

		ss = frappe.qb.DocType("Salary Slip")
		ss_list = (
			frappe.qb.from_(ss)
			.select(ss.name, ss.salary_structure)
			.where(
				(ss.docstatus == ss_status)
				& (ss.start_date >= self.start_date)
				& (ss.end_date <= self.end_date)
				& (ss.payroll_entry == self.name)
				& (Coalesce(ss.salary_slip_based_on_timesheet, 0) == self.salary_slip_based_on_timesheet)
			)
		).run(as_dict=as_dict)

		return ss_list

	@frappe.whitelist()
	def submit_salary_slips(self):
		self.check_permission("write")
		salary_slips = self.get_sal_slip_list(ss_status=0)

		if len(salary_slips) > 30 or frappe.flags.enqueue_payroll_entry:
			self.db_set("status", "Queued")
			frappe.enqueue(
				submit_salary_slips_for_employees,
				timeout=3000,
				payroll_entry=self,
				salary_slips=salary_slips,
				publish_progress=False,
			)
			frappe.msgprint(
				_("Salary Slip submission is queued. It may take a few minutes"),
				alert=True,
				indicator="blue",
			)
		else:
			submit_salary_slips_for_employees(self, salary_slips, publish_progress=False)

	def email_salary_slip(self, submitted_ss):
		if frappe.db.get_single_value("Payroll Settings", "email_salary_slip_to_employee"):
			from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import email_each

			email_each(submitted_ss)

	def get_salary_component_account(self, salary_component):
		account = frappe.db.get_value(
			"Salary Component Account",
			{"parent": salary_component, "company": self.company},
			"account",
			cache=True,
		)

		if not account:
			frappe.throw(
				_("Please set account in Salary Component {0}").format(
					get_link_to_form("Salary Component", salary_component)
				)
			)

		return account

	def get_salary_components(self, component_type):
		salary_slips = self.get_sal_slip_list(ss_status=1, as_dict=True)

		if salary_slips:
			ss = frappe.qb.DocType("Salary Slip")
			ssd = frappe.qb.DocType("Salary Detail")
			salary_components = (
				frappe.qb.from_(ss)
				.join(ssd)
				.on(ss.name == ssd.parent)
				.select(
					ssd.salary_component,
					ssd.amount,
					ssd.parentfield,
					ssd.additional_salary,
					ss.salary_structure,
					ss.employee,
				)
				.where(
					(ssd.parentfield == component_type)
					& (ss.name.isin([d.name for d in salary_slips]))
					& (
						(ssd.do_not_include_in_total == 0)
						| ((ssd.do_not_include_in_total == 1) & (ssd.do_not_include_in_accounts == 0))
					)
				)
			).run(as_dict=True)

			return salary_components

	def get_salary_component_total(
		self,
		component_type=None,
		employee_wise_accounting_enabled=False,
	):
		salary_components = self.get_salary_components(component_type)
		if salary_components:
			component_dict = {}

			for item in salary_components:
				if not self.should_add_component_to_accrual_jv(component_type, item):
					continue

				employee_cost_centers = self.get_payroll_cost_centers_for_employee(
					item.employee, item.salary_structure
				)
				employee_advance = self.get_advance_deduction(component_type, item)

				for cost_center, percentage in employee_cost_centers.items():
					amount_against_cost_center = flt(item.amount) * percentage / 100

					if employee_advance:
						self.add_advance_deduction_entry(
							item, amount_against_cost_center, cost_center, employee_advance
						)
					else:
						key = (item.salary_component, cost_center)
						component_dict[key] = component_dict.get(key, 0) + amount_against_cost_center

					if employee_wise_accounting_enabled:
						self.set_employee_based_payroll_payable_entries(
							component_type, item.employee, amount_against_cost_center
						)

			account_details = self.get_account(component_dict=component_dict)

			return account_details

	def should_add_component_to_accrual_jv(self, component_type: str, item: dict) -> bool:
		add_component_to_accrual_jv = True
		if component_type == "earnings":
			is_flexible_benefit, only_tax_impact = frappe.get_cached_value(
				"Salary Component", item["salary_component"], ["is_flexible_benefit", "only_tax_impact"]
			)
			if cint(is_flexible_benefit) and cint(only_tax_impact):
				add_component_to_accrual_jv = False

		return add_component_to_accrual_jv

	def get_advance_deduction(self, component_type: str, item: dict) -> str | None:
		if component_type == "deductions" and item.additional_salary:
			ref_doctype, ref_docname = frappe.db.get_value(
				"Additional Salary",
				item.additional_salary,
				["ref_doctype", "ref_docname"],
			)

			if ref_doctype == "Employee Advance":
				return ref_docname
		return

	def add_advance_deduction_entry(
		self,
		item: dict,
		amount: float,
		cost_center: str,
		employee_advance: str,
	) -> None:
		self._advance_deduction_entries.append(
			{
				"employee": item.employee,
				"account": self.get_salary_component_account(item.salary_component),
				"amount": amount,
				"cost_center": cost_center,
				"reference_type": "Employee Advance",
				"reference_name": employee_advance,
			}
		)

	def set_accounting_entries_for_advance_deductions(
		self,
		accounts: list,
		currencies: list,
		company_currency: str,
		accounting_dimensions: list,
		precision: int,
		payable_amount: float,
	):
		for entry in self._advance_deduction_entries:
			payable_amount = self.get_accounting_entries_and_payable_amount(
				entry.get("account"),
				entry.get("cost_center"),
				entry.get("amount"),
				currencies,
				company_currency,
				payable_amount,
				accounting_dimensions,
				precision,
				entry_type="credit",
				accounts=accounts,
				party=entry.get("employee"),
				reference_type="Employee Advance",
				reference_name=entry.get("reference_name"),
				is_advance="Yes",
			)

		return payable_amount

	def set_employee_based_payroll_payable_entries(
		self, component_type, employee, amount, salary_structure=None
	):
		employee_details = self.employee_based_payroll_payable_entries.setdefault(employee, {})

		employee_details.setdefault(component_type, 0)
		employee_details[component_type] += amount

		if salary_structure and "salary_structure" not in employee_details:
			employee_details["salary_structure"] = salary_structure

	def get_payroll_cost_centers_for_employee(self, employee, salary_structure):
		if not hasattr(self, "employee_cost_centers"):
			self.employee_cost_centers = {}

		if not self.employee_cost_centers.get(employee):
			SalaryStructureAssignment = frappe.qb.DocType("Salary Structure Assignment")
			EmployeeCostCenter = frappe.qb.DocType("Employee Cost Center")
			assignment_subquery = (
				frappe.qb.from_(SalaryStructureAssignment)
				.select(SalaryStructureAssignment.name)
				.where(
					(SalaryStructureAssignment.employee == employee)
					& (SalaryStructureAssignment.salary_structure == salary_structure)
					& (SalaryStructureAssignment.docstatus == 1)
					& (SalaryStructureAssignment.from_date <= self.end_date)
				)
				.orderby(SalaryStructureAssignment.from_date, order=frappe.qb.desc)
				.limit(1)
			)
			cost_centers = dict(
				(
					frappe.qb.from_(EmployeeCostCenter)
					.select(EmployeeCostCenter.cost_center, EmployeeCostCenter.percentage)
					.where(EmployeeCostCenter.parent == assignment_subquery)
				).run(as_list=True)
			)

			if not cost_centers:
				default_cost_center, department = frappe.get_cached_value(
					"Employee", employee, ["payroll_cost_center", "department"]
				)

				if not default_cost_center and department:
					default_cost_center = frappe.get_cached_value(
						"Department", department, "payroll_cost_center"
					)

				if not default_cost_center:
					default_cost_center = self.cost_center

				cost_centers = {default_cost_center: 100}

			self.employee_cost_centers.setdefault(employee, cost_centers)

		return self.employee_cost_centers.get(employee, {})

	def get_account(self, component_dict=None):
		account_dict = {}
		for key, amount in component_dict.items():
			component, cost_center = key
			account = self.get_salary_component_account(component)
			accounting_key = (account, cost_center)

			account_dict[accounting_key] = account_dict.get(accounting_key, 0) + amount

		return account_dict

	def make_accrual_jv_entry(self, submitted_salary_slips):
		self.check_permission("write")
		employee_wise_accounting_enabled = frappe.db.get_single_value(
			"Payroll Settings", "process_payroll_accounting_entry_based_on_employee"
		)
		self.employee_based_payroll_payable_entries = {}
		self._advance_deduction_entries = []

		earnings = (
			self.get_salary_component_total(
				component_type="earnings",
				employee_wise_accounting_enabled=employee_wise_accounting_enabled,
			)
			or {}
		)

		deductions = (
			self.get_salary_component_total(
				component_type="deductions",
				employee_wise_accounting_enabled=employee_wise_accounting_enabled,
			)
			or {}
		)

		precision = frappe.get_precision("Journal Entry Account", "debit_in_account_currency")

		if earnings or deductions:
			accounts = []
			currencies = []
			payable_amount = 0
			accounting_dimensions = get_accounting_dimensions() or []
			company_currency = erpnext.get_company_currency(self.company)

			payable_amount = self.get_payable_amount_for_earnings_and_deductions(
				accounts,
				earnings,
				deductions,
				currencies,
				company_currency,
				accounting_dimensions,
				precision,
				payable_amount,
			)

			payable_amount = self.set_accounting_entries_for_advance_deductions(
				accounts,
				currencies,
				company_currency,
				accounting_dimensions,
				precision,
				payable_amount,
			)

			self.set_payable_amount_against_payroll_payable_account(
				accounts,
				currencies,
				company_currency,
				accounting_dimensions,
				precision,
				payable_amount,
				self.payroll_payable_account,
				employee_wise_accounting_enabled,
			)

			# Employer contributions / provisions (Employer PF, ESI, Gratuity):
			# statistical components excluded from net pay, booked as a
			# self-balancing Dr expense / Cr payable pair so the liability is
			# recorded for compliance without paying the employee.
			self.add_statutory_provision_entries(
				accounts,
				currencies,
				company_currency,
				accounting_dimensions,
				precision,
			)

			self.make_journal_entry(
				accounts,
				currencies,
				self.payroll_payable_account,
				voucher_type="Journal Entry",
				user_remark=_("Accrual Journal Entry for salaries from {0} to {1}").format(
					self.start_date, self.end_date
				),
				submit_journal_entry=True,
				submitted_salary_slips=submitted_salary_slips,
				employee_wise_accounting_enabled=employee_wise_accounting_enabled,
			)

	def add_statutory_provision_entries(
		self,
		accounts,
		currencies,
		company_currency,
		accounting_dimensions,
		precision,
	):
		"""Book employer contributions / provisions that are marked as
		statistical components (e.g. Employer PF, Employer ESI, Gratuity).

		Statistical components are excluded from net pay and from the normal
		accrual entries, so nothing hits the ledger for them. When such a
		component carries a per-company Salary Component Account with BOTH an
		``account`` (expense) and a ``payable_account`` (liability/provision),
		post a self-balancing pair for the period total:

		    Dr  account          (expense)
		    Cr  payable_account   (liability / provision)

		This records the employer's liability for compliance without paying the
		employee and without disturbing the payroll payable / net figures (the
		debit and credit cancel out).
		"""
		slips = self.get_sal_slip_list(ss_status=1, as_dict=True)
		if not slips:
			return

		ssd = frappe.qb.DocType("Salary Detail")
		sc = frappe.qb.DocType("Salary Component")
		rows = (
			frappe.qb.from_(ssd)
			.join(sc)
			.on(ssd.salary_component == sc.name)
			.select(ssd.salary_component, Sum(ssd.amount).as_("amount"))
			.where(
				(ssd.parent.isin([d.name for d in slips]))
				& (ssd.parentfield == "earnings")
				& (sc.statistical_component == 1)
			)
			.groupby(ssd.salary_component)
		).run(as_dict=True)

		for row in rows:
			amount = flt(row.amount, precision)
			if not amount:
				continue

			mapping = frappe.db.get_value(
				"Salary Component Account",
				{"parent": row.salary_component, "company": self.company},
				["account", "payable_account"],
				as_dict=True,
			)
			# Only book when both sides are configured for this company; otherwise
			# leave the component purely statistical (unchanged behaviour).
			if not (mapping and mapping.account and mapping.payable_account):
				continue

			# Dr expense — throwaway payable var so real payable is untouched.
			self.get_accounting_entries_and_payable_amount(
				mapping.account,
				self.cost_center,
				amount,
				currencies,
				company_currency,
				0,
				accounting_dimensions,
				precision,
				entry_type="debit",
				accounts=accounts,
			)
			# Cr liability / provision
			self.get_accounting_entries_and_payable_amount(
				mapping.payable_account,
				self.cost_center,
				amount,
				currencies,
				company_currency,
				0,
				accounting_dimensions,
				precision,
				entry_type="credit",
				accounts=accounts,
			)

	def make_journal_entry(
		self,
		accounts,
		currencies,
		payroll_payable_account=None,
		voucher_type="Journal Entry",
		user_remark="",
		submitted_salary_slips: list | None = None,
		submit_journal_entry=False,
		employee_wise_accounting_enabled=False,
	) -> str:
		multi_currency = 0
		if len(currencies) > 1:
			multi_currency = 1

		journal_entry = frappe.new_doc("Journal Entry")
		journal_entry.voucher_type = voucher_type
		journal_entry.user_remark = user_remark
		journal_entry.company = self.company
		journal_entry.posting_date = self.posting_date
		journal_entry.party_not_required = True if not employee_wise_accounting_enabled else False

		journal_entry.set("accounts", accounts)
		journal_entry.multi_currency = multi_currency

		if voucher_type == "Journal Entry":
			journal_entry.title = payroll_payable_account

		journal_entry.save(ignore_permissions=True)

		try:
			if submit_journal_entry:
				journal_entry.submit()

			if submitted_salary_slips:
				self.set_journal_entry_in_salary_slips(submitted_salary_slips, jv_name=journal_entry.name)

		except Exception as e:
			if type(e) in (str, list, tuple):
				frappe.msgprint(e)

			self.log_error("Journal Entry creation against Salary Slip failed")
			raise

		return journal_entry

	def get_payable_amount_for_earnings_and_deductions(
		self,
		accounts,
		earnings,
		deductions,
		currencies,
		company_currency,
		accounting_dimensions,
		precision,
		payable_amount,
	):
		# Earnings
		for acc_cc, amount in earnings.items():
			payable_amount = self.get_accounting_entries_and_payable_amount(
				acc_cc[0],
				acc_cc[1] or self.cost_center,
				amount,
				currencies,
				company_currency,
				payable_amount,
				accounting_dimensions,
				precision,
				entry_type="debit",
				accounts=accounts,
			)

		# Deductions
		for acc_cc, amount in deductions.items():
			payable_amount = self.get_accounting_entries_and_payable_amount(
				acc_cc[0],
				acc_cc[1] or self.cost_center,
				amount,
				currencies,
				company_currency,
				payable_amount,
				accounting_dimensions,
				precision,
				entry_type="credit",
				accounts=accounts,
			)

		return payable_amount

	def set_payable_amount_against_payroll_payable_account(
		self,
		accounts,
		currencies,
		company_currency,
		accounting_dimensions,
		precision,
		payable_amount,
		payroll_payable_account,
		employee_wise_accounting_enabled,
	):
		# Payable amount
		if employee_wise_accounting_enabled:
			"""
			employee_based_payroll_payable_entries = {
			                'HREMP00004': {
			                                'earnings': 83332.0,
			                                'deductions': 2000.0
			                },
			                'HREMP00005': {
			                                'earnings': 50000.0,
			                                'deductions': 2000.0
			                }
			}
			"""
			for employee, employee_details in self.employee_based_payroll_payable_entries.items():
				payable_amount = (employee_details.get("earnings", 0) or 0) - (
					employee_details.get("deductions", 0) or 0
				)

				payable_amount = self.get_accounting_entries_and_payable_amount(
					payroll_payable_account,
					self.cost_center,
					payable_amount,
					currencies,
					company_currency,
					0,
					accounting_dimensions,
					precision,
					entry_type="payable",
					party=employee,
					accounts=accounts,
				)
		else:
			payable_amount = self.get_accounting_entries_and_payable_amount(
				payroll_payable_account,
				self.cost_center,
				payable_amount,
				currencies,
				company_currency,
				0,
				accounting_dimensions,
				precision,
				entry_type="payable",
				accounts=accounts,
			)

	def get_accounting_entries_and_payable_amount(
		self,
		account,
		cost_center,
		amount,
		currencies,
		company_currency,
		payable_amount,
		accounting_dimensions,
		precision,
		entry_type="credit",
		party=None,
		accounts=None,
		reference_type=None,
		reference_name=None,
		is_advance=None,
	):
		exchange_rate, amt = self.get_amount_and_exchange_rate_for_journal_entry(
			account, amount, company_currency, currencies
		)

		row = {
			"account": account,
			"exchange_rate": flt(exchange_rate),
			"cost_center": cost_center,
			"project": self.project,
		}

		if entry_type == "debit":
			payable_amount += flt(amount, precision)
			row.update(
				{
					"debit_in_account_currency": flt(amt, precision),
				}
			)
		elif entry_type == "credit":
			payable_amount -= flt(amount, precision)
			row.update(
				{
					"credit_in_account_currency": flt(amt, precision),
				}
			)
		else:
			row.update(
				{
					"credit_in_account_currency": flt(amt, precision),
					"reference_type": self.doctype,
					"reference_name": self.name,
				}
			)

		if party:
			row.update(
				{
					"party_type": "Employee",
					"party": party,
				}
			)

		if reference_type:
			row.update(
				{
					"reference_type": reference_type,
					"reference_name": reference_name,
					"is_advance": is_advance,
				}
			)

		self.update_accounting_dimensions(
			row,
			accounting_dimensions,
		)

		if amt:
			accounts.append(row)

		return payable_amount

	def update_accounting_dimensions(self, row, accounting_dimensions):
		for dimension in accounting_dimensions:
			row.update({dimension: self.get(dimension)})

		return row

	def get_amount_and_exchange_rate_for_journal_entry(self, account, amount, company_currency, currencies):
		conversion_rate = 1
		exchange_rate = self.exchange_rate
		account_currency = frappe.db.get_value("Account", account, "account_currency")

		if account_currency not in currencies:
			currencies.append(account_currency)

		if company_currency not in currencies:
			currencies.append(company_currency)

		if account_currency == company_currency:
			conversion_rate = self.exchange_rate
			exchange_rate = 1

		amount = flt(amount) * flt(conversion_rate)

		return exchange_rate, amount

	@frappe.whitelist()
	def has_bank_entries(self) -> dict[str, bool]:
		# Drives the "Make Bank Entry" button. It stays available until every
		# payable (Submitted, not-yet-Paid) slip in the run is Paid, so a payment
		# can be made in 2-3 parts — each Bank Entry pays only the still-unpaid
		# slips (make_bank_entry / get_salary_slip_details exclude Paid ones).
		remaining_to_pay = frappe.db.count(
			"Salary Slip",
			{"payroll_entry": self.name, "docstatus": 1, "status": "Submitted"},
		)
		return {
			"has_bank_entries": remaining_to_pay == 0,
			"has_bank_entries_for_withheld_salaries": not any(
				employee.is_salary_withheld for employee in self.employees
			),
		}

	def unsubmitted_payment(self, for_withheld_salaries=False):
		"""A payment of this run that is still a draft. Its slips are not Paid yet, so a
		second entry made now would pay the same people again."""
		JournalEntry = frappe.qb.DocType("Journal Entry")
		Row = frappe.qb.DocType("Journal Entry Account")
		Cycle = frappe.qb.DocType("Salary Withholding Cycle")
		drafts = (
			frappe.qb.from_(Row)
			.join(JournalEntry)
			.on(Row.parent == JournalEntry.name)
			.select(JournalEntry.name)
			.distinct()
			.where(
				(Row.reference_type == self.doctype)
				& (Row.reference_name == self.name)
				& (JournalEntry.docstatus == 0)
				& (JournalEntry.voucher_type.isin(["Bank Entry", "Cash Entry"]))
			)
		).run(pluck=True)
		if not drafts:
			return None
		releases = set(
			frappe.qb.from_(Cycle).select(Cycle.journal_entry).where(Cycle.journal_entry.isin(drafts)).run(pluck=True)
		)
		return next((name for name in drafts if (name in releases) == bool(cint(for_withheld_salaries))), None)

	@frappe.whitelist()
	def make_bank_entry(self, for_withheld_salaries=False):
		self.check_permission("write")
		draft = self.unsubmitted_payment(for_withheld_salaries)
		if draft:
			frappe.throw(
				_(
					"{0} already pays this run and is still a draft. Submit it, or delete it, before the next one is made."
				).format(get_link_to_form("Journal Entry", draft)),
				title=_("Payment Not Submitted"),
			)
		self.employee_based_payroll_payable_entries = {}
		employee_wise_accounting_enabled = frappe.db.get_single_value(
			"Payroll Settings", "process_payroll_accounting_entry_based_on_employee"
		)

		salary_slip_total = 0
		salary_details = self.get_salary_slip_details(for_withheld_salaries, exclude_paid=True)

		for salary_detail in salary_details:
			if salary_detail.parentfield == "earnings":
				is_flexible_benefit, only_tax_impact, statistical_component = frappe.db.get_value(
					"Salary Component",
					salary_detail.salary_component,
					("is_flexible_benefit", "only_tax_impact", "statistical_component"),
					cache=True,
				)

				# a perquisite (flexible benefit, tax impact only) is never paid in cash
				perquisite = is_flexible_benefit == 1 and only_tax_impact == 1
				if not perquisite and statistical_component != 1:
					if employee_wise_accounting_enabled:
						self.set_employee_based_payroll_payable_entries(
							"earnings",
							salary_detail.employee,
							salary_detail.amount,
							salary_detail.salary_structure,
						)
					salary_slip_total += salary_detail.amount

			if salary_detail.parentfield == "deductions":
				statistical_component = frappe.db.get_value(
					"Salary Component", salary_detail.salary_component, "statistical_component", cache=True
				)

				if not statistical_component:
					if employee_wise_accounting_enabled:
						self.set_employee_based_payroll_payable_entries(
							"deductions",
							salary_detail.employee,
							salary_detail.amount,
							salary_detail.salary_structure,
						)

					salary_slip_total -= salary_detail.amount

		total_loan_repayment = self.process_loan_repayments_for_bank_entry(salary_details) or 0
		salary_slip_total -= total_loan_repayment

		bank_entry = None
		if salary_slip_total > 0:
			remark = "withheld salaries" if for_withheld_salaries else "salaries"
			bank_entry = self.set_accounting_entries_for_bank_entry(
				salary_slip_total, remark, employee_wise_accounting_enabled
			)

			if for_withheld_salaries:
				link_bank_entry_in_salary_withholdings(salary_details, bank_entry.name)

		return bank_entry

	def get_salary_slip_details(self, for_withheld_salaries=False, exclude_paid=False):
		SalarySlip = frappe.qb.DocType("Salary Slip")
		SalaryDetail = frappe.qb.DocType("Salary Detail")

		query = (
			frappe.qb.from_(SalarySlip)
			.join(SalaryDetail)
			.on(SalarySlip.name == SalaryDetail.parent)
			.select(
				SalarySlip.name,
				SalarySlip.employee,
				SalarySlip.salary_structure,
				SalarySlip.salary_withholding_cycle,
				SalaryDetail.salary_component,
				SalaryDetail.amount,
				SalaryDetail.parentfield,
			)
			.where(
				(SalarySlip.docstatus == 1)
				& (SalarySlip.start_date >= self.start_date)
				& (SalarySlip.end_date <= self.end_date)
				& (SalarySlip.payroll_entry == self.name)
				& (
					(SalaryDetail.do_not_include_in_total == 0)
					| (
						(SalaryDetail.do_not_include_in_total == 1)
						& (SalaryDetail.do_not_include_in_accounts == 0)
					)
				)
			)
		)

		if "lending" in frappe.get_installed_apps():
			query = query.select(SalarySlip.total_loan_repayment)

		if for_withheld_salaries:
			query = query.where(SalarySlip.status == "Withheld")
		else:
			query = query.where(SalarySlip.status != "Withheld")

		# Already-paid slips must not be re-included, else a 2nd/3rd bank entry
		# (a split payment) would pay them again.
		if exclude_paid:
			query = query.where(SalarySlip.status != "Paid")
		return query.run(as_dict=True)

	@if_lending_app_installed
	def process_loan_repayments_for_bank_entry(self, salary_details: list[dict]) -> float:
		unique_salary_slips = {row["employee"]: row for row in salary_details}.values()
		total_loan_repayment = sum(flt(slip.get("total_loan_repayment", 0)) for slip in unique_salary_slips)

		if self.employee_based_payroll_payable_entries:
			for salary_slip in unique_salary_slips:
				if salary_slip.get("total_loan_repayment"):
					self.set_employee_based_payroll_payable_entries(
						"total_loan_repayment",
						salary_slip.employee,
						salary_slip.total_loan_repayment,
						salary_slip.salary_structure,
					)

		return total_loan_repayment

	def set_accounting_entries_for_bank_entry(
		self, je_payment_amount, user_remark, employee_wise_accounting_enabled
	):
		payroll_payable_account = self.payroll_payable_account
		precision = frappe.get_precision("Journal Entry Account", "debit_in_account_currency")

		accounts = []
		currencies = []
		company_currency = erpnext.get_company_currency(self.company)
		accounting_dimensions = get_accounting_dimensions() or []

		exchange_rate, amount = self.get_amount_and_exchange_rate_for_journal_entry(
			self.payment_account, je_payment_amount, company_currency, currencies
		)
		accounts.append(
			self.update_accounting_dimensions(
				{
					"account": self.payment_account,
					"bank_account": self.bank_account,
					"credit_in_account_currency": flt(amount, precision),
					"exchange_rate": flt(exchange_rate),
					"cost_center": self.cost_center,
				},
				accounting_dimensions,
			)
		)

		if self.employee_based_payroll_payable_entries:
			for employee, employee_details in self.employee_based_payroll_payable_entries.items():
				je_payment_amount = (
					(employee_details.get("earnings", 0) or 0)
					- (employee_details.get("deductions", 0) or 0)
					- (employee_details.get("total_loan_repayment", 0) or 0)
				)

				if not je_payment_amount:
					continue

				exchange_rate, amount = self.get_amount_and_exchange_rate_for_journal_entry(
					self.payment_account, je_payment_amount, company_currency, currencies
				)

				cost_centers = self.get_payroll_cost_centers_for_employee(
					employee, employee_details.get("salary_structure")
				)

				for cost_center, percentage in cost_centers.items():
					amount_against_cost_center = flt(amount) * percentage / 100
					accounts.append(
						self.update_accounting_dimensions(
							{
								"account": payroll_payable_account,
								"debit_in_account_currency": flt(amount_against_cost_center, precision),
								"exchange_rate": flt(exchange_rate),
								"reference_type": self.doctype,
								"reference_name": self.name,
								"party_type": "Employee",
								"party": employee,
								"cost_center": cost_center,
							},
							accounting_dimensions,
						)
					)
		else:
			exchange_rate, amount = self.get_amount_and_exchange_rate_for_journal_entry(
				payroll_payable_account, je_payment_amount, company_currency, currencies
			)
			accounts.append(
				self.update_accounting_dimensions(
					{
						"account": payroll_payable_account,
						"debit_in_account_currency": flt(amount, precision),
						"exchange_rate": flt(exchange_rate),
						"reference_type": self.doctype,
						"reference_name": self.name,
						"cost_center": self.cost_center,
					},
					accounting_dimensions,
				)
			)

		return self.make_journal_entry(
			accounts,
			currencies,
			voucher_type="Cash Entry"
			if frappe.get_cached_value("Account", self.payment_account, "account_type") == "Cash"
			else "Bank Entry",
			user_remark=_("Payment of {0} from {1} to {2}").format(
				_(user_remark), self.start_date, self.end_date
			),
			employee_wise_accounting_enabled=employee_wise_accounting_enabled,
		)

	def set_journal_entry_in_salary_slips(self, submitted_salary_slips, jv_name=None):
		SalarySlip = frappe.qb.DocType("Salary Slip")
		(
			frappe.qb.update(SalarySlip)
			.set(SalarySlip.journal_entry, jv_name)
			.where(SalarySlip.name.isin([salary_slip.name for salary_slip in submitted_salary_slips]))
		).run()

	def set_start_end_dates(self):
		self.update(
			get_start_end_dates(self.payroll_frequency, self.start_date or self.posting_date, self.company)
		)

	@frappe.whitelist()
	def get_employees_with_unmarked_attendance(self) -> list[dict] | None:
		if not self.validate_attendance:
			return

		unmarked_attendance = []
		employee_details = {record.name: record for record in self.get_employee_and_attendance_details()}
		# the holiday list in effect on each date (Holiday List Assignment, Employee, Company)
		holiday_list_ranges = get_holiday_list_ranges_for_employees(
			{name: details.company for name, details in employee_details.items()},
			self.start_date,
			self.end_date,
		)

		payroll_dates = {}
		for employee, details in employee_details.items():
			payroll_dates[employee] = self.get_payroll_dates_for_employee(details)
			holiday_list_ranges[employee] = clip_holiday_list_ranges(
				holiday_list_ranges.get(employee, []), *payroll_dates[employee]
			)

		holidays = get_holidays_in_ranges_map(holiday_list_ranges)

		for emp in self.employees:
			details = employee_details.get(emp.employee)
			if not details:
				continue

			start_date, end_date = payroll_dates[emp.employee]
			payroll_days = date_diff(end_date, start_date) + 1
			unmarked_days = payroll_days - (len(holidays.get(emp.employee, [])) + details.attendance_count)

			if unmarked_days > 0:
				unmarked_attendance.append(
					{
						"employee": emp.employee,
						"employee_name": emp.employee_name,
						"unmarked_days": unmarked_days,
					}
				)

		return unmarked_attendance

	def get_employee_and_attendance_details(self) -> list[dict]:
		"""Returns a list of employee and attendance details like
		[
		        {
		                "name": "HREMP00001",
		                "date_of_joining": "2019-01-01",
		                "relieving_date": "2022-01-01",
		                "company": "_Test Company",
		                "attendance_count": 22
		        }
		]
		"""
		employees = [emp.employee for emp in self.employees]

		Employee = frappe.qb.DocType("Employee")
		Attendance = frappe.qb.DocType("Attendance")

		return (
			frappe.qb.from_(Employee)
			.left_join(Attendance)
			.on(
				(Employee.name == Attendance.employee)
				& (Attendance.attendance_date.between(self.start_date, self.end_date))
				& (Attendance.docstatus == 1)
			)
			.select(
				Employee.name,
				Employee.date_of_joining,
				Employee.relieving_date,
				Employee.company,
				Count(Attendance.name).as_("attendance_count"),
			)
			.where(Employee.name.isin(employees))
			.groupby(Employee.name)
		).run(as_dict=True)

	def get_payroll_dates_for_employee(self, employee_details: dict) -> tuple[str, str]:
		start_date = self.start_date
		if employee_details.date_of_joining > getdate(self.start_date):
			start_date = employee_details.date_of_joining

		end_date = self.end_date
		if employee_details.relieving_date and employee_details.relieving_date < getdate(self.end_date):
			end_date = employee_details.relieving_date

		return start_date, end_date


def get_salary_structure(
	company: str, currency: str, salary_slip_based_on_timesheet: int, payroll_frequency: str
) -> list[str]:
	SalaryStructure = frappe.qb.DocType("Salary Structure")

	query = (
		frappe.qb.from_(SalaryStructure)
		.select(SalaryStructure.name)
		.where(
			(SalaryStructure.docstatus == 1)
			& (SalaryStructure.is_active == "Yes")
			# A blank company = a company-independent template usable by all
			# companies; include it alongside this company's own structures.
			& (Coalesce(SalaryStructure.company, "").isin([company, ""]))
			& (SalaryStructure.currency == currency)
			& (SalaryStructure.salary_slip_based_on_timesheet == salary_slip_based_on_timesheet)
		)
	)

	if not salary_slip_based_on_timesheet:
		query = query.where(SalaryStructure.payroll_frequency == payroll_frequency)

	return query.run(pluck=True)


def get_filtered_employees(
	sal_struct,
	filters,
	searchfield=None,
	search_string=None,
	fields=None,
	as_dict=False,
	limit=None,
	offset=None,
	ignore_match_conditions=False,
) -> list:
	SalaryStructureAssignment = frappe.qb.DocType("Salary Structure Assignment")
	Employee = frappe.qb.DocType("Employee")

	query = (
		frappe.qb.from_(Employee)
		.join(SalaryStructureAssignment)
		.on(Employee.name == SalaryStructureAssignment.employee)
		.where(
			(SalaryStructureAssignment.docstatus == 1)
			& (Employee.status != "Inactive")
			& (Employee.company == filters.company)
			& ((Employee.date_of_joining <= filters.end_date) | (Employee.date_of_joining.isnull()))
			& ((Employee.relieving_date >= filters.start_date) | (Employee.relieving_date.isnull()))
			& (SalaryStructureAssignment.salary_structure.isin(sal_struct))
			& (SalaryStructureAssignment.payroll_payable_account == filters.payroll_payable_account)
			& (filters.end_date >= SalaryStructureAssignment.from_date)
		)
	)

	# Virtual (management-only) employees draw no salary — never pull them into
	# payroll, no matter how they slipped a salary structure in historically.
	from indian_hrms_compliance.overrides.employee_master import employee_has_virtual_field

	if employee_has_virtual_field():
		query = query.where(Employee.is_virtual_employee != 1)

	query = set_fields_to_select(query, fields)
	query = set_searchfield(query, searchfield, search_string, qb_object=Employee)
	query = set_filter_conditions(query, filters, qb_object=Employee)

	if not ignore_match_conditions:
		query = set_match_conditions(query=query, qb_object=Employee)

	if limit:
		query = query.limit(limit)

	if offset:
		query = query.offset(offset)

	return query.run(as_dict=as_dict)


def set_fields_to_select(query, fields: list[str] | None = None):
	default_fields = ["employee", "employee_name", "department", "designation"]

	if fields:
		query = query.select(*fields).distinct()
	else:
		query = query.select(*default_fields).distinct()

	return query


def set_searchfield(query, searchfield, search_string, qb_object):
	if searchfield:
		query = query.where(
			(qb_object[searchfield].like("%" + search_string + "%"))
			| (qb_object.employee_name.like("%" + search_string + "%"))
		)

	return query


def set_filter_conditions(query, filters, qb_object):
	"""Append optional filters to employee query"""
	if filters.get("employees"):
		query = query.where(qb_object.name.notin(filters.get("employees")))

	for fltr_key in ["branch", "department", "designation", "grade"]:
		if filters.get(fltr_key):
			query = query.where(qb_object[fltr_key] == filters[fltr_key])

	return query


def set_match_conditions(query, qb_object):
	match_conditions = get_match_cond("Employee", as_condition=False)

	for cond in match_conditions:
		if isinstance(cond, dict):
			for key, value in cond.items():
				if isinstance(value, list):
					query = query.where(qb_object[key].isin(value))
				else:
					query = query.where(qb_object[key] == value)

	return query


def same_pay_period(SalarySlip, start_date, end_date, payroll_frequency=None):
	"""The slips that pay for the same days: the very same dates or, among slips of the same
	frequency, any day in common (the 1st to the 31st, and the 1st to the 30th)."""
	same = (SalarySlip.start_date == start_date) & (SalarySlip.end_date == end_date)
	if not payroll_frequency:
		return same
	return same | (
		(SalarySlip.payroll_frequency == payroll_frequency)
		& (SalarySlip.salary_slip_based_on_timesheet == 0)
		& (SalarySlip.start_date <= end_date)
		& (SalarySlip.end_date >= start_date)
	)


def remove_payrolled_employees(emp_list, start_date, end_date, payroll_frequency=None):
	SalarySlip = frappe.qb.DocType("Salary Slip")

	employees_with_payroll = (
		frappe.qb.from_(SalarySlip)
		.select(SalarySlip.employee)
		.where(
			(SalarySlip.docstatus == 1)
			& same_pay_period(SalarySlip, start_date, end_date, payroll_frequency)
		)
	).run(pluck=True)

	return [emp_list[emp] for emp in emp_list if emp not in employees_with_payroll]


@frappe.whitelist()
def get_start_end_dates(payroll_frequency, start_date=None, company=None):
	"""Returns dict of start and end dates for given payroll frequency based on start_date"""

	if payroll_frequency == "Monthly" or payroll_frequency == "Bimonthly" or payroll_frequency == "":
		fiscal_year = get_fiscal_year(start_date, company=company)[0]
		month = "%02d" % getdate(start_date).month
		m = get_month_details(fiscal_year, month)
		if payroll_frequency == "Bimonthly":
			if getdate(start_date).day <= 15:
				start_date = m["month_start_date"]
				end_date = m["month_mid_end_date"]
			else:
				start_date = m["month_mid_start_date"]
				end_date = m["month_end_date"]
		else:
			start_date = m["month_start_date"]
			end_date = m["month_end_date"]

	if payroll_frequency == "Weekly":
		end_date = add_days(start_date, 6)

	if payroll_frequency == "Fortnightly":
		end_date = add_days(start_date, 13)

	if payroll_frequency == "Daily":
		end_date = start_date

	return frappe._dict({"start_date": start_date, "end_date": end_date})


def get_frequency_kwargs(frequency_name):
	frequency_dict = {
		"monthly": {"months": 1},
		"fortnightly": {"days": 14},
		"weekly": {"days": 7},
		"daily": {"days": 1},
	}
	return frequency_dict.get(frequency_name)


@frappe.whitelist()
def get_end_date(start_date, frequency):
	start_date = getdate(start_date)
	frequency = frequency.lower() if frequency else "monthly"
	kwargs = get_frequency_kwargs(frequency) if frequency != "bimonthly" else get_frequency_kwargs("monthly")

	# weekly, fortnightly and daily intervals have fixed days so no problems
	end_date = add_to_date(start_date, **kwargs) - relativedelta(days=1)
	if frequency != "bimonthly":
		return dict(end_date=end_date.strftime(DATE_FORMAT))

	else:
		return dict(end_date="")


def get_month_details(year, month):
	ysd = frappe.db.get_value("Fiscal Year", year, "year_start_date")
	if ysd:
		import calendar
		import datetime

		diff_mnt = cint(month) - cint(ysd.month)
		if diff_mnt < 0:
			diff_mnt = 12 - int(ysd.month) + cint(month)
		msd = ysd + relativedelta(months=diff_mnt)  # month start date
		month_days = cint(calendar.monthrange(cint(msd.year), cint(month))[1])  # days in month
		mid_start = datetime.date(msd.year, cint(month), 16)  # month mid start date
		mid_end = datetime.date(msd.year, cint(month), 15)  # month mid end date
		med = datetime.date(msd.year, cint(month), month_days)  # month end date
		return frappe._dict(
			{
				"year": msd.year,
				"month_start_date": msd,
				"month_end_date": med,
				"month_mid_start_date": mid_start,
				"month_mid_end_date": mid_end,
				"month_days": month_days,
			}
		)
	else:
		frappe.throw(_("Fiscal Year {0} not found").format(year))


def log_payroll_failure(process, payroll_entry, error):
	error_log = frappe.log_error(
		title=_("Salary Slip {0} failed for Payroll Entry {1}").format(process, payroll_entry.name)
	)
	message_log = frappe.message_log.pop() if frappe.message_log else str(error)

	try:
		if isinstance(message_log, str):
			error_message = json.loads(message_log).get("message")
		else:
			error_message = message_log.get("message")
	except Exception:
		error_message = message_log

	error_message += "\n" + _("Check Error Log {0} for more details.").format(
		get_link_to_form("Error Log", error_log.name)
	)

	payroll_entry.db_set({"error_message": error_message, "status": "Failed"})


def create_salary_slips_for_employees(employees, args, publish_progress=True):
	payroll_entry = frappe.get_cached_doc("Payroll Entry", args.payroll_entry)

	try:
		salary_slips_exist_for = get_existing_salary_slips(employees, args)
		count = 0

		employees = list(set(employees) - set(salary_slips_exist_for))
		for emp in employees:
			args.update({"doctype": "Salary Slip", "employee": emp})
			frappe.get_doc(args).insert()

			count += 1
			if publish_progress:
				frappe.publish_progress(
					count * 100 / len(employees),
					title=_("Creating Salary Slips..."),
				)

		payroll_entry.db_set({"status": "Submitted", "salary_slips_created": 1, "error_message": ""})

		if salary_slips_exist_for:
			frappe.msgprint(
				_(
					"Salary Slips already exist for employees {}, and will not be processed by this payroll."
				).format(frappe.bold(", ".join(emp for emp in salary_slips_exist_for))),
				title=_("Message"),
				indicator="orange",
			)

	except Exception as e:
		frappe.db.rollback()
		log_payroll_failure("creation", payroll_entry, e)

	finally:
		frappe.db.commit()  # nosemgrep
		frappe.publish_realtime("completed_salary_slip_creation", user=frappe.session.user)


def show_payroll_submission_status(submitted, unsubmitted, payroll_entry):
	if not submitted and not unsubmitted:
		frappe.msgprint(
			_(
				"No salary slip found to submit for the above selected criteria OR salary slip already submitted"
			)
		)
	elif submitted and not unsubmitted:
		frappe.msgprint(
			_("Salary Slips submitted for period from {0} to {1}").format(
				payroll_entry.start_date, payroll_entry.end_date
			),
			title=_("Success"),
			indicator="green",
		)
	elif unsubmitted:
		frappe.msgprint(
			_("Could not submit some Salary Slips: {}").format(
				", ".join(get_link_to_form("Salary Slip", entry) for entry in unsubmitted)
			),
			title=_("Failure"),
			indicator="red",
		)


def get_existing_salary_slips(employees, args):
	SalarySlip = frappe.qb.DocType("Salary Slip")

	return (
		frappe.qb.from_(SalarySlip)
		.select(SalarySlip.employee)
		.distinct()
		.where(
			(SalarySlip.docstatus != 2)
			& (SalarySlip.company == args.company)
			& (SalarySlip.payroll_entry == args.payroll_entry)
			& (SalarySlip.start_date >= args.start_date)
			& (SalarySlip.end_date <= args.end_date)
			& (SalarySlip.employee.isin(employees))
		)
	).run(pluck=True)


def submit_salary_slips_for_employees(payroll_entry, salary_slips, publish_progress=True):
	to_mail = []
	try:
		submitted = []
		unsubmitted = {}
		frappe.flags.via_payroll_entry = True
		count = 0
		# a slip that fails half way (say in its own GL posting) must leave nothing behind:
		# the commit below would otherwise keep its partial writes (Frappe HR v16)
		savepoint = "before_salary_slip_submission"

		for entry in salary_slips:
			salary_slip = frappe.get_doc("Salary Slip", entry[0])
			if salary_slip.net_pay < 0:
				unsubmitted[entry[0]] = _("Net Pay cannot be less than 0")
			else:
				try:
					frappe.db.savepoint(savepoint)
					salary_slip.submit()
					submitted.append(salary_slip)
				except frappe.ValidationError as e:
					frappe.db.rollback(save_point=savepoint)
					unsubmitted[entry[0]] = strip_html(cstr(e))

			count += 1
			if publish_progress:
				frappe.publish_progress(
					count * 100 / len(salary_slips), title=_("Submitting Salary Slips...")
				)

		# Each slip posts its own GL directly on submit — no run-level accrual JE.

		# A slip that could not be submitted keeps the run open, and says why on the run
		# itself: a queued job has nobody to show a message to.
		left = frappe.db.exists("Salary Slip", {"payroll_entry": payroll_entry.name, "docstatus": 0})
		payroll_entry.db_set(
			{
				"salary_slips_submitted": 0 if left else 1,
				"status": "Failed" if unsubmitted else "Submitted",
				"error_message": "\n".join(
					f"{get_link_to_form('Salary Slip', name)}: {reason}" for name, reason in unsubmitted.items()
				),
			}
		)

		show_payroll_submission_status(submitted, unsubmitted, payroll_entry)
		to_mail = submitted

	except Exception as e:
		frappe.db.rollback()
		log_payroll_failure("submission", payroll_entry, e)

	finally:
		frappe.db.commit()  # nosemgrep
		frappe.publish_realtime("completed_salary_slip_submission", user=frappe.session.user)

	frappe.flags.via_payroll_entry = False
	# only now that the slips are saved: a PDF or a mail that fails must not undo the run
	if to_mail:
		payroll_entry.email_salary_slip(to_mail)


@frappe.whitelist()
def get_day_summary(payroll_entry: str) -> dict:
	"""The period's calendar (days, weekly offs, holidays from the company's holiday
	list) and the day counts on each salary slip of this payroll run."""
	from indian_hrms_compliance.hr.day_counts import count_holidays
	from indian_hrms_compliance.utils.holiday_list import get_holiday_weekly_off_map

	doc = frappe.get_doc("Payroll Entry", payroll_entry)
	doc.check_permission("read")
	start, end = getdate(doc.start_date), getdate(doc.end_date)
	holiday_list = frappe.get_cached_value("Company", doc.company, "default_holiday_list")
	weekly_offs = holidays = 0
	if holiday_list:
		weekly_offs, holidays = count_holidays(get_holiday_weekly_off_map(holiday_list, start, end), start, end)
	calendar_days = date_diff(end, start) + 1
	period = {
		"holiday_list": holiday_list,
		"calendar_days": calendar_days,
		"weekly_offs": weekly_offs,
		"holidays": holidays,
		"working_days": calendar_days - weekly_offs - holidays,
	}

	meta = frappe.get_meta("Salary Slip")
	day_fields = [
		f
		for f in (
			"total_working_days",
			"weekly_off_days",
			"holiday_days",
			"paid_leave_days",
			"leave_without_pay",
			"absent_days",
			"sandwich_days",
			"payment_days",
		)
		if meta.has_field(f)
	]
	slips = frappe.get_all(
		"Salary Slip",
		filters={"payroll_entry": doc.name, "docstatus": ("!=", 2)},
		fields=["name", "employee", "employee_name", *day_fields],
		order_by="employee asc",
	)
	return {"period": period, "fields": day_fields, "slips": slips}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_payroll_entries_for_jv(doctype, txt, searchfield, start, page_len, filters):
	# nosemgrep: frappe-semgrep-rules.rules.frappe-using-db-sql
	return frappe.db.sql(
		f"""
		select name from `tabPayroll Entry`
		where `{searchfield}` LIKE %(txt)s
		and name not in
			(select reference_name from `tabJournal Entry Account`
				where reference_type="Payroll Entry")
		order by name limit %(start)s, %(page_len)s""",
		{"txt": "%%%s%%" % txt, "start": start, "page_len": page_len},
	)


def get_employee_list(
	filters: frappe._dict,
	searchfield=None,
	search_string=None,
	fields: list[str] | None = None,
	as_dict=True,
	limit=None,
	offset=None,
	ignore_match_conditions=False,
) -> list:
	sal_struct = get_salary_structure(
		filters.company,
		filters.currency,
		filters.salary_slip_based_on_timesheet,
		filters.payroll_frequency,
	)

	if not sal_struct:
		return []

	emp_list = get_filtered_employees(
		sal_struct,
		filters,
		searchfield,
		search_string,
		fields,
		as_dict=as_dict,
		limit=limit,
		offset=offset,
		ignore_match_conditions=ignore_match_conditions,
	)

	if as_dict:
		employees_to_check = {emp.employee: emp for emp in emp_list}
	else:
		employees_to_check = {emp[0]: emp for emp in emp_list}

	return remove_payrolled_employees(
		employees_to_check,
		filters.start_date,
		filters.end_date,
		None if cint(filters.salary_slip_based_on_timesheet) else filters.payroll_frequency,
	)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def employee_query(doctype, txt, searchfield, start, page_len, filters):
	filters = frappe._dict(filters)

	if not filters.payroll_frequency:
		frappe.throw(_("Select Payroll Frequency."))

	employee_list = get_employee_list(
		filters,
		searchfield=searchfield,
		search_string=txt,
		fields=["name", "employee_name"],
		as_dict=False,
		limit=page_len,
		offset=start,
	)

	return employee_list


def get_salary_withholdings(
	start_date: str,
	end_date: str,
	employee: str | None = None,
	pluck: str | None = None,
) -> list[str] | list[dict]:
	Withholding = frappe.qb.DocType("Salary Withholding")
	WithholdingCycle = frappe.qb.DocType("Salary Withholding Cycle")
	withheld_salaries = (
		frappe.qb.from_(Withholding)
		.join(WithholdingCycle)
		.on(WithholdingCycle.parent == Withholding.name)
		.select(
			Withholding.employee,
			Withholding.name.as_("salary_withholding"),
			WithholdingCycle.name.as_("salary_withholding_cycle"),
		)
		.where(
			# the pay that falls due in the cycle: one cycle for every run, whatever day the
			# withholding begins on
			(WithholdingCycle.from_date <= end_date)
			& (WithholdingCycle.to_date >= end_date)
			& (WithholdingCycle.docstatus == 1)
			& (WithholdingCycle.is_salary_released != 1)
		)
	)

	if employee:
		withheld_salaries = withheld_salaries.where(Withholding.employee == employee)

	if pluck:
		return withheld_salaries.run(pluck=pluck)
	return withheld_salaries.run(as_dict=True)
