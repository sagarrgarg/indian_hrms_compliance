# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import calendar

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, rounded

from indian_hrms_compliance.payroll.doctype.employee_benefit_ledger.employee_benefit_ledger import (
	delete_employee_benefit_ledger_entry,
)
from indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure import build_salary_slip
from indian_hrms_compliance.payroll.utils import (
	cancel_linked_additional_salaries,
	statutory_amounts,
	statutory_arrear_components,
)


class PayrollCorrection(Document):
	def validate(self):
		if self.days_to_reverse <= 0:
			frappe.throw(_("Days to Reverse must be greater than zero."))
		self.validate_days()
		self.populate_breakup_table()

	def on_submit(self):
		self.validate_arrear_details()
		self.create_additional_salary()
		self.create_benefit_ledger_entry()

	def validate_days(self):
		if self.days_to_reverse and self.salary_slip_reference:
			salary_slip = frappe.get_doc("Salary Slip", self.salary_slip_reference)
			if salary_slip.employee != self.employee or salary_slip.docstatus != 1:
				frappe.throw(
					_("Salary Slip {0} is not a submitted salary slip of employee {1}.").format(
						frappe.bold(self.salary_slip_reference), frappe.bold(self.employee)
					)
				)
			self.working_days = salary_slip.total_working_days
			self.payment_days = salary_slip.payment_days
			# only unpaid days the employee was employed for can be reversed: days before
			# joining or after relieving are missing from payment days too, but were never
			# LWP (grace days already paid back some of them)
			unpaid_days = (
				flt(salary_slip.leave_without_pay)
				+ flt(salary_slip.get("absent_days"))
				+ flt(salary_slip.get("absence_penalty_days"))
				+ flt(salary_slip.get("sandwich_days"))
				- flt(salary_slip.get("grace_days"))
			)
			self.lwp_days = max(
				min(flt(salary_slip.total_working_days) - flt(salary_slip.payment_days), unpaid_days), 0
			)
			payroll_corrections = frappe.get_all(
				"Payroll Correction",
				filters={
					"docstatus": 1,
					"payroll_period": self.payroll_period,
					"salary_slip_reference": self.salary_slip_reference,
					"employee": self.employee,
					"name": ["!=", self.name],
				},
				fields=["days_to_reverse"],
			)
			total_days_reversed = sum(entry["days_to_reverse"] for entry in payroll_corrections) or 0
			if total_days_reversed + self.days_to_reverse > self.lwp_days:
				frappe.throw(
					_(
						"You cannot reverse more than the total LWP days {0}. You have already reversed {1} days for this employee."
					).format(self.lwp_days, total_days_reversed)
				)

	def on_cancel(self):
		cancel_linked_additional_salaries(self.doctype, self.name)
		delete_employee_benefit_ledger_entry("reference_document", self.name)

	@frappe.whitelist()
	def fetch_salary_slip_details(self) -> dict[str, list] | None:
		# Fetch salary slip details with LWP for the employee in the payroll period
		if not (self.employee and self.payroll_period and self.company):
			return {"months": [], "slip_details": []}

		# by date, not current_payroll_period: slips submitted before that field existed
		# have it empty
		period_start, period_end = frappe.db.get_value(
			"Payroll Period", self.payroll_period, ["start_date", "end_date"]
		)
		slips = frappe.get_all(
			"Salary Slip",
			filters={
				"employee": self.employee,
				"docstatus": 1,
				"start_date": ["between", [period_start, period_end]],
				"company": self.company,
			},
			fields=[
				"name",
				"payment_days",
				"start_date",
				"total_working_days",
				"leave_without_pay",
				"absent_days",
			],
			order_by="start_date asc",
		)
		slips = [
			slip
			for slip in slips
			if flt(slip.total_working_days) - flt(slip.payment_days) > 0
			and (flt(slip.leave_without_pay) > 0 or flt(slip.absent_days) > 0)
		]

		if not slips:
			frappe.msgprint(
				_("No Salary Slips with {0} found for employee {1} for payroll period {2}.").format(
					frappe.bold("Leave Without Pay"), self.employee, self.payroll_period
				)
			)
			return

		slip_details = []
		month_set = set()

		for slip in slips:
			start_date = slip.get("start_date")
			month_name = calendar.month_name[start_date.month]
			month_set.add(month_name)

			slip_details.append(
				{
					"salary_slip_reference": slip.get("name"),
					"absent_days": slip.get("absent_days"),
					"leave_without_pay": slip.get("leave_without_pay"),
					"month_name": month_name,
					"working_days": slip.get("total_working_days"),
					"payment_days": slip.get("payment_days"),
					"start_date": slip.get("start_date"),
				}
			)

		# chronological, as the slips were fetched (not alphabetical)
		sorted_months = list(dict.fromkeys(d["month_name"] for d in slip_details))

		return {"months": sorted_months, "slip_details": slip_details}

	def populate_breakup_table(self):
		# Get arrear salary components from salary slip that are not additional salary and add amounts to the breakup table
		salary_slip = frappe.get_doc("Salary Slip", self.salary_slip_reference)

		precision = (
			salary_slip.precision("gross_pay")
			or frappe.db.get_single_value("System Settings", "currency_precision")
			or 2
		)
		if not salary_slip:
			frappe.throw(_("Salary Slip not found."))

		self.set("earning_arrears", [])
		self.set("deduction_arrears", [])
		self.set("accrual_arrears", [])
		self.set("employer_arrears", [])
		statutory = statutory_arrear_components(self.company)

		salary_slip_components = {}
		arrear_components = []
		for section in ["earnings", "deductions"]:
			for item in getattr(salary_slip, section, []):
				if item.additional_salary:
					continue
				values = {
					"default_amount": item.default_amount or 0,
					"section": "earning_arrears" if section == "earnings" else "deduction_arrears",
				}
				if not item.depends_on_payment_days:
					values["per_day_amount"] = lost_per_unpaid_day(salary_slip, item)
					if values["per_day_amount"] <= 0:
						continue  # a fixed amount, paid in full
				salary_slip_components[item.salary_component] = values

		for item in getattr(salary_slip, "accrued_benefits", []):
			salary_slip_components[item.salary_component] = {
				"default_amount": item.amount or 0,
				"section": "accrual_arrears",
				"accrual_component": True,
			}

		# Fetch arrear components that exist in the salary slip
		if salary_slip_components:
			arrear_components = frappe.db.get_list(
				"Salary Component",
				filters={
					"arrear_component": 1,
					"name": ["in", salary_slip_components.keys()],
					"variable_based_on_taxable_salary": 0,
					"disabled": 0,
				},
				fields=["name"],
				pluck="name",
			)

		if not arrear_components:
			frappe.msgprint(
				_(
					"No arrear components found in the salary slip. Ensure Arrear Component is checked in the Salary Component master."
				)
			)
			return

		self.add_statutory_arrears(salary_slip, statutory, precision)

		for component in arrear_components:
			if component in statutory[0] or component in statutory[1]:
				continue  # PF / ESI come from the re-priced month, not from a per-day share
			component_data = salary_slip_components[component]

			if component_data.get("accrual_component"):
				total_working_days = salary_slip.get(
					"payment_days", 1
				)  # since accruals do not have default_amount field
			else:
				total_working_days = salary_slip.get("total_working_days", 1)

			if not total_working_days:
				frappe.throw(
					_(
						"Cannot calculate payroll correction for salary component {0} because salary slip {1} has zero {2}."
					).format(
						frappe.bold(component),
						frappe.bold(salary_slip.name),
						_("payment days") if component_data.get("accrual_component") else _("working days"),
					)
				)

			per_day_amount = component_data.get(
				"per_day_amount", flt(component_data["default_amount"] / total_working_days)
			)
			arrear_amount = flt(per_day_amount * self.days_to_reverse)

			self.append(
				component_data["section"],
				{"salary_component": component, "amount": flt(arrear_amount, precision)},
			)

	def add_statutory_arrears(self, salary_slip, statutory, precision):
		"""PF and ESI on the days paid back, both shares: the month priced again with
		those days, less what the slip and earlier corrections of it already carry.
		Following the structure's own formulas keeps the ceiling right, which a
		per-day share of the month's deduction does not."""
		if not (statutory[0] or statutory[1]):
			return
		earlier = frappe.get_all(
			"Payroll Correction",
			filters={
				"docstatus": 1,
				"salary_slip_reference": salary_slip.name,
				"name": ("!=", self.name or ""),
			},
			fields=["name", "days_to_reverse"],
		)
		earlier_days = sum(flt(d.days_to_reverse) for d in earlier)
		preview = build_salary_slip(
			salary_slip.salary_structure,
			frappe.get_doc(
				{
					"doctype": "Salary Slip",
					"employee": self.employee,
					"salary_structure": salary_slip.salary_structure,
					"posting_date": salary_slip.posting_date,
					"start_date": salary_slip.start_date,
					"end_date": salary_slip.end_date,
				}
			),
			self.employee,
			lwp_days_corrected=earlier_days,
		)
		if flt(preview.total_working_days) != flt(salary_slip.total_working_days):
			return  # the month can no longer be priced like for like
		preview.payment_days = min(
			flt(salary_slip.payment_days) + earlier_days + flt(self.days_to_reverse),
			flt(preview.total_working_days),
		)
		preview.calculate_net_pay()

		repriced = statutory_amounts(preview, statutory)
		on_slip = statutory_amounts(salary_slip, statutory)
		raised = {}
		if earlier:
			for row in frappe.get_all(
				"Payroll Correction Child",
				filters={
					"parenttype": "Payroll Correction",
					"parent": ("in", [d.name for d in earlier]),
					"parentfield": ("in", ["deduction_arrears", "employer_arrears"]),
				},
				fields=["salary_component", "amount"],
			):
				raised[row.salary_component] = raised.get(row.salary_component, 0) + flt(row.amount)

		for bucket, table in (("deductions", "deduction_arrears"), ("employer", "employer_arrears")):
			for component, amount in repriced[bucket].items():
				due = flt(amount - on_slip[bucket].get(component, 0) - raised.get(component, 0), precision)
				if due > 0:
					self.append(table, {"salary_component": component, "amount": due})

	def validate_arrear_details(self):
		# Ensure that there are arrear details to process
		if not (self.earning_arrears or self.deduction_arrears or self.accrual_arrears):
			frappe.throw(_("No arrear details found"))

	def create_additional_salary(self):
		# employer contributions go the same way: the slip books them, never pays them
		for component in (
			(self.earning_arrears or []) + (self.deduction_arrears or []) + (self.get("employer_arrears") or [])
		):
			additional_salary = frappe.get_doc(
				{
					"doctype": "Additional Salary",
					"employee": self.employee,
					"company": self.company,
					"payroll_date": self.payroll_date,
					"salary_component": component.salary_component,
					"currency": self.currency,
					"amount": component.amount,
					"ref_doctype": "Payroll Correction",
					"ref_docname": self.name,
					"overwrite_salary_structure_amount": 0,
				}
			)
			additional_salary.flags.made_by_source = True
			additional_salary.insert()
			additional_salary.submit()

	def create_benefit_ledger_entry(self):
		for component in self.accrual_arrears or []:
			if not component.salary_component or not component.amount:
				continue

			is_flexible_benefit = frappe.db.get_value(
				"Salary Component", component.salary_component, "is_flexible_benefit"
			)

			frappe.get_doc(
				{
					"doctype": "Employee Benefit Ledger",
					"employee": self.employee,
					"employee_name": self.employee_name,
					"company": self.company,
					"payroll_period": self.payroll_period,
					"salary_component": component.salary_component,
					"transaction_type": "Accrual",
					"amount": component.amount,
					"reference_doctype": "Payroll Correction",
					"reference_document": self.name,
					"remarks": "Accrual via Payroll Correction",
					"salary_slip": self.salary_slip_reference,
					"flexible_benefit": is_flexible_benefit,
				}
			).insert(ignore_permissions=True)


def lost_per_unpaid_day(salary_slip, row) -> float:
	"""What each unpaid day took off a row that does not depend on payment days itself. An
	allowance worked on Basic, for example, comes down with Basic."""
	unpaid_days = flt(salary_slip.total_working_days) - flt(salary_slip.payment_days)
	if unpaid_days <= 0:
		return 0
	full = flt(row.default_amount)
	if frappe.get_cached_value("Salary Component", row.salary_component, "round_to_the_nearest_integer"):
		full = rounded(full)
	return (full - flt(row.amount)) / unpaid_days
