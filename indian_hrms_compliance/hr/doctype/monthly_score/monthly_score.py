# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The score of one employee for one month, fixed on the 5th of the next (hr/scores.py).

Nobody types a score. The manager writes a note; the HR Head can have the month worked out
again when something was wrong with it, and what it was before stays in the comments."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr, flt, formatdate, get_first_day, getdate, now

from indian_hrms_compliance.hr import approvers
from indian_hrms_compliance.hr.salary_approval import tell


class MonthlyScore(Document):
	def autoname(self):
		self.month = get_first_day(self.month)
		self.name = f"{self.employee}-{getdate(self.month):%Y-%m}"

	def onload(self):
		self.set_onload("may_note", may_note(self))
		self.set_onload("may_work_out", _may_work_out(self))

	def take(self, found):
		"""``found``: the employee's part of scores.month_scores."""
		self.score = found["score"]
		self.set("kras", [])
		for row in found["kras"]:
			self.append(
				"kras",
				{
					"kra": row["kra"],
					"weight": row["weight"],
					"measured": row["score"] is not None,
					"score": flt(row["score"]),
					"detail": "\n".join(
						f"{m['label']}: {m['score']:g}% ({m['detail']})" for m in row["measures"]
					),
				},
			)

	def on_trash(self):
		if frappe.session.user != "Administrator":
			frappe.throw(_("A fixed score is not deleted. Have it worked out again if it is wrong."))


# ------------------------------------------------------------------------ the buttons


def _own(user) -> list:
	return frappe.get_all("Employee", filters={"user_id": user, "status": "Active"}, pluck="name")


def _is_above(user, employee) -> bool:
	"""Whether the employee works under the user, directly or further down."""
	mine, seen = set(_own(user)), set()
	above = frappe.db.get_value("Employee", employee, "reports_to")
	while above and above not in seen:
		if above in mine:
			return True
		seen.add(above)
		above = frappe.db.get_value("Employee", above, "reports_to")
	return False


def _is_own(doc, user=None) -> bool:
	return doc.employee in _own(user or frappe.session.user)


def _looks_after(doc) -> bool:
	"""The role, in a company of the score."""
	from indian_hrms_compliance.api import _hr_company_scope

	if not approvers.holds(approvers.WORK):
		return False
	scope = _hr_company_scope(frappe.session.user)
	return scope is None or doc.company in scope


def may_note(doc) -> bool:
	return not _is_own(doc) and (_is_above(frappe.session.user, doc.employee) or _looks_after(doc))


def _may_work_out(doc) -> bool:
	return _looks_after(doc) and not _is_own(doc)


@frappe.whitelist(methods=["POST"])
def write_note(name: str, note: str) -> dict:
	"""The manager's line on the month, in place of a rating."""
	doc = frappe.get_doc("Monthly Score", name)
	if not may_note(doc):
		frappe.throw(
			_("The note is written by a manager of {0}.").format(doc.employee_name), frappe.PermissionError
		)
	note = cstr(note).strip()
	if not note:
		frappe.throw(_("Write the note first."))
	doc.update({"manager_note": note, "noted_by": frappe.session.user, "noted_on": now()})
	doc.save(ignore_permissions=True)
	user = frappe.db.get_value("Employee", doc.employee, "user_id")
	if user:
		tell(user, _("On your work in {0}: {1}").format(formatdate(doc.month, "MMMM yyyy"), note), doc)
	return {"name": name, "manager_note": note}


@frappe.whitelist(methods=["POST"])
def work_out_again(name: str, reason: str) -> dict:
	"""From the jobs and returns as they are now, with the weights of that month."""
	from indian_hrms_compliance.hr.scores import month_scores

	doc = frappe.get_doc("Monthly Score", name)
	if not _may_work_out(doc):
		frappe.throw(
			_("Only the role {0} has a score worked out again, and not their own.").format(
				approvers.named(approvers.WORK)
			),
			frappe.PermissionError,
		)
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Write what was wrong with it."))
	found = month_scores([doc.employee], doc.month).get(doc.employee)
	if not found or found["score"] is None:
		frappe.throw(_("Nothing fell due for {0} in this month.").format(doc.employee_name))
	was = flt(doc.score)
	doc.take(found)
	doc.save(ignore_permissions=True)
	doc.add_comment(
		"Info",
		_("worked out again, {0}% before and {1}% now: {2}").format(
			f"{was:g}", f"{doc.score:g}", frappe.utils.escape_html(reason)
		),
	)
	return {"name": name, "score": doc.score}


# ------------------------------------------------------------------------ who sees it


def get_permission_query_conditions(user):
	user = user or frappe.session.user
	if _is_hr(user):
		return ""
	mine = ", ".join(frappe.db.escape(name) for name in _own(user)) or "''"
	return f"""`tabMonthly Score`.employee in (
		select name from `tabEmployee` where name in ({mine}) or reports_to in ({mine}))"""


def has_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	return _is_hr(user) or _is_own(doc, user) or _is_above(user, doc.employee)


def _is_hr(user) -> bool:
	return bool({"HR Manager", "HR User", "System Manager"} & set(frappe.get_roles(user)))
