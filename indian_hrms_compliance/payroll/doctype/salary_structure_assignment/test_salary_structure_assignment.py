# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests.utils import FrappeTestCase


class TestSalaryStructureAssignment(FrappeTestCase):
	pass


def _make_component(name, abbr, component_type, **values):
	"""A Salary Component, for the tests of the Job Offer."""
	if not frappe.db.exists("Salary Component", name):
		frappe.get_doc(
			{
				"doctype": "Salary Component",
				"salary_component": name,
				"salary_component_abbr": abbr,
				"type": component_type,
				**values,
			}
		).insert()
	return name
