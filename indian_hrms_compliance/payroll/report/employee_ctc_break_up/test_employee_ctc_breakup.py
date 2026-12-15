import frappe
from frappe.utils import flt

from indian_hrms_compliance.payroll.ctc import get_ctc_breakup
from indian_hrms_compliance.payroll.report.employee_ctc_break_up.employee_ctc_break_up import (
	SalaryBreakupReport,
	execute,
)
from indian_hrms_compliance.payroll.report.salary_register.salary_register import _group_earnings
from indian_hrms_compliance.tests.utils import HRMSTestSuite

COMPANY = "_Test Company"
STRUCTURE = "Test CTC Ladder"


class TestEmployeeCTCBreakup(HRMSTestSuite):
	"""Structure used by every test (base 40,000, monthly):

	Basic (TLB)            base * 0.5          20,000   wages
	HRA (TLH)              TLB * 0.4            8,000   wages
	Statutory Bonus (TLSB) round(TLB * 0.0833)  1,666   Exclude from Gross Wages
	Special (TLS)          base - the rest     10,334   wages
	Employer PF (TLEPF)    TLB * 0.12           2,400   statistical
	Gratuity (TLG)         round(TLB * 0.0481)    962   statistical, Exclude from CTC
	PF (TLPF)              TLB * 0.12           2,400   deduction
	Flexible benefit       12,000 a year on the assignment

	Gross Pay 40,000 + employer 2,400 + benefits 1,000 = CTC 43,400 a month
	CTC + Gratuity 962 = total cost 44,362; net 40,000 - 2,400 = 37,600
	"""

	def setUp(self):
		self.employee = make_test_employee()
		self.assignment = make_test_assignment(self.employee)

	def tearDown(self):
		frappe.db.rollback()

	def test_ladder(self):
		b = get_ctc_breakup(self.assignment)
		self.assertEqual((b.gross_wages, b.bonus_advance, b.gross_pay), (38334, 1666, 40000))
		self.assertEqual(
			[(r.component, r.per_cycle) for r in b.employer], [("Test Ladder Employer PF", 2400)]
		)
		self.assertEqual([(r.component, r.annual) for r in b.benefits], [("Test Ladder Fuel", 12000)])
		self.assertEqual((b.ctc, b.ctc_annual), (43400, 520800))
		self.assertEqual((b.provisions_total, b.total_cost), (962, 44362))
		self.assertEqual(b.net_pay, 37600)

	def test_assignment_ctc_matches_report(self):
		self.assertEqual(flt(self.assignment.ctc), 520800)
		self.assertEqual(flt(self.assignment.annual_gross_earning), 480000)
		report = SalaryBreakupReport(self.employee, self.assignment.name)
		self.assertEqual(report.ctc, flt(self.assignment.ctc))

	def test_report_rows(self):
		_columns, data, message, *_rest = execute(
			{"employee": self.employee, "salary_structure_assignment": self.assignment.name}
		)
		rows = {r["salary_component"]: r for r in data}
		self.assertEqual(
			[r["salary_component"] for r in data if r.get("bold")],
			[
				"Gross Wages",
				"Statutory Bonus (Advance)",
				"Gross Pay",
				"Employer Contributions",
				"Flexible Benefits",
				"Cost to Company (CTC)",
				"Provisions (outside CTC)",
				"Total Cost to Company",
				"Deductions",
				"Net Take-Home",
			],
		)
		self.assertEqual(rows["Cost to Company (CTC)"]["percent_of_ctc"], 100)
		self.assertAlmostEqual(
			sum(
				rows[k]["percent_of_ctc"]
				for k in ("Gross Pay", "Employer Contributions", "Flexible Benefits")
			),
			100,
			delta=0.05,
		)
		# the flexible benefit is shown once, in its own block
		self.assertEqual(sum(1 for r in data if r["salary_component"].startswith("Test Ladder Fuel")), 1)
		basic = rows["Test Ladder Basic (TLB)"]
		self.assertEqual(
			(basic["type"], basic["formula"], basic["per_cycle"]), ("Formula", "base * 0.5", 20000)
		)
		self.assertEqual(rows["Test Ladder Gratuity (TLG)"]["annual"], 11544)
		self.assertEqual(rows["Total Cost to Company"]["annual"], 532344)
		self.assertIn("Total Cost (with Gratuity)", message)
		self.assertNotIn("save the assignment again", message)

	def test_stale_ctc_field_is_flagged(self):
		self.assignment.db_set("ctc", 1000)
		message = execute({"employee": self.employee, "salary_structure_assignment": self.assignment.name})[2]
		self.assertIn("save the assignment again", message)

	def test_no_ctc_without_base(self):
		self.assignment.db_set({"base": 0, "variable": 0})
		frappe.db.delete("Employee Benefit Detail", {"parent": self.assignment.name})
		self.assertRaises(frappe.ValidationError, SalaryBreakupReport, self.employee, self.assignment.name)

	def test_salary_register_groups_earnings_like_the_report(self):
		groups = _group_earnings(
			[
				"Test Ladder Basic",
				"Test Ladder Statutory Bonus",
				"Test Ladder Employer PF",
				"Test Ladder Gratuity",
			]
		)
		self.assertEqual(groups["wages"], ["Test Ladder Basic"])
		self.assertEqual(groups["bonus"], ["Test Ladder Statutory Bonus"])
		self.assertEqual(groups["employer"], ["Test Ladder Employer PF"])
		self.assertEqual(groups["provisions"], ["Test Ladder Gratuity"])


COMPONENTS = (
	# name, abbr, type, flags
	("Test Ladder Basic", "TLB", "Earning", {}),
	("Test Ladder HRA", "TLH", "Earning", {}),
	("Test Ladder Statutory Bonus", "TLSB", "Earning", {"exclude_from_gross_wages": 1}),
	("Test Ladder Special", "TLS", "Earning", {}),
	("Test Ladder Employer PF", "TLEPF", "Earning", {"statistical_component": 1}),
	("Test Ladder Gratuity", "TLG", "Earning", {"statistical_component": 1, "exclude_from_ctc": 1}),
	("Test Ladder PF", "TLPF", "Deduction", {}),
	(
		"Test Ladder Fuel",
		"TLF",
		"Earning",
		{
			"is_flexible_benefit": 1,
			"accrual_component": 1,
			"payout_method": "Accrue per cycle, pay only on claim",
			"is_tax_applicable": 0,
			"max_benefit_amount": 20000,
		},
	),
)


def make_test_employee():
	branch = "Test CTC Branch"
	if not frappe.db.exists("Branch", branch):
		frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()
	employee = frappe.get_doc(
		{
			"doctype": "Employee",
			"first_name": "Test CTC Ladder",
			"gender": "Female",
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2024-01-01",
			"company": COMPANY,
			"branch": branch,
			"status": "Active",
		}
	).insert()
	return employee.name


def make_test_assignment(employee):
	meta = frappe.get_meta("Salary Component")
	for name, abbr, kind, flags in COMPONENTS:
		if frappe.db.exists("Salary Component", name):
			continue
		flags = {k: v for k, v in flags.items() if meta.has_field(k)}
		frappe.get_doc(
			{
				"doctype": "Salary Component",
				"salary_component": name,
				"salary_component_abbr": abbr,
				"type": kind,
				"depends_on_payment_days": 0,
				**flags,
			}
		).insert()

	def row(component, abbr, formula, **extra):
		return {
			"salary_component": component,
			"abbr": abbr,
			"amount_based_on_formula": 1,
			"formula": formula,
			"depends_on_payment_days": 0,
			**extra,
		}

	if frappe.db.exists("Salary Structure", STRUCTURE):
		frappe.db.delete("Salary Structure", STRUCTURE)
	currency = frappe.get_cached_value("Company", COMPANY, "default_currency")
	structure = frappe.get_doc(
		{
			"doctype": "Salary Structure",
			"name": STRUCTURE,
			"company": COMPANY,
			"currency": currency,
			"payroll_frequency": "Monthly",
			"is_active": "Yes",
			"max_benefits": 20000,
			"earnings": [
				row("Test Ladder Basic", "TLB", "base * 0.5"),
				row("Test Ladder HRA", "TLH", "TLB * 0.4"),
				row("Test Ladder Statutory Bonus", "TLSB", "round(TLB * 0.0833)"),
				row("Test Ladder Special", "TLS", "base - TLB - TLH - TLSB"),
				row("Test Ladder Employer PF", "TLEPF", "TLB * 0.12", statistical_component=1),
				row("Test Ladder Gratuity", "TLG", "round(TLB * 0.0481)", statistical_component=1),
			],
			"deductions": [row("Test Ladder PF", "TLPF", "TLB * 0.12")],
		}
	).insert()
	structure.submit()
	assignment = frappe.get_doc(
		{
			"doctype": "Salary Structure Assignment",
			"employee": employee,
			"salary_structure": STRUCTURE,
			"company": COMPANY,
			"currency": currency,
			"from_date": "2026-04-01",
			"base": 40000,
			"employee_benefits": [{"salary_component": "Test Ladder Fuel", "amount": 12000}],
		}
	).insert()
	assignment.submit()
	return assignment
