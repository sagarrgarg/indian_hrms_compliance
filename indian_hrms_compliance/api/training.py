# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""An employee's own training in the app: what is coming, what is over, feedback and result.

Employees have no right to the Training Event itself, which lists everybody invited and their
attendance; they get their own row of it here."""

import frappe
from frappe import _
from frappe.utils import cstr, get_datetime, now_datetime

from indian_hrms_compliance.api import get_my_employees


def _my_rows(name=None) -> list:
	mine = [employee["name"] for employee in get_my_employees()]
	if not mine:
		return []
	Event = frappe.qb.DocType("Training Event")
	Row = frappe.qb.DocType("Training Event Employee")
	query = (
		frappe.qb.from_(Event)
		.join(Row)
		.on((Row.parent == Event.name) & (Row.parenttype == "Training Event"))
		.select(
			Event.name,
			Event.event_name,
			Event.event_status,
			Event.type,
			Event.level,
			Event.course,
			Event.trainer_name,
			Event.location,
			Event.start_time,
			Event.end_time,
			Event.has_certificate,
			Row.employee,
			Row.is_mandatory,
			Row.attendance,
			Row.status,
		)
		.where((Event.docstatus == 1) & Row.employee.isin(mine))
		.orderby(Event.start_time)
	)
	if name:
		query = query.where(Event.name == name)
	return query.run(as_dict=True)


def _is_over(row) -> bool:
	return row.event_status == "Completed" or get_datetime(row.end_time) < now_datetime()


def _for_app(row) -> dict:
	over, cancelled = _is_over(row), row.event_status == "Cancelled"
	return {
		**row,
		"is_over": over,
		# Present is what a row starts with, so it says something once HR has closed the training
		"attendance": row.attendance
		if row.event_status == "Completed" or row.attendance == "Absent"
		else None,
		"can_give_feedback": bool(
			over and not cancelled and row.attendance != "Absent" and row.status != "Feedback Submitted"
		),
	}


@frappe.whitelist()
def get_my_training() -> dict:
	"""Coming training, the next one first, and what is over, the latest first."""
	rows = [_for_app(row) for row in _my_rows()]
	return {
		"coming": [row for row in rows if not row["is_over"]],
		"over": [row for row in reversed(rows) if row["is_over"]],
	}


@frappe.whitelist()
def get_training(name: str) -> dict | None:
	"""One training of the person signed in. None when they are not, or no longer, on its list."""
	rows = _my_rows(name)
	if not rows:
		return None
	training = _for_app(rows[0])
	training["introduction"] = frappe.db.get_value("Training Event", name, "introduction")
	Result = frappe.qb.DocType("Training Result")
	Mark = frappe.qb.DocType("Training Result Employee")
	marks = (
		frappe.qb.from_(Result)
		.join(Mark)
		.on(Mark.parent == Result.name)
		.select(Mark.hours, Mark.grade, Mark.comments)
		.where(
			(Result.docstatus == 1)
			& (Result.training_event == name)
			& (Mark.employee == training["employee"])
		)
		.limit(1)
	).run(as_dict=True)
	training["result"] = marks[0] if marks else None
	training["feedback"] = frappe.db.get_value(
		"Training Feedback",
		{"training_event": name, "employee": training["employee"], "docstatus": 1},
		"feedback",
	)
	return training


@frappe.whitelist(methods=["POST"])
def give_feedback(name: str, feedback: str) -> dict:
	rows = _my_rows(name)
	if not rows:
		frappe.throw(_("You are not on the list of this training."), frappe.PermissionError)
	if not _for_app(rows[0])["can_give_feedback"]:
		frappe.throw(_("Feedback is given once, after a training you attended."))
	if not cstr(feedback).strip():
		frappe.throw(_("Write your feedback."))
	doc = frappe.get_doc(
		{
			"doctype": "Training Feedback",
			"training_event": name,
			"employee": rows[0].employee,
			"feedback": cstr(feedback).strip(),
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	doc.submit()
	return get_training(name)
