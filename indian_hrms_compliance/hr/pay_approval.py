# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Additional Salary and Employee Advance: one person asks, another approves.

The approver holds a role of HR Settings > Approvals > Pay Grants and Advances. For
somebody who holds such a role themselves, their reporting manager approves. Nobody
approves what they raised, what they sent for approval or what is for themselves, a System
Manager included. So whoever changes a rejected request and sends it again needs another
person to approve it.

While a request waits, only the person who raised it changes what it asks for: an approver
who wants another amount rejects it with the reason. The approval fields are written by
Send for Approval, Approve and Reject, never by a save.
"""

import frappe
from frappe import _

from indian_hrms_compliance.hr import approvers

WAITING = "Pending Approval"
APPROVAL_FIELDS = (
	"approval_status",
	"approver",
	"sent_by",
	"approved_by",
	"approved_on",
	"decided_by",
	"decided_on",
)
# what the approver says yes to
ASKED_FOR = (
	"employee",
	"company",
	"currency",
	"salary_component",
	"amount",
	"grace_days",
	"payroll_date",
	"is_recurring",
	"from_date",
	"to_date",
	"grant_type",
	"advance_amount",
	"purpose",
)


def set_elsewhere(doc) -> bool:
	"""Written by an approval action, or by an install, migrate, patch or data import."""
	flags = frappe.flags
	return bool(
		doc.flags.approval_action
		or flags.in_patch
		or flags.in_install
		or flags.in_migrate
		or flags.in_import
	)


def guard_saved(doc):
	"""validate of a saved draft or submitted document: the approval is not typed in, and a
	waiting request is changed by its maker only."""
	before = doc.get_doc_before_save()
	if set_elsewhere(doc) or not before:
		return
	for field in APPROVAL_FIELDS:
		if not doc.meta.has_field(field):
			continue
		old, new = before.get(field), doc.get(field)
		if field == "approval_status":
			old, new = old or "Draft", new or "Draft"
		if str(old or "") != str(new or ""):
			frappe.throw(
				_("{0} is set by Send for Approval, Approve and Reject, not by editing.").format(
					_(doc.meta.get_label(field))
				),
				frappe.PermissionError,
				title=_("Not Permitted"),
			)
	if doc.approval_status == WAITING and frappe.session.user != doc.owner:
		changed = [
			_(doc.meta.get_label(field))
			for field in ASKED_FOR
			if doc.meta.has_field(field) and doc.has_value_changed(field)
		]
		if changed:
			frappe.throw(
				_(
					"This waits for an approval, so only {0}, who raised it, changes it ({1}). "
					"To approve something else, reject it with the reason."
				).format(frappe.bold(frappe.utils.get_fullname(doc.owner)), ", ".join(changed)),
				frappe.PermissionError,
				title=_("Waiting for approval"),
			)


def _user_of(employee) -> str | None:
	return employee and frappe.db.get_value("Employee", employee, "user_id")


def approver_for(doc) -> str | None:
	"""The one person who approves, or None for whoever holds a role of the setting."""
	person = _user_of(doc.employee)
	if not person or not approvers.holds(approvers.PAY, person):
		return None
	manager = _user_of(frappe.db.get_value("Employee", doc.employee, "reports_to"))
	usable = (
		manager
		and manager not in (doc.owner, frappe.session.user, person)
		and frappe.db.get_value("User", manager, "enabled")
	)
	return manager if usable else None


def send(doc):
	"""The request now waits for its approver. The caller saves it."""
	doc.approver = approver_for(doc)
	doc.sent_by = frappe.session.user
	doc.approval_status = WAITING


def why_not(doc, user=None) -> str | None:
	"""Why this user may not decide the request; None when they may."""
	user = user or frappe.session.user
	if user == _user_of(doc.employee):
		return _("This is for yourself, so someone else approves it.")
	if user == doc.owner:
		return _("You raised this, so someone else approves it.")
	if user == doc.get("sent_by"):
		return _("You sent this for approval, so someone else approves it.")
	if doc.get("approver"):
		return None if user == doc.approver else _("Only {0} can decide this.").format(
			frappe.utils.get_fullname(doc.approver)
		)
	if not approvers.holds(approvers.PAY, user):
		return _("Only somebody with the role {0} can decide this.").format(approvers.named(approvers.PAY))
	return None


def check(doc):
	"""Raises unless the current user may approve or reject it now."""
	reason = why_not(doc)
	if reason:
		frappe.throw(reason, frappe.PermissionError, title=_("Not Permitted"))
	# a named approver decides without a role; the others only what they may see
	if not doc.get("approver"):
		doc.check_permission("read")
	if doc.docstatus != 0 or doc.approval_status != WAITING:
		frappe.throw(_("This is not waiting for an approval."))


def may_decide(doc) -> bool:
	"""onload: the Approve and Reject buttons on the form."""
	return doc.docstatus == 0 and doc.get("approval_status") == WAITING and not why_not(doc)
