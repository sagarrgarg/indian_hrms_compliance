"""Punches from the phone, decided on the server (SOP HR-03).

The phone app hides its punch button when a shift does not allow the phone, but a
hidden button is not a rule: anyone who can log in can post a check-in to the API,
for any time and from anywhere. This check is the rule. A punch that comes from
neither HR nor a punch machine's account is a phone punch, and it counts only when

- the person punches for themself,
- it is new (a punch is never edited or deleted afterwards),
- it names no machine and no attendance,
- the time on it is now (the time field is also closed to employees, so Frappe
  stamps the server's time; this check holds if someone opens it),
- the person's shift allows punching from the phone, and
- it carries the phone's location.

Machines post with an HR account, so they are not touched. The phone app asks for
the location whenever the shift allows the phone (api.get_hr_settings).
"""

from functools import partial

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, format_datetime, get_datetime, getdate, now_datetime

from indian_hrms_compliance.hr import self_photo

# who may record a punch for anyone: HR, and the account a punch machine posts with
TRUSTED_ROLES = frozenset({"System Manager", "HR Manager", "HR User"})
# how far a phone punch may sit from the server's clock: the app takes the time when its
# punch screen opens, and a phone clock drifts a little
MINUTES_BEFORE, MINUTES_AFTER = 10, 2


class PhonePunchError(frappe.ValidationError):
	pass


def is_trusted(user: str | None = None) -> bool:
	user = user or frappe.session.user
	return user == "Administrator" or bool(TRUSTED_ROLES & set(frappe.get_roles(user)))


def phone_allowed(shift: str | None) -> bool:
	return bool(shift) and bool(
		cint(frappe.db.get_value("Shift Type", shift, "allow_employee_checkin_from_mobile_app"))
	)


def shifts_on(employee: str, day) -> list[str]:
	"""The shifts the person is on that day: active assignments, and the default shift."""
	day = getdate(day)
	shifts = frappe.get_all(
		"Shift Assignment",
		filters={"employee": employee, "docstatus": 1, "status": "Active", "start_date": ["<=", day]},
		or_filters=[["end_date", ">=", day], ["end_date", "is", "not set"]],
		pluck="shift_type",
	)
	shifts.append(frappe.db.get_value("Employee", employee, "default_shift"))
	return sorted(set(filter(None, shifts)))


def guard_checkin(doc, method=None):
	"""validate hook on Employee Checkin."""
	if frappe.flags.in_migrate or frappe.flags.in_patch or frappe.flags.in_install:
		return
	if is_trusted():
		return

	refuse = partial(frappe.throw, title=_("Punch not taken"), exc=PhonePunchError)
	if not doc.is_new():
		refuse(_("A punch cannot be changed once it is taken. Ask HR to correct it."))
	if frappe.db.get_value("Employee", doc.employee, "user_id") != frappe.session.user:
		refuse(_("You can punch only for yourself."))
	if doc.device_id or doc.attendance:
		refuse(_("A punch from the phone cannot name a punch machine or an attendance."))
	if self_photo.required() and not self_photo.has_checked_photo(doc.employee):
		refuse(_("Add your photo first: open the app and take your photo when it asks."))

	when, now = get_datetime(doc.time), now_datetime()
	if not add_to_date(now, minutes=-MINUTES_BEFORE) <= when <= add_to_date(now, minutes=MINUTES_AFTER):
		refuse(
			_(
				"The punch says {0}, but the time now is {1}. Set your phone's clock to automatic and punch again."
			).format(format_datetime(when, "dd-MM-yyyy HH:mm"), format_datetime(now, "dd-MM-yyyy HH:mm"))
		)

	# the shift the punch falls in; outside every shift window, the shifts the person is on today
	shifts = [doc.shift] if doc.shift else shifts_on(doc.employee, when)
	if not shifts:
		refuse(
			_("You have no shift today, so a punch from the phone cannot count. Ask HR to set your shift.")
		)
	if not any(phone_allowed(shift) for shift in shifts):
		refuse(
			_("Your shift {0} takes punches on the machine only, not from the phone.").format(
				", ".join(shifts)
			)
		)
	if not (flt(doc.latitude) or flt(doc.longitude)):
		refuse(_("A punch from the phone needs your location. Turn on location for the app and punch again."))


def guard_checkin_delete(doc, method=None):
	"""on_trash hook on Employee Checkin: a punch, once taken, is removed by HR only."""
	if frappe.flags.in_migrate or frappe.flags.in_patch or is_trusted():
		return
	frappe.throw(
		_("A punch cannot be deleted once it is taken. Ask HR to correct it."),
		exc=PhonePunchError,
		title=_("Punch not deleted"),
	)
