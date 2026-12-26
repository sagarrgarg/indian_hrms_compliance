# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _, bold
from frappe.query_builder.functions import Abs, Sum
from frappe.utils import cstr, flt, get_datetime, get_link_to_form

from erpnext.accounts.general_ledger import make_gl_entries
from erpnext.controllers.accounts_controller import AccountsController

from indian_hrms_compliance.compat import agg

# Exits where the five years are not needed: death, disablement due to accident or
# disease, and the end of a fixed term (Code on Social Security, 2020, s.53(1) second
# proviso). On death the exact service counts, pro rata (s.53(2) third proviso). A
# fixed term needs one year under the contract and then counts whole years like any
# other service (Social Security (Central) Rules, 2026, rule 33(1)(a) second proviso).
DEATH = "Death"
FIXED_TERM = "End of Contract"
DISABLEMENT = "Disablement (Accident or Disease)"

# Days worked in a year that make it a year of continuous service (s.54(2)). The High
# Courts count four years and this many days as the five years gratuity asks for
# (Mettur Beardsell, Madras 1996; followed in Kerala 2015 and Delhi 2024).
DAYS_THAT_MAKE_A_YEAR = 240

# Statutory ceiling on gratuity payable — ₹20,00,000 under the Payment of
# Gratuity Act, Sec 4(3) (retained by the Code on Social Security, 2020).
# Anything above this is ex-gratia (taxable) and must be paid outside the
# statutory gratuity, so the computed amount is capped here.
DEFAULT_GRATUITY_CEILING = 2000000.0


def _gratuity_ceiling() -> float:
	"""The statutory gratuity ceiling. Overridable via HR Settings.gratuity_ceiling
	when that field exists (defensive — never raises if it doesn't)."""
	meta = frappe.get_meta("HR Settings")
	if meta.has_field("gratuity_ceiling"):
		val = frappe.db.get_single_value("HR Settings", "gratuity_ceiling")
		if val:
			return flt(val)
	return DEFAULT_GRATUITY_CEILING


class Gratuity(AccountsController):
	def validate(self):
		data = self.calculate_work_experience_and_amount()
		self.current_work_experience = data["current_work_experience"]
		self.amount = data["amount"]
		self.set_status()

	@property
	def gratuity_settings(self):
		if not hasattr(self, "_gratuity_settings"):
			self._gratuity_settings = frappe.db.get_value(
				"Gratuity Rule",
				self.gratuity_rule,
				[
					"work_experience_calculation_function as method",
					"total_working_days_per_year",
					"minimum_year_for_gratuity",
					"calculate_gratuity_amount_based_on",
				],
				as_dict=True,
			)

		return self._gratuity_settings

	def set_status(self, update=False):
		status = {"0": "Draft", "1": "Submitted", "2": "Cancelled"}[cstr(self.docstatus or 0)]

		if self.docstatus == 1:
			precision = self.precision("paid_amount")
			if flt(self.paid_amount) > 0 and flt(self.amount, precision) == flt(self.paid_amount, precision):
				status = "Paid"
			else:
				status = "Unpaid"

		if update and self.status != status:
			self.db_set("status", status)
		else:
			self.status = status

	def on_submit(self):
		if self.pay_via_salary_slip:
			self.create_additional_salary()
		else:
			self.create_gl_entries()

	def on_cancel(self):
		self.ignore_linked_doctypes = ["GL Entry", "Payment Ledger Entry", "Advance Payment Ledger Entry"]
		if not self.pay_via_salary_slip:  # that one is booked by the slip
			self.create_gl_entries(cancel=True)
		self.set_status(update=True)

	def create_gl_entries(self, cancel=False):
		gl_entries = self.get_gl_entries()
		make_gl_entries(gl_entries, cancel)

	def get_gl_entries(self):
		gl_entry = []
		# payable entry
		if self.amount:
			gl_entry.append(
				self.get_gl_dict(
					{
						"account": self.payable_account,
						"credit": self.amount,
						"credit_in_account_currency": self.amount,
						"against": self.expense_account,
						"party_type": "Employee",
						"party": self.employee,
						"against_voucher_type": self.doctype,
						"against_voucher": self.name,
						"cost_center": self.cost_center,
					},
					item=self,
				)
			)

			# expense entries
			gl_entry.append(
				self.get_gl_dict(
					{
						"account": self.expense_account,
						"debit": self.amount,
						"debit_in_account_currency": self.amount,
						"against": self.payable_account,
						"cost_center": self.cost_center,
					},
					item=self,
				)
			)
		else:
			frappe.throw(_("Total Amount cannot be zero"))

		return gl_entry

	def create_additional_salary(self):
		if self.pay_via_salary_slip:
			additional_salary = frappe.new_doc("Additional Salary")
			additional_salary.employee = self.employee
			additional_salary.salary_component = self.salary_component
			additional_salary.overwrite_salary_structure_amount = 0
			additional_salary.amount = self.amount
			additional_salary.payroll_date = self.payroll_date
			additional_salary.company = self.company
			additional_salary.ref_doctype = self.doctype
			additional_salary.ref_docname = self.name
			additional_salary.flags.made_by_source = True
			additional_salary.submit()

	def set_total_advance_paid(self):
		from indian_hrms_compliance.overrides.employee_payment_entry import paid_by_payment_entries

		aple = frappe.qb.DocType("Advance Payment Ledger Entry")
		paid_amount = (
			frappe.qb.from_(aple)
			.select(Abs(Sum(aple.amount)).as_("paid_amount"))
			.where(
				(aple.company == self.company)
				& (aple.against_voucher_type == self.doctype)
				& (aple.against_voucher_no == self.name)
				& (aple.delinked == 0)
			)
		).run(as_dict=True)[0].paid_amount or paid_by_payment_entries(self.doctype, self.name)

		if flt(paid_amount) > self.amount:
			frappe.throw(_("Row {0}# Paid Amount cannot be greater than Total amount"))

		self.db_set("paid_amount", paid_amount)
		self.set_status(update=True)

	@frappe.whitelist()
	def calculate_work_experience_and_amount(self) -> dict:
		if self.gratuity_settings.method == "Manual":
			current_work_experience = flt(self.current_work_experience)
		else:
			current_work_experience = self.get_work_experience()

		gratuity_amount = self.get_gratuity_amount(current_work_experience)

		return {"current_work_experience": current_work_experience, "amount": gratuity_amount}

	def get_work_experience(self) -> float:
		work_experience, due = self.service_years()
		if not due and self.exit_details()[0] == FIXED_TERM:
			frappe.throw(
				_(
					"Employee: {0} was under the contract for less than one year, and a fixed term then gives no gratuity"
				).format(bold(self.employee))
			)
		if not due:
			frappe.throw(
				_("Employee: {0} have to complete minimum {1} years for gratuity").format(
					bold(self.employee), self.gratuity_settings.minimum_year_for_gratuity
				)
			)
		return work_experience or 0

	def service_years(self) -> tuple[float, bool]:
		"""``(years, due)``: the service gratuity is worked on, and whether it is due.
		On death and disablement the rule's minimum does not apply, and on death the
		exact service counts. A fixed term needs one year under the contract."""
		rule = self.gratuity_settings
		days = self.get_total_working_days()
		per_year = rule.total_working_days_per_year or 1
		exit_type, reason = self.exit_details()

		if rule.method == "Round off Work Experience" and exit_type != DEATH:
			years = round(days / per_year)
		else:
			years = flt(days / per_year, self.precision("current_work_experience"))

		if exit_type == DEATH or reason == DISABLEMENT:
			due = True
		elif exit_type == FIXED_TERM:
			# the day of joining and the last day both count: twelve months are a year
			due = days + 1 >= per_year
		elif self.in_india():
			due = days >= self.days_needed()
		else:
			due = years >= flt(rule.minimum_year_for_gratuity)
		return years, due

	def in_india(self) -> bool:
		return frappe.get_cached_value("Company", self.company, "country") == "India"

	def days_needed(self) -> float:
		"""The service the rule's minimum comes to in India, where the last of those
		years is complete with 240 days worked."""
		rule = self.gratuity_settings
		per_year = rule.total_working_days_per_year or 1
		minimum = flt(rule.minimum_year_for_gratuity)
		if not minimum:
			return 0
		return (minimum - 1) * per_year + min(DAYS_THAT_MAKE_A_YEAR, per_year)

	def service_basis(self) -> str | None:
		"""Says so when gratuity is due only because 240 days of the last year count as
		a year: the Code asks for the full years, and the courts read it this way."""
		rule = self.gratuity_settings
		exit_type, reason = self.exit_details()
		if exit_type in (DEATH, FIXED_TERM) or reason == DISABLEMENT or not self.in_india():
			return None
		days = self.get_total_working_days()
		per_year = rule.total_working_days_per_year or 1
		minimum = flt(rule.minimum_year_for_gratuity)
		if not minimum or not self.days_needed() <= days < minimum * per_year:
			return None
		whole = int(days // per_year)
		return _(
			"due on {0} years and {1} days of service because {2} days worked in the last year count as a year (High Courts of Madras, Kerala and Delhi; the Code asks for {3} years). Check the days worked before paying."
		).format(whole, int(days - whole * per_year), DAYS_THAT_MAKE_A_YEAR, f"{minimum:g}")

	def exit_details(self) -> tuple[str | None, str | None]:
		"""Type and reason of the employee's latest approved exit."""
		return frappe.db.get_value(
			"Exit Request",
			{"employee": self.employee, "status": ("in", ("Approved", "Completed"))},
			["request_type", "reason_category"],
			order_by="submission_date desc",
		) or (None, None)

	def get_total_working_days(self) -> float:
		date_of_joining, relieving_date = frappe.db.get_value(
			"Employee", self.employee, ["date_of_joining", "relieving_date"]
		)
		if not relieving_date:
			frappe.throw(
				_("Please set Relieving Date for employee: {0}").format(
					bold(get_link_to_form("Employee", self.employee))
				)
			)

		total_working_days = (get_datetime(relieving_date) - get_datetime(date_of_joining)).days

		# In India absence and unpaid leave do not shorten service: it stays continuous
		# unless an order under the standing orders treats the absence as a break
		# (Code on Social Security, 2020, s.54).
		if frappe.get_cached_value("Company", self.company, "country") == "India":
			return total_working_days

		payroll_based_on = frappe.db.get_single_value("Payroll Settings", "payroll_based_on") or "Leave"
		if payroll_based_on == "Leave":
			total_lwp = self.get_non_working_days(relieving_date, "On Leave")
			total_working_days -= total_lwp
		elif payroll_based_on == "Attendance":
			total_absent = self.get_non_working_days(relieving_date, "Absent")
			total_working_days -= total_absent

		return total_working_days

	def get_non_working_days(self, relieving_date: str, status: str) -> float:
		filters = {
			"docstatus": 1,
			"status": status,
			"employee": self.employee,
			"attendance_date": ("<=", get_datetime(relieving_date)),
		}

		if status == "On Leave":
			lwp_leave_types = frappe.get_all("Leave Type", filters={"is_lwp": 1}, pluck="name")
			filters["leave_type"] = ("IN", lwp_leave_types)

		record = frappe.get_all("Attendance", filters=filters, fields=[agg("COUNT", "*", "total_lwp")])
		return record[0].total_lwp if len(record) else 0

	def get_gratuity_amount(self, experience: float) -> float:
		total_component_amount = self.get_total_component_amount()
		calculate_amount_based_on = self.gratuity_settings.calculate_gratuity_amount_based_on

		gratuity_amount = 0
		slabs = self.get_gratuity_rule_slabs()
		slab_found = False
		years_left = experience

		for slab in slabs:
			if calculate_amount_based_on == "Current Slab":
				if self._is_experience_within_slab(slab, experience):
					gratuity_amount = (
						total_component_amount * experience * slab.fraction_of_applicable_earnings
					)
					if slab.fraction_of_applicable_earnings:
						slab_found = True

				if slab_found:
					break

			elif calculate_amount_based_on == "Sum of all previous slabs":
				# no slabs, fraction applicable for all years
				if slab.to_year == 0 and slab.from_year == 0:
					gratuity_amount += (
						years_left * total_component_amount * slab.fraction_of_applicable_earnings
					)
					slab_found = True
					break

				# completed more years than the current slab, so consider fraction for current slab too
				if self._is_experience_beyond_slab(slab, experience):
					gratuity_amount += (
						(slab.to_year - slab.from_year)
						* total_component_amount
						* slab.fraction_of_applicable_earnings
					)
					years_left -= slab.to_year - slab.from_year
					slab_found = True

				elif self._is_experience_within_slab(slab, experience):
					gratuity_amount += (
						years_left * total_component_amount * slab.fraction_of_applicable_earnings
					)
					slab_found = True
					break

		if not slab_found:
			frappe.throw(
				_(
					"No applicable slab found for the calculation of gratuity amount as per the Gratuity Rule: {0}"
				).format(bold(self.gratuity_rule))
			)

		# Cap at the statutory ceiling (₹20L). Excess is ex-gratia / taxable.
		ceiling = _gratuity_ceiling()
		if ceiling and gratuity_amount > ceiling:
			gratuity_amount = ceiling

		return flt(gratuity_amount, self.precision("amount"))

	def get_total_component_amount(self) -> float:
		"""The last drawn wage, at its full-month rate. A rule that lists no earning
		components takes the company's Basic and Dearness Allowance: the wage
		gratuity is worked on in India."""
		applicable_earning_components = self.get_applicable_components()
		salary_slip = get_last_salary_slip(self.employee)
		if not salary_slip:
			frappe.throw(_("No Salary Slip found for Employee: {0}").format(bold(self.employee)))

		if not applicable_earning_components:
			total_amount = basic_and_da(salary_slip)
			if total_amount is None:
				frappe.throw(
					_(
						"No Basic or Dearness Allowance found in the last salary slip of {0}. Set them in the Statutory Component Mapping of {1}, or list the earning components in Gratuity Rule {2}."
					).format(
						bold(self.employee),
						bold(self.company),
						bold(get_link_to_form("Gratuity Rule", self.gratuity_rule)),
					)
				)
			return total_amount

		total_amount = 0
		component_found = False
		for row in salary_slip.earnings:
			if row.salary_component in applicable_earning_components:
				total_amount += flt(row.default_amount)
				component_found = True

		if not component_found:
			frappe.throw(
				_("No applicable Earning component found in last salary slip for Gratuity Rule: {0}").format(
					bold(get_link_to_form("Gratuity Rule", self.gratuity_rule))
				)
			)

		return total_amount

	def get_applicable_components(self) -> list[str]:
		return frappe.get_all(
			"Gratuity Applicable Component", filters={"parent": self.gratuity_rule}, pluck="salary_component"
		)

	def get_gratuity_rule_slabs(self) -> list[dict]:
		return frappe.get_all(
			"Gratuity Rule Slab",
			filters={"parent": self.gratuity_rule},
			fields=["from_year", "to_year", "fraction_of_applicable_earnings"],
			order_by="idx",
		)

	def _is_experience_within_slab(self, slab: dict, experience: float) -> bool:
		return bool(slab.from_year <= experience and (experience <= slab.to_year or slab.to_year == 0))

	def _is_experience_beyond_slab(self, slab: dict, experience: float) -> bool:
		return bool(slab.from_year < experience and (slab.to_year < experience and slab.to_year != 0))


def basic_and_da(salary_slip) -> float | None:
	"""Full-month Basic + Dearness Allowance on a slip, by the company's Statutory
	Component Mapping or, without one, by component name. None when the slip has neither."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)
	from indian_hrms_compliance.overrides.salary_structure_validator import _slip_pf_wage

	return _slip_pf_wage(salary_slip, get_mapping_for_company(salary_slip.company))


def get_last_salary_slip(employee: str) -> dict | None:
	salary_slip = frappe.db.get_value(
		"Salary Slip", {"employee": employee, "docstatus": 1}, order_by="start_date desc"
	)
	if salary_slip:
		return frappe.get_doc("Salary Slip", salary_slip)
