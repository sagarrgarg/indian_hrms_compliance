# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt, get_link_to_form, has_common
from frappe.utils.formatters import fmt_money
from frappe.utils.jinja import render_template

from indian_hrms_compliance.hr.employee_access import within_companies


class SalaryBreakupReport:
	"""CTC break-up of one Salary Structure Assignment, from payroll.ctc: the same
	figures the assignment's CTC field holds, for a full pay cycle (this month's
	attendance does not change them). Percentages are of CTC, so Gross Pay,
	employer contributions and flexible benefits add up to 100%; Gratuity and other
	provisions are shown after CTC, up to the Total cost to company the books
	expense."""

	def __init__(self, employee, salary_structure_assignment):
		from indian_hrms_compliance.payroll.ctc import get_ctc_breakup

		self.employee = employee
		self.salary_structure_assignment = salary_structure_assignment
		assignment = frappe.get_doc("Salary Structure Assignment", salary_structure_assignment)
		if assignment.employee != employee:
			frappe.throw(
				_("Salary Structure Assignment {0} is not for Employee {1}").format(
					salary_structure_assignment, employee
				)
			)
		self.salary_structure = assignment.salary_structure
		self.currency = assignment.currency
		self.assignment_date = assignment.from_date
		self.income_tax_slab = assignment.income_tax_slab
		self.stored_ctc = flt(assignment.ctc)
		self.breakup = get_ctc_breakup(assignment)
		self.payroll_frequency = self.breakup.frequency or "Monthly"
		self.cycle_multiplier = self.breakup.periods
		self.ctc = self.breakup.ctc_annual
		self.validate_ctc()
		self.gross_pay = self.breakup.gross_pay
		self.net_pay = self.breakup.net_pay
		self.structure_rows = {
			d.salary_component: d
			for d in frappe.get_cached_doc("Salary Structure", self.salary_structure).get("earnings")
			+ frappe.get_cached_doc("Salary Structure", self.salary_structure).get("deductions")
		}

	def validate_ctc(self):
		if not self.ctc:
			frappe.throw(
				_("No CTC for employee {0}: set a Base on {1}").format(
					frappe.bold(self.employee),
					get_link_to_form(
						"Salary Structure Assignment",
						self.salary_structure_assignment,
						"Salary Structure Assignment",
					),
				),
				title=_("CTC Missing for Employee"),
			)

	def get_data(self):
		b = self.breakup
		data = []
		data += self.section("wages")
		data += self.section("bonus")
		data.append(self.total_row(_("Gross Pay"), b.gross_pay, b.gross_pay_annual))
		data += self.section("employer")
		data += self.section("benefits")
		data.append(self.total_row(_("Cost to Company (CTC)"), b.ctc, b.ctc_annual))
		if b.provisions:
			data += self.section("provisions")
			data.append(self.total_row(_("Total Cost to Company"), b.total_cost, b.total_cost_annual))
		data += self.section("deductions", always=True)
		data += self.section("tax")
		data.append(self.total_row(_("Net Take-Home"), b.net_pay, b.net_pay_annual))
		return data

	def section(self, block, always=False):
		rows = self.breakup[block]
		if not rows and not always:
			return []
		heading = {
			"wages": _("Gross Wages"),
			"bonus": _("Statutory Bonus (Advance)"),
			"employer": _("Employer Contributions"),
			"benefits": _("Flexible Benefits"),
			"provisions": _("Provisions (outside CTC)"),
			"deductions": _("Deductions"),
			"tax": _("Tax Deductions"),
		}[block]
		out = [self.total_row(heading, sum(r.per_cycle for r in rows), sum(r.annual for r in rows))]
		for r in rows:
			structure_row = self.structure_rows.get(r.component) or frappe._dict()
			is_formula = bool(structure_row.amount_based_on_formula and structure_row.formula)
			if r.note:
				# benefits: the assignment's yearly figure; PT / LWF: the state's rules
				kind, formula = (_("Fixed") if block == "benefits" else _("Computed")), r.note
			elif is_formula:
				kind, formula = _("Formula"), structure_row.formula
			else:
				kind, formula = _("Fixed"), r.per_cycle or "-"
			out.append(
				{
					"salary_component": f"{r.component} ({r.abbr})" if r.abbr else r.component,
					"type": kind,
					"formula": formula,
					"per_cycle": r.per_cycle,
					"annual": r.annual,
					"percent_of_ctc": self.calculate_percent_of_ctc(r.annual),
					"indent": 1,
				}
			)
		return out

	def total_row(self, label, per_cycle, annual):
		return {
			"salary_component": label,
			"type": "",
			"formula": "",
			"per_cycle": flt(per_cycle, 2),
			"annual": flt(annual, 2),
			"percent_of_ctc": self.calculate_percent_of_ctc(annual),
			"bold": True,
			"indent": 0,
		}

	def calculate_percent_of_ctc(self, amount):
		return flt(flt(amount) * 100 / self.ctc, 2) if self.ctc else 0

	def get_per_cycle_ctc(self):
		return flt(self.breakup.ctc, 2)

	def format_currency(self, amount):
		return fmt_money(amount, precision=2, currency=self.currency)

	def get_columns(self) -> list[dict]:
		"""Return columns for the report.

		One field definition per column, just like a DocType field definition.
		"""
		return [
			{
				"label": _("Component"),
				"fieldname": "salary_component",
				"fieldtype": "Data",
				"width": 300,
				"fixed": 1,
			},
			{
				"label": _("Type"),
				"fieldname": "type",
				"fieldtype": "Data",
				"width": 150,
				"fixed": 1,
			},
			{
				"label": _("Formula/Amount"),
				"fieldname": "formula",
				"fieldtype": "Data",
				"width": 250,
				"fixed": 1,
			},
			{
				"label": _(self.payroll_frequency),
				"fieldname": "per_cycle",
				"fieldtype": "Currency",
				"width": 250,
				"options": "currency",
				"fixed": 1,
			},
			{
				"label": _("Annual"),
				"fieldname": "annual",
				"fieldtype": "Currency",
				"width": 250,
				"options": "currency",
				"fixed": 1,
			},
			{
				"label": _("Percent of CTC (%)"),
				"fieldname": "percent_of_ctc",
				"fieldtype": "Percent",
				"width": 200,
				"fixed": 1,
			},
			{
				"fieldname": "currency",
				"label": _("Currency"),
				"fieldtype": "Link",
				"options": "Currency",
				"hidden": 1,
				"value": self.currency,
			},
		]

	def get_message(self):
		path = "indian_hrms_compliance/payroll/report/employee_ctc_break_up/employee_profile_card.html"
		employee_name, designation, image = frappe.get_value(
			"Employee", self.employee, ["employee_name", "designation", "image"]
		)
		context = dict(
			{
				"employee_name": employee_name,
				"designation": designation,
				"image": image,
				"salary_structure": self.salary_structure,
				"per_cycle": self.payroll_frequency,
				"annual_ctc": self.format_currency(self.ctc),
				"per_cycle_ctc": self.format_currency(self.get_per_cycle_ctc()),
				"per_cycle_gross_pay": self.format_currency(self.gross_pay),
				"per_cycle_net_pay": self.format_currency(self.net_pay),
				"per_cycle_total_cost": self.format_currency(self.breakup.total_cost)
				if self.breakup.provisions
				else None,
				"stored_ctc": self.format_currency(self.stored_ctc)
				if abs(self.stored_ctc - flt(self.ctc)) > 1
				else None,
				"assignment_date": frappe.utils.global_date_format(self.assignment_date, "long"),
				"income_tax_slab": self.income_tax_slab,
			}
		)
		# nosemgrep: frappe-semgrep-rules.rules.security.frappe-ssti
		employee_profile_card = render_template(path, context=context, is_path=True)
		return employee_profile_card


@within_companies
def execute(filters: dict | None = None):
	"""Return columns and data for the report.

	This is the main entry point for the report. It accepts the filters as a
	dictionary and should return columns and data. It is called by the framework
	every time the report is refreshed or a filter is updated.
	"""
	employee = filters.get("employee")
	salary_structure_assignment = filters.get("salary_structure_assignment")

	missing_filter = (
		"Employee"
		if not employee
		else "Salary Structure Assignment"
		if not salary_structure_assignment
		else None
	)
	if missing_filter:
		frappe.throw(
			_("Please set {0} to get CTC report").format(frappe.bold(missing_filter)),
			title=_("Missing value for filters"),
		)

	validate_employee_access(employee)

	salary_breakup_report = SalaryBreakupReport(employee, salary_structure_assignment)

	data = salary_breakup_report.get_data()
	columns = salary_breakup_report.get_columns()
	message = salary_breakup_report.get_message()
	return columns, data, message, None, None


ROLES_ALLOWED_TO_VIEW_ANY_EMPLOYEE = ("System Manager", "HR Manager", "HR User")


def validate_employee_access(employee: str):
	# HR kept to one company sees the pay of its people only
	can_view_any_employee = has_common(
		ROLES_ALLOWED_TO_VIEW_ANY_EMPLOYEE, frappe.get_roles()
	) and frappe.has_permission("Employee", "read", employee)
	is_own_record = frappe.db.get_value("Employee", employee, "user_id") == frappe.session.user

	if not can_view_any_employee and not is_own_record:
		frappe.throw(
			_("You are not permitted to access the CTC report of another employee."),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)
