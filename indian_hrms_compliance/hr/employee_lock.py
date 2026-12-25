# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Nobody edits an Employee by hand. Once the record exists, a field changes only through

- an approved Employee Profile Change Request: one side raises it, the other approves, or
- a document with its own approval or its own steps: Employee Transfer, Employee Promotion,
  Exit Request, Probation Review, Create Employee, a virtual record made or closed by HR.

Those open the lock for their own save (approved_change). Every other save is refused for
every role: the form, Data Import, bulk edit, the API, and a row of one of the Employee's
tables written on its own. The one thing HR still does on the form is reviewing documents:
asking for one, verifying it, sending it back. The employee gave the document, so that is
already two sides.

This module also keeps two facts the approval rests on:

- since when the record has its login (login_linked_on). An employee approves what HR raised
  only with a login that was already theirs: HR could otherwise link a login of its own and
  approve as the employee.
- which bank account came through an approval (approved_bank_key). An account written past
  the lock, on the database itself, no longer matches and is reported every day.
"""

import hashlib
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce
from frappe.utils import cint, cstr, flt, get_datetime, getdate, now_datetime

from indian_hrms_compliance.hr import approvers
from indian_hrms_compliance.hr.doctype.employee_document_type.employee_document_type import PAPERS

FLAG = "employee_change_approved"

BANK = ("salary_mode", "bank_name", "bank_ac_no", "ifsc_code", "micr_code", "iban")
# what makes an account another account: a change of these needs proof
ACCOUNT = ("bank_name", "bank_ac_no", "ifsc_code")

PERSONAL = (
	"salutation",
	"first_name",
	"middle_name",
	"last_name",
	"gender",
	"date_of_birth",
	"image",
	"marital_status",
	"blood_group",
	"father_or_husband_name",
	"father_spouse_relation",
	"family_background",
	"family_members",
	"health_details",
	"differently_abled",
	"cell_number",
	"personal_email",
	"prefered_contact_email",
	"unsubscribed",
	"current_address",
	"current_accommodation_type",
	"permanent_address",
	"permanent_address_same_as_current",
	"permanent_accommodation_type",
	"person_to_be_contacted",
	"emergency_phone_number",
	"relation",
	"pan_number",
	"aadhaar_number",
	"passport_number",
	"valid_upto",
	"date_of_issue",
	"place_of_issue",
	"bio",
	"documents",
	"education",
	"external_work_history",
)

# worked out by the system from other fields, or part of the record itself: never asked for
KEPT_BY_SYSTEM = (
	"employee",
	"employee_name",
	"naming_series",
	"prefered_email",
	"aadhaar_last_4",
	"self_photo_checked",
	"virtual_of",
	"lft",
	"rgt",
	"old_parent",
	"approved_bank_key",
	"login_linked_user",
	"login_linked_on",
	# the copies on the Documents tab follow the documents table (hr/employee_papers.py)
	*PAPERS,
)

# a Transfer or a Promotion moves a person to another post. What describes the person, and
# what decides who may approve or how they are paid, needs a request of its own.
NOT_BY_TRANSFER = (
	*BANK,
	*PERSONAL,
	*KEPT_BY_SYSTEM,
	"user_id",
	"status",
	"relieving_date",
	"attendance_not_tracked",
	"is_virtual_employee",
	"uan_number",
	"esic_ip_number",
	"provident_fund_account",
	"nps_pran",
	"job_offer",
	"job_requisition",
	"job_applicant",
)

NOT_STORED = frozenset(
	{"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Heading", "Fold", "Image"}
)
TABLES = frozenset({"Table", "Table MultiSelect"})


@contextmanager
def approved_change():
	"""Let the saves inside this block through: the change has its approval."""
	previous = frappe.flags.get(FLAG)
	frappe.flags[FLAG] = True
	try:
		yield
	finally:
		frappe.flags[FLAG] = previous


def is_approved() -> bool:
	return bool(frappe.flags.get(FLAG))


def _watching() -> bool:
	"""Not while the site installs or migrates, and in the test suites (this app's and
	ERPNext's, which prepare their people with plain saves) only when a test asks for it."""
	if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
		return False
	if frappe.flags.in_setup_wizard:
		return False
	return not frappe.flags.in_test or bool(frappe.flags.get("check_employee_lock"))


def locked() -> bool:
	return not is_approved() and _watching()


# ---------------------------------------------------------------------------- comparing


def stored_fields(meta=None) -> list:
	meta = meta or frappe.get_meta("Employee")
	return [df for df in meta.fields if df.fieldtype not in NOT_STORED and not df.get("is_virtual")]


def plain(df, value):
	"""One form for a value, wherever it comes from: the database, the desk or a request."""
	if df.fieldtype in ("Check", "Int"):
		return cint(value)
	if df.fieldtype in ("Currency", "Float", "Percent", "Rating", "Duration"):
		return flt(value, 9)
	if not value:
		return ""
	if df.fieldtype == "Date":
		return str(getdate(value))
	if df.fieldtype == "Datetime":
		return str(get_datetime(value))
	return cstr(value).replace("\r\n", "\n")


def table_rows(df, rows) -> list:
	"""The rows of a table as plain values, each with the name it is stored under."""
	fields = stored_fields(frappe.get_meta(df.options))
	return [
		{
			"name": None if not row.get("name") or row.get("__islocal") else row.get("name"),
			**{f.fieldname: plain(f, row.get(f.fieldname)) for f in fields},
		}
		for row in rows or []
	]


def field_value(df, doc):
	value = doc.get(df.fieldname)
	return table_rows(df, value) if df.fieldtype in TABLES else plain(df, value)


def changed_fields(before, after) -> list:
	"""The fields of an Employee whose value differs between two versions of it."""
	return [df for df in stored_fields(after.meta) if field_value(df, before) != field_value(df, after)]


# ---------------------------------------------------------------------------- the lock


def guard_employee(doc, method=None):
	"""Employee before_validate, before anything on the server works a field out: refuse a
	save by hand that changes the record."""
	if doc.is_new() or not locked():
		return
	before = doc.get_doc_before_save()
	if not before:
		return
	from indian_hrms_compliance.hr.employee_papers import may_file

	changed = [
		df
		for df in changed_fields(before, doc)
		if not (df.fieldname == "documents" and only_reviews_documents(before, doc))
		and not (df.fieldname in PAPERS and may_file(before))
		and not _fetched(df, before, doc)
	]
	if changed:
		refuse(", ".join(_(df.label or df.fieldname) for df in changed))


def _fetched(df, before, doc) -> bool:
	"""Filled from a linked record by Frappe itself, just before this runs (fetch_from): the
	cost centre a department was given after the employee was last saved."""
	link, dot, source = cstr(df.fetch_from).partition(".")
	linked = doc.meta.get_field(link)
	if not (dot and linked and doc.get(link)) or (df.fetch_if_empty and before.get(df.fieldname)):
		return False
	value = frappe.db.get_value(linked.options, doc.get(link), source)
	return plain(df, value) == plain(df, doc.get(df.fieldname))


def guard_row(doc, method=None):
	"""before_validate and on_trash of the tables on an Employee, for a row written on its
	own through the API. Rows saved with their Employee do not come here."""
	before = doc.get_doc_before_save()  # a row moved off the employee was theirs
	if "Employee" in (doc.get("parenttype"), before and before.get("parenttype")) and locked():
		refuse(_(doc.doctype))


def guard_rename(doc, method=None, old=None, new=None, merge=False):
	"""Employee before_rename. Merging moves one person's payslips, salary and attendance to
	another; a new ID alone moves nothing, and is left to whoever runs the system."""
	if not locked():
		return
	if merge:
		frappe.throw(
			_("One employee is not merged into another: payslips, salary and attendance would change hands."),
			title=_("Not merged"),
		)
	if "System Manager" not in frappe.get_roles():
		frappe.throw(_("Only a System Manager gives an employee another ID."), frappe.PermissionError)


def refuse(what: str):
	frappe.throw(
		_(
			"An employee's record is changed only by a request that someone else approves. Open the "
			"employee and use Request Change. Not saved: {0}"
		).format(what),
		title=_("Approval needed"),
	)


def only_reviews_documents(before, after) -> bool:
	"""HR asked for a document, verified one or sent it back. The files and numbers the
	employee gave stay, and nobody reviews their own."""
	from indian_hrms_compliance.hr.doctype.employee_document.employee_document import HR_FIELDS

	if before.user_id and before.user_id == frappe.session.user:
		return False
	df = after.meta.get_field("documents")
	old = {row["name"]: row for row in table_rows(df, before.get("documents"))}
	for row in table_rows(df, after.get("documents")):
		was = old.pop(row["name"], None)
		if was is None:
			if row["status"] != "Pending" or row["attachment"] or row["document_number"] or row["verified_on"]:
				return False
		elif any(row[f] != was[f] for f in row if f not in HR_FIELDS):
			return False
	# what is left was taken off: only a document asked for and never given
	return not any(row["attachment"] for row in old.values())


# ---------------------------------------------------------------------------- transfer and promotion


def check_property_rows(rows, may_move_login=False):
	"""Employee Transfer and Promotion validate: the fields they may not carry."""
	carried = {row.fieldname for row in movable(rows, may_move_login)}
	refused = [row.property or row.fieldname for row in rows or [] if row.fieldname not in carried]
	if refused:
		frappe.throw(
			_("Not changed by a transfer or a promotion: {0}. Use Request Change on the employee.").format(
				", ".join(_(r) for r in refused)
			),
			title=_("Approval needed"),
		)


def movable(rows, may_move_login=False) -> list:
	"""The rows a transfer may write. One submitted before this rule can hold others: when it
	is cancelled those stay as they are now."""
	return [
		row
		for row in rows or []
		if row.fieldname not in NOT_BY_TRANSFER or (may_move_login and row.fieldname == "user_id")
	]


@frappe.whitelist()
def not_by_transfer(new_employee_id: int = 0) -> list:
	"""For the property picker of a transfer or a promotion: the fields it leaves out."""
	return [f for f in NOT_BY_TRANSFER if not (cint(new_employee_id) and f == "user_id")]


# ---------------------------------------------------------------------------- the login and the account


def bank_key(values) -> str:
	"""Tells one account from another without holding a second copy of its number."""
	parts = [cstr(values.get(f)).strip().upper() for f in ACCOUNT]
	return hashlib.sha256("|".join(parts).encode()).hexdigest()[:40] if any(parts) else ""


def remember(doc, method=None):
	"""Employee on_update: since when the record has this login, and that its bank account
	came through an approval."""
	if not doc.meta.has_field("login_linked_user"):
		return  # sync_custom_fields has not run on this site yet
	before = doc.get_doc_before_save()
	values = {}
	if not before or cstr(doc.user_id) != cstr(doc.get("login_linked_user")):
		values["login_linked_user"] = doc.user_id or None
		values["login_linked_on"] = None if _login_is_theirs(doc) else now_datetime()
	if not before or (is_approved() and any(cstr(before.get(f)) != cstr(doc.get(f)) for f in ACCOUNT)):
		values["approved_bank_key"] = bank_key(doc)
	if values:
		frappe.db.set_value("Employee", doc.name, values, update_modified=False)
		doc.update(values)


def _login_is_theirs(doc) -> bool:
	"""The email the candidate accepted the offer with, on their private link, or a login the
	same person already had on another record. An address only HR vouches for counts as new: one
	changed on the joining form, or typed for a walk-in who signed the offer on paper."""
	if not doc.user_id or doc.get("is_virtual_employee"):
		return True
	if frappe.flags.in_new_employee_setup and doc.get("job_offer"):
		offer = frappe.db.get_value(
			"Job Offer", doc.job_offer, ["applicant_email", "signed_offer"], as_dict=True
		)
		if offer and not offer.signed_offer and doc.user_id == cstr(offer.applicant_email).strip().lower():
			return True
	return bool(
		frappe.db.exists(
			"Employee",
			{
				"login_linked_user": doc.user_id,
				"login_linked_on": ("is", "not set"),
				"name": ("!=", doc.name),
				# the same person, not someone lending their login to this record
				"first_name": doc.first_name,
				"date_of_birth": doc.date_of_birth,
			},
		)
	)


@frappe.whitelist(methods=["POST"])
def create_user(employee: str, email: str | None = None, create_user_permission: int = 0) -> str:
	"""ERPNext's Create User on the Employee form (override_whitelisted_methods): it saves the
	employee. Only who may make a User gets through it, and the login counts as new."""
	from erpnext.setup.doctype.employee.employee import create_user as make_user

	with approved_change():
		return make_user(employee, email, create_user_permission)


def unapproved_accounts(filters=None) -> list:
	"""Employees whose bank account was written past the approval. A cleared or purged account
	pays nobody and is left out."""
	if not frappe.get_meta("Employee").has_field("approved_bank_key"):
		return []
	rows = frappe.get_all(
		"Employee",
		filters={"bank_ac_no": ("not in", ("", "[Anonymized]")), **(filters or {})},
		fields=["name", "approved_bank_key", *ACCOUNT],
	)
	return [r.name for r in rows if cstr(r.approved_bank_key) != bank_key(r)]


def date_moved_logins():
	"""A login that reached the record without a save (a renamed User, the database itself)
	counts from the day it is noticed."""
	Employee = frappe.qb.DocType("Employee")
	rows = (
		frappe.qb.from_(Employee)
		.select(Employee.name, Employee.user_id)
		.where(Coalesce(Employee.user_id, "") != Coalesce(Employee.login_linked_user, ""))
	).run(as_dict=True)
	for row in rows:
		frappe.db.set_value(
			"Employee",
			row.name,
			{"login_linked_user": row.user_id, "login_linked_on": now_datetime()},
			update_modified=False,
		)


def report_unapproved_accounts():
	"""Daily: tell the Director and the HR Head of every bank account without an approval, and
	date the logins that moved past the lock."""
	from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

	date_moved_logins()
	users = approvers.holders(approvers.EMPLOYEE_CHANGE)
	message = _(
		"The bank account of {0} was changed without an approved request. Check it before the next pay run."
	)
	for employee in unapproved_accounts() if users else []:
		enqueue_create_notification(
			frappe.get_all("User", filters={"name": ("in", users)}, pluck="email"),
			{
				"type": "Alert",
				"document_type": "Employee",
				"document_name": employee,
				"subject": message.format(employee),
			},
		)


def check_party_account(doc, method=None):
	"""Bank Account (ERPNext) validate: an account kept for an employee is the approved one,
	since a Payment Entry pays to it. Those of customers, suppliers and companies are free."""
	if doc.party_type != "Employee" or not doc.party or cint(doc.disabled) or not _watching():
		return
	approved = cstr(frappe.db.get_value("Employee", doc.party, "bank_ac_no")).strip()
	if approved and cstr(doc.bank_account_no).strip() == approved:
		return
	frappe.throw(
		_(
			"The account number is not the approved bank account of {0}. Change it there first, with "
			"Request Change; then make this Bank Account."
		).format(doc.party),
		title=_("Approval needed"),
	)


def account_changed(employee: str):
	"""An approved change of the bank account reaches what still is to be paid: draft payslips
	take the new one, and the employee's other ERPNext Bank Accounts are disabled. A submitted
	payslip keeps the account it was submitted with."""
	emp = frappe.db.get_value("Employee", employee, ["salary_mode", *ACCOUNT], as_dict=True)
	for slip in frappe.get_all("Salary Slip", {"employee": employee, "docstatus": 0}, pluck="name"):
		frappe.db.set_value(
			"Salary Slip",
			slip,
			{
				"mode_of_payment": emp.salary_mode,
				"bank_name": emp.bank_name,
				"bank_account_no": emp.bank_ac_no,
				"ifsc_code": emp.ifsc_code,
			},
		)
	for account in frappe.get_all(
		"Bank Account",
		filters={"party_type": "Employee", "party": employee, "disabled": 0},
		fields=["name", "bank_account_no"],
	):
		if cstr(account.bank_account_no).strip() != cstr(emp.bank_ac_no).strip():
			frappe.db.set_value("Bank Account", account.name, {"disabled": 1, "is_default": 0})


def start_from_today():
	"""Patch: today's logins and accounts are the starting point the daily check compares with."""
	fields = ["name", "user_id", "login_linked_user", "approved_bank_key", *ACCOUNT]
	for row in frappe.get_all("Employee", fields=fields):
		values = {}
		if not row.approved_bank_key and bank_key(row):
			values["approved_bank_key"] = bank_key(row)
		if row.user_id and not row.login_linked_user:
			values["login_linked_user"] = row.user_id
		if values:
			frappe.db.set_value("Employee", row.name, values, update_modified=False)
