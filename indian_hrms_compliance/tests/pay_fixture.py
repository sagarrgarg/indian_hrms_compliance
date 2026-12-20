"""A submitted, active salary structure for tests that make employees.

Create Employee and the statutory checks need a real structure (hr/pay_assignment.py):
Basic is the whole base, PF is 12% of Basic within the EPF ceiling, ESI is worked out
while Basic is within 21,000, and the employer shares are statistical rows. Made once
per company and kept, like the other ZZ fixtures of these tests.
"""

import frappe

PF_FORMULA = "round(0.12 * (B if B < 25000 else 25000))"
COMPONENTS = (
	("Basic", "B", "Earning"),
	("Provident Fund", "PF", "Deduction"),
	("Employer Provident Fund", "EPF", "Earning"),
	("Employee State Insurance", "ESI", "Deduction"),
	("Employer ESI", "EESI", "Earning"),
)


def _component(name, abbr, kind):
	if not frappe.db.exists("Salary Component", name):
		frappe.get_doc(
			{
				"doctype": "Salary Component",
				"salary_component": name,
				"salary_component_abbr": abbr,
				"type": kind,
			}
		).insert(ignore_permissions=True)


def active_structure(company, name=None) -> str:
	name = name or "ZZ Test Pay Structure - {}".format(frappe.get_cached_value("Company", company, "abbr"))
	if frappe.db.exists("Salary Structure", name):
		if frappe.db.get_value("Salary Structure", name, "is_active") != "Yes":
			frappe.db.set_value("Salary Structure", name, "is_active", "Yes")
		return name
	for component in COMPONENTS:
		_component(*component)
	esi = "B <= 21000"
	doc = frappe.get_doc(
		{
			"doctype": "Salary Structure",
			"name": name,
			"company": company,
			"currency": frappe.get_cached_value("Company", company, "default_currency"),
			"payroll_frequency": "Monthly",
			"is_active": "Yes",
			"earnings": [
				{
					"salary_component": "Basic",
					"abbr": "B",
					"amount_based_on_formula": 1,
					"formula": "base",
					"depends_on_payment_days": 1,
				},
				{
					"salary_component": "Employer Provident Fund",
					"abbr": "EPF",
					"amount_based_on_formula": 1,
					"formula": PF_FORMULA,
					"statistical_component": 1,
					"depends_on_payment_days": 0,
				},
				{
					"salary_component": "Employer ESI",
					"abbr": "EESI",
					"amount_based_on_formula": 1,
					"formula": "ceil(B * 0.0325)",
					"condition": esi,
					"statistical_component": 1,
					"depends_on_payment_days": 0,
				},
			],
			"deductions": [
				{
					"salary_component": "Provident Fund",
					"abbr": "PF",
					"amount_based_on_formula": 1,
					"formula": PF_FORMULA,
					"depends_on_payment_days": 0,
				},
				{
					"salary_component": "Employee State Insurance",
					"abbr": "ESI",
					"amount_based_on_formula": 1,
					"formula": "ceil(B * 0.0075)",
					"condition": esi,
					"depends_on_payment_days": 0,
				},
			],
		}
	)
	doc.insert(ignore_permissions=True)
	doc.submit()
	return doc.name
