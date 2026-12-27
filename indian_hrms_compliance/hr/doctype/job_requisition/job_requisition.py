# Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""A request to hire, raised from a place in the org chart.

The way through (hiring SOP HR-01, steps 2 and 3):

	Pending (the HR Head decides) -> Waiting for MD (the MD decides) -> Open & Approved -> Filled

Either approver may also send it back (Sent Back, the requester edits and sends it again) or
reject it. Approved requisitions can be put on hold, and anything not yet filled can be
cancelled. The status changes only through `decide`; a save cannot set it.

Who may raise one: HR, and a Hiring Manager for their own place in the chart and the places
under it ("Reports To" is the place). The HR Head is the role HR Manager, the MD the role
Hiring Approver. The role is the only gate: whoever holds the role of a step decides it, on
a requisition they raised too, and one person with both roles takes both steps. Each step
is still taken on its own and recorded with the name and the time.

The MD's approval makes the Job Opening. A requisition is filled when as many people joined
through its opening as it asked for; closing the opening only stops new applicants. What was
approved stays as it was approved, from the HR Head's approval on. A requisition whose offers
are out or accepted is not cancelled until those offers are ended.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.utils import (
	cint,
	flt,
	format_duration,
	get_link_to_form,
	getdate,
	now_datetime,
	time_diff_in_seconds,
	today,
)

from indian_hrms_compliance.compat import agg
from indian_hrms_compliance.hr import approvers
from indian_hrms_compliance.hr.kept_fields import keep

HIRING_MANAGER = "Hiring Manager"
HR_ROLES = {"HR Manager", "HR User", "System Manager"}

# asked for and not yet given up: these count against the staffing plan
OPEN = ("Pending", "Waiting for MD", "Open & Approved", "On Hold")
# the requester may still change what is asked for
EDITABLE = ("Pending", "Sent Back")
# what an approval was given for; changing it needs a new requisition
APPROVED_FOR = (
	"designation",
	"no_of_positions",
	"department",
	"company",
	"reports_to",
	"request_type",
	"replaces",
	"track",
	# the pay band of its offers (hr/offer_flow.py)
	"expected_compensation",
)
# written by the approval, never by a save
WRITTEN_BY_FLOW = (
	"hr_approver",
	"hr_approved_on",
	"md_approver",
	"md_approved_on",
	"decision_note",
	"job_opening",
)


class JobRequisition(Document):
	def onload(self):
		self.set_onload("actions", allowed_actions(self))
		if self.job_opening:
			self.set_onload("opening_status", frappe.db.get_value("Job Opening", self.job_opening, "status"))

	def validate(self):
		self.guard_status()
		self.fill_from_chart()
		self.validate_place_in_chart()
		self.validate_request()
		self.keep_what_was_approved()
		self.check_plan()
		self.set_time_to_fill()

	def guard_status(self):
		"""The status is the flow's: a save never moves it."""
		if self.flags.status_set_by_flow:
			return
		if self.is_new():
			if frappe.session.user != "Administrator" or not self.status:
				self.status = "Pending"
				keep(self, WRITTEN_BY_FLOW)
			return
		keep(self, WRITTEN_BY_FLOW)
		before = self.get_doc_before_save()
		if before and before.status != self.status:
			frappe.throw(
				_(
					"The status changes only through the buttons on the form "
					"(approve, send back, reject, hold, cancel)."
				),
				title=_("Status is set by the approval"),
			)

	def fill_from_chart(self):
		"""While it is being written: once it is with the approvers, a manager who moved since
		must not change what they approve."""
		if not self.is_new() and self.status not in EDITABLE:
			return
		if self.reports_to:
			manager = frappe.db.get_value(
				"Employee", self.reports_to, ["company", "department", "branch", "status"], as_dict=True
			)
			if not manager:
				frappe.throw(_("Employee {0} does not exist.").format(self.reports_to))
			if manager.status != "Active":
				frappe.throw(
					_("{0} is not an active employee. Pick the place in the org chart again.").format(
						frappe.bold(self.reports_to_name or self.reports_to)
					)
				)
			# the place in the chart decides the company: a manager has reports in their own company only
			if self.company != manager.company:
				self.company = manager.company
				if (
					self.department
					and frappe.db.get_value("Department", self.department, "company") != self.company
				):
					self.department = None
			self.department = self.department or manager.department
			self.branch = self.branch or manager.branch

		if self.request_type == "Replacement" and self.replaces:
			leaver = frappe.db.get_value(
				"Employee", self.replaces, ["designation", "department", "company"], as_dict=True
			)
			if leaver:
				self.designation = self.designation or leaver.designation
				self.department = self.department or leaver.department
				self.company = self.company or leaver.company
				if leaver.company != self.company:
					frappe.throw(_("A replacement is asked for in the company of the person who leaves."))
		elif self.request_type != "Replacement":
			self.replaces = None

		if not self.requested_by:
			self.requested_by = _own_employee(frappe.session.user, self.company) or self.reports_to

	def validate_place_in_chart(self):
		"""A Hiring Manager asks only for their own team or a team under it."""
		if self.flags.status_set_by_flow or is_hr(frappe.session.user):
			return
		if HIRING_MANAGER not in frappe.get_roles():
			return
		mine = own_employees(frappe.session.user)
		if not self.reports_to:
			frappe.throw(_("Pick the place in the org chart the new person joins (Reports To)."))
		if not under(self.reports_to, mine):
			frappe.throw(
				_("You can ask for people only for your own team or teams under you."),
				title=_("Outside your part of the org chart"),
			)
		if self.replaces and not under(self.replaces, mine):
			frappe.throw(_("You can ask for a replacement only for someone in your part of the org chart."))
		if self.requested_by not in mine:
			self.requested_by = _own_employee(frappe.session.user, self.company) or mine[0]
		if not self.is_new() and self.status not in EDITABLE:
			frappe.throw(_("This requisition is with the approvers now. Ask HR to change it."))

	def validate_request(self):
		if cint(self.no_of_positions) < 1:
			frappe.throw(_("Ask for at least one person."))
		if self.request_type == "Replacement" and not self.replaces:
			frappe.throw(_("Say whom the new person replaces."))
		if self.request_type != "Replacement" and self.status in EDITABLE and not _has_text(self.description):
			frappe.throw(
				_("A new post needs a short job description with the must-have requirements."),
				title=_("Job description missing"),
			)

	def keep_what_was_approved(self):
		if self.is_new():
			return
		before = self.get_doc_before_save()
		if not before or before.status in EDITABLE:
			return
		changed = [f for f in APPROVED_FOR if not _same(before.get(f), self.get(f))]
		if "reports_to" in changed and not _is_active(before.reports_to):
			# the manager left after the approval: whoever joins needs another one
			changed.remove("reports_to")
		if not changed:
			return
		what = ", ".join(_(self.meta.get_label(f)) for f in changed)
		if before.status == "Waiting for MD":
			frappe.throw(
				_(
					"The HR Head approved this already, so it cannot change ({0}). Send it back to change it."
				).format(what),
				title=_("Waiting for the MD"),
			)
		frappe.throw(
			_("An approved requisition cannot change ({0}). Cancel it and raise a new one.").format(what)
			if before.status not in ("Rejected", "Cancelled")
			else _("This requisition is closed and cannot change ({0}). Raise a new one.").format(what),
			title=_("Already approved") if before.status not in ("Rejected", "Cancelled") else _("Closed"),
		)

	def check_plan(self):
		"""Inside the staffing plan or not: a snapshot until the MD approves."""
		if self.status not in ("Pending", "Waiting for MD", "Sent Back"):
			return
		if not (self.company and self.designation):
			return
		seat = plan_position(
			self.company,
			self.department,
			self.designation,
			exclude=None if self.is_new() else self.name,
			replaces=self.replaces if self.request_type == "Replacement" else None,
		)
		self.staffing_plan = seat.plan
		self.in_plan = int(
			bool(seat.plan) and seat.working + seat.asked + cint(self.no_of_positions) <= seat.planned
		)
		self.plan_note = plan_note(seat, cint(self.no_of_positions), self.designation)

	def set_time_to_fill(self):
		if self.status == "Filled" and self.completed_on:
			self.time_to_fill = time_diff_in_seconds(self.completed_on, self.posting_date)

	@frappe.whitelist()
	def check_duplicate_job_requisition(self):
		return frappe.db.exists(
			"Job Requisition",
			{
				"designation": self.designation,
				"department": self.department,
				"requested_by": self.requested_by,
				"status": ("not in", ["Cancelled", "Filled", "Rejected"]),
				"name": ("!=", self.name),
			},
		)

	@frappe.whitelist(methods=["POST"])
	def associate_job_opening(self, job_opening: str) -> None:
		"""An opening made before openings came from requisitions, taken over by this one."""
		self.check_permission("write")
		frappe.has_permission("Job Opening", "write", job_opening, throw=True)
		if self.status != "Open & Approved":
			frappe.throw(_("Only an approved requisition takes a job opening."))
		if self.job_opening:
			frappe.throw(_("This requisition has the job opening {0} already.").format(self.job_opening))
		opening = frappe.db.get_value(
			"Job Opening", job_opening, ["job_requisition", "company", "designation"], as_dict=True
		)
		if opening.job_requisition and opening.job_requisition != self.name:
			frappe.throw(
				_("Job Opening {0} belongs to Job Requisition {1}.").format(
					job_opening, opening.job_requisition
				)
			)
		if (opening.company, opening.designation) != (self.company, self.designation):
			frappe.throw(_("The job opening is for another company or designation."))
		frappe.db.set_value(
			"Job Opening", job_opening, {"job_requisition": self.name, "vacancies": self.no_of_positions}
		)
		self.db_set("job_opening", job_opening)
		frappe.msgprint(
			_("Job Requisition {0} has been associated with Job Opening {1}").format(
				frappe.bold(self.name), get_link_to_form("Job Opening", job_opening)
			),
			title=_("Job Opening Associated"),
		)


# --------------------------------------------------------------------------- #
# The approval
# --------------------------------------------------------------------------- #
@frappe.whitelist(methods=["POST"])
def decide(name: str, action: str, note: str | None = None) -> dict:
	"""Move a requisition one step: approve, send_back, reject, resubmit, hold, resume or cancel."""
	doc = frappe.get_doc("Job Requisition", name)
	doc.check_permission("read")
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	note = (note or "").strip()
	raised_it = user in _requesters(doc)

	def need(approval, label):
		if not approvers.holds(approval, user):
			frappe.throw(
				_("Only the {0} can do this at this step (role {1}).").format(label, approvers.named(approval)),
				frappe.PermissionError,
			)

	def reason():
		if not note:
			frappe.throw(_("Write the reason, so the requester knows what to do."))

	if action in ("approve", "send_back", "reject"):
		if doc.status == "Pending":
			need(approvers.HIRING_FIRST, _("HR Head"))
		elif doc.status == "Waiting for MD":
			need(approvers.HIRING_FINAL, _("MD"))
		else:
			frappe.throw(_("This requisition is not waiting for an approval."))
		if action != "approve":
			reason()
		elif _nobody_else(doc, user):
			frappe.throw(
				_("You raised this requisition and approved it as the HR Head, so another person gives the final approval."),
				frappe.PermissionError,
			)
		elif doc.status == "Pending" and flt(doc.expected_compensation) <= 0:
			frappe.throw(
				_("Fill Expected Pay per Month first: an offer above it needs an approval of its own."),
				title=_("Expected pay missing"),
			)

	if action == "approve" and doc.status == "Pending":
		doc.status, doc.hr_approver, doc.hr_approved_on = "Waiting for MD", user, now_datetime()
		said = _("HR Head approved. It now waits for the MD.")
	elif action == "approve":
		doc.status, doc.md_approver, doc.md_approved_on = "Open & Approved", user, now_datetime()
		said = _("MD approved. The job opening is made.")
	elif action == "send_back":
		doc.status = "Sent Back"
		said = _("Sent back to the requester.")
	elif action == "reject":
		doc.status = "Rejected"
		said = _("Rejected.")
	elif action == "resubmit":
		if doc.status != "Sent Back":
			frappe.throw(_("Only a requisition that was sent back is sent again."))
		if not (raised_it or roles & HR_ROLES):
			frappe.throw(_("Only the requester or HR sends it again."), frappe.PermissionError)
		doc.status, doc.hr_approver, doc.hr_approved_on = "Pending", None, None
		said = _("Sent again for approval.")
	elif action in ("hold", "resume"):
		need(approvers.HIRING_FIRST, _("HR Head"))
		if (action, doc.status) not in (("hold", "Open & Approved"), ("resume", "On Hold")):
			frappe.throw(_("Only an approved requisition is put on hold, and only one on hold is resumed."))
		if action == "hold":
			reason()
		doc.status = "On Hold" if action == "hold" else "Open & Approved"
		said = _("Put on hold.") if action == "hold" else _("Resumed.")
	elif action == "cancel":
		if doc.status in ("Filled", "Rejected", "Cancelled"):
			frappe.throw(_("This requisition is already closed."))
		approved = doc.status in ("Open & Approved", "On Hold")
		if not (approvers.holds(approvers.HIRING_FIRST, user) or (not approved and (raised_it or roles & HR_ROLES))):
			frappe.throw(
				_("Only the HR Head cancels an approved requisition.")
				if approved
				else _("Only the requester or HR cancels it."),
				frappe.PermissionError,
			)
		reason()
		_check_no_offers_out(doc)
		doc.status = "Cancelled"
		said = _("Cancelled.")
	else:
		frappe.throw(_("Unknown action {0}.").format(action))

	if note:
		doc.decision_note = note
	doc.flags.status_set_by_flow = True
	doc.flags.ignore_permissions = True
	if doc.status == "Open & Approved" and not doc.job_opening:
		doc.job_opening = _open_job(doc)
	doc.save()
	if action == "cancel":
		_close_opening(doc)
	doc.add_comment("Info", said + (f" {_('Note')}: {frappe.utils.escape_html(note)}" if note else ""))
	_tell_next(doc, said)
	return {"status": doc.status, "job_opening": doc.job_opening}


def _nobody_else(doc, user) -> bool:
	"""The final approval by the person who raised the requisition and gave the first one too:
	then nobody else has looked at it."""
	return doc.status == "Waiting for MD" and doc.hr_approver == user and user in _requesters(doc)


def _check_no_offers_out(doc):
	"""A candidate who holds an offer keeps it: HR ends the offer first."""
	from indian_hrms_compliance.hr.offer_flow import offers_holding

	offers = offers_holding(doc.name)
	if offers:
		frappe.throw(
			_(
				"Offers of this requisition are out or accepted: {0}. Cancel them, or mark them "
				"Did Not Join, first."
			).format(", ".join(get_link_to_form("Job Offer", o) for o in offers)),
			title=_("Offers are out"),
		)


def allowed_actions(doc, user=None) -> list[str]:
	"""What the user may do with the requisition now: the buttons on the form, by the rules of `decide`."""
	if doc.is_new():
		return []
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	raised_it = user in _requesters(doc)
	actions = []
	first = approvers.holds(approvers.HIRING_FIRST, user)
	final = doc.status == "Waiting for MD" and approvers.holds(approvers.HIRING_FINAL, user)
	if final or (doc.status == "Pending" and first):
		if not _nobody_else(doc, user):
			actions.append("approve")
		actions += ["send_back", "reject"]
	if doc.status == "Sent Back" and (raised_it or roles & HR_ROLES):
		actions.append("resubmit")
	if first and doc.status == "Open & Approved":
		actions.append("hold")
	if first and doc.status == "On Hold":
		actions.append("resume")
	if doc.status in ("Open & Approved", "On Hold"):
		if first:
			actions.append("cancel")
	elif doc.status not in ("Filled", "Rejected", "Cancelled") and (
		first or raised_it or roles & HR_ROLES
	):
		actions.append("cancel")
	return actions


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def team_query(doctype, txt, searchfield, start, page_len, filters):
	"""Active employees a requisition can name: the Hiring Manager's own part of the chart, or
	everyone in the company for HR."""
	from indian_hrms_compliance.api import _hr_company_scope

	company = (filters or {}).get("company")
	conditions = {"status": "Active"}
	mine = _hr_company_scope(frappe.session.user)
	if mine is not None:
		conditions["company"] = ("in", [c for c in mine if not company or c == company] or [""])
	elif company:
		conditions["company"] = company
	if _scoped(frappe.session.user):
		conditions["name"] = ("in", sorted(team_of(own_employees(frappe.session.user))) or [""])
	return frappe.get_all(
		"Employee",
		filters=conditions,
		or_filters={"name": ("like", f"%{txt}%"), "employee_name": ("like", f"%{txt}%")} if txt else None,
		fields=["name", "employee_name", "designation"],
		order_by="employee_name",
		start=start,
		page_length=page_len,
		as_list=True,
	)


def _open_job(doc) -> str:
	# the MD's approval opens the job, whether or not the MD may make openings by hand
	opening = _map_opening(doc.name, ignore_permissions=True)
	opening.company = doc.company
	opening.vacancies = doc.no_of_positions
	opening.staffing_plan = doc.staffing_plan if doc.in_plan else None
	opening.posted_on = now_datetime()
	opening.publish = 0
	opening.route = (
		f"jobs/{frappe.scrub(doc.company)}/{frappe.scrub(doc.designation)}-{frappe.scrub(doc.name)}"
	).replace("_", "-")
	opening.flags.approved_requisition = True
	opening.flags.ignore_permissions = True
	opening.flags.ignore_mandatory = True
	opening.insert()
	return opening.name


def _close_opening(doc):
	if doc.job_opening and frappe.db.get_value("Job Opening", doc.job_opening, "status") == "Open":
		opening = frappe.get_doc("Job Opening", doc.job_opening)
		opening.status = "Closed"
		opening.flags.ignore_permissions = True
		opening.flags.ignore_mandatory = True
		opening.save()


def _reopen_opening(doc):
	"""The requisition hires again: so does its opening, which its last joiner closed."""
	if doc.job_opening and frappe.db.get_value("Job Opening", doc.job_opening, "status") == "Closed":
		opening = frappe.get_doc("Job Opening", doc.job_opening)
		opening.status = "Open"
		if opening.closes_on and getdate(opening.closes_on) < getdate():
			opening.closes_on = None
		opening.flags.ignore_permissions = True
		opening.flags.ignore_mandatory = True
		opening.save()


def _tell_next(doc, said):
	"""A bell (and an email, by the user's settings) for whoever acts next."""
	if doc.status == "Pending":
		users = set(approvers.holders(approvers.HIRING_FIRST))
	elif doc.status == "Waiting for MD":
		users = set(approvers.holders(approvers.HIRING_FINAL))
	else:
		users = _requesters(doc)
		if doc.status == "Open & Approved":
			users |= set(users_with_role("HR User")) | set(approvers.holders(approvers.HIRING_FIRST))
	users = sorted(u for u in users if u not in ("Administrator", "Guest", frappe.session.user))
	if not users:
		return
	from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

	enqueue_create_notification(
		users,
		{
			"type": "Alert",
			"document_type": doc.doctype,
			"document_name": doc.name,
			"subject": _("Job requisition {0} ({1}, {2}): {3}").format(
				doc.name, doc.designation, doc.reports_to_name or doc.department or doc.company, said
			),
			"from_user": frappe.session.user,
		},
	)


# --------------------------------------------------------------------------- #
# The staffing plan
# --------------------------------------------------------------------------- #
def plan_position(company, department, designation, exclude=None, replaces=None):
	"""Planned, working and already asked for, for one designation.

	A plan written for the department wins over a plan for the whole company. A replacement
	does not add a seat while the person it replaces still counts as working.
	"""
	rows = frappe.db.sql(
		"""select sp.name, sp.department, spd.number_of_positions
		from `tabStaffing Plan Detail` spd join `tabStaffing Plan` sp on spd.parent = sp.name
		where sp.docstatus = 1 and sp.company = %s and spd.designation = %s
		and sp.from_date <= %s and sp.to_date >= %s
		order by sp.from_date desc""",
		(company, designation, today(), today()),
		as_dict=True,
	)
	row = next((r for r in rows if department and r.department == department), None) or next(
		(r for r in rows if not r.department), None
	)
	seat = frappe._dict(plan=None, department=None, planned=0, working=0, asked=0)
	if not row:
		return seat
	seat.plan, seat.department, seat.planned = row.name, row.department, cint(row.number_of_positions)

	where = {"company": company, "designation": designation}
	if row.department:
		where["department"] = row.department
	seat.working = frappe.db.count("Employee", {**where, "status": "Active"})
	if replaces and frappe.db.exists("Employee", {**where, "name": replaces, "status": "Active"}):
		seat.working -= 1

	others = frappe.get_all(
		"Job Requisition",
		filters={**where, "status": ("in", OPEN), "name": ("!=", exclude or "")},
		fields=["name", "no_of_positions"],
	)
	seat.asked = sum(max(cint(r.no_of_positions) - joined(r.name), 0) for r in others)
	return seat


def plan_note(seat, asking, designation) -> str:
	if not seat.plan:
		return _("No staffing plan in force for {0}: outside the plan.").format(designation)
	free = seat.planned - seat.working - seat.asked
	where = _("for {0}").format(seat.department) if seat.department else _("for the company")
	text = _("Plan {0} {1}: {2} planned, {3} working, {4} asked for in other requisitions.").format(
		seat.plan, where, seat.planned, seat.working, seat.asked
	)
	if asking <= free:
		return text + " " + _("This request fits: inside the plan.")
	return (
		text
		+ " "
		+ _("This request needs {0} more than the plan allows: outside the plan.").format(
			asking - max(free, 0)
		)
	)


def joined(requisition: str) -> int:
	"""People who joined through the requisition: by their applicant's job opening, or by
	the offer they accepted (counted once)."""
	from indian_hrms_compliance.hr.offer_flow import joined_through

	return len(joined_through(requisition))


def _requisition_of(employee) -> str | None:
	"""The requisition the person joined through: set on them, their offer's, or their
	applicant's opening's."""
	requisition = employee.get("job_requisition")
	if not requisition and employee.get("job_offer"):
		requisition = frappe.db.get_value("Job Offer", employee.job_offer, "job_requisition")
	if not requisition and employee.get("job_applicant"):
		opening = frappe.db.get_value("Job Applicant", employee.job_applicant, "job_title")
		requisition = opening and frappe.db.get_value("Job Opening", opening, "job_requisition")
	return requisition if requisition and frappe.db.exists("Job Requisition", requisition) else None


def on_employee_deleted(doc, method=None):
	"""Employee after_delete (one made by mistake): the position is free again."""
	requisition = _requisition_of(doc)
	if not requisition:
		return
	req = frappe.get_doc("Job Requisition", requisition)
	if req.status != "Filled" or joined(req.name) >= cint(req.no_of_positions):
		return
	req.status = "Open & Approved"
	req.completed_on = req.time_to_fill = None
	req.flags.status_set_by_flow = True
	req.flags.ignore_permissions = True
	req.save()
	_reopen_opening(req)
	req.add_comment(
		"Info", _("Open again: the employee {0} was deleted.").format(doc.employee_name or doc.name)
	)


def on_employee_joined(doc, method=None):
	"""Employee after_insert: fill the requisition when its last person joins."""
	requisition = _requisition_of(doc)
	if not requisition:
		return
	req = frappe.get_doc("Job Requisition", requisition)
	if req.status != "Open & Approved" or joined(req.name) < cint(req.no_of_positions):
		return
	req.status = "Filled"
	req.completed_on = getdate()
	req.flags.status_set_by_flow = True
	req.flags.ignore_permissions = True
	req.save()
	req.add_comment("Info", _("Filled: {0} joined.").format(doc.employee_name or doc.name))
	if req.job_opening and frappe.db.get_value("Job Opening", req.job_opening, "status") == "Open":
		opening = frappe.get_doc("Job Opening", req.job_opening)
		opening.status = "Closed"
		opening.flags.ignore_permissions = True
		opening.flags.ignore_mandatory = True
		opening.save()


# --------------------------------------------------------------------------- #
# Who is who
# --------------------------------------------------------------------------- #
def is_hr(user=None) -> bool:
	user = user or frappe.session.user
	return user == "Administrator" or bool(HR_ROLES & set(frappe.get_roles(user)))


def own_employees(user) -> list[str]:
	return frappe.get_all("Employee", filters={"user_id": user, "status": "Active"}, pluck="name")


def _own_employee(user, company=None) -> str | None:
	rows = frappe.get_all(
		"Employee", filters={"user_id": user, "status": "Active"}, fields=["name", "company"]
	)
	return next((r.name for r in rows if r.company == company), None) or (rows[0].name if rows else None)


def under(employee: str, managers: list[str]) -> bool:
	"""Is the employee one of the managers, or somewhere below one of them?"""
	if not employee or not managers:
		return False
	managers, seen, current = set(managers), set(), employee
	while current and current not in seen and len(seen) < 100:
		if current in managers:
			return True
		seen.add(current)
		current = frappe.db.get_value("Employee", current, "reports_to")
	return False


def team_of(managers: list[str]) -> set[str]:
	"""The managers and everyone below them, by the reports-to lines."""
	children = {}
	for row in frappe.get_all(
		"Employee", filters={"reports_to": ("is", "set")}, fields=["name", "reports_to"]
	):
		children.setdefault(row.reports_to, []).append(row.name)
	team, todo = set(), list(managers)
	while todo:
		current = todo.pop()
		if current in team:
			continue
		team.add(current)
		todo.extend(children.get(current, []))
	return team


def users_with_role(role) -> list[str]:
	users = frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent")
	if not users:
		return []
	return frappe.get_all("User", filters={"name": ("in", users), "enabled": 1}, pluck="name")


def _requesters(doc) -> set[str]:
	user = frappe.db.get_value("Employee", doc.requested_by, "user_id") if doc.requested_by else None
	return {u for u in (doc.owner, user) if u}


def _same(one, other) -> bool:
	if isinstance(one, int | float) or isinstance(other, int | float):
		return flt(one) == flt(other)
	return str(one or "") == str(other or "")


def _is_active(employee) -> bool:
	return bool(employee) and frappe.db.get_value("Employee", employee, "status") == "Active"


def _has_text(html) -> bool:
	from frappe.utils import strip_html

	return bool(strip_html(html or "").strip())


def _scoped(user) -> bool:
	"""A Hiring Manager without HR or MD rights: sees their part of the chart only."""
	roles = set(frappe.get_roles(user))
	if user == "Administrator" or HIRING_MANAGER not in roles or roles & HR_ROLES:
		return False
	return not (approvers.holds(approvers.HIRING_FIRST, user) or approvers.holds(approvers.HIRING_FINAL, user))


def get_permission_query_conditions(user=None):
	user = user or frappe.session.user
	if not _scoped(user):
		return ""
	team = team_of(own_employees(user))
	if not team:
		return "1=0"
	names = ", ".join(frappe.db.escape(n) for n in sorted(team))
	return f"(`tabJob Requisition`.reports_to in ({names}) or `tabJob Requisition`.requested_by in ({names}))"


def has_permission(doc, ptype=None, user=None, debug=False):
	user = user or frappe.session.user
	if not _scoped(user) or not doc.get("creation"):
		return True
	mine = own_employees(user)
	return bool(under(doc.get("reports_to"), mine) or doc.get("requested_by") in mine)


def _own_requisitions(user) -> list[str]:
	team = sorted(team_of(own_employees(user)))
	if not team:
		return []
	return frappe.get_all(
		"Job Requisition",
		or_filters={"reports_to": ("in", team), "requested_by": ("in", team)},
		pluck="name",
	)


def _own_openings(user) -> list[str]:
	requisitions = _own_requisitions(user)
	if not requisitions:
		return []
	return frappe.get_all("Job Opening", filters={"job_requisition": ("in", requisitions)}, pluck="name")


def _in(column, names):
	if not names:
		return "1=0"
	return f"{column} in ({', '.join(frappe.db.escape(n) for n in names)})"


def opening_query_conditions(user=None):
	"""A Hiring Manager reads the openings of their own requisitions only."""
	user = user or frappe.session.user
	return _in("`tabJob Opening`.job_requisition", _own_requisitions(user)) if _scoped(user) else ""


def opening_has_permission(doc, ptype=None, user=None, debug=False):
	user = user or frappe.session.user
	return not _scoped(user) or doc.get("job_requisition") in _own_requisitions(user)


def applicant_query_conditions(user=None):
	"""A Hiring Manager reads the applicants of their own requisitions only."""
	user = user or frappe.session.user
	return _in("`tabJob Applicant`.job_title", _own_openings(user)) if _scoped(user) else ""


def applicant_has_permission(doc, ptype=None, user=None, debug=False):
	user = user or frappe.session.user
	return not _scoped(user) or doc.get("job_title") in _own_openings(user)


# --------------------------------------------------------------------------- #
# Kept from Frappe HR
# --------------------------------------------------------------------------- #
@frappe.whitelist()
def make_job_opening(source_name: str, target_doc: str | Document | None = None) -> Document:
	return _map_opening(source_name, target_doc)


def _map_opening(source_name, target_doc=None, ignore_permissions=False) -> Document:
	def set_missing_values(source, target):
		target.job_title = source.designation
		target.status = "Open"
		target.currency = frappe.db.get_value("Company", source.company, "default_currency")
		target.lower_range = source.expected_compensation
		target.description = source.description
		target.location = source.branch

	return get_mapped_doc(
		"Job Requisition",
		source_name,
		{
			"Job Requisition": {
				"doctype": "Job Opening",
			},
			"field_map": {
				"designation": "designation",
				"name": "job_requisition",
				"department": "department",
				"no_of_positions": "vacancies",
			},
		},
		target_doc,
		set_missing_values,
		ignore_permissions=ignore_permissions,
	)


@frappe.whitelist()
def get_avg_time_to_fill(
	company: str | None = None, department: str | None = None, designation: str | None = None
):
	filters = {"status": "Filled"}
	if company:
		filters["company"] = company
	if department:
		filters["department"] = department
	if designation:
		filters["designation"] = designation

	avg_time_to_fill = frappe.db.get_list(
		"Job Requisition",
		filters=filters,
		fields=[agg("AVG", "time_to_fill", "average_time")],
	)[0].average_time

	return format_duration(avg_time_to_fill) if avg_time_to_fill else 0
