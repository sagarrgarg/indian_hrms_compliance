# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Phase 5 doc_event additions to Employee Grievance + workflow setup.

The grievance lifecycle is:
  Open → Manager Review → HR Review → Skip-Level Review → Resolved
                                                        ↘ Invalid
Whoever it waits for gets a ToDo and may finish it (let_reviewer_open). HR also takes it up
or closes it from the app's Approvals (triage).

SLA breach reminders are driven by sla_due_date — set on validate from
the severity / Grievance Type defaults / HR Settings fallbacks.

Wired in hooks.py under doc_events["Employee Grievance"].
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, getdate, today
from indian_hrms_compliance.utils.settings import hr_alerts_role
from indian_hrms_compliance.utils.settings import hr_setting as _hr_setting


GRIEVANCE_WORKFLOW = "Grievance Resolution"


# ---- doc_events ----


WORKFLOW_TO_STATUS = {
	"Open": "Open",
	"Manager Review": "Investigated",
	"HR Review": "Investigated",
	"Skip-Level Review": "Investigated",
	"Resolved": "Resolved",
	"Invalid": "Invalid",
}


def compute_sla_due_date(doc, method=None):
	"""validate: derive sla_due_date + sync status from workflow_state.

	Frappe Workflow only updates workflow_state; the underlying status
	field is independent. We mirror them so the existing Submit guard
	(status in Resolved/Invalid) is satisfied when the workflow advances
	to a terminal state."""
	# Sync status from workflow_state.
	if doc.workflow_state and doc.workflow_state in WORKFLOW_TO_STATUS:
		doc.status = WORKFLOW_TO_STATUS[doc.workflow_state]

	# Grievance Type defaults live on Custom Fields — guard the reads so a
	# not-yet-synced site (mid-migrate / drift) doesn't crash a grievance save
	# on a missing column.
	gt_meta = frappe.get_meta("Grievance Type")

	# Severity fallback chain: doc.severity → Grievance Type default → "Medium"
	if not doc.severity and doc.grievance_type and gt_meta.has_field("default_severity"):
		doc.severity = (
			frappe.db.get_value("Grievance Type", doc.grievance_type, "default_severity")
			or "Medium"
		)

	if doc.sla_due_date:
		return  # HR explicitly set it

	# SLA days chain: Grievance Type default → HR Settings severity default → 14
	sla_days = None
	if doc.grievance_type and gt_meta.has_field("default_sla_days"):
		sla_days = frappe.db.get_value("Grievance Type", doc.grievance_type, "default_sla_days")
	if not sla_days:
		sla_days = _severity_sla_days(doc.severity or "Medium")
	if doc.date and sla_days:
		doc.sla_due_date = add_days(doc.date, int(sla_days))


def _severity_sla_days(severity):
	"""HR Settings severity → SLA days lookup with safe defaults."""
	defaults = {"Critical": 7, "High": 14, "Medium": 21, "Low": 30}
	key = f"grievance_sla_days_{severity.lower()}"
	val = _hr_setting(key)
	return int(val) if val else defaults.get(severity, 21)


def route_grievance_todos(doc, method=None):
	"""on_update: when workflow_state advances, route a ToDo to the right
	approver and close the ones of the steps before. Idempotent — keyed on
	(reference, allocated_to, state).

	Open → Manager Review: ToDo to raised_by.reports_to
	Manager Review → HR Review: ToDo to HR User role holders in Company
	HR Review → Skip-Level: ToDo to manager's reports_to
	"""
	state = doc.workflow_state
	reviewing = state in ("Manager Review", "HR Review", "Skip-Level Review")
	recipients = _resolve_workflow_recipients(doc, state) if reviewing else set()
	_close_earlier_todos(doc, state, recipients)
	for user in recipients:
		_upsert_grievance_todo(doc, user, state)


def _close_earlier_todos(doc, state, reviewers=()):
	"""The reminders go to whoever holds an open ToDo: a step that is over holds none. Whoever
	reviewed it then can still read the grievance, but no longer decide it."""
	over = set()
	for todo in frappe.get_all(
		"ToDo",
		filters={"reference_type": "Employee Grievance", "reference_name": doc.name},
		fields=["name", "description", "status", "allocated_to"],
	):
		if any(f"[{step}]" in (todo.description or "") for step in WORKFLOW_TO_STATUS if step != state):
			over.add(todo.allocated_to)
			if todo.status == "Open":
				frappe.db.set_value("ToDo", todo.name, "status", "Closed")
	over -= set(reviewers)
	if over:
		frappe.db.set_value(
			"DocShare",
			{"share_doctype": "Employee Grievance", "share_name": doc.name, "user": ("in", list(over))},
			{"write": 0, "submit": 0},
		)


def triage(doc, valid: bool, note: str):
	"""HR's answer in the app's Approvals to a grievance nobody has taken up: HR looks into it,
	or it is closed as Invalid. The state is what the status follows (compute_sla_due_date)."""
	state = "HR Review" if valid else "Invalid"
	values = {"status": WORKFLOW_TO_STATUS[state], "cause_of_grievance": doc.cause_of_grievance or note}
	if doc.meta.has_field("workflow_state"):
		# no step of the workflow leads there, so it is not left to the workflow to move it
		values["workflow_state"] = state
	doc.db_set(values)
	doc.flags.ignore_permissions = True
	doc.save() if valid else doc.submit()


def _resolve_workflow_recipients(doc, state):
	"""Never the person the grievance is about. When that was the manager to look into it, HR does."""
	from indian_hrms_compliance.hr.request_approvers import is_about

	recipients = _usual_recipients(doc, state)
	left = {user for user in recipients if not is_about(doc, user)}
	if recipients and not left and state != "HR Review":
		left = {user for user in _usual_recipients(doc, "HR Review") if not is_about(doc, user)}
	return left


def _usual_recipients(doc, state):
	recipients = set()
	if state == "Manager Review":
		reports_to = frappe.db.get_value("Employee", doc.raised_by, "reports_to")
		if reports_to:
			u = frappe.db.get_value("Employee", reports_to, "user_id")
			if u:
				recipients.add(u)
	elif state == "HR Review":
		from indian_hrms_compliance.hr.utils import hr_of_company

		company = doc.get("company") or frappe.db.get_value("Employee", doc.raised_by, "company")
		recipients.update(hr_of_company(company, "HR User", "HR Manager"))
	elif state == "Skip-Level Review":
		# Skip-level = raised_by → reports_to → reports_to
		mgr = frappe.db.get_value("Employee", doc.raised_by, "reports_to")
		if mgr:
			skip = frappe.db.get_value("Employee", mgr, "reports_to")
			if skip:
				u = frappe.db.get_value("Employee", skip, "user_id")
				if u:
					recipients.add(u)
	return recipients


def let_reviewer_open(grievance, user):
	"""A grievance is open to its raiser and HR (hr/employee_access.py), and to the manager it is
	sent to for review. Resolving it submits it, which only the HR Manager's role allows."""
	if not all(
		frappe.has_permission("Employee Grievance", ptype, doc=grievance, user=user)
		for ptype in ("write", "submit")
	):
		frappe.share.add_docshare(
			"Employee Grievance",
			grievance,
			user,
			write=1,
			submit=1,
			flags={"ignore_share_permission": True},
		)


def _upsert_grievance_todo(doc, user, state):
	existing = frappe.db.exists(
		"ToDo",
		{
			"reference_type": "Employee Grievance",
			"reference_name": doc.name,
			"allocated_to": user,
			"status": "Open",
			"description": ("like", f"%[{state}]%"),
		},
	)
	if existing:
		return
	description = _(
		"Grievance [{0}] {1}: <a href='/app/employee-grievance/{2}'>{3}</a> "
		"raised by {4}. SLA due {5}."
	).format(
		state,
		doc.severity or "Medium",
		doc.name,
		doc.subject or doc.name,
		doc.employee_name or doc.raised_by,
		doc.sla_due_date or "—",
	)
	try:
		frappe.get_doc(
			{
				"doctype": "ToDo",
				"allocated_to": user,
				"description": description,
				"reference_type": "Employee Grievance",
				"reference_name": doc.name,
				"date": doc.sla_due_date,
				"priority": "High" if doc.severity in ("High", "Critical") else "Medium",
			}
		).insert(ignore_permissions=True)
		let_reviewer_open(doc.name, user)
	except Exception:
		frappe.log_error(
			title=f"Grievance ToDo failed: {doc.name}/{user}",
			message=frappe.get_traceback(),
		)


# ---- scheduler ----


def send_overdue_grievance_reminders():
	"""Scheduler (daily): for each Open Grievance past sla_due_date that
	hasn't been reminded today, PWA-notify the assignees + HR digest.

	Same NULL-safe pattern as Phase 3/4 reminders."""
	today_d = getdate(today())

	overdue_names = frappe.db.sql(
		"""
		SELECT name FROM `tabEmployee Grievance`
		WHERE status NOT IN ('Resolved', 'Invalid')
		  AND sla_due_date < %s
		  AND (last_reminder_sent_on IS NULL OR last_reminder_sent_on != %s)
		""",
		(today_d, today_d),
		as_dict=False,
	)
	if not overdue_names:
		return

	overdue = frappe.get_all(
		"Employee Grievance",
		filters={"name": ("in", [r[0] for r in overdue_names])},
		fields=[
			"name",
			"subject",
			"raised_by",
			"employee_name",
			"company",
			"severity",
			"sla_due_date",
			"workflow_state",
			"status",
			"grievance_type",
		],
	)
	if not overdue:
		return

	# (a) PWA Notification to each assignee + stamp reminder.
	for g in overdue:
		# Find Open ToDos for this grievance — assume those are the assignees.
		todo_users = frappe.get_all(
			"ToDo",
			filters={
				"reference_type": "Employee Grievance",
				"reference_name": g.name,
				"status": "Open",
			},
			pluck="allocated_to",
		)
		for user in set(todo_users):
			_safe_pwa_notification(
				to_user=user,
				message=_(
					"Overdue Grievance [{0}]: {1} — SLA was {2}."
				).format(g.severity, g.subject or g.name, g.sla_due_date),
				ref_type="Employee Grievance",
				ref_name=g.name,
			)
		frappe.db.set_value(
			"Employee Grievance", g.name, "last_reminder_sent_on", today_d, update_modified=False
		)

	# (b) HR digest email (gated by HR Settings — same pattern as Phase 3/4).
	if not int(_hr_setting("send_overdue_grievance_hr_digest", 1) or 0):
		return
	recipients_role = hr_alerts_role()
	from indian_hrms_compliance.hr.utils import rows_for_hr

	for users, rows in rows_for_hr(overdue, recipients_role):
		_mail_overdue_digest(users, rows, today_d)


def _mail_overdue_digest(hr_users, overdue, today_d):
	by_company = defaultdict(list)
	for g in overdue:
		by_company[g.company].append(g)

	rows_html = []
	for company, items in by_company.items():
		rows_html.append(
			f"<h4 style='margin-top:16px'>{frappe.utils.escape_html(company or '(no company)')}</h4>"
		)
		rows_html.append(
			"<table border='1' cellpadding='6' cellspacing='0' "
			"style='border-collapse:collapse;font-size:13px'>"
			"<tr><th>Grievance</th><th>Type</th><th>Severity</th><th>Raised By</th>"
			"<th>State</th><th>SLA</th><th>Days Overdue</th></tr>"
		)
		for g in sorted(items, key=lambda a: a.sla_due_date or today_d):
			days_late = (today_d - getdate(g.sla_due_date)).days if g.sla_due_date else 0
			rows_html.append(
				f"<tr>"
				f"<td>{frappe.utils.escape_html(g.subject or g.name)}</td>"
				f"<td>{frappe.utils.escape_html(g.grievance_type or '')}</td>"
				f"<td>{frappe.utils.escape_html(g.severity or '')}</td>"
				f"<td>{frappe.utils.escape_html(g.employee_name or g.raised_by or '')}</td>"
				f"<td>{frappe.utils.escape_html(g.workflow_state or g.status or '')}</td>"
				f"<td>{g.sla_due_date or '—'}</td>"
				f"<td style='color:#c0392b'><strong>{days_late}</strong></td>"
				f"</tr>"
			)
		rows_html.append("</table>")

	body = (
		f"<p>{len(overdue)} grievance(s) past SLA across {len(by_company)} company(ies) as of {today_d}.</p>"
		+ "".join(rows_html)
		+ "<p style='margin-top:16px;font-size:12px;color:#777'>Daily digest from indian_hrms_compliance.</p>"
	)
	try:
		frappe.sendmail(
			recipients=hr_users,
			subject=f"[HRMS] Overdue Grievances — {len(overdue)} past SLA",
			message=body,
			now=False,
		)
	except Exception:
		frappe.log_error(title="Grievance overdue digest email failed", message=frappe.get_traceback())


# ---- workflow setup ----


# an HR Manager without the HR User role works on an HR Review too, and the manager one level up
# finishes the one that was escalated to them (only they and HR can write to it)
MORE_STATES = [
	{"state": "HR Review", "doc_status": "0", "allow_edit": "HR Manager"},
	{"state": "Skip-Level Review", "doc_status": "0", "allow_edit": "Employee"},
]
MORE_TRANSITIONS = [
	{"state": state, "action": action, "next_state": to, "allowed": role, "allow_self_approval": 1}
	for state, action, to, role in (
		("HR Review", "Escalate to Skip-Level", "Skip-Level Review", "HR Manager"),
		("HR Review", "Resolve", "Resolved", "HR Manager"),
		("HR Review", "Mark Invalid", "Invalid", "HR Manager"),
		("Skip-Level Review", "Resolve", "Resolved", "Employee"),
		("Skip-Level Review", "Mark Invalid", "Invalid", "Employee"),
	)
]


def let_reviewers_finish():
	"""Add the steps above to a workflow made before them; one that somebody changed since
	(another number of steps) stays as it is."""
	if not frappe.db.exists("Workflow", GRIEVANCE_WORKFLOW):
		return
	workflow = frappe.get_doc("Workflow", GRIEVANCE_WORKFLOW)
	if (len(workflow.states), len(workflow.transitions)) != (6, 8):
		return
	workflow.extend("states", MORE_STATES)
	workflow.extend("transitions", MORE_TRANSITIONS)
	workflow.save(ignore_permissions=True)


def setup_grievance_workflow():
	"""Idempotent — creates the Workflow, its States and Actions if missing."""
	state_specs = [
		("Open", "Primary"),
		("Manager Review", "Warning"),
		("HR Review", "Warning"),
		("Skip-Level Review", "Warning"),
		("Resolved", "Success"),
		("Invalid", "Danger"),
	]
	for name, style in state_specs:
		if not frappe.db.exists("Workflow State", name):
			frappe.get_doc(
				{"doctype": "Workflow State", "workflow_state_name": name, "style": style}
			).insert(ignore_permissions=True)

	action_specs = ["Send to Manager", "Escalate to HR", "Escalate to Skip-Level", "Resolve", "Mark Invalid"]
	for action in action_specs:
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc(
				{"doctype": "Workflow Action Master", "workflow_action_name": action}
			).insert(ignore_permissions=True)

	if frappe.db.exists("Workflow", GRIEVANCE_WORKFLOW):
		return
	frappe.get_doc(
		{
			"doctype": "Workflow",
			"workflow_name": GRIEVANCE_WORKFLOW,
			"document_type": "Employee Grievance",
			"workflow_state_field": "workflow_state",
			"is_active": 1,
			"send_email_alert": 1,
			"override_status": 0,
			"states": [
				{"state": "Open", "doc_status": "0", "allow_edit": "Employee"},
				{"state": "Manager Review", "doc_status": "0", "allow_edit": "Employee"},
				{"state": "HR Review", "doc_status": "0", "allow_edit": "HR User"},
				{"state": "Skip-Level Review", "doc_status": "0", "allow_edit": "HR Manager"},
				*MORE_STATES,
				{"state": "Resolved", "doc_status": "1", "allow_edit": "HR Manager"},
				{"state": "Invalid", "doc_status": "1", "allow_edit": "HR Manager"},
			],
			"transitions": [
				{"state": "Open", "action": "Send to Manager", "next_state": "Manager Review", "allowed": "Employee", "allow_self_approval": 1},
				{"state": "Manager Review", "action": "Escalate to HR", "next_state": "HR Review", "allowed": "Employee", "allow_self_approval": 1},
				{"state": "Manager Review", "action": "Resolve", "next_state": "Resolved", "allowed": "Employee", "allow_self_approval": 1},
				{"state": "HR Review", "action": "Escalate to Skip-Level", "next_state": "Skip-Level Review", "allowed": "HR User", "allow_self_approval": 1},
				{"state": "HR Review", "action": "Resolve", "next_state": "Resolved", "allowed": "HR User", "allow_self_approval": 1},
				{"state": "HR Review", "action": "Mark Invalid", "next_state": "Invalid", "allowed": "HR User", "allow_self_approval": 1},
				{"state": "Skip-Level Review", "action": "Resolve", "next_state": "Resolved", "allowed": "HR Manager", "allow_self_approval": 1},
				{"state": "Skip-Level Review", "action": "Mark Invalid", "next_state": "Invalid", "allowed": "HR Manager", "allow_self_approval": 1},
				*MORE_TRANSITIONS,
			],
		}
	).insert(ignore_permissions=True)


# ---- helpers ----


def _safe_pwa_notification(to_user, message, ref_type, ref_name):
	msg_count_before = len(getattr(frappe.local, "message_log", []) or [])
	try:
		frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": to_user,
				"from_user": frappe.session.user or "Administrator",
				"message": message,
				"reference_document_type": ref_type,
				"reference_document_name": ref_name,
			}
		).insert(ignore_permissions=True)
	except Exception:
		try:
			if hasattr(frappe.local, "message_log") and frappe.local.message_log:
				frappe.local.message_log = frappe.local.message_log[:msg_count_before]
		except Exception:
			pass
		frappe.log_error(title="Grievance PWA notification failed", message=frappe.get_traceback())
