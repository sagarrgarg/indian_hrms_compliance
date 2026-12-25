# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""ESI Monthly Contribution — Phase 6B-1.

Per Company × Wage Month container for the monthly ESIC contribution
upload. Holds the per-Insured-Person rows + the generated Excel file +
audit metadata.

Workflow mirrors PF ECR Filing: Draft → Generate Contribution File →
Generated → Mark as Filed → Filed.

Generator logic lives in overrides/esi_generator.py.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, formatdate, get_first_day, getdate


class ESIMonthlyContribution(Document):
	def autoname(self):
		if self.wage_month:
			# any day picked in the month means that month: two returns of a month must meet
			self.wage_month = get_first_day(self.wage_month)
		self._compute_wage_month_label()
		earlier = frappe.db.count(
			"ESI Monthly Contribution", {"company": self.company, "wage_month": self.wage_month}
		)
		if earlier:
			# a supplementary (or re-made) return keeps the month in its name
			self.name = f"ESI-{self.company}-{self.wage_month_label}-{earlier + 1}"

	def validate(self):
		self._compute_wage_month_label()
		self._fetch_esi_code()
		self._enforce_unique_filing()

	def _compute_wage_month_label(self):
		if not self.wage_month:
			return
		try:
			dt = getdate(self.wage_month)
			self.wage_month_label = dt.strftime("%b-%Y")
		except Exception:
			pass

	def _fetch_esi_code(self):
		if self.esi_code:
			return
		if not self.company:
			return
		for fld in ("esic_establishment_code", "esi_code", "esic_code", "esi_establishment_code"):
			if frappe.get_meta("Company").get_field(fld):
				val = frappe.db.get_value("Company", self.company, fld)
				if val:
					self.esi_code = val
					return

	def _enforce_unique_filing(self):
		"""One open ESI Monthly Contribution per (company, wage_month). Once the month's return is
		filed, a further one is supplementary: it carries only what the filed one did
		not (a late joiner's slip, a slip amended upwards). Cancelled docs don't count."""
		if not (self.company and self.wage_month):
			return
		others = frappe.get_all(
			"ESI Monthly Contribution",
			filters={
				"company": self.company,
				"wage_month": self.wage_month,
				"name": ("!=", self.name or ""),
				"filing_status": ("!=", "Cancelled"),
			},
			fields=["name", "filing_status", "supplementary"],
		)
		if self.is_new():
			clash = next((o.name for o in others if o.filing_status != "Filed"), None)
			self.supplementary = 1 if others and not clash else 0
		else:
			clash = (
				None if self.supplementary else next((o.name for o in others if not o.supplementary), None)
			)
		if clash:
			frappe.throw(
				_(
					"An ESI Monthly Contribution already exists for {0} / {1}: {2}. Use that one, or delete it."
				).format(self.company, formatdate(self.wage_month), clash)
			)


def get_total_contribution(doc):
	"""Pure helper — challan amount = employee + employer share."""
	return flt(doc.total_employee_contribution) + flt(doc.total_employer_contribution)
