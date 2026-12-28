# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Expense claims, started on either side, approved here only, booked and paid in the ERP.

One claim is one Expense Claim here. A claim of the ERP comes in as a draft and goes through the approval of
every other claim. Once it is approved the ERP books it and reports what it has paid. The ledger here is
not touched by any of this: it books a claim as ever.
"""

import base64
import binascii
import hashlib
import json

import frappe
from frappe import _
from frappe.utils import cint, cstr, escape_html, flt, getdate, strip_html
from frappe.utils.html_utils import unescape_html

from indian_hrms_compliance.erp_sync import MESSAGE, messages, people
from indian_hrms_compliance.erp_sync.connections import link_of
from indian_hrms_compliance.erp_sync.names import ACCOUNT, COST_CENTER, Names
from indian_hrms_compliance.erp_sync.salary import rupees

FLOW, DOCTYPE = "Expense Claim", "Expense Claim"
MAX_FILE = 5 * 1024 * 1024
# what a paper may be, by how the file begins
PAPERS = {"pdf": b"%PDF", "png": b"\x89PNG", "jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff"}


# from the ERP ----------------------------------------------------------------


def receive(action, data, link, key) -> dict:
	if action == "state":
		return _paid(data, link)
	if not key:
		frappe.throw(_("The claim has no id."))
	name = frappe.db.get_value(DOCTYPE, {"erp_claim_id": key, "company": link.company}, "name", for_update=True)
	if action == "new" and name:
		return _known(name, _("This claim was here already."))
	if action == "new":
		return _known(_new(data, link, key))
	if not name:
		if action == "withdraw":
			return {"message": _("There was nothing to withdraw.")}
		frappe.throw(_("The HRMS does not have this claim any more."))
	claim = frappe.get_doc(DOCTYPE, name)
	if action == "update":
		return _update(claim, data, link)
	if action == "withdraw":
		return _withdraw(claim)
	if action == "attach":
		return _attach(claim, data, link)
	frappe.throw(_("The ERP cannot {0} a claim. That is done in the HRMS.").format(action))


def _known(name, message=None) -> dict:
	return {"doctype": DOCTYPE, "document": name, "message": message}


def _new(data, link, key) -> str:
	from indian_hrms_compliance.hr.request_approvers import choices

	claim = frappe.new_doc(DOCTYPE)
	claim.employee = people.employee_here(link, data.get("employee"))
	claim.company = link.company
	claim.payable_account = frappe.get_cached_value("Company", link.company, "default_expense_claim_payable_account")
	claim.cost_center = frappe.get_cached_value("Company", link.company, "cost_center")
	claim.erp_claim, claim.erp_claim_id = cstr(data.get("claim"))[:140], key
	_fill(claim, data)
	approvers = choices(DOCTYPE, claim.employee)
	if approvers:
		claim.expense_approver = approvers[0].name
	claim.insert(ignore_permissions=True)
	claim.db_set("erp_version", _version(claim), update_modified=False)
	return claim.name


def _fill(claim, data):
	"""Only what an employee may say about a claim. Nothing the ERP sends says how it is decided."""
	try:
		claim.posting_date = getdate(data.get("posting_date"))
	except Exception:
		frappe.throw(_("The date of the claim cannot be read."))
	claim.remark = strip_html(cstr(data.get("remark")))[:500]
	claim.set("expenses", [])
	rows = data.get("lines")
	if not isinstance(rows, list) or not 0 < len(rows) <= 100:
		frappe.throw(_("A claim has between 1 and 100 lines."))
	for row in rows:
		kind, amount = cstr(row.get("expense_type")), flt(row.get("amount"), 2)
		if kind not in expense_types(claim.company):
			frappe.throw(_("The HRMS has no expense type {0} for {1}.").format(kind[:140], claim.company))
		if not 0 < amount < 10**9:
			frappe.throw(_("The amount of {0} is not valid.").format(kind))
		claim.append(
			"expenses",
			{
				"expense_type": kind,
				"expense_date": row.get("expense_date") and getdate(row["expense_date"]),
				"description": escape_html(cstr(row.get("description"))[:1000]),
				"amount": amount,
				"sanctioned_amount": amount,
				"cost_center": claim.cost_center,
			},
		)


def _version(claim) -> str:
	"""What the claim says, to tell whether somebody changed it here."""
	lines = [
		(d.expense_type, cstr(d.expense_date), cstr(d.description), flt(d.amount, 2), flt(d.sanctioned_amount, 2))
		for d in claim.expenses
	]
	said = json.dumps([lines, cstr(claim.posting_date), cstr(claim.remark)])
	return hashlib.sha256(said.encode()).hexdigest()[:40]


def _update(claim, data, link) -> dict:
	if claim.docstatus != 0 or claim.approval_status != "Draft":
		frappe.throw(_("The claim is decided already, so it cannot be changed."))
	if _version(claim) != claim.erp_version:
		frappe.throw(_("The claim was changed in the HRMS since. Change it there."))
	if people.employee_here(link, data.get("employee")) != claim.employee:
		frappe.throw(_("A claim stays with its employee."))
	_fill(claim, data)
	claim.save(ignore_permissions=True)
	claim.db_set("erp_version", _version(claim), update_modified=False)
	return _known(claim.name)


def _withdraw(claim) -> dict:
	if claim.docstatus != 0 or claim.approval_status != "Draft":
		frappe.throw(_("The claim is decided already, so it cannot be withdrawn."))
	name = claim.name
	claim.flags.withdrawn = True
	claim.delete(ignore_permissions=True)
	return {"message": _("Withdrawn. It was {0}.").format(name)}


def _attach(claim, data, link) -> dict:
	if not cint(link.claim_files):
		frappe.throw(_("The HRMS does not take papers from this ERP."))
	name = cstr(data.get("file_name"))[:140]
	try:
		content = base64.b64decode(cstr(data.get("content")), validate=True)
	except (binascii.Error, ValueError):
		frappe.throw(_("The paper {0} arrived damaged.").format(name))
	begins = PAPERS.get(name.rsplit(".", 1)[-1].lower())
	if not begins or not content.startswith(begins):
		frappe.throw(_("{0} is not a PDF or a picture.").format(name))
	if len(content) > MAX_FILE:
		frappe.throw(_("{0} is larger than 5 MB.").format(name))
	there = frappe.get_all("File", {"attached_to_doctype": DOCTYPE, "attached_to_name": claim.name}, ["file_name", "file_size"])
	if any(f.file_name == name and f.file_size == len(content) for f in there):
		return _known(claim.name, _("This paper was here already."))
	file = {"doctype": "File", "file_name": name, "attached_to_doctype": DOCTYPE, "attached_to_name": claim.name}
	frappe.get_doc({**file, "is_private": 1, "content": content}).insert(ignore_permissions=True)
	return _known(claim.name)


def _paid(data, link) -> dict:
	"""What the ERP has paid on a claim it booked."""
	from indian_hrms_compliance.hr.doctype.expense_claim.expense_claim import update_reimbursed_amount

	name = frappe.db.get_value(
		DOCTYPE,
		{"name": cstr(data.get("hrms_claim")), "company": link.company, "paid_in_erp": 1, "docstatus": 1},
		"name",
		for_update=True,
	)
	if not name:
		frappe.throw(_("The HRMS has no approved claim {0} that this ERP pays.").format(cstr(data.get("hrms_claim"))[:140]))
	claim, paid = frappe.get_doc(DOCTYPE, name), flt(data.get("paid"), 2)
	if not 0 <= paid <= flt(claim.grand_total, 2) + 0.005:
		frappe.throw(_("The ERP says {0} was paid, and the claim is for {1}.").format(paid, claim.grand_total))
	before = flt(claim.erp_paid_amount, 2)
	claim.db_set({"erp_paid_amount": paid, "erp_entry": cstr(data.get("entry"))[:140]})
	update_reimbursed_amount(claim)
	if before != paid:
		claim.add_comment("Info", _("Paid in the ERP so far: {0}").format(claim.get_formatted("erp_paid_amount")))
	return _known(name)


def expense_types(company) -> list:
	return frappe.get_all(
		"Expense Claim Account",
		{"parenttype": "Expense Claim Type", "company": company, "default_account": ("is", "set")},
		pluck="parent",
		distinct=True,
		order_by="parent",
	)


# the hooks of Expense Claim ----------------------------------------------------


def active_link(company):
	link = link_of(company)
	return link if link and cint(link.sync_claims) else None


def before_submit(doc, method=None):
	"""Approved or rejected. What the ERP cannot book yet is stopped here, before anybody relies on it."""
	link = active_link(doc.company)
	doc.paid_in_erp = 0
	if doc.approval_status != "Approved":
		return
	if not link:
		if doc.get("erp_claim_id") and link_of(doc.company):
			frappe.throw(
				_("This claim came from the ERP of {0}, and the exchange of claims is switched off. Switch it on, or reject the claim.").format(
					doc.company
				)
			)
		return
	user = frappe.db.get_value("Employee", doc.employee, "user_id")
	if user and user == frappe.session.user:
		frappe.throw(_("Nobody approves their own claim."), title=_("Not Allowed"))
	if not flt(doc.total_sanctioned_amount):
		return
	reason = None
	if doc.advances:
		reason = _("It is set off against an Employee Advance, which is booked in the HRMS.")
	elif doc.is_paid:
		reason = _("It is marked as paid already, so there is nothing left to pay in the ERP.")
	elif doc.taxes:
		reason = _("It has lines for taxes, which the ERP cannot book from a claim yet.")
	if reason:
		frappe.throw(
			_("The claims of {0} are paid in its ERP, and this one cannot go there. {1}").format(doc.company, reason),
			title=_("Not Supported Yet"),
		)
	doc.paid_in_erp = 1


def on_submit(doc, method=None):
	if doc.get("paid_in_erp"):
		messages.send(FLOW, "book", doc.company, DOCTYPE, doc.name)
	elif doc.get("erp_claim_id") and link_of(doc.company):
		messages.send(FLOW, "rejected", doc.company, DOCTYPE, doc.name)


def before_cancel(doc, method=None):
	if doc.get("paid_in_erp") and flt(doc.get("erp_paid_amount")):
		frappe.throw(
			_("{0} of this claim is paid in the ERP. Accounts cancels the payment there first.").format(
				doc.get_formatted("erp_paid_amount")
			),
			title=_("Paid in the ERP"),
		)


def on_cancel(doc, method=None):
	if link_of(doc.company) and (doc.get("paid_in_erp") or doc.get("erp_claim_id")):
		messages.send(FLOW, "cancel", doc.company, DOCTYPE, doc.name, _ids(doc))


def on_trash(doc, method=None):
	"""A draft of the ERP that somebody deletes here: the ERP is told."""
	if doc.docstatus == 0 and doc.get("erp_claim_id") and not doc.flags.withdrawn and link_of(doc.company):
		messages.send(FLOW, "removed", doc.company, DOCTYPE, doc.name, _ids(doc))


def guard_payment(doc, method=None):
	"""validate of Payment Entry and Journal Entry: a claim that the ERP pays is not paid here as well."""
	if doc.doctype == "Payment Entry":
		claims = {r.reference_name for r in doc.references if r.reference_doctype == DOCTYPE}
	else:
		claims = {r.reference_name for r in doc.accounts if r.reference_type == DOCTYPE}
	for name in filter(None, claims):
		if is_paid_in_erp(name):
			frappe.throw(_("{0} is paid in the ERP of {1}, not here.").format(name, doc.company), title=_("Paid in the ERP"))


def is_paid_in_erp(name) -> bool:
	return frappe.db.has_column(DOCTYPE, "paid_in_erp") and bool(frappe.db.get_value(DOCTYPE, name, "paid_in_erp"))


# to the ERP ------------------------------------------------------------------


def _ids(claim) -> dict:
	return {"hrms_claim": claim.name, "claim_id": claim.erp_claim_id or claim.name}


def prepare(message, link) -> dict | None:
	claim = frappe.get_doc(DOCTYPE, message.reference_name)
	if message.action == "rejected":
		return {**_ids(claim), "reason": _reason(claim)}
	if claim.docstatus != 1:
		return None  # cancelled before the ERP heard of it
	names, lines = Names(link), []
	for row in claim.expenses:
		if not flt(row.sanctioned_amount):
			continue
		lines.append(
			{
				"expense_type": row.expense_type,
				"expense_date": cstr(row.expense_date),
				"description": unescape_html(strip_html(cstr(row.description)))[:1000],
				"amount": rupees(round(flt(row.sanctioned_amount) * 100)),
				"account": names.get(ACCOUNT, row.default_account),
				"cost_center": names.get(COST_CENTER, row.cost_center or claim.cost_center),
			}
		)
	return {
		**_ids(claim),
		"employee": people.employee_there(link, claim.employee),
		"posting_date": cstr(claim.posting_date),
		"remark": strip_html(cstr(claim.remark))[:500],
		"currency": frappe.get_cached_value("Company", link.company, "default_currency"),
		"lines": lines,
		"total": rupees(sum(round(flt(row["amount"]) * 100) for row in lines)),
		"payable_account": names.get(ACCOUNT, claim.payable_account, payable=True),
		"cost_center": names.get(COST_CENTER, claim.cost_center or frappe.get_cached_value("Company", link.company, "cost_center")),
		"dimensions": names.dimensions(),
		# the ERP has the papers of its own claims
		"files": [] if claim.erp_claim_id or not cint(link.claim_files) else papers(claim.name),
	}


def _reason(claim) -> str:
	said = frappe.get_all(
		"Comment",
		{"reference_doctype": DOCTYPE, "reference_name": claim.name, "comment_type": "Comment"},
		pluck="content",
		order_by="creation desc",
		limit=1,
	)
	if claim.approval_status == "Approved":
		return _("Approved with an amount of 0.")
	return strip_html(said[0])[:500] if said else _("No reason was given.")


def papers(name) -> list:
	files = frappe.get_all(
		"File",
		{"attached_to_doctype": DOCTYPE, "attached_to_name": name, "is_folder": 0},
		["name as id", "file_name", "file_size"],
		order_by="creation",
	)
	return [f for f in files if cstr(f.file_name).rsplit(".", 1)[-1].lower() in PAPERS and cint(f.file_size) <= MAX_FILE]


def paper(request) -> dict:
	"""One paper of a claim that is on its way to this ERP. No other file can be asked for."""
	from indian_hrms_compliance.erp_sync.gate import Refused

	message = frappe.db.get_value(
		MESSAGE,
		{
			"uid": cstr(request.data.get("uid")),
			"connection": request.connection.name,
			"direction": "Out",
			"flow": FLOW,
			"action": "book",
			"status": "Sent",
		},
		["payload", "reference_name"],
		as_dict=True,
	)
	wanted = cstr(request.data.get("file"))
	if not message or wanted not in [f["id"] for f in json.loads(message.payload or "{}").get("files") or []]:
		raise Refused("a file that is not part of an entry for this ERP")
	file = frappe.get_doc("File", wanted)
	if (file.attached_to_doctype, file.attached_to_name) != (DOCTYPE, message.reference_name):
		raise Refused("a file that does not belong to the claim any more")
	content = file.get_content()
	content = content.encode() if isinstance(content, str) else content
	return {"file_name": file.file_name, "content": base64.b64encode(content).decode()}


def answered(message):
	if message.action == "book" and frappe.db.exists(DOCTYPE, message.reference_name):
		claim = frappe.get_doc(DOCTYPE, message.reference_name)
		claim.db_set("erp_entry", message.erp_status or message.erp_document)
		claim.add_comment("Info", _("Booked in the ERP: {0}").format(message.erp_document))


# the names in use ------------------------------------------------------------


def names_in_use(link) -> list:
	company = link.company
	payable = frappe.get_cached_value("Company", company, "default_expense_claim_payable_account")
	missing = _("Set the Default Expense Claim Payable Account of the company here.")
	rows = [
		{"kind": ACCOUNT, "hrms_name": payable or "", "used_for": _("Owed to employees for claims"), "payable": True}
		| ({} if payable else {"problem": missing})
	]
	found = {}
	for row in frappe.get_all(
		"Expense Claim Account",
		{"parenttype": "Expense Claim Type", "company": company, "default_account": ("is", "set")},
		["parent", "default_account"],
		order_by="parent",
	):
		found.setdefault(row.default_account, []).append(row.parent)
	rows += [{"kind": ACCOUNT, "hrms_name": name, "used_for": ", ".join(some)} for name, some in found.items()]
	center = frappe.get_cached_value("Company", company, "cost_center")
	if center:
		rows.append({"kind": COST_CENTER, "hrms_name": center, "used_for": _("Claims")})
	return rows
