# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A licence, registration, policy or agreement of a company: its number, its copy, until when
it is valid, and who looks after it (hr/compliance_owner.py).

Before it expires, a Compliance Filing with the expiry as due date is opened, so that a
renewal is reminded, escalated and scored like a return. Renewed puts the new number, dates
and copy on the document, keeps the old ones below, and closes that filing.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, cstr, date_diff, formatdate, getdate, today

from indian_hrms_compliance.hr import approvers, compliance_owner

DOCTYPE = compliance_owner.DOCUMENT
FILING = compliance_owner.FILING
VALID, DUE, EXPIRED, CLOSED = "Valid", "Renewal Due", "Expired", "Closed"
# kept on a renewal, and what they were before goes to the table below
RENEWED_FIELDS = ("document_number", "valid_from", "valid_till", "file")


class CompanyDocument(Document):
	def onload(self):
		if self.status != CLOSED:
			self.set_onload("may_renew", compliance_owner.may_act(self))
			self.set_onload("may_close", _may_close(self))

	def before_insert(self):
		self.status = None
		self.closed_on = self.closed_reason = None
		self.set("renewals", [])

	def validate(self):
		self._fill_in()
		self._check_dates()
		if not self.is_new() and not self.flags.by_the_program:
			self._guard()
		if self.status != CLOSED:
			compliance_owner.set_owner(self)
			self.status = status_of(self)

	def _fill_in(self):
		kind = frappe.db.get_value(
			"Compliance Type", self.document_type, ["kind", "renew_before_days"], as_dict=True
		)
		if not kind or kind.kind != "Document":
			frappe.throw(_("{0} is not a kind of document.").format(frappe.bold(self.document_type)))
		self.title = " ".join(cstr(self.title).split()) or self.document_type
		if self.is_new() and not cint(self.renew_before_days):
			self.renew_before_days = kind.renew_before_days

	def _check_dates(self):
		if cint(self.renew_before_days) < 0:
			frappe.throw(_("The days before the expiry cannot be negative."))
		if self.no_expiry:
			self.valid_till = None
			self.renew_before_days = 0
		elif not self.valid_till:
			frappe.throw(_("Enter until when it is valid, or tick No Expiry."))
		if self.valid_till and self.valid_from and getdate(self.valid_till) < getdate(self.valid_from):
			frappe.throw(_("It cannot expire before it starts."))
		if cstr(self.file).startswith("/files/"):
			frappe.throw(_("Upload the copy as a private file: anybody can open a public one."))

	def _guard(self):
		"""Renewals and closing go through their buttons, so that nothing is lost."""
		before = self.get_doc_before_save()
		if before.status == CLOSED:
			frappe.throw(_("{0} is closed.").format(self.title), title=_("Closed"))
		for field in ("closed_on", "closed_reason", "status"):
			self.set(field, before.get(field))
		if _versions(self) != _versions(before):
			frappe.throw(_("The earlier versions are kept as they were."))
		if self.company != before.company or self.document_type != before.document_type:
			frappe.throw(_("The company and the kind of a document do not change. Make a new one."))
		if cstr(self.valid_till) != cstr(before.valid_till) and open_renewal(self.name):
			frappe.throw(
				_("Its renewal is open. Use the Renewed button, so that the old version is kept."),
				title=_("Renewal Is Open"),
			)

	def on_trash(self):
		frappe.throw(
			_("A company document is not deleted. Close it when it is no longer needed."),
			title=_("Close It Instead"),
		)


def _versions(doc) -> list:
	return [
		(row.name, *(cstr(row.get(field)) for field in (*RENEWED_FIELDS, "renewed_on", "renewed_by")))
		for row in doc.renewals
	]


def status_of(doc) -> str:
	if not doc.valid_till:
		return VALID
	left = date_diff(doc.valid_till, today())
	if left < 0:
		return EXPIRED
	return DUE if left <= cint(doc.renew_before_days) else VALID


def open_renewal(name) -> str | None:
	return frappe.db.get_value(
		FILING,
		{
			"linked_filing_doctype": DOCTYPE,
			"linked_filing_name": name,
			"filing_status": ("in", compliance_owner.OPEN_FILING),
		},
	)


# ------------------------------------------------------------------------ the buttons


@frappe.whitelist(methods=["POST"])
def renew(
	name: str,
	file: str,
	document_number: str | None = None,
	valid_from: str | None = None,
	valid_till: str | None = None,
	no_expiry: int = 0,
) -> dict:
	"""The new version is here: its number, dates and copy."""
	doc = frappe.get_doc(DOCTYPE, name)
	compliance_owner.check_may_act(doc)
	if doc.status == CLOSED:
		frappe.throw(_("{0} is closed.").format(doc.title))
	if not file:
		frappe.throw(_("Attach the copy of the new version."))
	compliance_owner.take_file(doc, "file", file)
	if not cint(no_expiry):
		if not valid_till:
			frappe.throw(_("Enter until when the new version is valid."))
		if doc.valid_till and getdate(valid_till) <= getdate(doc.valid_till):
			frappe.throw(
				_("The new version has to be valid beyond {0}.").format(formatdate(doc.valid_till))
			)
	filing = open_renewal(name)
	doc.append(
		"renewals",
		{
			**{field: doc.get(field) for field in RENEWED_FIELDS},
			"renewed_on": today(),
			"renewed_by": frappe.session.user,
		},
	)
	lead = doc.renew_before_days or frappe.db.get_value(
		"Compliance Type", doc.document_type, "renew_before_days"
	)
	doc.update(
		{
			"document_number": document_number or doc.document_number,
			"valid_from": valid_from,
			"valid_till": None if cint(no_expiry) else valid_till,
			"no_expiry": cint(no_expiry),
			"renew_before_days": lead,
			"file": file,
		}
	)
	doc.flags.by_the_program = True
	doc.save(ignore_permissions=True)
	if filing:
		from indian_hrms_compliance.hr.doctype.compliance_filing.compliance_filing import file_it

		file_it(
			frappe.get_doc(FILING, filing), number=doc.document_number or _("Renewed"), proof=file, filed_on=today()
		)
	return {"name": name, "status": doc.status}


def _may_close(doc) -> bool:
	return compliance_owner.may_change(doc) and approvers.holds(approvers.WORK)


@frappe.whitelist(methods=["POST"])
def close(name: str, reason: str) -> dict:
	"""Not needed any more: sold, given up, replaced by another kind."""
	doc = frappe.get_doc(DOCTYPE, name)
	doc.check_permission("write")
	if not _may_close(doc):
		frappe.throw(
			_("Only the role {0} closes a company document.").format(approvers.named(approvers.WORK)),
			frappe.PermissionError,
		)
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Write why it is no longer needed."))
	if doc.status == CLOSED:
		frappe.throw(_("{0} is closed.").format(doc.title))
	doc.update({"status": CLOSED, "closed_on": today(), "closed_reason": reason})
	doc.flags.by_the_program = True
	doc.save(ignore_permissions=True)
	filing = open_renewal(name)
	if filing:
		row = frappe.get_doc(FILING, filing)
		row.filing_status = "Waived"
		row.notes = "\n".join(filter(None, [row.notes, _("Document closed: {0}").format(reason)]))
		row.save(ignore_permissions=True)
	return {"name": name, "status": doc.status}


# ------------------------------------------------------------------------ every night


def follow_expiry() -> int:
	"""Daily, before the reminders: the status by today's date, and a filing for every document
	whose renewal should have started. Returns how many filings were opened."""
	opened = 0
	for row in frappe.get_all(
		DOCTYPE,
		filters={"status": ("!=", CLOSED), "valid_till": ("is", "set")},
		fields=["name", "status", "valid_till", "renew_before_days"],
	):
		status = status_of(row)
		if status != row.status:
			frappe.db.set_value(DOCTYPE, row.name, "status", status, update_modified=False)
		if status == VALID:
			continue
		frappe.db.savepoint("open_renewal")
		try:
			opened += _open_filing(frappe.get_doc(DOCTYPE, row.name))
		except Exception:
			frappe.db.rollback(save_point="open_renewal")
			frappe.log_error(title=f"Renewal of {row.name} could not be opened")
	return opened


def _open_filing(doc) -> int:
	"""One for each expiry date, whatever became of it."""
	if frappe.db.exists(
		FILING,
		{"linked_filing_doctype": DOCTYPE, "linked_filing_name": doc.name, "due_date": doc.valid_till},
	):
		return 0
	frappe.get_doc(
		{
			"doctype": FILING,
			"company": doc.company,
			"return_type": doc.document_type,
			"period_label": f"till {getdate(doc.valid_till)} {doc.name}",
			"period_start": add_days(doc.valid_till, -cint(doc.renew_before_days)),
			"period_end": doc.valid_till,
			"due_date": doc.valid_till,
			"filing_status": "Pending",
			"linked_filing_doctype": DOCTYPE,
			"linked_filing_name": doc.name,
			"responsible_person": doc.responsible_person if doc.named_by_hand else None,
			"notes": _("Renewal of {0}.").format(doc.title),
		}
	).insert(ignore_permissions=True)
	return 1
