"""Employee Onboarding as the hub of one hire (Frappe HR's doctype, shaped for larger teams).

One onboarding per accepted offer, made and submitted when the candidate accepts. The best
matching Employee Onboarding Template gives the tasks and a Project holds them, as in
Frappe HR. Frappe's template names a user, who may leave, or a role, which meant everyone
holding it in every company. Here each task row says who does it for this hire:

- Reporting Manager: the login of the person the joiner will report to;
- Department Head: the head of the joiner's department (acting cover counts);
- Role in the Company / Role in the Branch: the users with the role who work, as active
  employees, in the joiner's company (and branch);
- Named User: that user, while enabled and not left.

Nobody found: the company's HR Managers. A person who leaves, or whose login is disabled,
hands their open tasks on by the same rule. The tasks marked "Required for Employee
Creation" must be done before HR creates the employee from the joining form. Assignees
close their tasks from the app's Approvals, or hand them to HR.
"""

import frappe
from frappe import _
from frappe.utils import get_link_to_form, getdate, now_datetime, strip_html, today

from indian_hrms_compliance.utils.jobs import on_its_own

HR_HEAD = "HR Manager"
HR_ROLES = ("HR Manager", "HR User", "System Manager")
TASK_CLOSED = ("Completed", "Cancelled")
NOT_PEOPLE = ("Administrator", "Guest")


class IncompleteTaskError(frappe.ValidationError):
	pass


COPIED = (
	"activity_name",
	"assign_to",
	"user",
	"role",
	"begin_on",
	"duration",
	"task_weight",
	"required_for_employee_creation",
	"description",
)


# ------------------------------------------------------------------------------ the hub
def template_for(company, department, designation):
	"""The Employee Onboarding Template whose company, department and designation all match
	the hire, the most specific first (the rule Exit Request uses for separation)."""
	want = {"company": company, "department": department, "designation": designation}
	best, best_score = None, -1
	for t in frappe.get_all(
		"Employee Onboarding Template",
		fields=["name", "company", "department", "designation"],
		order_by="creation asc",
	):
		keys = [k for k in want if t.get(k)]
		if all(t.get(k) == want[k] for k in keys) and len(keys) > best_score:
			best, best_score = t.name, len(keys)
	return best


def hub_of(job_offer):
	return frappe.db.get_value("Employee Onboarding", {"job_offer": job_offer, "docstatus": ("<", 2)}, "name")


def start(offer, application=None):
	"""The onboarding of an accepted offer: made once, submitted, its tasks handed out.
	Runs for the candidate too (no login), so it skips permission checks."""
	name = hub_of(offer.name)
	if name and frappe.db.get_value("Employee Onboarding", name, "docstatus") == 0:
		# a draft made by hand has handed out no task: the offer's own takes its place
		frappe.delete_doc("Employee Onboarding", name, ignore_permissions=True)
		name = None
	if not name:
		template = template_for(offer.company, offer.department, offer.designation)
		hub = frappe.new_doc("Employee Onboarding")
		hub.update(
			{
				"job_applicant": offer.job_applicant,
				"job_offer": offer.name,
				"onboarding_application": application,
				"employee_name": offer.applicant_name,
				"company": offer.company,
				"department": offer.department,
				"designation": offer.designation,
				"date_of_joining": offer.date_of_joining,
				"boarding_begins_on": today(),
				"holiday_list": frappe.get_cached_value("Company", offer.company, "default_holiday_list"),
				"employee_onboarding_template": template,
				"notify_users_by_email": 1,
			}
		)
		if template:
			for row in frappe.get_doc("Employee Onboarding Template", template).activities:
				hub.append("activities", {field: row.get(field) for field in COPIED})
		hub.flags.ignore_permissions = True
		hub.insert()
		hub.submit()
		name = hub.name
		if not template:
			hub.add_comment(
				"Info",
				_("No Employee Onboarding Template matches {0}, {1}, {2}: no tasks.").format(
					offer.company, offer.department or "-", offer.designation
				),
			)
	if application:
		frappe.db.set_value("Employee Onboarding", name, "onboarding_application", application)
		frappe.db.set_value("Employee Onboarding Application", application, "employee_onboarding", name)
	return name


def check_offer(hub):
	"""Employee Onboarding validate: it is the onboarding of an accepted offer."""
	offer = frappe.db.get_value(
		"Job Offer", hub.job_offer, ["docstatus", "status", "job_applicant"], as_dict=True
	)
	if not offer or offer.docstatus != 1 or offer.status != "Accepted":
		frappe.throw(
			_("The onboarding starts by itself when the candidate accepts Job Offer {0}.").format(
				hub.job_offer
			),
			title=_("Offer not accepted"),
		)
	if offer.job_applicant != hub.job_applicant:
		frappe.throw(_("Job Offer {0} is not of Job Applicant {1}.").format(hub.job_offer, hub.job_applicant))


def check_may_cancel(hub):
	"""Employee Onboarding before_cancel: cancelling deletes the project and its tasks, those
	required before joining too, so it ends with the offer and not on its own."""
	if hub.flags.offer_ended:
		return
	employee = hub.employee or (
		hub.job_offer and frappe.db.get_value("Employee", {"job_offer": hub.job_offer}, "name")
	)
	if employee:
		frappe.throw(
			_("{0} joined through this onboarding, so it stays as it is.").format(
				get_link_to_form("Employee", employee)
			),
			title=_("Candidate has joined"),
		)
	offer = frappe.db.get_value("Job Offer", hub.job_offer, ["docstatus", "status"], as_dict=True)
	if offer and offer.docstatus == 1 and offer.status == "Accepted":
		frappe.throw(
			_(
				"The onboarding ends with its offer. On Job Offer {0}, use Candidate > Did Not Join, or "
				"cancel the offer."
			).format(get_link_to_form("Job Offer", hub.job_offer)),
			title=_("Offer is accepted"),
		)


def stop(job_offer, reason):
	"""The offer came to nothing (a no-show, or HR took it back): the onboarding, its
	project and its tasks are cancelled."""
	name = hub_of(job_offer)
	if not name:
		return
	hub = frappe.get_doc("Employee Onboarding", name)
	tasks = [row.task for row in hub.activities if row.task]
	if hub.docstatus == 0:
		frappe.delete_doc("Employee Onboarding", name, ignore_permissions=True)
		return
	for todo in frappe.get_all(
		"ToDo",
		filters={"reference_type": "Task", "reference_name": ("in", tasks or [""]), "status": "Open"},
		pluck="name",
	):
		frappe.db.set_value("ToDo", todo, "status", "Cancelled")
	# Frappe HR's cancel deletes the project and its tasks
	hub.flags.ignore_permissions = True
	hub.flags.offer_ended = True
	hub.cancel()
	hub.add_comment("Info", _("Cancelled. {0}").format(reason or ""))


# The onboarding and its joining form name each other, and Frappe refuses to delete a
# document that another names, cancelled or not: neither could ever go. on_trash runs
# before that check.
def release_form(hub):
	"""Employee Onboarding on_trash (a draft or a cancelled one: Frappe refuses a submitted
	one before this): its joining form no longer names it."""
	frappe.db.set_value(
		"Employee Onboarding Application", {"employee_onboarding": hub.name}, "employee_onboarding", None
	)


def release_hub(application):
	"""Employee Onboarding Application on_trash: an onboarding that is not in progress no
	longer names it. One in progress keeps its form, so Frappe refuses."""
	frappe.db.set_value(
		"Employee Onboarding",
		{"onboarding_application": application.name, "docstatus": ("!=", 1)},
		"onboarding_application",
		None,
	)


def undo_joining(employee, method=None):
	"""Employee on_trash (one made by mistake): its joining form goes back to Verified, so
	the employee can be made again, and nothing of the hire names it any more. Other records
	of the employee still keep it from being deleted."""
	for name in frappe.get_all(
		"Employee Onboarding Application", filters={"linked_employee": employee.name}, pluck="name"
	):
		form = frappe.get_doc("Employee Onboarding Application", name)
		form.db_set(
			{"linked_employee": None, "status": "Verified" if form.status == "Converted" else form.status}
		)
		form.add_comment("Info", _("Employee {0} was deleted.").format(employee.name))
	frappe.db.set_value("Employee Onboarding", {"employee": employee.name}, "employee", None)
	if employee.get("job_applicant") and frappe.get_meta("Job Applicant").has_field("source_employee"):
		frappe.db.set_value(
			"Job Applicant",
			{"name": employee.job_applicant, "source_employee": employee.name},
			{"source_employee": None, "is_internal_applicant": 0},
		)


def employee_joined(hub, employee):
	if hub and frappe.db.exists("Employee Onboarding", hub):
		frappe.db.set_value("Employee Onboarding", hub, "employee", employee)


def hub_for_employee(employee):
	"""The submitted onboarding a new employee comes from: by the offer, else the applicant."""
	for field in ("job_offer", "job_applicant"):
		if employee.get(field):
			name = frappe.db.get_value(
				"Employee Onboarding", {field: employee.get(field), "docstatus": 1}, "name"
			)
			if name:
				return name
	return None


def check_before_joining(employee, method=None):
	"""Employee validate: a new employee from an onboarding needs the tasks required before
	it done, whichever way the employee is made."""
	if not employee.is_new():
		return
	hub = hub_for_employee(employee)
	if not hub:
		return
	still_open = open_before_joining(hub)
	if still_open:
		frappe.throw(
			_("Finish these tasks of Employee Onboarding {0} first: {1}.").format(hub, ", ".join(still_open)),
			IncompleteTaskError,
			title=_("Onboarding tasks open"),
		)
	frappe.db.set_value("Employee Onboarding", hub, "employee", employee.name)


def open_before_joining(hub) -> list[str]:
	"""The tasks required before the employee is created that are not done yet. One its
	holder cancelled is not done."""
	if not hub or frappe.db.get_value("Employee Onboarding", hub, "docstatus") != 1:
		return []
	rows = frappe.get_all(
		"Employee Boarding Activity",
		filters={"parenttype": "Employee Onboarding", "parent": hub, "required_for_employee_creation": 1},
		fields=["activity_name", "task"],
		order_by="idx asc",
	)
	status = dict(
		frappe.get_all(
			"Task",
			filters={"name": ("in", [r.task for r in rows if r.task] or [""])},
			fields=["name", "status"],
			as_list=True,
		)
	)
	return [
		r.activity_name + (f" ({_('cancelled')})" if status.get(r.task) == "Cancelled" else "")
		for r in rows
		if status.get(r.task) != "Completed"
	]


# ----------------------------------------------------------------------- the tasks
def create_tasks(hub):
	"""Employee Onboarding on submit (and for rows added after it): one Task per row,
	handed to whoever the row's rule finds."""
	holiday_list = hub.get_holiday_list()
	for activity in hub.activities:
		if activity.task:
			continue
		begins, ends = hub.get_task_dates(activity, holiday_list)
		task = frappe.get_doc(
			{
				"doctype": "Task",
				"project": hub.project,
				"subject": f"{activity.activity_name} : {hub.employee_name}",
				"description": activity.description,
				"department": hub.department,
				"company": hub.company,
				"task_weight": activity.task_weight,
				"exp_start_date": begins,
				"exp_end_date": ends,
			}
		).insert(ignore_permissions=True)
		activity.db_set("task", task.name)
		hand_out(hub, activity)


def hand_out(hub, activity, leaving=()):
	"""Give the row's task to whoever its rule finds now, keeping those who have it and
	are still there. Nobody: the company's HR Managers. Returns who got it now."""
	leaving = set(leaving)
	holding = [u for u in task_holders(activity.task) if u not in leaving]
	wanted = [u for u in assignees(hub, activity) if u not in leaving]
	fallback = not wanted and not holding
	if fallback:
		wanted = [u for u in hr_managers(hub.company) if u not in leaving]
	given = [u for u in wanted if u not in holding]
	if given:
		_assign(
			activity.task, given, f"{activity.activity_name} : {hub.employee_name}", hub.notify_users_by_email
		)
	activity.db_set("assigned_to", "\n".join(task_holders(activity.task)), update_modified=False)
	if fallback and given:
		hub.add_comment(
			"Info",
			_("Nobody found for {0} ({1}): given to the HR Manager.").format(
				activity.activity_name, _(rule_of(activity) or "no rule")
			),
		)
	return given


def rule_of(activity):
	"""The row's rule. Rows from before the rules: a user, else a role in the company."""
	if activity.get("assign_to"):
		return activity.assign_to
	if activity.user:
		return "Named User"
	if activity.role:
		return "Role in the Company"
	return None


def assignees(hub, activity) -> list[str]:
	rule = rule_of(activity)
	if rule == "Reporting Manager":
		return logins_of([_reports_to(hub)])
	if rule == "Department Head":
		from indian_hrms_compliance.overrides.org_tree import department_head_of

		return logins_of([department_head_of(hub.department)])
	if rule in ("Role in the Company", "Role in the Branch"):
		branch = _branch(hub) if rule == "Role in the Branch" else None
		return role_holders(activity.role, hub.company, branch)
	if rule == "Named User":
		return [activity.user] if usable(activity.user) else []
	return []


def _reports_to(hub):
	if hub.employee:
		return frappe.db.get_value("Employee", hub.employee, "reports_to")
	return frappe.db.get_value("Job Offer", hub.job_offer, "reports_to")


def _branch(hub):
	if hub.employee:
		return frappe.db.get_value("Employee", hub.employee, "branch")
	return frappe.db.get_value("Job Offer", hub.job_offer, "branch")


def logins_of(employees) -> list[str]:
	"""The enabled logins of the active employees given."""
	employees = [e for e in employees if e]
	if not employees:
		return []
	users = frappe.get_all(
		"Employee", filters={"name": ("in", employees), "status": "Active"}, pluck="user_id"
	)
	return sorted(u for u in users if u and _enabled(u))


def role_holders(role, company, branch=None) -> list[str]:
	"""Users with the role who work, as active employees, in the company (and branch)."""
	if not role:
		return []
	users = frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent")
	users = [u for u in users if u not in NOT_PEOPLE]
	if not users:
		return []
	filters = {"user_id": ("in", users), "status": "Active", "company": company}
	if branch:
		filters["branch"] = branch
	return sorted({u for u in frappe.get_all("Employee", filters=filters, pluck="user_id") if _enabled(u)})


def hr_managers(company) -> list[str]:
	"""The company's HR Managers; a company with none: every HR Manager."""
	found = role_holders(HR_HEAD, company)
	if found:
		return found
	users = frappe.get_all("Has Role", filters={"role": HR_HEAD, "parenttype": "User"}, pluck="parent")
	return sorted({u for u in users if u not in NOT_PEOPLE and _enabled(u)})


def usable(user) -> bool:
	"""An enabled login that is not of someone who left."""
	if not user or user in NOT_PEOPLE or not _enabled(user):
		return False
	statuses = frappe.get_all("Employee", filters={"user_id": user}, pluck="status")
	return not statuses or "Active" in statuses


def _enabled(user):
	return bool(frappe.db.get_value("User", user, "enabled"))


def task_holders(task) -> list[str]:
	if not task:
		return []
	return sorted(
		frappe.get_all(
			"ToDo",
			filters={"reference_type": "Task", "reference_name": task, "status": "Open"},
			pluck="allocated_to",
		)
	)


def _assign(task, users, description, notify):
	"""Assign without the current user's rights (the candidate accepting has none). Each
	assignee who cannot open Tasks gets this one shared, to read and close it."""
	from frappe.desk.form import assign_to

	doc = frappe.get_doc("Task", task)
	for user in users:
		if not frappe.has_permission(doc=doc, ptype="write", user=user):
			frappe.share.add_docshare(
				"Task", task, user, read=1, write=1, flags={"ignore_share_permission": True}
			)
	args = {"assign_to": users, "doctype": "Task", "name": task, "description": description, "notify": notify}
	if hasattr(assign_to, "_add"):
		assign_to._add(args, ignore_permissions=True)
	else:  # Frappe 15
		assign_to.add(args, ignore_permissions=True)


def _rows_of(tasks):
	"""Task -> its row on a submitted onboarding."""
	if not tasks:
		return {}
	rows = frappe.get_all(
		"Employee Boarding Activity",
		filters={"parenttype": "Employee Onboarding", "task": ("in", list(tasks))},
		fields=["name", "parent", "task", "activity_name"],
	)
	live = set(
		frappe.get_all(
			"Employee Onboarding",
			filters={"name": ("in", [r.parent for r in rows] or [""]), "docstatus": 1},
			pluck="name",
		)
	)
	return {r.task: r for r in rows if r.parent in live}


# --------------------------------------------------------------- people who leave
def reassign_from(user) -> int:
	"""Hand the user's open onboarding tasks to whoever each task's rule finds now."""
	todos = frappe.get_all(
		"ToDo",
		filters={"reference_type": "Task", "allocated_to": user, "status": "Open"},
		fields=["name", "reference_name"],
	)
	rows = _rows_of({t.reference_name for t in todos})
	moved = 0
	for todo in todos:
		row = rows.get(todo.reference_name)
		if not row:
			continue
		frappe.db.set_value("ToDo", todo.name, "status", "Cancelled")
		hub = frappe.get_doc("Employee Onboarding", row.parent)
		activity = next(a for a in hub.activities if a.name == row.name)
		given = hand_out(hub, activity, leaving={user})
		if given:
			to = ", ".join(_full_name(u) for u in given)
		elif task_holders(activity.task):
			to = _("those who already have it")
		else:
			to = _("nobody: assign it on the task")
		hub.add_comment(
			"Info",
			_("{0} is no longer here: {1} goes to {2}.").format(_full_name(user), activity.activity_name, to),
		)
		moved += 1
	return moved


def on_employee_update(doc, method=None):
	"""Employee on_update: someone who stops being active hands their tasks on. ERPNext 16
	also disables their login (on_user_update then does it first); ERPNext 15 does not."""
	if (
		doc.user_id
		and doc.status != "Active"
		and doc.has_value_changed("status")
		# not when a virtual record is closed, or one of two jobs of the same person
		and not frappe.db.exists(
			"Employee", {"user_id": doc.user_id, "status": "Active", "name": ("!=", doc.name)}
		)
	):
		reassign_from(doc.user_id)


def on_user_update(doc, method=None):
	"""User on_update: a disabled login hands its tasks on."""
	if not doc.enabled and doc.has_value_changed("enabled"):
		reassign_from(doc.name)


def reassign_orphaned():
	"""Daily: open onboarding tasks held by a disabled login or someone who left (a change
	made without the hooks above, such as a data import)."""
	holders = frappe.get_all(
		"ToDo",
		filters={"reference_type": "Task", "status": "Open"},
		pluck="allocated_to",
		distinct=True,
	)
	for user in holders:
		if user and not usable(user):
			with on_its_own(f"Onboarding tasks of {user}"):
				reassign_from(user)


# ---------------------------------------------------------------- the assignee's app
def inbox_items(user) -> list[dict]:
	"""The open onboarding tasks the user holds, for the app's Approvals."""
	tasks = frappe.get_all(
		"ToDo",
		filters={"reference_type": "Task", "allocated_to": user, "status": "Open"},
		pluck="reference_name",
	)
	rows = _rows_of(set(tasks))
	if not rows:
		return []
	open_tasks = {
		t.name: t
		for t in frappe.get_all(
			"Task",
			filters={"name": ("in", list(rows)), "status": ("not in", TASK_CLOSED)},
			fields=["name", "exp_end_date", "creation"],
		)
	}
	hubs = {
		h.name: h
		for h in frappe.get_all(
			"Employee Onboarding",
			filters={"name": ("in", sorted({r.parent for r in rows.values()}))},
			fields=["name", "employee", "employee_name", "date_of_joining", "designation"],
		)
	}
	items = []
	for task, row in rows.items():
		if task not in open_tasks:
			continue
		hub = hubs[row.parent]
		due = open_tasks[task].exp_end_date
		joining = frappe.format(hub.date_of_joining, {"fieldtype": "Date"})
		subtitle = (
			_("{0}, joining {1}").format(hub.designation, joining)
			if hub.designation
			else _("Joining {0}").format(joining)
		)
		if due:
			subtitle += " · " + _("due {0}").format(frappe.format(due, {"fieldtype": "Date"}))
		given = open_tasks[task].creation
		items.append(
			{
				"doctype": "Task",
				"name": task,
				"category": "Onboarding",
				"title": _("{0} for {1}").format(row.activity_name, hub.employee_name),
				"subtitle": subtitle,
				"employee": hub.employee or "",
				"employee_name": hub.employee_name,
				# when it was given, like every other card; the due date is in the subtitle
				"date": str(getdate(given)) if given else None,
				"_ts": str(given) if given else None,
				"action_type": "status",
				"approve_label": _("Done"),
				"reject_label": _("Hand to HR"),
			}
		)
	return items


def _row_for_action(task):
	row = _rows_of({task}).get(task)
	if not row:
		frappe.throw(_("{0} is not a task of an onboarding in progress.").format(task))
	if frappe.db.get_value("Task", task, "status") in TASK_CLOSED:
		frappe.throw(_("This task is closed already."))
	user = frappe.session.user
	if user not in task_holders(task):
		if not set(HR_ROLES) & set(frappe.get_roles(user)):
			frappe.throw(_("This task is not yours."), frappe.PermissionError)
		from indian_hrms_compliance.api import _assert_hr_company

		company = frappe.db.get_value("Employee Onboarding", row.parent, "company")
		_assert_hr_company(frappe._dict(company=company))
	return row


@frappe.whitelist(methods=["POST"])
def complete_task(task: str, comment: str | None = None):
	"""The person holding the task (or HR) marks it done."""
	row = _row_for_action(task)
	doc = frappe.get_doc("Task", task)
	doc.status = "Completed"
	if doc.meta.has_field("completed_by"):
		doc.completed_by = frappe.session.user
	if doc.meta.has_field("completed_on"):
		doc.completed_on = getdate(today())
	doc.flags.ignore_permissions = True
	doc.save()
	note = strip_html(comment or "").strip()
	frappe.get_doc("Employee Onboarding", row.parent).add_comment(
		"Info",
		_("{0}: done by {1}.").format(row.activity_name, _full_name(frappe.session.user))
		+ (f" {note}" if note else ""),
	)
	return {"name": task, "status": "Completed"}


@frappe.whitelist(methods=["POST"])
def hand_to_hr(task: str, comment: str):
	"""The person holding the task cannot do it: it goes to the company's HR Managers."""
	note = strip_html(comment or "").strip()
	if not note:
		frappe.throw(_("Say why you hand it on."))
	row = _row_for_action(task)
	user = frappe.session.user
	hub = frappe.get_doc("Employee Onboarding", row.parent)
	activity = next(a for a in hub.activities if a.name == row.name)
	others = [u for u in hr_managers(hub.company) if u != user]
	holders = task_holders(task)
	fresh = [u for u in others if u not in holders]
	if not fresh and not [u for u in holders if u != user]:
		# the only HR Manager handing it on would leave it with nobody
		frappe.throw(_("Nobody else in HR to hand it to: do it, or give it to someone on the task."))
	for todo in frappe.get_all(
		"ToDo",
		filters={"reference_type": "Task", "reference_name": task, "allocated_to": user, "status": "Open"},
		pluck="name",
	):
		frappe.db.set_value("ToDo", todo, "status", "Cancelled")
	if fresh:
		_assign(task, fresh, f"{activity.activity_name} : {hub.employee_name}", hub.notify_users_by_email)
	activity.db_set("assigned_to", "\n".join(task_holders(task)), update_modified=False)
	hub.add_comment(
		"Info",
		_("{0}: {1} handed it to HR ({2}). {3}").format(
			activity.activity_name,
			_full_name(user),
			", ".join(_full_name(u) for u in fresh) or _("already with HR"),
			note,
		),
	)
	return {"name": task, "handed_to": fresh, "at": str(now_datetime())}


def _full_name(user):
	from indian_hrms_compliance.hr.people import name_of

	return name_of(user)
