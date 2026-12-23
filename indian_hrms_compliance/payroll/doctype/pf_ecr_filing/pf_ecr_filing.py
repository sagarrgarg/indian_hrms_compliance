# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""PF ECR Filing — Phase 6B-1.

Per Company × Wage Month container for the monthly EPFO Electronic
Challan-cum-Return (ECR) file. Holds the per-employee rows + the
generated .txt file + audit metadata (status, generated_on, filed_on,
challan_number, exceptions).

Workflow:
  1. HR creates the doc (Draft) with company + wage_month.
  2. Clicks "Generate ECR" → ``generate_pf_ecr`` populates rows from
     submitted Salary Slips, computes totals, builds the pipe-delimited
     .txt file, attaches it, and flips status to Generated.
  3. HR uploads the .txt on the EPFO portal, pays the challan, then
     clicks "Mark as Filed" → captures challan_number + flips to Filed.
     A filed return no longer changes (overrides/filed_returns.py).

All wage-base / contribution math lives in
overrides/pf_ecr_generator.py — this class is intentionally thin.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, formatdate, get_first_day, getdate


class PFECRFiling(Document):
	def autoname(self):
		if self.wage_month:
			# any day picked in the month means that month: two filings of a month must meet
			self.wage_month = get_first_day(self.wage_month)
		self._compute_wage_month_label()
		earlier = frappe.db.count("PF ECR Filing", {"company": self.company, "wage_month": self.wage_month})
		if earlier:
			# a supplementary (or re-made) return keeps the month in its name
			self.name = f"PFECR-{self.company}-{self.wage_month_label}-{earlier + 1}"

	def validate(self):
		self._compute_wage_month_label()
		self._fetch_establishment_code()
		self._enforce_unique_filing()

	def _compute_wage_month_label(self):
		if not self.wage_month:
			return
		try:
			dt = getdate(self.wage_month)
			# EPFO convention: "MMM-YYYY" e.g. May-2026
			self.wage_month_label = dt.strftime("%b-%Y")
		except Exception:
			pass

	def _fetch_establishment_code(self):
		"""Pull from Company custom field if present and the user hasn't
		overridden manually. Custom field name conventions tried in order:
		pf_establishment_code, pf_establishment_id."""
		if self.establishment_code:
			return
		if not self.company:
			return
		for fld in ("pf_establishment_code", "pf_establishment_id"):
			if frappe.get_meta("Company").get_field(fld):
				val = frappe.db.get_value("Company", self.company, fld)
				if val:
					self.establishment_code = val
					return

	def _enforce_unique_filing(self):
		"""One open PF ECR Filing per (company, wage_month). Once the month's return is
		filed, a further one is supplementary: it carries only what the filed one did
		not (a late joiner's slip, a slip amended upwards). Cancelled docs don't count."""
		if not (self.company and self.wage_month):
			return
		others = frappe.get_all(
			"PF ECR Filing",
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
					"A PF ECR Filing already exists for {0} / {1}: {2}. Use that one, or delete it."
				).format(self.company, formatdate(self.wage_month), clash)
			)


def get_total_remittance(doc):
	"""Pure helper — sum of EPF + EPS + EDLI + Admin. Used both by the
	generator and externally if anyone needs to reconcile."""
	return (
		flt(doc.total_epf_contribution)
		+ flt(doc.total_eps_contribution)
		+ flt(doc.total_edli_contribution)
		+ flt(doc.total_admin_charges)
	)
