# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Salary Structure, Salary Structure Assignment and KRA Assignment: one person prepares,
another approves.

  Document                       Approved by (HR Settings > Approvals)   Stands in
  Salary Structure               Salary Structures: the HR Head          the MD
  Salary Structure Assignment    Salary of an Employee: the MD           the HR Head
  KRA Assignment                 Work and Targets: the HR Head           the MD

Submitting is the approval, however it is done: Approve on the form or the list, the app's
inbox, the Submit button, an import or the API. The draft is sent for approval first, and a
change made after that takes it back. Nobody approves what they prepared or sent; only the
MD does, who has nobody above. Nobody approves their own salary, the MD included. Where
these rules leave none of the usual approvers, the other column approves.

Once approved, only an approver cancels it or changes what is still open on it. Cost centres
and the letter head are no pay, so HR changes those.

A KRA Assignment says who does which KRA with which target. That is no pay, but it decides
what somebody is scored on, so the same two people stand behind it.

A joiner's first assignment is approved already when it is what the accepted offer says: the
MD approved that pay on the requisition, or on the offer when it was above the band.
"""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.core.doctype.version.version import get_diff
from frappe.utils import cstr, flt, fmt_money, formatdate, get_fullname, getdate, now_datetime, strip_html

from indian_hrms_compliance.hr import approvers, work
from indian_hrms_compliance.payroll.utils import sanitize_expression

STRUCTURE = "Salary Structure"
ASSIGNMENT = "Salary Structure Assignment"
WORK = work.ASSIGNMENT
# (who approves, who stands in when the rules leave nobody there)
APPROVALS = {
	STRUCTURE: (approvers.SALARY_STRUCTURE, approvers.SALARY_ASSIGNMENT),
	ASSIGNMENT: (approvers.SALARY_ASSIGNMENT, approvers.SALARY_STRUCTURE),
	WORK: (approvers.WORK, approvers.HIRING_FINAL),
}

DRAFT, WAITING, APPROVED, REJECTED = "Draft", "Pending Approval", "Approved", "Rejected"
FIELDS = ("approval_status", "sent_by", "approved_by", "approved_on", "approval_note")

# worked out or fetched on every save, so a difference there is nobody's change
WORKED_OUT = {
	STRUCTURE: {"total_earning", "total_deduction", "net_pay"},
	ASSIGNMENT: {
		"employee_name",
		"department",
		"designation",
		"grade",
		"annual_gross_earning",
		"ctc",
	},
	WORK: {"employee_name", "department", "designation", "company", "total_weight", "needs_acceptance"},
}
# open to HR after the approval: no pay
NO_PAY = {STRUCTURE: {"letter_head"}, ASSIGNMENT: {"payroll_cost_centers"}, WORK: set()}
# this year's pay and tax from outside the system: the HR Head corrects them as well
OPENING_FIGURES = {"taxable_earnings_till_date", "tax_deducted_till_date"}

FLAG = "salary_approved_elsewhere"
MOST_AT_ONCE = 50


@contextmanager
def approved_elsewhere():
	"""Let the salary documents made inside this block through: a repair run from the bench."""
	previous = frappe.flags.get(FLAG)
	frappe.flags[FLAG] = True
	try:
		yield
	finally:
		frappe.flags[FLAG] = previous


def _watching() -> bool:
	"""Not while the site installs or migrates. In the test suites (this app's and ERPNext's,
	which submit their fixtures as Administrator) only when a test asks for it."""
	flags = frappe.flags
	if flags.get(FLAG) or flags.in_install or flags.in_migrate or flags.in_patch or flags.in_setup_wizard:
		return False
	return not flags.in_test or bool(flags.get("check_salary_approval"))


# ---------------------------------------------------------------------------- who approves


def approves_alone(user) -> bool:
	"""The MD, who has nobody above to approve what they prepare."""
	return approvers.was_given(approvers.HIRING_FINAL, user)


def _is_own(doc, user) -> bool:
	return bool(
		doc.get("employee") and user == frappe.db.get_value("Employee", doc.get("employee"), "user_id")
	)


def _barred(doc, user, preparing=True) -> str | None:
	"""What keeps an approver from deciding this one."""
	if _is_own(doc, user):
		if doc.get("doctype") == WORK:
			return _("This is your own work, so someone else approves it.")
		return _("This is your own salary, so someone else approves it.")
	if preparing and user in (doc.get("owner"), doc.get("sent_by")) and not approves_alone(user):
		return _("You prepared this or sent it for approval, so someone else approves it.")
	return None


def deciders(doc, preparing=True) -> list:
	"""Who may approve it: the usual approvers, or, when the rules bar every one of them, those
	who stand in. Empty when nobody was given the role: then a role is missing, and nobody
	else takes its place."""
	usual, stand_in = (approvers.holders(approval) for approval in APPROVALS[doc.get("doctype")])
	free = [user for user in usual if not _barred(doc, user, preparing)]
	if free or not usual:
		return free
	return [user for user in stand_in if not _barred(doc, user, preparing)]


def why_not(doc, user=None, preparing=True) -> str | None:
	"""Why this user may not approve it; None when they may. ``doc`` as the database has it: a
	form can say anything about who prepared it. Administrator, whom ERPNext gives every role,
	is nobody's HR Head or MD. ``preparing``: False for what is approved already, where it no
	longer matters who prepared it."""
	user = user or frappe.session.user
	if user == frappe.session.user and (frappe.session.data or {}).get("impersonated_by"):
		return _("This is approved with one's own login, not by somebody using it for them.")
	if user in deciders(doc, preparing):
		return None
	usual = APPROVALS[doc.get("doctype")][0]
	if user in approvers.holders(usual):
		return _barred(doc, user, preparing)
	return _("Only the role {0} approves a {1}.").format(approvers.named(usual), _(doc.get("doctype")))


# ---------------------------------------------------------------------------- the documents


def _changed(before, doc) -> set:
	"""The fields somebody changed between the two."""
	diff = get_diff(before, doc)
	if not diff:
		return set()
	fields = {row[0] for kind in ("changed", "added", "removed") for row in diff.get(kind) or []}
	for table, _idx, _name, cells in diff.get("row_changed") or []:
		if any(not _same_formula(*cell) for cell in cells):
			fields.add(table)
	return fields - set(FIELDS) - {"docstatus"}


def _same_formula(field, old, new) -> bool:
	"""While it saves, a Salary Structure holds its formulas on one line; stored, as typed."""
	return field in ("condition", "formula") and sanitize_expression(old) == sanitize_expression(new)


def guard_draft(doc, method=None):
	"""validate: the approval is never typed in, and a change of a document that waits for one
	takes it back to a draft."""
	if not _watching() or doc.flags.approval_action:
		return
	before = doc.get_doc_before_save()
	if doc.is_new() or not before:
		# a copy or an amendment of an approved one starts again
		doc.update({**dict.fromkeys(FIELDS), "approval_status": DRAFT})
		return
	for field in FIELDS:
		doc.set(field, before.get(field))
	if doc.docstatus == 0 and before.approval_status == WAITING:
		if _changed(before, doc) - WORKED_OUT[doc.doctype]:
			doc.approval_status, doc.sent_by = DRAFT, None
			frappe.msgprint(
				_("Changed after it was sent, so it has to be sent for approval again."),
				indicator="orange",
				alert=True,
			)


def approve_on_submit(doc, method=None):
	"""before_submit: whoever submits it approves it, so it has to be somebody who may."""
	if not _watching():
		return
	if doc.flags.approved_with_offer:
		doc.update(doc.flags.approved_with_offer)
		return
	before = doc.get_doc_before_save()
	stored = before or frappe._dict(
		doctype=doc.doctype, employee=doc.get("employee"), owner=frappe.session.user
	)
	refused = why_not(stored)
	if refused:
		frappe.throw(refused, frappe.PermissionError, title=_("Not yours to approve"))
	if not approves_alone(frappe.session.user):
		if not before or before.approval_status != WAITING:
			frappe.throw(_("Save it and use Send for Approval first."), title=_("Not sent for approval"))
		if _changed(before, doc) - WORKED_OUT[doc.doctype]:
			frappe.throw(
				_(
					"You changed it, so it is not what was sent for approval. Reload it, or reject it "
					"with the reason."
				),
				title=_("Changed while approving"),
			)
	doc.update(
		{
			"approval_status": APPROVED,
			"approved_by": frappe.session.user,
			"approved_on": now_datetime(),
			"approval_note": None,
		}
	)


def guard_approved(doc, method=None):
	"""before_update_after_submit: what is still open on an approved document."""
	if not _watching():
		return
	before = doc.get_doc_before_save()
	for field in FIELDS:
		doc.set(field, before.get(field))
	pay = _changed(before, doc) - NO_PAY[doc.doctype]
	if not pay:
		return
	refused = why_not(before, preparing=False)
	if refused and doc.doctype == ASSIGNMENT and pay <= OPENING_FIGURES:
		user = frappe.session.user
		if user in approvers.holders(approvers.SALARY_STRUCTURE) and not _is_own(before, user):
			refused = None
	if refused:
		frappe.throw(
			_("{0} is approved, so {1} is not changed by HR. {2}").format(
				doc.name, ", ".join(sorted(_(doc.meta.get_label(field)) for field in pay)), refused
			),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)


def guard_component_sync(doc):
	"""A Salary Component writes its formula straight into the structures, past their events. An
	approved structure takes it from an approver only; one that waits goes back to a draft."""
	if not _watching():
		return
	if doc.docstatus == 0:
		if doc.approval_status == WAITING:
			doc.approval_status, doc.sent_by = DRAFT, None
		return
	refused = why_not(doc, preparing=False)
	if refused:
		frappe.throw(
			_("{0} is approved, so its formulas are not changed by HR. {1}").format(doc.name, refused),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)


def guard_cancel(doc, method=None):
	"""before_cancel: without it the earlier pay counts again, so it is a change of pay too."""
	if not _watching():
		return
	refused = why_not(doc.get_doc_before_save() or doc, preparing=False)
	if refused:
		says = (
			_("Cancelling changes who does what. {0}")
			if doc.doctype == WORK
			else _("Cancelling changes what is paid. {0}")
		)
		frappe.throw(
			says.format(refused),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)


def guard_row(doc, method=None):
	"""before_validate and on_trash of the tables on both documents, for a row written on its own
	through the API, past the document's events. Rows saved with their document do not come here."""
	before = doc.get_doc_before_save()
	parent = {doc.get("parenttype"), before and before.get("parenttype")} & set(APPROVALS)
	if parent and _watching():
		frappe.throw(_("Change this on the {0} itself.").format(_(parent.pop())), title=_("Approval needed"))


def guard_merge(doc, method=None, old=None, new=None, merge=False):
	"""before_rename: merging one structure into another moves its people to another pay."""
	if merge and _watching():
		frappe.throw(
			_("A {0} is not merged into another: people would be paid something nobody approved.").format(
				_(doc.doctype)
			),
			title=_("Not merged"),
		)


# ---------------------------------------------------------------------------- the actions


def _nobody(doctype) -> str:
	return _(
		"Nobody can approve this. Give somebody the role {0}, or choose another role in HR Settings > Approvals."
	).format(approvers.named(APPROVALS[doctype][0]))


def send(doc):
	"""The draft now waits for its approval. Tell the approvers with tell_waiting."""
	if doc.docstatus != 0 or doc.approval_status == WAITING:
		frappe.throw(_("{0} is not a draft that can be sent for approval.").format(doc.name))
	doc.update(
		{
			"approval_status": WAITING,
			"sent_by": frappe.session.user,
			"approved_by": None,
			"approved_on": None,
			"approval_note": None,
		}
	)
	if not deciders(doc):
		frappe.throw(_nobody(doc.doctype), title=_("No approver"))
	doc.flags.approval_action = True
	try:
		doc.save()
	finally:
		doc.flags.approval_action = False


def submit_or_send(doc) -> bool:
	"""For code that made a draft: submitted when the user may approve it alone, otherwise sent
	for approval. Whether it is submitted."""
	if not _watching() or (approves_alone(frappe.session.user) and not why_not(doc)):
		doc.submit()
		return True
	send(doc)
	return False


def assign_joiner(doc, job_offer: str | None) -> bool:
	"""The first assignment, made by Create Employee. Whether it is submitted."""
	approval = _pay_of_offer_approved(doc, job_offer) if _watching() else None
	if approval:
		doc.flags.approved_with_offer = approval
		doc.submit()
		return True
	if submit_or_send(doc):
		return True
	tell_waiting([doc])
	return False


def _pay_of_offer_approved(doc, job_offer) -> dict | None:
	"""The approval the accepted offer carries, when this assignment is exactly its pay."""
	offer = job_offer and frappe.db.get_value(
		"Job Offer",
		{"name": job_offer, "docstatus": 1, "status": "Accepted"},
		[
			"company",
			"salary_structure",
			"base",
			"date_of_joining",
			"band_ceiling",
			"above_band",
			"band_md_approved_by",
			"band_md_approved_on",
			"job_requisition",
		],
		as_dict=True,
	)
	if not offer or flt(offer.band_ceiling) <= 0:
		return None
	same = (
		offer.company == doc.company
		and offer.salary_structure == doc.salary_structure
		and flt(offer.base, 2) == flt(doc.base, 2)
		and not flt(doc.variable)
		and getdate(offer.date_of_joining) == getdate(doc.from_date)
	)
	if not same:
		return None
	if offer.above_band:
		by, on = offer.band_md_approved_by, offer.band_md_approved_on
	else:
		by, on = frappe.db.get_value(
			"Job Requisition", offer.job_requisition, ["md_approver", "md_approved_on"]
		) or (None, None)
	if not by:
		return None
	return {
		"approval_status": APPROVED,
		"sent_by": frappe.session.user,
		"approved_by": by,
		"approved_on": on,
		"approval_note": _("The pay approved for Job Offer {0}.").format(job_offer),
	}


def _each(doctype, names, action) -> dict:
	"""One document raises what is wrong with it. Of several, those that work are done and the
	others come back with the reason."""
	if doctype not in APPROVALS:
		frappe.throw(_("Unsupported approval document type: {0}").format(doctype))
	if isinstance(names, str):
		names = frappe.parse_json(names) if names.startswith("[") else [names]
	names = list(dict.fromkeys(names or []))
	if not names or len(names) > MOST_AT_ONCE:
		frappe.throw(_("Choose 1 to {0} documents.").format(MOST_AT_ONCE))
	done, failed = [], []
	for name in names:
		frappe.db.savepoint("salary_approval")
		try:
			doc = frappe.get_doc(doctype, name, for_update=True)
			action(doc)
			done.append(doc)
		except Exception as e:
			if len(names) == 1:
				raise
			frappe.db.rollback(save_point="salary_approval")
			frappe.clear_last_message()
			if not isinstance(e, frappe.ValidationError | frappe.PermissionError):
				frappe.log_error(title=f"Salary approval failed: {doctype} {name}")
			failed.append({"name": name, "why": strip_html(cstr(e)) or type(e).__name__})
	return {"done": done, "failed": failed}


def _answer(out) -> dict:
	return {"done": [doc.name for doc in out["done"]], "failed": out["failed"]}


@frappe.whitelist(methods=["POST"])
def send_for_approval(doctype: str, names: str | list) -> dict:
	"""HR sends drafts for approval."""

	def one(doc):
		doc.check_permission("write")
		send(doc)

	out = _each(doctype, names, one)
	tell_waiting(out["done"])
	return _answer(out)


@frappe.whitelist(methods=["POST"])
def approve(doctype: str, names: str | list, modified: str | None = None) -> dict:
	"""Approve and submit. ``modified``: that of the form the approver looks at, so that nobody
	approves something other than what they saw."""

	def one(doc):
		doc.check_permission("read")
		if modified and cstr(doc.modified) != cstr(modified):
			frappe.throw(_("{0} was changed since you opened it. Reload it.").format(doc.name))
		doc.flags.ignore_permissions = True  # the approver may have no HR role
		doc.submit()

	out = _each(doctype, names, one)
	_tell_decided(out["done"])
	return _answer(out)


@frappe.whitelist(methods=["POST"])
def reject(doctype: str, names: str | list, reason: str) -> dict:
	"""Back to HR with the reason. Written past validate: a draft that no longer passes its own
	checks can still be rejected."""
	reason = strip_html(reason or "").strip()
	if not reason:
		frappe.throw(_("A rejection reason is required."))

	def one(doc):
		doc.check_permission("read")
		check(doc)
		doc.db_set(
			{
				"approval_status": REJECTED,
				"approved_by": frappe.session.user,
				"approved_on": now_datetime(),
				"approval_note": reason,
			},
			notify=True,
		)
		# the note goes when it is sent again, the timeline stays
		doc.add_comment("Comment", _("Rejected: {0}").format(frappe.utils.escape_html(reason)))

	out = _each(doctype, names, one)
	_tell_decided(out["done"])
	return _answer(out)


@frappe.whitelist(methods=["POST"])
def cancel(doctype: str, name: str, reason: str) -> dict:
	"""An approver takes an approved one back; the MD has no HR role that could cancel it."""
	reason = strip_html(reason or "").strip()
	if not reason:
		frappe.throw(_("Say why it is cancelled."))

	def one(doc):
		doc.check_permission("read")
		doc.flags.ignore_permissions = True  # guard_cancel decides
		doc.cancel()
		doc.add_comment("Comment", _("Cancelled: {0}").format(frappe.utils.escape_html(reason)))

	return _answer(_each(doctype, name, one))


def check(doc):
	"""Raises unless the current user may approve or reject it now."""
	refused = why_not(doc)
	if refused:
		frappe.throw(refused, frappe.PermissionError, title=_("Not yours to approve"))
	if doc.docstatus != 0 or doc.approval_status != WAITING:
		frappe.throw(_("This is not waiting for an approval."))


# ---------------------------------------------------------------------------- what is shown


def say_state(doc, method=None):
	"""onload: the buttons and the line on top of the form."""
	if doc.docstatus == 2 or doc.is_new():
		return
	if doc.docstatus == 1:
		doc.set_onload("salary_approval", {"may_cancel": not why_not(doc, preparing=False)})
		return
	user = frappe.session.user
	waiting = doc.approval_status == WAITING
	may = not why_not(doc)
	who = deciders(doc if waiting else frappe._dict(doc.as_dict(), sent_by=user))
	doc.set_onload(
		"salary_approval",
		{
			"may_decide": waiting and may,
			"may_approve": may and (waiting or approves_alone(user)),
			"may_send": not waiting and bool(doc.has_permission("write")),
			"approvers": [get_fullname(u) for u in who[:3]],
			"nobody": None if who else _nobody(doc.doctype),
			"counts": _("Counts once approved by {0}.")
			if doc.doctype == WORK
			else _("Counts for pay once approved by {0}."),
			"change": {ASSIGNMENT: pay_change, WORK: work_change}.get(doc.doctype, lambda doc: None)(doc),
		},
	)


@frappe.whitelist()
def my_part(doctype: str) -> dict:
	"""What the list offers this user for the ticked rows."""
	if doctype not in APPROVALS:
		frappe.throw(_("Unsupported approval document type: {0}").format(doctype))
	return {
		"sends": bool(frappe.has_permission(doctype, "write")),
		"approves": frappe.session.user in approvers.holders(*APPROVALS[doctype]),
	}


def pay_change(doc) -> str | None:
	"""What the assignment does to the pay, for whoever approves it: the new pay on one line,
	the present one on the next."""
	if not doc.get("employee") or not doc.get("from_date"):
		return None

	def money(amount):
		return fmt_money(flt(amount), currency=doc.get("currency"))

	now = frappe.get_all(
		ASSIGNMENT,
		filters={"employee": doc.employee, "docstatus": 1, "from_date": ("<=", doc.from_date)},
		fields=["base", "salary_structure", "from_date", "ctc"],
		order_by="from_date desc",
		limit=1,
	)
	base = money(doc.base)
	if now and flt(now[0].base):
		base += f" ({(flt(doc.base) / flt(now[0].base) - 1) * 100:+.1f}%)"
	new = _("New: base {0} on {1} from {2}, CTC {3} a year.").format(
		base, doc.salary_structure, formatdate(doc.from_date), money(doc.ctc)
	)
	if not now:
		return new + "\n" + _("No earlier salary.")
	now = now[0]
	return (
		new
		+ "\n"
		+ _("Now: base {0} on {1} since {2}, CTC {3} a year.").format(
			money(now.base), now.salary_structure, formatdate(now.from_date), money(now.ctc)
		)
	)


def work_change(doc) -> str | None:
	"""The KRAs the assignment gives, on one line, and those of the present one on the next."""
	if not doc.get("employee") or not doc.get("from_date"):
		return None

	def listed(name):
		rows = frappe.get_all(
			"KRA Assignment Item",
			filters={"parent": name, "parenttype": WORK},
			fields=["kra", "weight"],
			order_by="idx",
		)
		return ", ".join(f"{row.kra} {flt(row.weight):g}%" for row in rows) or _("no KRA")

	lines = [_("New from {0}: {1}.").format(formatdate(doc.from_date), listed(doc.name))]
	now = work.in_force(doc.from_date, employees=[doc.employee]).get(doc.employee)
	lines.append(
		_("Now since {0}: {1}.").format(formatdate(now.from_date), listed(now.name))
		if now
		else _("No earlier KRA Assignment.")
	)
	own = frappe.get_all(
		"KRA Assignment Target",
		filters={"parent": doc.name, "parenttype": WORK},
		fields=["task_name", "target_value", "standard_target"],
		order_by="idx",
	)
	if own:
		lines.append(
			_("Own targets: {0}.").format(
				", ".join(
					_("{0} {1} instead of {2}").format(
						row.task_name, f"{flt(row.target_value):g}", f"{flt(row.standard_target):g}"
					)
					for row in own
				)
			)
		)
	return "\n".join(lines)


def _what_is_in(structure) -> str:
	"""The components of a structure and who sent it, for the card in the app."""
	rows = frappe.get_all(
		"Salary Detail",
		filters={"parent": structure.name, "parenttype": STRUCTURE, "statistical_component": 0},
		fields=["parentfield", "salary_component"],
		order_by="idx",
	)
	parts = []
	for table, label in (("earnings", _("Earnings")), ("deductions", _("Deductions"))):
		names = [_(row.salary_component) for row in rows if row.parentfield == table]
		if names:
			parts.append(f"{label}: {', '.join(names)}.")
	return " ".join([*parts, _("Sent by {0}.").format(get_fullname(structure.sent_by or structure.owner))])


def waiting_for(user) -> list:
	"""The app's inbox: what this user may approve."""
	if user not in approvers.holders(*{approval for both in APPROVALS.values() for approval in both}):
		return []
	assignment_fields = [
		"employee",
		"employee_name",
		"from_date",
		"base",
		"ctc",
		"currency",
		"salary_structure",
	]
	out = []
	for doctype, fields in (
		(STRUCTURE, []),
		(ASSIGNMENT, assignment_fields),
		(WORK, ["employee", "employee_name", "from_date"]),
	):
		if not frappe.db.has_column(doctype, "approval_status"):
			continue  # the code is ahead of the site's migrate
		if not frappe.has_permission(doctype, "read", user=user):
			continue
		for row in frappe.get_list(
			doctype,
			filters={"docstatus": 0, "approval_status": WAITING},
			fields=["name", "owner", "sent_by", "modified", *fields],
			order_by="modified desc",
			limit_page_length=0,
			user=user,
		):
			row.doctype = doctype
			if why_not(row, user):
				continue
			person = row.get("employee_name") or row.get("employee")
			title, subtitle = {
				STRUCTURE: lambda: (_("Salary Structure: {0}").format(row.name), _what_is_in(row)),
				ASSIGNMENT: lambda: (_("Salary: {0}").format(person), pay_change(row)),
				WORK: lambda: (_("Work: {0}").format(person), work_change(row)),
			}[doctype]()
			out.append(
				{
					"doctype": doctype,
					"name": row.name,
					"category": "Task" if doctype == WORK else "Compensation",
					"title": title,
					"subtitle": subtitle,
					"employee": row.get("employee"),
					"employee_name": row.get("employee_name"),
					"date": str(getdate(row.modified)),
					"_ts": str(row.modified),
					"action_type": "status",
				}
			)
	return out


# ---------------------------------------------------------------------------- telling people


def tell_waiting(docs):
	"""One message to each approver, however many documents were sent together."""
	per_user = {}
	for doc in docs:
		for user in deciders(doc):
			per_user.setdefault(user, []).append(doc)
	sender = get_fullname(frappe.session.user)
	for user, mine in per_user.items():
		if len(mine) == 1:
			what = f"{_(mine[0].doctype)} {_title(mine[0])}"
			tell(user, _("{0} asks for your approval: {1}").format(sender, what), mine[0])
		else:
			tell(
				user,
				_("{0} asks for your approval of {1} documents: {2}").format(
					sender, len(mine), _(mine[0].doctype)
				),
				mine[0],
			)


def tell_made(assignments):
	"""After several assignments were made at once: what happened to them."""
	waiting = [doc for doc in assignments if doc.docstatus == 0]
	if not waiting:
		frappe.msgprint(_("Structures have been assigned successfully"))
		return
	tell_waiting(waiting)
	frappe.msgprint(
		_("{0} assignments wait for approval by the role {1}. They count for pay once approved.").format(
			len(waiting), approvers.named(approvers.SALARY_ASSIGNMENT)
		),
		title=_("Sent for approval"),
		indicator="orange",
	)


def _tell_decided(docs):
	per_user = {}
	for doc in docs:
		for user in {doc.owner, doc.sent_by} - {None, ""}:
			per_user.setdefault(user, []).append(doc)
	for user, mine in per_user.items():
		first = mine[0]
		if len(mine) > 1:
			what = _("{0} documents: {1}").format(len(mine), _(first.doctype))
		else:
			what = f"{_(first.doctype)} {_title(first)}"
		if first.approval_status == APPROVED:
			subject = _("Approved: {0}").format(what)
		else:
			subject = _("Rejected: {0}. {1}").format(what, first.approval_note)
		tell(user, subject, first)


def _title(doc) -> str:
	return doc.get("employee_name") or doc.name


def tell(user, subject, doc):
	"""In the desk and in the app."""
	from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

	from indian_hrms_compliance.mixins.pwa_notifications import tell_quietly

	if user == frappe.session.user:
		return
	tell_quietly(to_user=user, message=subject, ref_type=doc.doctype, ref_name=doc.name)
	if doc.doctype == "Goal":
		return  # PWA Notification shows those on the desk itself
	enqueue_create_notification(
		[user],
		{
			"type": "Alert",
			"document_type": doc.doctype,
			"document_name": doc.name,
			"subject": frappe.utils.escape_html(subject),
			"from_user": frappe.session.user,
		},
	)
