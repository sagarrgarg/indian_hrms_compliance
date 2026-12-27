# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A job somebody cannot do, and a job that goes to somebody else.

The employee says why they cannot do it. It stays theirs until their manager decides: give it
to somebody else, call it not needed, which counts for nobody, or send it back to be done.
Without a decision it is missed like any other. A manager gives an open job of anybody under
them to anybody else under them, and takes one over the same way.
"""

import frappe
from frappe import _
from frappe.utils import cstr, getdate

from indian_hrms_compliance.hr import approvers
from indian_hrms_compliance.hr.employee_access import looks_after, people_of_hr
from indian_hrms_compliance.overrides.employee_master import exclude_virtual

OPEN = ("Pending", "In Progress")
NOT_NEEDED = "Closed"


def _records_of(user) -> list:
	return frappe.get_all("Employee", filters={"user_id": user, "status": "Active"}, pluck="name")


def _user_of(employee) -> str | None:
	"""The login of somebody who can still sign in."""
	row = employee and frappe.db.get_value("Employee", employee, ["user_id", "status"], as_dict=True)
	if not row or row.status != "Active" or not row.user_id:
		return None
	return row.user_id if frappe.db.get_value("User", row.user_id, "enabled") else None


def deciders(employee) -> list:
	"""Who decides on a job the employee cannot do: the manager, or the HR Head where there is
	none who could."""
	manager = _user_of(frappe.db.get_value("Employee", employee, "reports_to"))
	if manager:
		return [manager]
	own = _user_of(employee)
	return [user for user in approvers.holders(approvers.WORK) if user != own]


def _job(name):
	doc = frappe.get_doc("Goal", name)
	if doc.goal_type != "Task Instance":
		frappe.throw(_("This is not a job."), frappe.PermissionError)
	return doc


def check_open(doc):
	from indian_hrms_compliance.api import _has_open_children

	if doc.status not in OPEN:
		frappe.throw(_("This job is {0} already.").format(_(doc.status)))
	if doc.submitted_at and doc.status == "In Progress":
		frappe.throw(_("This job waits for approval."))
	if _has_open_children(doc.name):
		frappe.throw(_("Parts of this job are with other people. It is done when they are."))


@frappe.whitelist(methods=["POST"])
def cannot_do(goal_name: str, reason: str) -> dict:
	"""The employee, about their own open job."""
	doc = _job(goal_name)
	if doc.employee not in _records_of(frappe.session.user):
		frappe.throw(_("Only whoever has the job says that they cannot do it."), frappe.PermissionError)
	check_open(doc)
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Write why you cannot do it."))
	_save(doc, cannot_do_reason=reason, approval_notes=None)
	_comment(doc, _("cannot do it: {0}"), reason)
	for user in deciders(doc.employee):
		_tell(user, _("{0} cannot do {1}: {2}").format(doc.employee_name, doc.goal_name, reason), doc)
	return {"name": doc.name}


def is_waiting(name) -> bool:
	"""Whether somebody said that they cannot do this job and nobody has decided yet."""
	return bool(
		frappe.db.exists("Goal", {"name": name, "cannot_do_reason": ("is", "set"), "status": ("in", OPEN)})
	)


def decide(name, needed: bool, comment=None) -> dict:
	"""From the approvals of the app. A job that goes to somebody else is given on its page."""
	from indian_hrms_compliance.api import _maybe_complete_accountable_parent

	doc = _job(name)
	if not is_waiting(name):
		frappe.throw(_("There is nothing to decide on this job."))
	if frappe.session.user not in deciders(doc.employee):
		frappe.throw(
			_("Only the manager of {0} decides this.").format(doc.employee_name), frappe.PermissionError
		)
	comment = cstr(comment).strip()
	if needed:
		_save(doc, cannot_do_reason=None, approval_notes=comment)
		_comment(doc, _("has to be done: {0}"), comment)
		news = _("{0} has to be done: {1}").format(doc.goal_name, comment)
	else:
		_save(doc, cannot_do_reason=None, approval_notes=comment or None, status=NOT_NEEDED)
		_comment(doc, _("not needed: {0}"), comment or doc.goal_name)
		if doc.get("accountable_parent"):
			_maybe_complete_accountable_parent(doc.accountable_parent)
		news = _("{0} is not needed.").format(doc.goal_name)
	_tell(_user_of(doc.employee), news, doc)
	return {"name": doc.name, "status": doc.status}


def _save(doc, **values):
	doc.update(values)
	doc.flags.ihc_governed_write = True
	doc.save(ignore_permissions=True)


def _comment(doc, text, reason):
	doc.add_comment("Info", text.format(frappe.utils.escape_html(reason)))


def _tell(user, text, doc):
	from indian_hrms_compliance.api import _INBOX_CACHE_KEYS, _REQUESTER_CACHE_KEYS_BY_DOCTYPE, _pwa_refetch
	from indian_hrms_compliance.hr.salary_approval import tell

	if user:
		tell(user, text, doc)
		_pwa_refetch([*_REQUESTER_CACHE_KEYS_BY_DOCTYPE["Goal"], *_INBOX_CACHE_KEYS], user=user)


def waiting_for(user) -> list:
	"""Rows for the approvals of the app: jobs somebody of this user cannot do."""
	filters = {
		"goal_type": "Task Instance",
		"status": ("in", OPEN),
		"cannot_do_reason": ("is", "set"),
	}
	if not approvers.holds(approvers.WORK, user):
		mine = _records_of(user)
		team = mine and frappe.get_all(
			"Employee", filters={"reports_to": ("in", mine), "status": "Active"}, pluck="name"
		)
		if not team:
			return []
		filters["employee"] = ("in", team)
	return [
		{
			"doctype": "Goal",
			"name": row.name,
			"category": "Task",
			"title": _("Cannot do: {0}").format(row.goal_name),
			"subtitle": row.cannot_do_reason,
			"employee": row.employee,
			"employee_name": row.employee_name,
			"date": str(getdate(row.due_date)) if row.due_date else None,
			"_ts": str(row.modified),
			"approve_label": _("Not Needed"),
			"reject_label": _("Has to Be Done"),
			"give": 1,
			"action_type": "workflow",
		}
		for row in frappe.get_all(
			"Goal",
			filters=filters,
			fields=[
				"name",
				"goal_name",
				"employee",
				"employee_name",
				"cannot_do_reason",
				"due_date",
				"modified",
			],
		)
		if user in deciders(row.employee)
	]


# ------------------------------------------------------------------ to somebody else


def under(employees) -> set:
	"""Every active employee below these, at any depth."""
	found, level = set(), set(employees)
	while level:
		level = (
			set(
				frappe.get_all(
					"Employee", filters={"reports_to": ("in", list(level)), "status": "Active"}, pluck="name"
				)
			)
			- found
		)
		found |= level
	return found - set(employees)


def may_have(doc, user=None) -> dict:
	"""{employee: name} the user may give the open job to. Empty when it is not theirs to give."""
	from indian_hrms_compliance.api import _caller_is_hr

	mine = _records_of(user or frappe.session.user)
	team = under(mine)
	filters = {"status": "Active", "company": doc.company, "name": ("!=", doc.employee)}
	if _caller_is_hr() and doc.employee not in mine and looks_after(doc, user):
		people = people_of_hr(user or frappe.session.user)
		if people is not None:
			filters["name"] = ("in", sorted(people - {doc.employee}) or [""])
	else:
		if doc.employee not in team | set(mine) and doc.get("delegated_from") not in mine:
			return {}
		filters["name"] = ("in", sorted((team | set(mine)) - {doc.employee}) or [""])
	return dict(
		frappe.get_all(
			"Employee",
			filters=exclude_virtual(filters),
			fields=["name", "employee_name"],
			order_by="employee_name",
			as_list=True,
		)
	)


@frappe.whitelist()
def people_to_give(goal_name: str) -> list:
	doc = _job(goal_name)
	if doc.status not in OPEN:
		return []
	return [{"value": name, "label": label} for name, label in may_have(doc).items()]
