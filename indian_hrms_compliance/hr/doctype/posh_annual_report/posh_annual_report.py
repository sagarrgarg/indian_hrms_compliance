# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from datetime import date

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, getdate, today


class POSHAnnualReport(Document):
	def validate(self):
		self.validate_year()
		self._recompute_stats()
		if self.status == "Filed with District Officer" and not self.filed_with_district_officer_on:
			# the compliance calendar closes its row on this date
			self.filed_with_district_officer_on = today()

	def validate_year(self):
		"""One report for each calendar year (the Act, s.21), which began in 2013."""
		year = cint(self.calendar_year)
		if not 2013 <= year <= getdate().year:
			frappe.throw(
				_("Calendar Year must be a year from 2013 to {0}.").format(getdate().year),
				title=_("Calendar Year"),
			)
		self.calendar_year = str(year)

	def _recompute_stats(self):
		"""Complaint counts of the calendar year. Read with SQL: HR may see the counts
		on this report but not the complaints themselves, which a permission query
		keeps from them."""
		if not (self.company and self.calendar_year):
			return
		year = cint(self.calendar_year)
		first, last = date(year, 1, 1), date(year, 12, 31)

		self.complaints_received = frappe.db.sql(
			"""
			SELECT COUNT(*) FROM `tabPOSH Complaint`
			WHERE company = %s AND filing_date BETWEEN %s AND %s
			""",
			(self.company, first, last),
		)[0][0]

		self.complaints_disposed = frappe.db.sql(
			"""
			SELECT COUNT(*) FROM `tabPOSH Complaint`
			WHERE company = %s AND workflow_state = 'Closed'
			  AND closed_on BETWEEN %s AND %s
			""",
			(self.company, first, last),
		)[0][0]

		# open at the end of the year: filed by then and not closed by then
		open_at_year_end = """
			SELECT COUNT(*) FROM `tabPOSH Complaint`
			WHERE company = %s AND filing_date <= %s
			  AND (workflow_state != 'Closed' OR closed_on > %s)
		"""
		self.complaints_pending_at_year_end = frappe.db.sql(open_at_year_end, (self.company, last, last))[0][
			0
		]
		# ...of which filed more than ninety days before the year ended
		self.complaints_pending_over_90_days = frappe.db.sql(
			open_at_year_end, (self.company, add_days(last, -90), last)
		)[0][0]

		# Auto-link the IC + policy if not set
		if not self.internal_committee:
			ic = frappe.db.get_value(
				"POSH Internal Committee",
				{"company": self.company, "status": "Active"},
				"name",
				order_by="constitution_date desc",
			)
			if ic:
				self.internal_committee = ic
		if self.internal_committee and not self.linked_posh_policy:
			self.linked_posh_policy = frappe.db.get_value(
				"POSH Internal Committee", self.internal_committee, "linked_posh_policy"
			)
