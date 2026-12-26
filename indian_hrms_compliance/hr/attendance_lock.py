# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Paid days are closed.

Pay is worked out from attendance. Once a person's Salary Slip is submitted, the days it
covers are closed for them: attendance, attendance requests and leave inside those days can
no longer be submitted or cancelled. A difference found later goes on the next slip, so the paid
slip and the attendance behind it always agree: a Payroll Correction pays back unpaid days of the
paid slip, an Additional Salary recovers. Cancelling the slip opens the days again.

The nightly auto attendance leaves closed days alone (see Shift Type.get_dates_for_attendance);
a late biometric punch for a closed day is skipped with a comment on the check-in."""

import frappe
from frappe import _
from frappe.utils import add_days, formatdate, getdate


class PaidPeriodError(frappe.ValidationError):
	pass


def _paid_slips(employee, from_date, to_date):
	return frappe.get_all(
		"Salary Slip",
		filters={
			"employee": employee,
			"docstatus": 1,
			"start_date": ("<=", getdate(to_date)),
			"end_date": (">=", getdate(from_date)),
		},
		fields=["name", "start_date", "end_date"],
		order_by="start_date",
	)


def paid_dates(employee, from_date, to_date) -> set:
	"""The days between from_date and to_date that a submitted Salary Slip of the employee covers."""
	from_date, to_date = getdate(from_date), getdate(to_date)
	days = set()
	for slip in _paid_slips(employee, from_date, to_date):
		day = max(getdate(slip.start_date), from_date)
		while day <= min(getdate(slip.end_date), to_date):
			days.add(day)
			day = add_days(day, 1)
	return days


def check_not_paid(employee, from_date, to_date, what) -> None:
	"""Refuse a change to `what` on days a submitted Salary Slip has already paid."""
	if not employee or not from_date or frappe.flags.in_migrate or frappe.flags.in_patch:
		return
	slips = _paid_slips(employee, from_date, to_date or from_date)
	if not slips:
		return
	slip = slips[0]
	frappe.throw(
		_(
			"Pay for {0} to {1} is already submitted for {2} (Salary Slip {3}), so {4} on those days "
			"cannot change. Settle the difference on the next salary slip: a Payroll Correction pays "
			"back unpaid days, an Additional Salary recovers."
		).format(
			formatdate(slip.start_date),
			formatdate(slip.end_date),
			frappe.bold(frappe.db.get_value("Employee", employee, "employee_name") or employee),
			slip.name,
			what,
		),
		PaidPeriodError,
		title=_("Pay already submitted"),
	)


def guard_attendance(doc, method=None):
	check_not_paid(doc.employee, doc.attendance_date, doc.attendance_date, _("attendance"))


def guard_attendance_request(doc, method=None):
	check_not_paid(doc.employee, doc.from_date, doc.to_date, _("attendance"))


def guard_leave_application(doc, method=None):
	# a rejected application changes no day; an approved one turns days into leave. On cancelling,
	# the document says Cancelled already (LeaveApplication.before_cancel runs first)
	status = (
		frappe.db.get_value("Leave Application", doc.name, "status")
		if method == "before_cancel"
		else doc.status
	)
	if status == "Approved":
		check_not_paid(doc.employee, doc.from_date, doc.to_date, _("leave"))
