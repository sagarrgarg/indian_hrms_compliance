# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A kind of return, payment or company document: GSTR-3B, PF ECR, Factory Licence. A KRA
lists the kinds it handles, and whoever holds the KRA looks after them (hr/compliance_owner.py)."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

RETURN, DOCUMENT = "Return", "Document"

# the program knows these by name: it makes their files, works out amounts and closes them
BUILT_IN = (
	# name, area, one for each state
	("PF ECR", "Provident Fund", 0),
	("ESI Monthly", "ESI", 0),
	("ESI Half-Yearly", "ESI", 0),
	("TDS Deposit", "Income Tax", 0),
	("TDS Form 24Q", "Income Tax", 0),
	("TDS Form 138", "Income Tax", 0),
	# the March deposit and the last quarter's statement have dates of their own
	("TDS Deposit on Vendors", "Income Tax", 0),
	("TDS Statement on Vendors", "Income Tax", 0),
	("Form 16", "Income Tax", 0),
	("Professional Tax", "Labour Law", 1),
	("LWF", "Labour Law", 1),
	("Bonus Form D", "Labour Law", 0),
	("POSH Annual Report", "Labour Law", 0),
	("S&E Annual Return", "Labour Law", 1),
	("Other", "Other", 0),
)

# A start for HR, who changes, adds and deletes. Dates are the usual ones for a monthly filer
# with a year ending in March; extensions are entered on the filing. A kind without days has
# no date here: HR enters it on the Compliance Return Definition.
USUAL_RETURNS = (
	# name, area, frequency, days, counted from
	("GSTR-1", "GST", "Monthly", 11, "Period End"),
	("GSTR-3B", "GST", "Monthly", 20, "Period End"),
	("GSTR-9", "GST", "Annual", 275, "Fiscal Year End"),
	("ITC-04", "GST", "Half-yearly", 25, "Period End"),
	("TCS Statement", "Income Tax", "Quarterly", None, None),
	("Advance Tax", "Income Tax", "Quarterly", None, None),
	("Tax Audit Report", "Income Tax", "Annual", None, None),
	("Income Tax Return", "Income Tax", "Annual", None, None),
	("ROC Financial Statements (AOC-4)", "Company Law", "Annual", None, None),
	("ROC Annual Return (MGT-7)", "Company Law", "Annual", None, None),
	("Return of Deposits (DPT-3)", "Company Law", "Annual", None, None),
	("MSME Payments (MSME-1)", "Company Law", "Half-yearly", None, None),
	("Factory Annual Return", "Factory and Safety", "Annual", None, None),
)
USUAL_DOCUMENTS = (
	# name, area, start the renewal this many days before the expiry
	("Factory Licence", "Factory and Safety", 90),
	("Fire Safety Certificate", "Factory and Safety", 60),
	("Lift Licence", "Factory and Safety", 60),
	("Pollution Consent to Operate", "Environment", 120),
	("Hazardous Waste Authorisation", "Environment", 120),
	("Shops and Establishments Registration", "Labour Law", 60),
	("Contract Labour Licence", "Labour Law", 60),
	("PF Registration", "Provident Fund", 0),
	("ESI Registration", "ESI", 0),
	("Professional Tax Registration", "Labour Law", 0),
	("GST Registration", "GST", 0),
	("PAN", "Income Tax", 0),
	("TAN", "Income Tax", 0),
	("Certificate of Incorporation", "Company Law", 0),
	("Udyam Registration", "Trade and Quality", 0),
	("Import Export Code", "Trade and Quality", 60),
	("Trade Licence", "Trade and Quality", 60),
	("BIS Licence", "Trade and Quality", 90),
	("Trademark Registration", "Trade and Quality", 180),
	("Weights and Measures Stamping", "Trade and Quality", 30),
	("ISO Certificate", "Trade and Quality", 60),
	("Digital Signature Certificate", "Other", 30),
	("Rent or Lease Agreement", "Property and Insurance", 90),
	("Insurance Policy", "Property and Insurance", 30),
	("Vehicle Papers", "Property and Insurance", 30),
	("Maintenance Contract", "Property and Insurance", 30),
	("Bank Guarantee", "Property and Insurance", 45),
	("Other Document", "Other", 30),
)


class ComplianceType(Document):
	def validate(self):
		before = self.get_doc_before_save()
		if before and cint(before.built_in):
			self.built_in = 1
			if self.kind != before.kind or cint(self.state_needed) != cint(before.state_needed):
				frappe.throw(_("The program works with {0}, so its kind stays.").format(self.name))
		elif not self.flags.seeding:
			self.built_in = 0
			if before and self.kind != before.kind and self._in_use():
				frappe.throw(_("{0} is in use, so its kind stays.").format(self.name))
		if cint(self.renew_before_days) < 0:
			frappe.throw(_("The days before the expiry cannot be negative."))
		if self.kind == DOCUMENT:
			self.frequency = self.due_offset_from = None
			self.due_offset_days = self.state_needed = 0
		else:
			self.renew_before_days = 0

	def _in_use(self) -> bool:
		return any(
			frappe.db.exists(doctype, {field: self.name})
			for doctype, field in (
				("Compliance Return Definition", "return_type"),
				("Compliance Filing", "return_type"),
				("Company Document", "document_type"),
			)
		)

	def before_rename(self, old, new, merge=False):
		self._keep_built_in()

	def on_trash(self):
		self._keep_built_in()

	def _keep_built_in(self):
		if cint(self.built_in):
			frappe.throw(_("The program works with {0}, so it stays.").format(self.name))


def seed():
	"""after_install and after_migrate. The built-in kinds are always there; the usual ones
	come once, so what HR deleted stays deleted."""
	from indian_hrms_compliance.overrides.compliance_calendar import SEED_DEFINITIONS

	dates = {
		row["return_type"]: {field: row[field] for field in ("frequency", "due_offset_days", "due_offset_from")}
		for row in SEED_DEFINITIONS
	}
	dates["TDS Deposit on Vendors"] = dates["TDS Deposit"]
	dates["TDS Statement on Vendors"] = dates["TDS Form 138"] = dates["TDS Form 24Q"]
	first_time = not frappe.db.exists("Compliance Type", {"built_in": 0})
	for name, area, state_needed in BUILT_IN:
		_make(name, RETURN, area, built_in=1, state_needed=state_needed, **dates.get(name, {}))
	if not first_time:
		return
	for name, area, frequency, days, counted_from in USUAL_RETURNS:
		_make(name, RETURN, area, frequency=frequency, due_offset_days=days, due_offset_from=counted_from)
	for name, area, days in USUAL_DOCUMENTS:
		_make(name, DOCUMENT, area, renew_before_days=days)


def _make(name, kind, area, **values):
	if frappe.db.exists("Compliance Type", name):
		return
	doc = frappe.get_doc(
		{"doctype": "Compliance Type", "type_name": name, "kind": kind, "area": area, **values}
	)
	doc.flags.seeding = True
	doc.insert(ignore_permissions=True)
