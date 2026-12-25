# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import calendar

import frappe
from frappe import _
from frappe.model import no_value_fields
from frappe.model.document import Document
from frappe.utils import (
	cint,
	comma_and,
	cstr,
	escape_html,
	flt,
	fmt_money,
	format_time,
	getdate,
	global_date_format,
	in_words,
	to_timedelta,
)

from indian_hrms_compliance.hr.kept_fields import keep
from indian_hrms_compliance.hr.doctype.appointment_letter_template.appointment_letter_template import (
	get_default_template,
)


DEFAULT_PRINT_FORMAT = "Appointment Letter Classic"
# what the person reads in a letter
WORDING = ("letter_type", "applicant_name", "employee", "company", "appointment_date", "letter_body")


class AppointmentLetter(Document):
	def before_insert(self):
		self.set_print_format_for_letter_type()
		if not self.shift_type:
			self.set_shift_from_employee()
		if not self.letter_body:
			self.appointment_letter_template = self.appointment_letter_template or get_template_for(
				self.get("letter_type")
			)
			self.letter_body = self.get_template_body()

	def on_trash(self):
		if self.get("given_on") and frappe.session.user != "Administrator":
			frappe.throw(_("This letter was given on {0}, so it stays on record.").format(format_date(self.given_on)))

	def keep_what_was_given(self):
		"""Exit letters are marked as given from the Exit Request, and stay as they were given."""
		keep(self, ("given_on", "given_by"))
		if self.get("given_on") and any(self.has_value_changed(field) for field in WORDING):
			frappe.throw(
				_("This letter was given on {0}, so its wording stays.").format(format_date(self.given_on))
			)

	def validate(self):
		self.keep_what_was_given()
		# job_offer is mandatory unless the letter is to an existing employee
		# (mandatory_depends_on is enforced only in the form).
		if not (self.job_offer or self.employee):
			frappe.throw(
				_("Set the Job Offer, or the Employee for a letter to an existing employee."),
				frappe.MandatoryError,
				title=_("Job Offer Required"),
			)
		if not self.working_hours:
			self.working_hours = get_working_hours(self.start_time, self.end_time)

	def set_print_format_for_letter_type(self):
		"""Letters to an existing employee (confirmation, relieving, warning) are not
		letters of appointment: print them with a format that says what they are."""
		letter_type = self.get("letter_type")
		if not letter_type or letter_type == "Appointment":
			return
		if self.appointment_letter_print_format not in (None, "", DEFAULT_PRINT_FORMAT):
			return
		print_format = "Warning Letter" if letter_type == "Warning Letter" else "Employee Letter"
		if frappe.db.exists("Print Format", print_format):
			self.appointment_letter_print_format = print_format

	def get_template_body(self) -> str | None:
		if self.appointment_letter_template:
			return frappe.db.get_value(
				"Appointment Letter Template", self.appointment_letter_template, "letter_body"
			)

	@frappe.whitelist()
	def set_shift_from_employee(self):
		if not self.employee:
			return
		shift_type = get_shift_type_on(self.employee, getdate(self.appointment_date))
		if shift_type:
			self.shift_type = shift_type
			self.start_time, self.end_time = frappe.get_cached_value(
				"Shift Type", shift_type, ["start_time", "end_time"]
			)
			self.working_hours = get_working_hours(self.start_time, self.end_time)

	def before_print(self, settings=None):
		self.letter_body = self.get_letter_body_html()

	def get_letter_body_html(self) -> str:
		body = self.letter_body or ""
		for key, value in self.get_placeholders().items():
			# Multi-line values (incident details) keep their line breaks.
			text = escape_html(cstr(value)).replace("\n", "<br>")
			body = body.replace("{{ " + key + " }}", text).replace("{{" + key + "}}", text)
		return body

	def get_placeholders(self) -> dict:
		offer = frappe.get_cached_doc("Job Offer", self.job_offer) if self.job_offer else frappe._dict()
		# Letters to an existing employee (confirmation, relieving, warning) have no
		# offer: the role placeholders come from the Employee record instead.
		employee = (
			frappe.db.get_value(
				"Employee",
				self.employee,
				[
					"employee_name",
					"designation",
					"department",
					"reports_to",
					"employment_type",
					"grade",
					"branch",
					"date_of_joining",
					"relieving_date",
				],
				as_dict=True,
			)
			if self.employee
			else None
		) or frappe._dict()
		placeholders = {
			**self.get_field_placeholders(),
			"applicant_name": self.applicant_name,
			"company": self.company,
			"employee": self.employee,
			"employee_name": employee.employee_name or self.applicant_name,
			"designation": offer.designation or employee.designation,
			"department": get_title(
				"Department", offer.department or employee.department, "department_name"
			),
			"reports_to": get_title("Employee", offer.reports_to or employee.reports_to, "employee_name"),
			"employment_type": offer.employment_type or employee.employment_type,
			"grade": offer.grade or employee.grade,
			"date_of_joining": format_date(employee.date_of_joining),
			"relieving_date": format_date(employee.relieving_date),
			"probation_extended_till": format_date(
				frappe.db.get_value("Probation Review", self.get("probation_review"), "new_scheduled_confirmation_date")
				if self.get("probation_review")
				else None
			),
			"warning_summary": self.get_warning_summary(),
			"appointment_date": format_date(self.appointment_date),
			"letter_date": format_date(self.letter_date),
			"offer_date": format_date(offer.offer_date),
			"place_of_posting": offer.branch or employee.branch,
			"probation": format_probation(offer.probation_period_days),
			"notice_period": format_days(offer.notice_number_of_days),
			"notice_period_during_probation": format_days(offer.notice_period_during_probation),
			"ctc": fmt_money(offer.ctc, currency=offer.currency) if offer.ctc else "",
			"variable": fmt_money(offer.variable, currency=offer.currency) if offer.variable else "",
			"working_days": get_working_days(offer.weekly_off_days),
			"weekly_off": comma_and(split_days(offer.weekly_off_days), add_quotes=False),
			"start_time": format_time(self.start_time, "h:mm a") if self.start_time else "",
			"end_time": format_time(self.end_time, "h:mm a") if self.end_time else "",
			"working_hours": format_number(self.working_hours or offer.working_hours),
			"public_holidays": offer.total_public_holidays,
			"leave_entitlement": comma_and(
				[
					_("{0} days of {1}").format(format_number(row.annual_allocation), row.leave_type)
					for row in offer.get("leave_allocations") or []
				],
				add_quotes=False,
			),
			"retirement_age": cint(frappe.db.get_single_value("HR Settings", "retirement_age")) or "",
		}
		return {key: "" if value is None else value for key, value in placeholders.items()}

	def get_warning_summary(self) -> str:
		"""The reason paragraph of a Warning Letter: the incident when one is
		recorded, else the standard reference to the disciplinary inquiry."""
		if self.get("letter_type") != "Warning Letter":
			return ""
		if not (self.get("incident_details") or self.get("warning_category")):
			return _(
				"This letter is in reference to the disciplinary proceedings initiated against you by "
				"{0}. Following the inquiry, the management has decided to issue you a formal Warning "
				"Letter."
			).format(self.company)

		when = _(" on {0}").format(format_date(self.incident_date)) if self.get("incident_date") else ""
		about = _(" regarding {0}").format(self.warning_category.lower()) if self.get("warning_category") else ""
		text = _("It has come to the notice of the management{0}{1}:").format(about, when)
		if self.get("incident_details"):
			text += "\n\n" + self.incident_details.strip()
		text += "\n\n" + _(
			"This is not acceptable under the company's rules of conduct, and this letter is issued to "
			"you as a {0}."
		).format((self.get("warning_level") or _("Warning")).lower())
		return text

	def get_field_placeholders(self) -> dict:
		return {
			f"doc.{df.fieldname}": self.get_formatted(df.fieldname)
			for df in self.meta.fields
			if df.fieldtype not in (*no_value_fields, "Password") and df.fieldname != "letter_body"
		}


def get_template_for(letter_type: str | None) -> str | None:
	"""Template for a new letter: the one set up for its letter type, else the
	default template for an appointment letter."""
	if letter_type and letter_type != "Appointment":
		if frappe.get_meta("Appointment Letter Template").has_field("letter_type"):
			return frappe.db.get_value(
				"Appointment Letter Template", {"letter_type": letter_type}, "name", order_by="creation asc"
			)
		return None
	return get_default_template()


def get_shift_type_on(employee: str, date) -> str | None:
	assignment = frappe.get_all(
		"Shift Assignment",
		filters={"employee": employee, "docstatus": 1, "status": "Active", "start_date": ("<=", date)},
		or_filters=[["end_date", "is", "not set"], ["end_date", ">=", date]],
		pluck="shift_type",
		order_by="start_date desc",
		limit=1,
	)
	return assignment[0] if assignment else frappe.db.get_value("Employee", employee, "default_shift")


def get_working_hours(start_time, end_time) -> float:
	if not (start_time and end_time):
		return 0
	seconds = (to_timedelta(end_time) - to_timedelta(start_time)).total_seconds() % 86400
	return flt(seconds / 3600, 2)


def get_title(doctype: str, name: str | None, title_field: str) -> str | None:
	return frappe.get_cached_value(doctype, name, title_field) if name else None


def format_date(date) -> str:
	return global_date_format(date, "long") if date else ""


def format_number(value) -> str:
	return f"{flt(value):g}" if value else ""


def format_days(days: int | None) -> str:
	if not days:
		return ""
	return _("{0} ({1}) days").format(in_words(days), days) if days > 1 else _("one (1) day")


def format_probation(days: int | None) -> str:
	if not days or days % 30:
		return format_days(days)
	months = days // 30
	return _("{0} ({1}) months").format(in_words(months), months) if months > 1 else _("one (1) month")


def split_days(days: str | None) -> list[str]:
	return [day.strip() for day in (days or "").split(",") if day.strip()]


def get_working_days(weekly_off_days: str | None) -> str:
	off_days = split_days(weekly_off_days)
	if not off_days:
		return ""
	week = list(calendar.day_name)
	working_days = [day for day in week if day not in off_days]
	positions = [week.index(day) for day in working_days]
	if len(working_days) > 2 and positions == list(range(positions[0], positions[-1] + 1)):
		return _("{0} to {1}").format(_(working_days[0]), _(working_days[-1]))
	return comma_and([_(day) for day in working_days], add_quotes=False)
