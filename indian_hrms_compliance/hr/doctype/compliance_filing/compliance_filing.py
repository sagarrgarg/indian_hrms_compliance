# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Compliance Filing — Phase 6C.

One record per (Company x Return Type x Period). This is the unified
calendar entry HR sees in the List view; the actual filing payload
(challan rows, computed wages, etc.) lives on the underlying doctype
(e.g. PF ECR Filing) which back-links to this row via
linked_filing_doctype + linked_filing_name.

This controller is intentionally thin — heavy lifting (auto-populate,
penalty computation, scheduler reminders, doc_event back-linking) lives
in overrides/compliance_calendar.py. Who looks after a row, and who sees it,
is in hr/compliance_owner.py.

The renewal of a Company Document is a row here too, so that it is reminded and
scored like a return.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr, getdate, today

from indian_hrms_compliance.hr import approvers, compliance_owner

FILING = compliance_owner.FILING
OPEN = compliance_owner.OPEN_FILING


class ComplianceFiling(Document):
	def autoname(self):
		# Sanitise period_label / state for the autoname (slashes, spaces).
		if self.period_label:
			self.period_label = self._sanitised_period_label()

	def _sanitised_period_label(self):
		val = (self.period_label or "").strip()
		# Replace anything that breaks autoname.
		for bad, good in (("/", "-"), ("\\", "-"), ("#", ""), ("&", "and")):
			val = val.replace(bad, good)
		return val

	def onload(self):
		if self.filing_status in OPEN and not is_renewal(self):
			self.set_onload("may_file", compliance_owner.may_act(self))
			self.set_onload("may_waive", compliance_owner.may_change(self))
		if self.filing_status in ("Filed", "Late Filed", "Waived", "Not Applicable"):
			self.set_onload("may_reopen", _may_reopen(self))

	def validate(self):
		self._enforce_unique_per_period()
		self._validate_dates()
		if self.filing_status in OPEN:
			compliance_owner.set_owner(self)

	def on_update(self):
		if self.filing_status not in ("Pending", "In Progress"):
			from indian_hrms_compliance.overrides.compliance_calendar import close_filing_todos

			close_filing_todos(self.name)

	def _enforce_unique_per_period(self):
		"""One Compliance Filing per (company, return_type, period_start,
		period_end, state). A supplementary row (the difference after payroll
		changed) sits beside it."""
		if not (self.company and self.return_type and self.period_start and self.period_end):
			return
		if self.get("supplementary") or is_renewal(self):
			return
		filters = {
			"company": self.company,
			"return_type": self.return_type,
			"period_start": self.period_start,
			"period_end": self.period_end,
			"name": ("!=", self.name or ""),
			"supplementary": 0,
		}
		if self.state:
			filters["state"] = self.state
		existing = frappe.db.exists("Compliance Filing", filters)
		if existing:
			frappe.throw(
				_(
					"A Compliance Filing already exists for {0} / {1} / {2}: {3}"
				).format(self.company, self.return_type, self.period_label or "this period", existing)
			)

	def _validate_dates(self):
		if self.period_start and self.period_end:
			if getdate(self.period_end) < getdate(self.period_start):
				frappe.throw(_("Period End cannot be before Period Start."))
		if self.due_date and self.period_start:
			if getdate(self.due_date) < getdate(self.period_start):
				frappe.throw(_("Due Date cannot be before Period Start."))


def is_renewal(doc) -> bool:
	return doc.get("linked_filing_doctype") == compliance_owner.DOCUMENT


@frappe.whitelist(methods=["POST"])
def mark_as_filed(
	name: str,
	acknowledgement_number: str | None = None,
	filed_on: str | None = None,
	amount_filed: float | None = None,
	proof: str | None = None,
) -> str:
	"""HR, or whoever looks after the return, says that it is filed or paid, with the
	acknowledgement: its number or a copy."""
	doc = frappe.get_doc(FILING, name)
	compliance_owner.check_may_act(doc)
	if is_renewal(doc):
		frappe.throw(_("Use the Renewed button on {0}.").format(doc.linked_filing_name))
	number = cstr(acknowledgement_number).strip()
	if not (number or proof or doc.acknowledgement_number or doc.proof):
		frappe.throw(
			_("Enter the acknowledgement or challan number, or attach the copy."), title=_("Proof Missing")
		)
	if proof:
		compliance_owner.take_file(doc, "proof", proof)
	return file_it(doc, number, proof, filed_on, amount_filed)


def file_it(doc, number=None, proof=None, filed_on=None, amount_filed=None) -> str:
	from indian_hrms_compliance.overrides.compliance_calendar import _compute_penalty

	if doc.filing_status not in OPEN:
		frappe.throw(_("{0} is {1} already.").format(doc.name, _(doc.filing_status)))
	filed_dt = getdate(filed_on or today())
	if filed_dt > getdate(today()):
		frappe.throw(_("The date it was filed cannot be in the future."))
	if filed_dt < getdate(doc.period_start):
		frappe.throw(_("It cannot be filed before its period begins."))
	doc.filed_on = filed_dt
	if number:
		doc.acknowledgement_number = number
	if proof:
		doc.proof = proof
	if amount_filed is not None:
		doc.amount_filed = amount_filed

	if doc.due_date and filed_dt > getdate(doc.due_date):
		doc.filing_status = "Late Filed"
		doc.days_late = (filed_dt - getdate(doc.due_date)).days
		amount, basis = _compute_penalty(doc)
		doc.penalty_amount = amount
		doc.penalty_basis = basis
	else:
		doc.filing_status = "Filed"
		doc.days_late = 0
		doc.penalty_amount = 0
		doc.penalty_basis = ""

	doc.save(ignore_permissions=True)
	return doc.name


@frappe.whitelist(methods=["POST"])
def waive(name: str, reason: str) -> str:
	"""HR: nothing is to be filed for this period, with the reason."""
	doc = frappe.get_doc(FILING, name)
	doc.check_permission("write")
	if is_renewal(doc):
		frappe.throw(_("Close {0} when it is no longer needed.").format(doc.linked_filing_name))
	if doc.filing_status not in OPEN:
		frappe.throw(_("{0} is {1} already.").format(doc.name, _(doc.filing_status)))
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Write why nothing is to be filed."))
	doc.filing_status = "Waived"
	doc.notes = "\n".join(filter(None, [doc.notes, f"[WAIVED] {reason}"]))
	doc.save(ignore_permissions=True)
	return doc.name


def _may_reopen(doc) -> bool:
	"""A return with a record of its own is reopened there, and a renewal has its document."""
	return (
		not doc.linked_filing_name
		and compliance_owner.may_change(doc)
		and approvers.holds(approvers.FILED_RETURNS)
	)


@frappe.whitelist(methods=["POST"])
def reopen(name: str, reason: str) -> str:
	"""Undo Mark as Filed or Waive, with the reason kept on the row."""
	doc = frappe.get_doc(FILING, name)
	doc.check_permission("write")
	if doc.filing_status in OPEN:
		frappe.throw(_("{0} is open.").format(doc.name))
	if doc.linked_filing_name:
		frappe.throw(_("Reopen {0} instead.").format(doc.linked_filing_name))
	if not _may_reopen(doc):
		frappe.throw(
			_("Only the role {0} can reopen a filed return.").format(approvers.named(approvers.FILED_RETURNS)),
			frappe.PermissionError,
		)
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Write why the return is reopened."))
	was = _(doc.filing_status)
	if doc.acknowledgement_number:
		was += f" ({frappe.utils.escape_html(doc.acknowledgement_number)})"
	doc.update(
		{
			"filing_status": "Pending",
			"filed_on": None,
			"acknowledgement_number": None,
			"proof": None,
			"days_late": 0,
			"penalty_amount": 0,
			"penalty_basis": "",
		}
	)
	doc.save(ignore_permissions=True)
	doc.add_comment("Info", _("reopened, was {0}: {1}").format(was, frappe.utils.escape_html(reason)))
	return doc.name
