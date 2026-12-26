# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Compliance Return Definition — Phase 6C.

The applicability spec per Company x Return Type (x State). HR
configures: "We file PF ECR monthly", "PT state is KA so monthly",
"S&E is registered in DL so lifetime no annual return", etc.

The auto-populate flow in overrides/compliance_calendar reads these
rows to know which Compliance Filing entries to spawn for a given FY.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint


class ComplianceReturnDefinition(Document):
	def before_insert(self):
		self._take_usual_dates()

	def validate(self):
		self._validate_kind()
		self._enforce_unique_definition()
		self._sync_cadence_schedule()
		if not self.frequency and not self.use_cadence_schedule:
			frappe.throw(_("Choose how often {0} is due, or enter its due dates.").format(self.return_type))

	def on_update(self):
		from indian_hrms_compliance.hr import compliance_owner

		before = self.get_doc_before_save()
		if (self.responsible_person or None) != ((before and before.responsible_person) or None):
			compliance_owner.refresh({self.company})

	def _take_usual_dates(self):
		"""What HR left open comes from the kind. It counts from the first period still to be filed."""
		if not self.frequency and not self.cadence_schedule:
			usual = frappe.db.get_value(
				"Compliance Type", self.return_type, ["frequency", "due_offset_days", "due_offset_from"], as_dict=True
			)
			if usual and usual.frequency:
				self.update(usual)
		if not self.effective_from:
			from indian_hrms_compliance.overrides.compliance_calendar import first_open_period

			self.effective_from = first_open_period(self)

	def _sync_cadence_schedule(self):
		"""Keep the 'use explicit schedule' flag honest and the rows sane.

		Adding rows auto-enables the schedule so a user doesn't have to remember
		the checkbox; occurrence labels must be distinct because they seed the
		Compliance Filing period label (and its unique name)."""
		rows = self.get("cadence_schedule") or []
		if rows and not self.use_cadence_schedule:
			self.use_cadence_schedule = 1

		seen = set()
		for row in rows:
			label = (row.occurrence_label or "").strip()
			if not label:
				continue
			key = label.lower()
			if key in seen:
				frappe.throw(
					_("Duplicate occurrence '{0}' in the Cadence Schedule — labels must be unique.").format(label)
				)
			seen.add(key)

	def _validate_kind(self):
		"""PT, LWF and S&E are due for each state."""
		kind = frappe.db.get_value("Compliance Type", self.return_type, ["kind", "state_needed"], as_dict=True)
		if kind and kind.kind != "Return":
			frappe.throw(
				_("{0} is a document. Enter it as a Company Document: its expiry is the due date.").format(
					self.return_type
				)
			)
		if kind and cint(kind.state_needed) and not self.state:
			frappe.throw(_("State is required for {0}.").format(self.return_type))

	def _enforce_unique_definition(self):
		"""One definition per (company, return_type, state) — state may be
		empty for federal returns."""
		filters = {
			"company": self.company,
			"return_type": self.return_type,
			"name": ("!=", self.name or ""),
		}
		if self.state:
			filters["state"] = self.state
		else:
			filters["state"] = ("in", ("", None))
		existing = frappe.db.exists("Compliance Return Definition", filters)
		if existing:
			frappe.throw(
				_("A definition already exists for {0} / {1} / {2}: {3}").format(
					self.company, self.return_type, self.state or "(federal)", existing
				)
			)
