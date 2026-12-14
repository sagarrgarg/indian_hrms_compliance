"""Mark the Arrear salary component as an Arrear Payout, so Additional Salary for it
asks which month the arrears belong to and pays them only in the next month's
payroll (Payroll Settings > Arrear Payout Validity)."""

import frappe

ARREAR_NAMES = ("Arrear", "Arrears", "Salary Arrear", "Salary Arrears")


def execute():
	if not frappe.get_meta("Salary Component").has_field("is_arrear_payout"):
		return
	for name in frappe.get_all(
		"Salary Component", filters={"name": ("in", ARREAR_NAMES), "type": "Earning"}, pluck="name"
	):
		frappe.db.set_value("Salary Component", name, "is_arrear_payout", 1, update_modified=False)
