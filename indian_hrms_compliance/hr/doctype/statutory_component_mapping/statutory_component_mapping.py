# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Statutory Component Mapping — Phase 6A.

Per-Company canonical reference of which Salary Components map to which
statutory line. The Salary Structure Validator reads from here to:

  - check that PF Employee/Employer/EPS/EDLI/Admin rows exist when PF
    applies,
  - check that ESI Employee/Employer rows exist when ESI applies,
  - check that PT / LWF rows exist when the state mandates them,
  - check that Basic/DA components are present so the Wage Code §2(y)
    50% rule can be computed correctly.

Validation here is intentionally lenient (warnings only) — a Company may
genuinely lack ESI applicability if all employees earn > ₹21,000/mo. The
real enforcement lives in the validator that consumes this mapping.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils.caching import request_cache


# Components considered essential for any minimally compliant Indian
# salary structure. Warned (not blocked) if missing.
RECOMMENDED_COMPONENTS = (
	"basic_component",
	"pf_employee_component",
	"pf_employer_component",
	"pt_component",
	"income_tax_component",
)


# Where the state's rules write each of these components on a salary slip, and so
# the kind of Salary Component it has to be.
WRITTEN_AMONG = (
	("pt_component", "Deduction"),
	("lwf_employee_component", "Deduction"),
	("lwf_employer_component", "Earning"),
)


class StatutoryComponentMapping(Document):
	def validate(self):
		self.validate_where_the_states_rows_go()
		missing = [
			self.meta.get_field(f).label
			for f in RECOMMENDED_COMPONENTS
			if not self.get(f)
		]
		if missing:
			frappe.msgprint(
				_(
					"Statutory Component Mapping for {0} is missing recommended components: {1}. "
					"Salary Structure validation may flag these as warnings until set."
				).format(self.company, ", ".join(missing)),
				indicator="orange",
				alert=True,
			)

	def validate_where_the_states_rows_go(self):
		"""Professional tax and the employee's welfare fund share are written among a
		slip's deductions, the employer's share among its earnings, where it is booked
		as the employer's cost. A component of the other kind would be on the slip
		and wrong, or missing, in the books."""
		for field, kind in WRITTEN_AMONG:
			component = self.get(field)
			if component and frappe.db.get_value("Salary Component", component, "type") != kind:
				frappe.throw(
					_("{0}: {1} has to be a Salary Component of type {2}.").format(
						_(self.meta.get_label(field)), frappe.bold(component), _(kind)
					)
				)

	def on_update(self):
		"""The employer's welfare fund share is booked as the employer's cost against a
		payable account. A component named here gets one now, statistical or not: left
		to the next migrate, the salary slips until then would not book the share."""
		if self.lwf_employer_component:
			from indian_hrms_compliance.payroll.salary_component_accounts import ensure_default_accounts

			ensure_default_accounts(company=self.company, component=self.lwf_employer_component)


def get_mapping_for_company(company):
	"""Return the Statutory Component Mapping doc for a Company, or None."""
	doctype = "Statutory Component Mapping"
	# a salary slip asks several times: the name is the company's, and that answer is kept
	if company and frappe.db.exists(doctype, company, cache=True):
		doc = frappe.get_cached_doc(doctype, company)
		if doc.company == company:
			return doc
	name = _named_otherwise(company)
	return frappe.get_cached_doc(doctype, name) if name else None


@request_cache
def _named_otherwise(company):
	"""A company renamed since: its mapping keeps the name the company had."""
	return frappe.db.exists("Statutory Component Mapping", {"company": company})
