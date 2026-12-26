"""No "House Rent Paid (HRA)" among the amounts to declare.

It took the whole rent off the income. What is exempt is the least of the HRA received, the
rent above a tenth of the basic pay, and 40% or 50% of the basic pay: the declaration works
that out from its Monthly House Rent. The line is switched off where it still has no limit;
declarations already submitted with it keep it, for HR to check.
"""

import frappe


def execute():
	name = "House Rent Paid (HRA)"
	if frappe.db.get_value("Employee Tax Exemption Sub Category", name, "max_amount") == 0:
		frappe.db.set_value("Employee Tax Exemption Sub Category", name, "is_active", 0)
