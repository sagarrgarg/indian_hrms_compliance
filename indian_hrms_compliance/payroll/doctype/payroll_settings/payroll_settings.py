# Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.model.document import Document
from frappe.utils import cint


WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def parse_weekdays(value: str | None) -> list[str]:
	"""'sun, Saturday' -> ['Saturday', 'Sunday'] in week order. Throws on a name
	that is not a weekday, so a typo never silently disables the exemption."""
	days = set()
	for part in (value or "").replace(";", ",").split(","):
		part = part.strip().lower()
		if not part:
			continue
		match = [day for day in WEEKDAYS if day.lower() == part or day.lower()[:3] == part]
		if not match:
			frappe.throw(_("{0} is not a weekday.").format(frappe.bold(part)), title=_("Never Sandwich These Days"))
		days.add(match[0])
	return [day for day in WEEKDAYS if day in days]


class PayrollSettings(Document):
	def validate(self):
		self.validate_password_policy()

		if not self.daily_wages_fraction_for_half_day:
			self.daily_wages_fraction_for_half_day = 0.5
		self.validate_sandwich_exempt_weekdays()

	def validate_sandwich_exempt_weekdays(self):
		days = parse_weekdays(self.get("sandwich_exempt_weekdays"))
		self.sandwich_exempt_weekdays = ", ".join(days)

	def validate_password_policy(self):
		if self.email_salary_slip_to_employee and self.encrypt_salary_slips_in_emails:
			if not self.password_policy:
				frappe.throw(_("Password policy for Salary Slips is not set"))

	def on_update(self):
		self.toggle_rounded_total()
		frappe.clear_cache()

	def toggle_rounded_total(self):
		self.disable_rounded_total = cint(self.disable_rounded_total)
		make_property_setter(
			"Salary Slip",
			"rounded_total",
			"hidden",
			self.disable_rounded_total,
			"Check",
			validate_fields_for_doctype=False,
		)
		make_property_setter(
			"Salary Slip",
			"rounded_total",
			"print_hide",
			self.disable_rounded_total,
			"Check",
			validate_fields_for_doctype=False,
		)
