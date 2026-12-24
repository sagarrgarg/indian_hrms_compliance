# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Hours worked so far in the current shift, for the check-out warning in the app."""

import frappe
from frappe.utils import flt, get_datetime, now_datetime

from indian_hrms_compliance.hr.doctype.shift_assignment.shift_assignment import (
	get_actual_start_end_datetime_of_shift,
)


@frappe.whitelist()
def get_current_shift_hours() -> dict:
	"""{"shift", "required_hours", "worked_hours"} for the logged-in employee's
	current shift; empty when there is no shift or it requires no set hours."""
	from indian_hrms_compliance.api import get_active_employee_name

	# the record chosen in the app, for a person employed by more than one company
	employee = get_active_employee_name()
	if not employee:
		return {}

	now = now_datetime()
	shift = get_actual_start_end_datetime_of_shift(employee, now, consider_default_shift=True)
	if not shift or not shift.get("shift_type"):
		return {}
	shift_name = shift.shift_type.name
	required, based_on = frappe.get_cached_value(
		"Shift Type", shift_name, ["required_working_hours", "working_hours_calculation_based_on"]
	)
	if not flt(required):
		return {}

	logs = frappe.get_all(
		"Employee Checkin",
		filters={"employee": employee, "time": ("between", [shift.actual_start, now])},
		fields=["log_type", "time"],
		order_by="time asc",
	)
	return {
		"shift": shift_name,
		"required_hours": flt(required),
		"worked_hours": flt(worked_hours(logs, based_on, now), 2),
	}


def worked_hours(logs, based_on, now) -> float:
	"""Hours from the check-ins so far, counting the open check-in up to now."""
	ins = [get_datetime(log.time) for log in logs if log.log_type == "IN"]
	if not ins:
		return 0
	if based_on != "Every Valid Check-in and Check-out":
		return (now - ins[0]).total_seconds() / 3600

	seconds, opened = 0, None
	for log in logs:
		time = get_datetime(log.time)
		if log.log_type == "IN" and opened is None:
			opened = time
		elif log.log_type == "OUT" and opened is not None:
			seconds += (time - opened).total_seconds()
			opened = None
	if opened is not None:
		seconds += (now - opened).total_seconds()
	return seconds / 3600
