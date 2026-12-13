# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Flexible benefits moved to the Frappe HR v16 model (payout method + Employee
Benefit Ledger). Map the v15 settings so existing benefits keep paying:

* Salary Component: "Pay Against Benefit Claim" -> "Accrue per cycle, pay only on
  claim" (accrual, unclaimed balance paid and taxed in the last cycle); otherwise ->
  "Pay every payroll cycle" (the v15 pro-rata payout).
* Employee Benefit Application Detail: earning_component -> salary_component.
* v15 kept flexible benefits as earning rows of the Salary Structure (yearly limit =
  the component's Max Benefit Amount). Copy them into the structure's and its
  assignments' Flexible Benefits tables; the slip skips the old rows. v15 paid them
  only against a Benefit Application, so keep that rule (Payroll Settings >
  Mandatory Benefit Application).
"""

import frappe
from frappe.utils import flt


def execute():
	if frappe.db.has_column("Salary Component", "pay_against_benefit_claim"):
		for row in frappe.db.sql(
			"""select name, pay_against_benefit_claim from `tabSalary Component`
			where is_flexible_benefit = 1 and ifnull(payout_method, '') = ''""",
			as_dict=True,
		):
			if row.pay_against_benefit_claim:
				values = {
					"payout_method": "Accrue per cycle, pay only on claim",
					"accrual_component": 1,
					"final_cycle_accrual_payout": 1,
				}
			else:
				values = {"payout_method": "Pay every payroll cycle", "accrual_component": 0}
			frappe.db.set_value("Salary Component", row.name, values, update_modified=False)

	if frappe.db.has_column("Employee Benefit Application Detail", "earning_component"):
		frappe.db.sql(
			"""update `tabEmployee Benefit Application Detail`
			set salary_component = earning_component
			where ifnull(salary_component, '') = '' and ifnull(earning_component, '') != ''"""
		)

	move_structure_flexible_rows()


def move_structure_flexible_rows():
	flexible = frappe.get_all("Salary Component", {"is_flexible_benefit": 1}, ["name", "max_benefit_amount"])
	if not flexible:
		return
	max_amounts = {c.name: flt(c.max_benefit_amount) for c in flexible}
	rows = frappe.get_all(
		"Salary Detail",
		filters={
			"parenttype": "Salary Structure",
			"parentfield": "earnings",
			"salary_component": ("in", list(max_amounts)),
		},
		fields=["parent", "salary_component"],
		order_by="parent, idx",
	)
	if not rows:
		return

	by_structure = {}
	for row in rows:
		by_structure.setdefault(row.parent, []).append(row.salary_component)

	for structure, components in by_structure.items():
		add_benefit_rows("Salary Structure", structure, components, max_amounts)
		max_benefits = frappe.db.get_value("Salary Structure", structure, "max_benefits")
		for assignment in frappe.get_all(
			"Salary Structure Assignment", {"salary_structure": structure, "docstatus": ("<", 2)}, pluck="name"
		):
			add_benefit_rows("Salary Structure Assignment", assignment, components, max_amounts)
			if not frappe.db.get_value("Salary Structure Assignment", assignment, "max_benefits"):
				frappe.db.set_value(
					"Salary Structure Assignment", assignment, "max_benefits", max_benefits, update_modified=False
				)

	frappe.db.set_single_value("Payroll Settings", "mandatory_benefit_application", 1)


def add_benefit_rows(doctype, name, components, max_amounts):
	existing = set(
		frappe.get_all(
			"Employee Benefit Detail",
			{"parenttype": doctype, "parent": name, "parentfield": "employee_benefits"},
			pluck="salary_component",
		)
	)
	docstatus = frappe.db.get_value(doctype, name, "docstatus")
	idx = len(existing)
	for component in components:
		if component in existing:
			continue
		idx += 1
		frappe.get_doc(
			{
				"doctype": "Employee Benefit Detail",
				"parenttype": doctype,
				"parent": name,
				"parentfield": "employee_benefits",
				"salary_component": component,
				"amount": max_amounts.get(component, 0),
				"idx": idx,
				"docstatus": docstatus,
			}
		).db_insert()
		existing.add(component)
