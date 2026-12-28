# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Punches collected in the ERP become Employee Checkins, and from there on everything is as with a punch
machine: shifts, corrections, approvals, and paid days that stay closed."""

from datetime import datetime
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, cstr, flt, get_datetime, get_system_timezone, getdate, now_datetime

from indian_hrms_compliance.erp_sync import MESSAGE, people
from indian_hrms_compliance.hr.attendance_lock import paid_dates

# a clock may be a little ahead
MINUTES_AHEAD = 10


def receive(action, data, link, key) -> dict:
	if action != "checkin" or not key:
		frappe.throw(_("Not a punch."))
	before = frappe.db.get_value(
		MESSAGE,
		{
			"flow": "Attendance",
			"direction": "In",
			"status": "Done",
			"company": link.company,
			"connection": link.connection,
			"record_key": key,
		},
		"reference_name",
	)
	if before:
		return {**_taken(before), "message": _("This punch was here already.")}

	employee = people.employee_here(link, data.get("employee"))
	if people.is_virtual(employee):
		frappe.throw(
			_("{0} is a virtual record in {1}: this person punches for the company that employs them.").format(
				employee, link.company
			)
		)
	if data.get("log_type") not in ("IN", "OUT"):
		frappe.throw(_("A punch is either IN or OUT."))
	when = _time_here(data)
	if when > add_to_date(now_datetime(), minutes=MINUTES_AHEAD):
		frappe.throw(_("The punch is in the future: {0}.").format(when))
	same = frappe.db.get_value(
		"Employee Checkin", {"employee": employee, "time": when, "log_type": data["log_type"]}, "name"
	)
	if same:
		return {**_taken(same), "message": _("There is a punch of this person at this time already.")}

	latitude, longitude = flt(data.get("latitude")), flt(data.get("longitude"))
	if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
		frappe.throw(_("The place of the punch is not on the map."))
	doc = frappe.new_doc("Employee Checkin")
	doc.update(
		{
			"employee": employee,
			"time": when,
			"log_type": data["log_type"],
			"device_id": ", ".join(filter(None, (cstr(data.get("source")), cstr(data.get("place")))))[:140],
			"latitude": latitude,
			"longitude": longitude,
		}
	)
	# a night shift belongs to the day it began
	doc.before_validate()
	doc.fetch_shift()
	day = getdate(doc.shift_start or when)
	paid = bool(paid_dates(employee, day, day))
	doc.skip_auto_attendance = cint(paid)
	doc.insert(ignore_permissions=True)
	if not paid:
		return _taken(doc.name)
	text = _(
		"Came after the pay of this day was submitted, so the attendance of the day is as it was. A difference "
		"goes on the next slip."
	)
	doc.add_comment("Comment", text)
	return {**_taken(doc.name), "message": text}


def _taken(name) -> dict:
	return {"doctype": "Employee Checkin", "document": name}


def _time_here(data) -> datetime:
	try:
		when = get_datetime(cstr(data.get("time"))).replace(microsecond=0)
		here, there = get_system_timezone(), cstr(data.get("time_zone"))
		if there and there != here:
			when = when.replace(tzinfo=ZoneInfo(there)).astimezone(ZoneInfo(here)).replace(tzinfo=None)
	except Exception:
		frappe.throw(_("The time of the punch cannot be read."))
	return when
