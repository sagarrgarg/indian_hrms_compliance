# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Employee Profile Change Request: the one way a field of an Employee is changed by hand
(hr/employee_lock.py refuses every other save). One side raises it, the other approves.

  Fields                          Raised by                      Approved by
  Personal and Bank               the employee, in the app       HR Head or Director
                                  HR, for the employee           the employee, in the app,
                                                                 or the MD
                                  the MD, for the employee       the MD or the HR Head
  Job and Statutory               HR                             HR Head or Director
  Reports To only                 the department's head as well  HR Head or Director

"HR Head or Director" is whoever holds the role Employee Change Approver, never the person
who raised the request and never the person it is about. The MD is the exception: nobody is
above them, so an approver who is the MD too (HR Settings, "MD: Final Approval") approves
what they raised, what is about themselves, and what HR raised that waits for the employee.
What the MD raises does not wait for the employee, who is told of it. A new account still
needs its proof. HR changing their own personal details counts as the employee.

An employee who cannot approve in the app (no login, left, or a login linked to the record
less than 30 days before the request or after it) is replaced by the HR Head or Director,
with a letter signed by the employee attached.

A request does not change once raised: whoever raised it withdraws it and raises another.
A field waits in one request at a time. A new bank account needs its proof (cancelled cheque
or passbook). Values are checked against the Employee's own rules when the request is raised
and written when it is approved. Once decided, the request keeps only the last digits of ID
and account numbers: the full value is on the Employee and in its version history.
"""

import hashlib
import json
import re
from functools import partial

import frappe
from frappe import _
from frappe.core.doctype.file.utils import delete_file
from frappe.model.document import Document
from frappe.utils import add_days, cint, cstr, get_datetime, getdate, now_datetime, strip_html, today

from indian_hrms_compliance.hr import approvers as approver_roles
from indian_hrms_compliance.hr import employee_lock
from indian_hrms_compliance.hr.addresses import cover
from indian_hrms_compliance.hr.employee_lock import (
	ACCOUNT,
	BANK,
	KEPT_BY_SYSTEM,
	PERSONAL,
	TABLES,
	approved_change,
	plain,
	table_rows,
)
from indian_hrms_compliance.hr.people import name_of, shows_login
from indian_hrms_compliance.utils.jobs import on_its_own

DOCTYPE = "Employee Profile Change Request"
HR_ROLES = ("HR Manager", "HR User", "System Manager")

PERSON = "Personal and Bank"
JOB = "Job and Statutory"
BY_EMPLOYEE, BY_HR, BY_HEAD = "Employee", "HR", "Department Head"
# waits_for
THE_EMPLOYEE = "Employee"
THE_APPROVER = "HR Head or Director"
LOGIN_SETTLES_IN = 30  # days

# the checks inside ERPNext's Employee.validate
ERPNEXT_RULES = (
	"validate_date",
	"validate_email",
	"validate_status",
	"validate_reports_to",
	"validate_preferred_email",
	"validate_user_details",
)

# Default surface — overridable via HR Settings.self_editable_employee_fields
# (one fieldname per line). Curated to "fields the employee knows best
# themselves". Job, pay and statutory numbers are raised by HR.
DEFAULT_EDITABLE_FIELDS = (
	"cell_number",
	"personal_email",
	"current_address",
	"current_accommodation_type",
	"permanent_address",
	"permanent_accommodation_type",
	"marital_status",
	"blood_group",
	"emergency_phone_number",
	"person_to_be_contacted",
	"relation",
	"family_members",
	"education",
	# Statutory IDs — sensitive; masked in get_my_profile_editable_fields.
	"pan_number",
	"aadhaar_number",
	"bank_name",
	"bank_ac_no",
	"ifsc_code",
	"image",
)

# Fields whose CURRENT value we never expose verbatim to the PWA prefill —
# only a masked indicator. Empty submission = no change.
SENSITIVE_FIELDS = frozenset(
	{
		"pan_number",
		"aadhaar_number",
		"passport_number",
		"bank_ac_no",
		"iban",
		"uan_number",
		"esic_ip_number",
		"provident_fund_account",
		"nps_pran",
	}
)
# the same for a column of a table
SENSITIVE_COLUMNS = frozenset({"document_number"})
# what makes a File another paper, or the paper of something else
PAPER_FIELDS = (
	"file_url",
	"content_hash",
	"is_private",
	"attached_to_doctype",
	"attached_to_name",
	"attached_to_field",
)


class EmployeeProfileChangeRequest(Document):
	def before_insert(self):
		if not self.flags.by_flow:
			frappe.throw(
				_("Open the employee and use Request Change, or ask for the change in the app."),
				title=_("Not made by hand"),
			)
		self.submitted_at = now_datetime()
		self.status = "Submitted"
		self.raised_by = frappe.session.user
		if self.dpdp_consent:
			self.consent_timestamp = now_datetime()
			self.consent_ip = getattr(frappe.local, "request_ip", None) or ""
		# Snapshot the active consent text version at submission time.
		self.consent_text_version = (
			frappe.db.get_single_value("HR Settings", "employee_consent_text_version") or "1.0"
		)

	def validate(self):
		if not self.flags.by_flow:
			frappe.throw(
				_("A request does not change once it is raised. Withdraw it and raise another."),
				title=_("Not changed by hand"),
			)

	def before_print(self, settings=None):
		meta = frappe.get_meta("Employee")
		for row in self.changes:
			df = meta.get_field(row.fieldname)
			for part in ("old_value", "new_value"):
				if df and df.fieldtype not in TABLES:
					row.set(part, shown(df, row.get(part)))
				if row.fieldname != "user_id":
					row.set(part, cover(cstr(row.get(part)), {}))

	def on_trash(self):
		if self.status in ("Submitted", "Approved") and not self.flags.with_employee:
			frappe.throw(
				_("{0} is the record of who approved what, so it stays. An open one is withdrawn or rejected.").format(
					self.name
				)
			)


# ---------------------------------------------------------------------------
# Field surface + validation
# ---------------------------------------------------------------------------


def group_of(fieldname: str) -> str:
	return PERSON if fieldname in PERSONAL or fieldname in BANK else JOB


def get_editable_fieldnames() -> list[str]:
	"""Resolve the active editable fieldname list from HR Settings, falling back
	to DEFAULT_EDITABLE_FIELDS. One fieldname per line, blank lines / # comments
	ignored. Filters to fields that exist on Employee and that the employee, not
	HR, raises. Documents have their own screen in the app."""
	# §1 guard: get_single_value RAISES (not None) if the field is absent from the
	# meta — e.g. on a site that hasn't migrated the field yet. Degrade to defaults.
	raw = ""
	if frappe.get_meta("HR Settings").has_field("self_editable_employee_fields"):
		raw = frappe.db.get_single_value("HR Settings", "self_editable_employee_fields") or ""
	configured = [
		line.strip()
		for line in raw.splitlines()
		if line.strip() and not line.strip().startswith("#")
	]
	candidates = configured or list(DEFAULT_EDITABLE_FIELDS)

	meta = frappe.get_meta("Employee")
	return [f for f in candidates if meta.has_field(f) and group_of(f) == PERSON and f != "documents"]


def _validate_field_value(fieldname: str, value):
	"""Reuse the canonical validators that the Employee master enforces — we
	want the same hard locks here so an approval can't sneak bad data in."""
	if value in (None, ""):
		return

	from indian_hrms_compliance.overrides.employee_master import (
		AADHAAR_FULL_RE,
		IFSC_RE,
		PAN_RE,
		UAN_RE,
		verhoeff_check_aadhaar,
	)

	if fieldname == "pan_number":
		v = str(value).strip().upper()
		if not PAN_RE.match(v):
			frappe.throw(_("PAN must match ABCDE1234F."))
	elif fieldname == "aadhaar_number":
		v = re.sub(r"\D", "", str(value))
		if not AADHAAR_FULL_RE.match(v):
			frappe.throw(_("Aadhaar must be exactly 12 digits and start with 2-9."))
		if not verhoeff_check_aadhaar(v):
			frappe.throw(_("Aadhaar checksum failed — please re-check the number."))
	elif fieldname == "uan_number":
		v = re.sub(r"\D", "", str(value))
		if not UAN_RE.match(v):
			frappe.throw(_("UAN must be exactly 12 digits."))
	elif fieldname == "ifsc_code":
		v = str(value).strip().upper()
		if not IFSC_RE.match(v):
			frappe.throw(_("IFSC must be 4 letters + '0' + 6 alphanumeric (e.g., HDFC0001234)."))
	elif fieldname == "cell_number":
		v = re.sub(r"[^\d+]", "", str(value))
		if not re.match(r"^(\+?91)?[6-9]\d{9}$", v):
			frappe.throw(_("Mobile must be a 10-digit Indian number (starting 6/7/8/9), optionally prefixed +91."))
	elif fieldname == "personal_email":
		if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", str(value)):
			frappe.throw(_("Email format looks invalid."))


def _normalised(fieldname: str, value):
	"""Mirror the same normalisation Employee.validate would apply, so what we
	store on Employee matches what we'd have stored if HR set it directly."""
	if value in (None, ""):
		return value
	if fieldname == "pan_number":
		return str(value).strip().upper()
	if fieldname == "aadhaar_number":
		return re.sub(r"\D", "", str(value))
	if fieldname == "uan_number":
		return re.sub(r"\D", "", str(value))
	if fieldname == "ifsc_code":
		return str(value).strip().upper()
	if fieldname == "bank_ac_no":
		return re.sub(r"\s", "", str(value))
	if fieldname == "cell_number":
		return re.sub(r"[^\d+]", "", str(value))
	if fieldname == "personal_email":
		return str(value).strip().lower()
	return value


def mask_value(fieldname: str, value):
	"""Return a user-safe display of a sensitive field. Non-sensitive fields
	pass through unchanged."""
	if not value:
		return ""
	if fieldname not in SENSITIVE_FIELDS:
		return value
	s = str(value)
	if fieldname == "aadhaar_number":
		return f"XXXX XXXX {s[-4:]}" if len(s) >= 4 else "XXXX"
	if fieldname == "pan_number":
		return f"XXXXX{s[-4:]}" if len(s) >= 4 else "XXXXX"
	# bank_ac_no / esic_ip_number etc.
	return f"...{s[-4:]}" if len(s) >= 4 else "***"


def table_text(df, rows) -> str:
	"""The rows of a table as lines a person reads and compares."""
	fields = employee_lock.stored_fields(frappe.get_meta(df.options))
	lines = []
	for n, row in enumerate(rows, 1):
		parts = []
		for f in fields:
			value = row.get(f.fieldname)
			if not value:
				continue
			if f.fieldname in SENSITIVE_COLUMNS:
				value = f"...{cstr(value)[-4:]}"
			parts.append(f"{_(f.label)}: {_('Yes') if f.fieldtype == 'Check' else value}")
		lines.append(f"{n}. " + ", ".join(parts))
	return "\n".join(lines)


def shown(df, value) -> str:
	"""A stored value as people read it."""
	if df.fieldtype == "Check":
		return _("Yes") if cint(value) else _("No")
	if not value:
		return ""
	if df.fieldtype == "Date":
		return frappe.format_value(value, {"fieldtype": "Date"})
	if df.fieldtype == "Link" and df.options == "Employee":
		name = frappe.db.get_value("Employee", value, "employee_name")
		return f"{name} ({value})" if name else cstr(value)
	if df.fieldtype == "Link" and df.options == "User" and not shows_login(df.parent, df.fieldname):
		return name_of(value)
	return cstr(value)


# ---------------------------------------------------------------------------
# Who decides
# ---------------------------------------------------------------------------


def _employee(name: str):
	return frappe.db.get_value(
		"Employee",
		name,
		["name", "employee_name", "company", "status", "user_id", "login_linked_user", "login_linked_on"],
		as_dict=True,
	)


def why_employee_cannot_decide(emp, raised_on=None) -> str | None:
	"""What stops the employee from approving in the app what HR raised, if anything."""
	if emp.status == "Left":
		return _("{0} has left").format(emp.employee_name)
	if not emp.user_id or not frappe.db.get_value("User", emp.user_id, "enabled"):
		return _("{0} has no login for the app").format(emp.employee_name)
	changed = emp.login_linked_on
	if cstr(emp.login_linked_user) != emp.user_id:
		return _("the login of {0} was changed outside this system").format(emp.employee_name)
	if changed and get_datetime(changed) > get_datetime(add_days(raised_on or now_datetime(), -LOGIN_SETTLES_IN)):
		return _("the login of {0} was linked on {1}, less than {2} days before this request").format(
			emp.employee_name, frappe.format_value(getdate(changed), {"fieldtype": "Date"}), LOGIN_SETTLES_IN
		)
	return None


def raised_side(doc) -> str:
	# requests raised before HR could raise them all came from the employee
	return doc.get("raised_side") or BY_EMPLOYEE


def decider(doc, emp=None) -> str:
	"""Whose approval the request waits for, as things stand now."""
	if raised_side(doc) == BY_HR and doc.change_group == PERSON and not is_md(doc.raised_by):
		if not why_employee_cannot_decide(emp or _employee(doc.employee), doc.submitted_at):
			return THE_EMPLOYEE
	return THE_APPROVER


def is_approver(user) -> bool:
	"""Given the role by hand. Administrator has every role without being the HR Head or the
	Director, so the login of whoever runs the system approves nothing."""
	return approver_roles.was_given(approver_roles.EMPLOYEE_CHANGE, user)


def approves_alone(user) -> bool:
	"""The MD, who has nobody above to approve what they raise or what is about themselves."""
	return approver_roles.was_given(approver_roles.HIRING_FINAL, user)


def is_md(user) -> bool:
	"""An approver of these changes who is the MD: needs no approval of the employee."""
	return bool(user) and is_approver(user) and approves_alone(user)


def why_not(doc, user=None) -> str | None:
	"""Why this user may not decide the request; None when they may."""
	user = user or frappe.session.user
	emp = _employee(doc.employee)
	if user == frappe.session.user and (frappe.session.data or {}).get("impersonated_by"):
		return _("This is approved with one's own login, not by somebody using it for them.")
	if decider(doc, emp) == THE_EMPLOYEE and not is_md(user):
		if user != emp.user_id:
			return _("{0} approves this in the app: HR raised it.").format(emp.employee_name)
		if user == doc.raised_by:
			return _("You raised this request, so someone else approves it.")
		return None
	if not is_approver(user):
		return _("The HR Head or the Director approves this (role {0}).").format(
			approver_roles.named(approver_roles.EMPLOYEE_CHANGE)
		)
	if user in (doc.raised_by or doc.owner, emp.user_id) and not approves_alone(user):
		if user == emp.user_id:
			return _("This is your own record, so someone else approves it.")
		return _("You raised this request, so someone else approves it.")
	if not frappe.has_permission(DOCTYPE, "read", doc=doc, user=user):
		return _("Your user permissions do not let you see {0} of {1}.").format(
			emp.employee_name, doc.company
		)
	return None


def missing_paper(doc) -> str | None:
	"""What the HR Head or the Director needs to see before approving."""
	by_md = is_md(frappe.session.user)
	if decider(doc) == THE_EMPLOYEE and not by_md:
		return None  # the employee knows their own account
	if needs_proof(doc.changes) and not doc.proof:
		return _("Attach the cancelled cheque or the passbook of the new account first.")
	if by_md or is_md(doc.raised_by):
		return None  # in the place of the employee, so no letter signed by them
	if raised_side(doc) == BY_HR and doc.change_group == PERSON and not doc.signed_letter:
		return _("Attach the letter signed by the employee first: {0}.").format(
			why_employee_cannot_decide(_employee(doc.employee), doc.submitted_at)
		)
	return None


def needs_proof(rows) -> bool:
	return any(row.get("fieldname") in ACCOUNT and row.get("new_value") for row in rows)


# ---------------------------------------------------------------------------
# Raising
# ---------------------------------------------------------------------------


def raise_changes(
	employee: str,
	changes: list,
	reason: str | None = None,
	proof: str | None = None,
	signed_letter: str | None = None,
	head: bool = False,
	consent: bool = False,
	joining: bool = False,
) -> list:
	"""Raise the requests for these changes: one for personal and bank fields, one for the
	rest. ``changes``: [{fieldname, new_value}], for a table [{fieldname, rows}]. ``head``: a
	department head giving a member another manager. ``joining``: the account HR typed on the
	joining form, raised by Create Employee."""
	emp = frappe.get_doc("Employee", employee, for_update=True)
	groups = _grouped(emp, changes)
	if not groups:
		frappe.throw(_("Nothing is different from what is on the record."))
	requests = []
	for group, rows in groups.items():
		side = _side(emp, group, rows, head)
		doc = frappe.new_doc(DOCTYPE)
		doc.update(
			{
				"employee": emp.name,
				"employee_name": emp.employee_name,
				"company": emp.company,
				"change_group": group,
				"raised_side": side,
				"raised_by": frappe.session.user,
				"submitted_at": now_datetime(),
				"reason": (reason or "").strip() or None,
				"dpdp_consent": 1 if consent else 0,
				"changes": rows,
			}
		)
		papers = {
			"proof": _own_file(proof) if proof and needs_proof(rows) else None,
			"signed_letter": _own_file(signed_letter) if signed_letter and group == PERSON else None,
		}
		doc.update({field: file.file_url for field, file in papers.items() if file})
		_check_request(doc, emp, joining)
		doc.waits_for = decider(doc)
		doc.flags.by_flow = True
		doc.insert(ignore_permissions=True)
		_attach(doc, papers)
		_tell_raised(doc)
		requests.append(doc)
	return requests


def _grouped(emp, changes) -> dict:
	groups = {}
	for change in changes:
		df = emp.meta.get_field((change.get("fieldname") or "").strip())
		if not df or df.fieldtype in employee_lock.NOT_STORED or df.fieldname in KEPT_BY_SYSTEM:
			frappe.throw(_("Field {0} is not changed by a request.").format(change.get("fieldname")))
		row = _change_row(emp, df, change)
		if row:
			groups.setdefault(group_of(df.fieldname), []).append(row)
	return groups


def _change_row(emp, df, change) -> dict | None:
	"""The row of the request for one field; None when the value is what the record has."""
	row = {"fieldname": df.fieldname, "label": _(df.label or df.fieldname)}
	if df.fieldtype in TABLES:
		known = {r.name for r in emp.get(df.fieldname) or []}
		old = table_rows(df, emp.get(df.fieldname))
		new = table_rows(df, change.get("rows"))
		for r in new:
			if r["name"] not in known:
				r["name"] = None
		if new == old:
			return None
		return {
			**row,
			"old_value": table_text(df, old),
			"new_value": table_text(df, new),
			"rows_json": json.dumps({"was": _rows_key(old), "rows": new}),
		}
	new = plain(df, _normalised(df.fieldname, change.get("new_value")))
	old = plain(df, emp.get(df.fieldname))
	if new == old:
		return None
	_validate_field_value(df.fieldname, new)
	# an old ID or account number is kept by its last digits only
	return {
		**row,
		"old_value": cstr(mask_value(df.fieldname, cstr(old))),
		"new_value": cstr(new),
	}


def _rows_key(rows) -> str:
	"""Tells whether a table changed. Its text cannot: that is in the language of the reader."""
	return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:40]


def _side(emp, group, rows, head) -> str:
	user = frappe.session.user
	own = bool(emp.user_id) and emp.user_id == user
	if own and group == PERSON:
		return BY_EMPLOYEE
	if set(HR_ROLES) & set(frappe.get_roles(user)):
		emp.check_permission("write")
		return BY_HR
	if head and [r["fieldname"] for r in rows] == ["reports_to"]:
		return BY_HEAD
	if own:
		frappe.throw(
			_("HR raises a change of {0}. Ask HR.").format(", ".join(r["label"] for r in rows)),
			frappe.PermissionError,
		)
	frappe.throw(_("Only HR or the employee asks for this change."), frappe.PermissionError)


def _check_request(doc, emp, joining):
	from indian_hrms_compliance.hr.joiner_gate import HIRED_THROUGH, may_add_directly

	fields = [row.fieldname for row in doc.changes]
	if emp.get("is_virtual_employee") and doc.change_group == PERSON:
		frappe.throw(
			_("A virtual record copies the person from {0}. Request the change there.").format(emp.virtual_of)
		)
	if set(fields) & set(HIRED_THROUGH) and not may_add_directly():
		frappe.throw(
			_("Only a System Manager asks to change the offer, requisition or applicant an employee was hired through."),
			frappe.PermissionError,
		)
	_refuse_an_exit(emp, doc.changes)
	waiting = _waiting_with(emp.name, fields)
	if waiting:
		frappe.throw(
			_("{0} already waits for approval in {1}. Withdraw that request first.").format(
				waiting[0].label, frappe.utils.get_link_to_form(DOCTYPE, waiting[0].parent)
			),
			title=_("Already asked for"),
		)
	if raised_side(doc) == BY_HR and not doc.reason:
		frappe.throw(_("Say why this change is needed."))
	photo = next((row for row in doc.changes if row.fieldname == "image" and row.new_value), None)
	if photo:
		from indian_hrms_compliance.hr.self_photo import validate_change_photo

		validate_change_photo(emp.name, photo.new_value)
	if needs_proof(doc.changes) and not doc.proof and not joining:
		frappe.throw(
			_("Attach the cancelled cheque or the passbook of the new bank account."), title=_("Proof needed")
		)
	# the paper that stands in for the employee; for a joiner it is attached before approval
	problem = missing_paper(doc)
	if problem and not joining:
		frappe.throw(problem, title=_("Signed letter needed"))
	_check_would_save(emp.name, doc.changes)


def _refuse_an_exit(emp, rows):
	"""Somebody leaves through an Exit Request only: it brings the clearance and the settlement.
	A request still corrects the relieving date of who has left, or makes them Active again."""
	asked = {row.fieldname: row.new_value for row in rows}
	status = asked.get("status") or emp.status
	if (status == "Left" and emp.status != "Left") or (status != "Left" and asked.get("relieving_date")):
		frappe.throw(
			_("{0} leaves through an {1}: it marks them Left and sets the relieving date.").format(
				emp.employee_name, frappe.bold(_("Exit Request"))
			),
			title=_("Raise an Exit Request"),
		)


def _waiting_with(employee, fields) -> list:
	"""Open requests that hold one of these fields. A locking read: the employee's row is
	locked, and a plain read would not see what another user raised a moment ago."""
	return frappe.db.sql(
		"""select item.parent, item.label
		from `tabEmployee Profile Change Item` item
		inner join `tabEmployee Profile Change Request` request on request.name = item.parent
		where request.employee = %(employee)s and request.status = 'Submitted'
			and item.fieldname in %(fields)s
		for update""",
		{"employee": employee, "fields": tuple(fields)},
		as_dict=True,
	)


def _own_file(file_url: str):
	"""The file this user just uploaded, made private: a request carries no other file."""
	files = frappe.get_all(
		"File",
		filters={"file_url": cstr(file_url), "owner": frappe.session.user, "is_folder": 0},
		fields=["name", "file_url", "is_private", "attached_to_doctype"],
		order_by="creation desc",
	)
	# one attached elsewhere is the paper of another record and stays with it
	file = next((f for f in files if (f.attached_to_doctype or "Employee") == "Employee"), None)
	if not file:
		frappe.throw(_("Upload the file again: it was not found among your uploads."))
	if not file.is_private:
		# stored again rather than switched to private: the switch keeps the name, and stops
		# when somebody else's private file has the same one ("cheque.jpg")
		public = frappe.get_doc("File", file.name)
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": public.file_name,
				"content": public.get_content(),
				"is_private": 1,
			}
		).insert(ignore_permissions=True)
		public.delete(ignore_permissions=True)
		# Frappe leaves the public file on the disk while another File has the same content
		frappe.db.after_commit.add(partial(_off_the_disk, public.file_url))
	return file


def _off_the_disk(file_url: str):
	if not frappe.db.exists("File", {"file_url": file_url}):
		delete_file(file_url)


def guard_paper(doc, method=None):
	"""File before_validate and on_trash: the papers of a request stay what the approver saw. They go
	with the request itself, whose row is gone by the time its files are deleted."""
	before = doc if method == "on_trash" else doc.get_doc_before_save()
	if not before or before.attached_to_doctype != DOCTYPE:
		return
	if method != "on_trash" and all(cstr(doc.get(f)) == cstr(before.get(f)) for f in PAPER_FIELDS):
		return
	if frappe.db.exists(DOCTYPE, before.attached_to_name):
		frappe.throw(
			_("{0} is a paper of {1} and stays with it.").format(before.file_name, before.attached_to_name),
			title=_("Kept with the request"),
		)


def _attach(doc, papers):
	for field, file in papers.items():
		if file:
			frappe.db.set_value(
				"File",
				file.name,
				{"attached_to_doctype": DOCTYPE, "attached_to_name": doc.name, "attached_to_field": field},
			)


# ---------------------------------------------------------------------------
# Writing the change
# ---------------------------------------------------------------------------


def _put(emp, rows) -> list:
	"""Set the changes on an Employee that is about to be saved. Returns the person's other
	records that got the same value."""
	from indian_hrms_compliance.overrides.employee_master import PERSON_LEVEL_FIELDS

	person = {}
	for row in rows:
		df = emp.meta.get_field(row.fieldname)
		if df.fieldtype in TABLES:
			_put_table(emp, df, json.loads(row.rows_json)["rows"])
			continue
		value = plain(df, _normalised(row.fieldname, row.new_value))
		emp.set(row.fieldname, None if value == "" else value)
		if row.fieldname in PERSON_LEVEL_FIELDS:
			person[row.fieldname] = emp.get(row.fieldname)
	if not person or not emp.user_id:
		return []
	# One person can work for two companies of the group. These fields must agree on both
	# records, and neither is changed alone, so the other record gets the same value.
	if "aadhaar_number" in person:
		person["aadhaar_last_4"] = cstr(person["aadhaar_number"])[-4:] or None
	others = frappe.get_all(
		"Employee",
		filters={"user_id": emp.user_id, "name": ("!=", emp.name), "is_virtual_employee": 0},
		pluck="name",
	)
	for other in others:
		frappe.db.set_value("Employee", other, person)
	return others


def _put_table(emp, df, rows):
	kept = {row.name: row for row in emp.get(df.fieldname) or []}
	emp.set(df.fieldname, [])
	for n, values in enumerate(rows, 1):
		stored = kept.get(values.pop("name", None))
		values = {field: None if value == "" else value for field, value in values.items()}
		if stored:
			stored.update(values)
		row = emp.append(df.fieldname, stored or values)
		row.idx = n


def _problems(employee, rows=()) -> list:
	"""What the Employee's own rules say to these changes, without keeping anything. Each rule
	is asked by itself: an old error in one does not hide a new one in the next."""
	messages = list(frappe.local.message_log)
	found = []
	frappe.db.savepoint("employee_change_check")
	try:
		with approved_change():
			emp = frappe.get_doc("Employee", employee)
			_put(emp, rows)
			emp.load_doc_before_save()
			emp._action = "save"
			events = frappe.get_doc_hooks()
			hooks = [
				partial(frappe.get_attr(method), emp, "validate")
				for doctype in ("Employee", "*")
				for method in events.get(doctype, {}).get("validate", [])
			]
			for rule in (
				emp._validate_links,
				emp.validate,
				# ERPNext's validate stops at its first error, so its rules one by one as well
				*(getattr(emp, name) for name in ERPNEXT_RULES if hasattr(emp, name)),
				*hooks,
				emp._validate_mandatory,
				emp._validate_selects,
				emp._validate_length,
			):
				try:
					rule()
				except frappe.ValidationError as e:
					found.append(cstr(e) or _("The change does not fit the employee's record."))
	finally:
		frappe.db.rollback(save_point="employee_change_check")
		frappe.local.message_log = messages
	return found


def _check_would_save(employee, rows) -> bool:
	"""Refuse a change that breaks a rule of the Employee. An error the record had before is
	not the change's fault: False then, and the change is written past it."""
	problems = _problems(employee, rows)
	if not problems:
		return True
	had = _problems(employee)
	new = [problem for problem in problems if problem not in had]
	if new:
		frappe.throw("<br>".join(dict.fromkeys(new)), title=_("Cannot be changed to this"))
	return False


def apply_changes(req: "EmployeeProfileChangeRequest") -> list:
	"""Write the approved changes to the Employee. Returns the fields that changed."""
	emp = frappe.get_doc("Employee", req.employee, for_update=True)
	rows = [row for row in req.changes if _still_a_change(req, emp, row)]
	if not rows:
		return []
	_refuse_an_exit(emp, rows)
	fields = [row.fieldname for row in rows]
	with approved_change():
		if set(fields) <= set(BANK):
			_write_bank(emp, rows)
		else:
			_save(req, emp, rows)
	if set(fields) & set(BANK):
		employee_lock.account_changed(emp.name)
	return fields


def _still_a_change(req, emp, row) -> bool:
	"""False when the record has the value already. Refused when the record was changed since
	the request was raised: the approver would not be approving what was asked."""
	df = emp.meta.get_field(row.fieldname)
	if not df:
		frappe.throw(_("Field {0} is no longer on the employee.").format(row.label))
	if df.fieldtype in TABLES:
		rows = table_rows(df, emp.get(df.fieldname))
		now = table_text(df, rows)
		if _rows_key(rows) == json.loads(row.rows_json)["was"]:
			return True
	else:
		now = cstr(plain(df, emp.get(df.fieldname)))
		if now == cstr(plain(df, _normalised(row.fieldname, row.new_value))):
			return False
		now = cstr(mask_value(row.fieldname, now))
		if row.fieldname in SENSITIVE_FIELDS and not row.old_value:
			return True  # requests raised before the last digits were kept
	if df.fieldtype in TABLES or (req.raised_by and now != cstr(row.old_value)):
		frappe.throw(
			_("{0} was changed after this was asked for. It is now: {1}. Reject this request and raise it again.").format(
				row.label, now or _("empty")
			),
			title=_("Changed in the meantime"),
		)
	return True


def _write_bank(emp, rows):
	"""Bank fields alone are written without saving the whole record, so nothing else on it
	can hold up a person's pay."""
	before = frappe.get_doc("Employee", emp.name)
	values = {}
	for row in rows:
		value = plain(emp.meta.get_field(row.fieldname), _normalised(row.fieldname, row.new_value))
		values[row.fieldname] = value or None
	frappe.db.set_value("Employee", emp.name, values)
	emp.reload()
	if emp.meta.has_field("approved_bank_key"):
		frappe.db.set_value(
			"Employee", emp.name, "approved_bank_key", employee_lock.bank_key(emp), update_modified=False
		)
	version = frappe.new_doc("Version")
	if version.update_version_info(before, emp):
		version.insert(ignore_permissions=True)
	emp.notify_update()


def _save(req, emp, rows):
	clean = _check_would_save(emp.name, rows)
	others = _put(emp, rows)
	# A new photo from the app passed its one-face check and has now been seen by the
	# approver, so it counts as the employee's self photo (see hr/self_photo.py).
	photo = any(row.fieldname == "image" for row in rows) and raised_side(req) == BY_EMPLOYEE
	if photo and emp.meta.has_field("self_photo_checked"):
		emp.self_photo_checked = 1
		frappe.flags.self_photo_ok = True
	if not clean:
		emp.flags.ignore_validate = emp.flags.ignore_mandatory = emp.flags.ignore_links = True
		# what validate, now skipped, works out from the fields a request can carry
		emp.set_employee_name()
		if emp.meta.has_field("aadhaar_last_4"):
			emp.aadhaar_last_4 = cstr(emp.get("aadhaar_number"))[-4:] or None
	try:
		emp.save(ignore_permissions=True)
	finally:
		frappe.flags.self_photo_ok = False
	for other in others:
		frappe.get_doc("Employee", other).add_comment(
			"Info", _("The same change as on {0}, approved in {1}.").format(emp.name, req.name)
		)


def record_consent_for_request(req: "EmployeeProfileChangeRequest"):
	"""Write a Data Consent row tied to the profile update — the employee
	re-consented to fresh processing when they submitted the change."""
	if not frappe.db.exists("Data Consent Purpose", "STATUTORY_PAYROLL"):
		return
	try:
		frappe.get_doc(
			{
				"doctype": "Data Consent",
				"employee": req.employee,
				"purpose": "STATUTORY_PAYROLL",
				"consent_version": req.consent_text_version or "1.0",
				"granted_on": (req.consent_timestamp and getdate(req.consent_timestamp)) or getdate(),
				"consent_method": "Web Form",
				"consent_status": "Active",
				"notes": _("Captured at profile change request {0}. Source IP: {1}.").format(
					req.name, req.consent_ip or _("not captured")
				),
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(
			title="Profile Change: Data Consent write failed",
			message=frappe.get_traceback(),
		)


def _close(doc, status: str, comment: str | None = None, applied=()):
	"""End the request. The full ID and account numbers leave it: written past the document,
	so its version history does not keep them either."""
	for row in doc.changes:
		values = {"applied": 1 if status == "Approved" else 0, "rows_json": None}
		if row.fieldname in SENSITIVE_FIELDS:
			values["new_value"] = mask_value(row.fieldname, row.new_value)
		frappe.db.set_value("Employee Profile Change Item", row.name, values, update_modified=False)
	doc.reload()
	doc.flags.by_flow = True
	doc.status = status
	doc.waits_for = None
	if status != "Withdrawn":
		doc.reviewed_by = frappe.session.user
		doc.reviewed_at = now_datetime()
	if comment:
		doc.review_notes = strip_html(comment).strip()
	doc.save(ignore_permissions=True)


# ---------------------------------------------------------------------------
# Endpoints: the employee, in the app
# ---------------------------------------------------------------------------


def _get_current_employee_for_user() -> str:
	"""Resolve the current session user → Employee.name. Throws if missing.

	Uses the same active-employee resolution as the PWA context
	(``get_active_employee_name`` — honours the multi-employment switcher /
	Primary Employer), so ESS profile actions target the employer the user is
	actually viewing rather than an arbitrary first Active row.
	"""
	from indian_hrms_compliance.api import get_active_employee_name

	emp = get_active_employee_name()
	if not emp:
		frappe.throw(_("No active Employee record is linked to your User."))
	return emp


@frappe.whitelist()
def get_my_profile_editable_fields() -> list[dict]:
	"""Return [{fieldname, label, fieldtype, options, current, sensitive}] for
	every editable field, with `current` MASKED for sensitive fields. A table
	also has its columns and its rows."""
	employee = _get_current_employee_for_user()
	meta = frappe.get_meta("Employee")
	fields = [meta.get_field(f) for f in get_editable_fieldnames()]
	# Direct SQL read — avoid putting a Document instance in doc_cache that
	# could shadow the live state in a later approve flow.
	single = [df.fieldname for df in fields if df.fieldtype not in TABLES]
	values = frappe.db.get_value("Employee", employee, single, as_dict=True) or {} if single else {}

	out = []
	for df in fields:
		fn = df.fieldname
		row = {
			"fieldname": fn,
			"label": _(df.label) if df.label else fn,
			"fieldtype": df.fieldtype,
			"options": df.options or "",
			"description": _(df.description) if df.description else "",
			"sensitive": 1 if fn in SENSITIVE_FIELDS else 0,
			"needs_proof": 1 if fn in ACCOUNT else 0,
		}
		if df.fieldtype in TABLES:
			row["columns"] = [
				{
					"fieldname": f.fieldname,
					"label": _(f.label),
					"fieldtype": f.fieldtype,
					"options": f.options or "",
					"reqd": cint(f.reqd),
				}
				for f in employee_lock.stored_fields(frappe.get_meta(df.options))
			]
			row["rows"] = table_rows(
				df,
				frappe.get_all(
					df.options,
					filters={"parent": employee, "parenttype": "Employee", "parentfield": fn},
					fields=["name", *[c["fieldname"] for c in row["columns"]]],
					order_by="idx",
				),
			)
			row["current"] = ""
		else:
			current = values.get(fn)
			row["current"] = mask_value(fn, current) if fn in SENSITIVE_FIELDS else (current or "")
		out.append(row)
	return out


@frappe.whitelist()
def submit_profile_change_request(
	changes: list | str, dpdp_consent: int = 1, proof: str | None = None
) -> dict:
	"""Employee endpoint. `changes` = [{fieldname, new_value}, ...], a table as
	{fieldname, rows}. Skips rows with empty new_value (= "no change requested for
	this field")."""
	employee = _get_current_employee_for_user()
	changes = frappe.parse_json(changes)
	if not changes:
		frappe.throw(_("Submit at least one field change."))
	if not cint(dpdp_consent):
		frappe.throw(_("Please tick the consent box to submit your changes."))

	allowed = set(get_editable_fieldnames())
	wanted = [c for c in changes if "rows" in c or cstr(c.get("new_value")).strip()]
	if not wanted:
		frappe.throw(_("No actual changes detected — all submitted values were blank."))
	for change in wanted:
		if (change.get("fieldname") or "").strip() not in allowed:
			frappe.throw(_("Field {0} is not editable.").format(change.get("fieldname")))
	doc = raise_changes(employee, wanted, proof=proof, consent=True)[0]
	return {"name": doc.name, "status": doc.status, "count": len(doc.changes)}


@frappe.whitelist()
def get_my_profile_change_requests(limit: int = 20) -> list[dict]:
	"""The last N change requests about the current employee, raised by them or by
	HR. Powers the PWA 'My Profile Updates' view."""
	employee = _get_current_employee_for_user()
	rows = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee},
		fields=[
			"name",
			"status",
			"submitted_at",
			"reviewed_at",
			"reviewed_by",
			"review_notes",
			"raised_side",
			"raised_by",
			"waits_for",
			"reason",
		],
		order_by="submitted_at desc",
		limit=cint(limit) or 20,
	)
	labels = {}
	for item in frappe.get_all(
		"Employee Profile Change Item",
		filters={"parent": ("in", [r.name for r in rows] or [""])},
		fields=["parent", "label"],
		order_by="idx",
	):
		labels.setdefault(item.parent, []).append(item.label)
	for r in rows:
		r["fields"] = labels.get(r.name, [])
		r["change_count"] = len(r["fields"])
		r["mine"] = (r.raised_by or frappe.session.user) == frappe.session.user
		# people are shown by name, never by login
		for field in ("raised_by", "reviewed_by"):
			r[field] = frappe.utils.get_fullname(r[field]) if r[field] else None
		# HR raised it and this login may decide: the card with Approve and Reject
		if r.status == "Submitted" and not r["mine"]:
			doc = frappe.get_doc(DOCTYPE, r.name)
			r["to_approve"] = None if why_not(doc) else approval_item(doc)
	return rows


@frappe.whitelist()
def withdraw_profile_change_request(name: str) -> dict:
	"""Whoever raised an open request takes it back."""
	doc = _open_request(name)
	if frappe.session.user != (doc.raised_by or doc.owner):
		frappe.throw(_("You can only withdraw your own request."), frappe.PermissionError)
	_close(doc, "Withdrawn")
	_refresh_screens(doc)
	return {"name": doc.name, "status": doc.status}


# ---------------------------------------------------------------------------
# Endpoints: HR, on the Employee form
# ---------------------------------------------------------------------------


def _changes_on_form(doc) -> tuple:
	"""What differs between the Employee as it is on HR's screen and as it is stored."""
	frappe.only_for(HR_ROLES)
	data = frappe.parse_json(doc)
	stored = frappe.get_doc("Employee", data.get("name"))
	stored.check_permission("write")
	if get_datetime(data.get("modified")) != get_datetime(stored.modified):
		frappe.throw(_("{0} was changed since you opened it. Reload and make your changes again.").format(stored.name))
	screen = frappe.get_doc(data)
	if hasattr(screen, "_restore_masked_fields_from_db"):
		screen._restore_masked_fields_from_db()
	changes = []
	for df in employee_lock.changed_fields(stored, screen):
		# a field closed to this user is empty on their screen, which is no wish to clear it
		if df.fieldname in KEPT_BY_SYSTEM or not stored.has_permlevel_access_to(
			df.fieldname, permission_type="write"
		):
			continue
		value = screen.get(df.fieldname)
		if df.fieldtype in TABLES:
			changes.append({"fieldname": df.fieldname, "rows": [row.as_dict() for row in value or []]})
		else:
			changes.append({"fieldname": df.fieldname, "new_value": value})
	return stored, changes


@frappe.whitelist(methods=["POST"])
def preview_change(doc: str | dict) -> list[dict]:
	"""What the changes on HR's screen would ask for, whose approval each part needs and which
	papers it takes. Nothing is stored."""
	emp, changes = _changes_on_form(doc)
	out = []
	for group, rows in _grouped(emp, changes).items():
		request = frappe._dict(
			change_group=group,
			raised_side=_side(emp, group, rows, False),
			raised_by=frappe.session.user,
			employee=emp.name,
			submitted_at=now_datetime(),
		)
		waits_for = decider(request)
		stand_in = (
			request.raised_side == BY_HR
			and group == PERSON
			and waits_for == THE_APPROVER
			and not is_md(frappe.session.user)
		)
		out.append(
			{
				"group": _(group),
				"waits_for": _(waits_for),
				"needs_reason": request.raised_side == BY_HR,
				"needs_proof": needs_proof(rows),
				"needs_letter": why_employee_cannot_decide(_employee(emp.name)) if stand_in else None,
				# the role to give somebody, when nobody can approve this
				"nobody": approver_roles.named(approver_roles.EMPLOYEE_CHANGE)
				if waits_for == THE_APPROVER
				and not approvers(emp.name, emp.company, but=(frappe.session.user, emp.user_id))
				else None,
				"changes": [
					{
						"label": row["label"],
						"fieldname": row["fieldname"],
						"current": _current(emp, row["fieldname"]),
						"new": _new(emp, row),
					}
					for row in rows
				],
			}
		)
	return out


@frappe.whitelist(methods=["POST"])
def request_change(
	doc: str | dict, reason: str, proof: str | None = None, signed_letter: str | None = None
) -> list[dict]:
	"""Raise the requests for what HR changed on the screen."""
	emp, changes = _changes_on_form(doc)
	requests = raise_changes(emp.name, changes, reason=reason, proof=proof, signed_letter=signed_letter)
	return [{"name": r.name, "waits_for": _(r.waits_for)} for r in requests]


@frappe.whitelist()
def get_open_changes(employee: str) -> list[dict]:
	"""The open requests about an employee, for the line on top of the form."""
	rows = frappe.get_list(
		DOCTYPE, filters={"employee": employee, "status": "Submitted"}, fields=["name", "waits_for"]
	)
	for row in rows:
		row["fields"] = frappe.get_all(
			"Employee Profile Change Item", filters={"parent": row.name}, pluck="label", order_by="idx"
		)
		row["waits_for"] = _(row.waits_for or THE_APPROVER)
	return rows


@frappe.whitelist(methods=["POST"])
def attach_papers(name: str, proof: str | None = None, signed_letter: str | None = None) -> dict:
	"""Add the paper an open request lacks. One that is there is not replaced: the approver
	may have looked at it already."""
	doc = _open_request(name)
	if frappe.session.user != doc.raised_by:
		frappe.only_for(HR_ROLES)
		doc.check_permission("read")
	papers = {}
	for field, url in (("proof", proof), ("signed_letter", signed_letter)):
		if not url:
			continue
		if doc.get(field):
			frappe.throw(
				_("{0} is attached already. To send another, withdraw the request and raise it again.").format(
					_(doc.meta.get_label(field))
				)
			)
		papers[field] = _own_file(url)
	if not papers:
		frappe.throw(_("Pick the file to attach."))
	doc.update({field: file.file_url for field, file in papers.items()})
	doc.flags.by_flow = True
	doc.save(ignore_permissions=True)
	_attach(doc, papers)
	return get_request_review(name)


# ---------------------------------------------------------------------------
# Endpoints: deciding
# ---------------------------------------------------------------------------


def _open_request(name: str):
	"""The request, locked and still open. The employee is locked first, as when a request is
	raised, so the two never wait for each other."""
	frappe.db.get_value("Employee", frappe.db.get_value(DOCTYPE, name, "employee"), "name", for_update=True)
	doc = frappe.get_doc(DOCTYPE, name, for_update=True)
	if doc.status != "Submitted":
		frappe.throw(_("{0} is {1} already.").format(doc.name, _(doc.status)))
	return doc


def assert_may_decide(doc):
	reason = why_not(doc)
	if reason:
		frappe.throw(reason, frappe.PermissionError, title=_("Not yours to approve"))


@frappe.whitelist()
def approve_profile_change_request(name: str, comment: str | None = None) -> dict:
	"""The other side approves: write the changes to the Employee and close the request."""
	doc = _open_request(name)
	assert_may_decide(doc)
	problem = missing_paper(doc)
	if problem:
		frappe.throw(problem, title=_("Paper missing"))

	sp = "profile_change_approve"
	frappe.db.savepoint(sp)
	try:
		applied = apply_changes(doc)
		_close(doc, "Approved", comment)
		if raised_side(doc) == BY_EMPLOYEE and doc.dpdp_consent:
			record_consent_for_request(doc)
	except Exception:
		try:
			frappe.db.rollback(save_point=sp)
		except Exception:
			pass
		raise

	_tell_decided(doc)
	return {"name": doc.name, "status": doc.status, "applied_fields": applied}


@frappe.whitelist()
def reject_profile_change_request(name: str, comment: str) -> dict:
	"""Rejected with a reason, by whoever may approve it."""
	if not (comment and comment.strip()):
		frappe.throw(_("A rejection reason is required."))
	doc = _open_request(name)
	assert_may_decide(doc)
	_close(doc, "Rejected", comment)
	_tell_decided(doc)
	return {"name": doc.name, "status": doc.status}


@frappe.whitelist()
def get_request_review(name: str) -> dict:
	"""Everything the other side needs to decide, for the desk form and the app."""
	doc = frappe.get_doc(DOCTYPE, name)
	doc.check_permission("read")
	return review(doc)


def review(doc) -> dict:
	emp = frappe.get_doc("Employee", doc.employee)
	is_open = doc.status == "Submitted"
	refused = why_not(doc) if is_open else None
	return {
		"name": doc.name,
		"status": doc.status,
		"group": _(doc.change_group or ""),
		"raised_side": _(raised_side(doc)),
		"raised_by": frappe.utils.get_fullname(doc.raised_by or doc.owner),
		"reason": doc.reason,
		"waits_for": _(decider(doc)) if is_open else None,
		"can_decide": is_open and not refused,
		"why_not": refused,
		"missing": missing_paper(doc) if is_open else None,
		"can_withdraw": is_open and frappe.session.user == (doc.raised_by or doc.owner),
		"proof": doc.proof,
		"signed_letter": doc.signed_letter,
		"changes": [
			{
				"label": row.label or row.fieldname,
				"fieldname": row.fieldname,
				"current": _current(emp, row.fieldname) if is_open else _new(emp, row, "old_value"),
				"new": _new(emp, row),
			}
			for row in doc.changes
		],
		"warnings": _warnings(doc, emp) if is_open else [],
	}


def approval_item(doc) -> dict:
	"""The card of a request in the app's approvals inbox (api._pending_profile_change_approvals)."""
	facts = review(doc)
	papers = ((_("Proof of the account"), facts["proof"]), (_("Signed letter"), facts["signed_letter"]))
	return {
		"doctype": DOCTYPE,
		"name": doc.name,
		"category": "Profile Update",
		"title": ", ".join(c["label"] for c in facts["changes"]),
		"subtitle": _("Asked for by {0}").format(facts["raised_by"]),
		"reason": facts["reason"],
		"changes": facts["changes"],
		"warnings": [*facts["warnings"], *([facts["missing"]] if facts["missing"] else [])],
		"papers": [{"label": label, "url": url} for label, url in papers if url],
		"employee": doc.employee,
		"employee_name": doc.employee_name,
		"date": str(getdate(doc.submitted_at)) if doc.submitted_at else None,
		"action_type": "status",
	}


def _current(emp, fieldname) -> str:
	df = emp.meta.get_field(fieldname)
	if not df:
		return ""
	if df.fieldtype in TABLES:
		return table_text(df, table_rows(df, emp.get(fieldname)))
	value = plain(df, emp.get(fieldname))
	return mask_value(fieldname, value) if fieldname in SENSITIVE_FIELDS else shown(df, value)


def _new(emp, row, field="new_value") -> str:
	df = emp.meta.get_field(row.get("fieldname"))
	if not df or df.fieldtype in TABLES:
		return row.get(field) or ""
	return shown(df, row.get(field))


def _warnings(doc, emp) -> list:
	"""What an approver would want to know before saying yes to a bank account."""
	account = next((row.new_value for row in doc.changes if row.fieldname == "bank_ac_no" and row.new_value), None)
	out = []
	if account and _sees_all(frappe.session.user):  # whose account it is, is not for an employee
		others = frappe.get_all(
			"Employee",
			filters={"bank_ac_no": account, "name": ("!=", emp.name)},
			fields=["name", "employee_name", "user_id"],
		)
		others = [o for o in others if not (emp.user_id and o.user_id == emp.user_id)]
		if others:
			out.append(
				_("The same account is already used by {0}.").format(
					", ".join(f"{o.employee_name} ({o.name})" for o in others)
				)
			)
	if any(row.fieldname in BANK for row in doc.changes):
		unpaid = frappe.get_all(
			"Salary Slip",
			filters={
				"employee": emp.name,
				"docstatus": 1,
				"status": ("!=", "Paid"),
				"end_date": (">=", add_days(today(), -62)),
			},
			pluck="name",
		)
		if unpaid:
			out.append(
				_("Submitted payslips keep the old account: {0}. If that account is closed, cancel and remake them.").format(
					", ".join(unpaid)
				)
			)
	return out


@frappe.whitelist()
def get_profile_change_old_values(name: str) -> list[dict]:
	"""HR-only: return the LIVE current value (masked for sensitive fields) of
	each field referenced by this change request. Lets HR review without us
	having stored the raw historical value on the request row.

	Returns [{fieldname, label, current_display, sensitive, requested}].
	"""
	if not _sees_all(frappe.session.user):
		raise frappe.PermissionError
	doc = frappe.get_doc(DOCTYPE, name)
	doc.check_permission("read")
	emp = frappe.get_doc("Employee", doc.employee)
	return [
		{
			"fieldname": row.fieldname,
			"label": row.label or row.fieldname,
			"current_display": _current(emp, row.fieldname),
			"sensitive": 1 if row.fieldname in SENSITIVE_FIELDS else 0,
			"requested": row.new_value,
			"applied": cint(row.applied),
		}
		for row in doc.changes
	]


# ---------------------------------------------------------------------------
# Who sees a request
# ---------------------------------------------------------------------------


def _sees_all(user) -> bool:
	return (
		user == "Administrator"
		or bool(set(HR_ROLES) & set(frappe.get_roles(user)))
		or approver_roles.was_given(approver_roles.EMPLOYEE_CHANGE, user)
	)


def get_permission_query_conditions(user=None) -> str:
	"""Without an HR role: the requests about oneself, and those one raised."""
	user = user or frappe.session.user
	if _sees_all(user):
		return ""
	me = frappe.db.escape(user)
	return (
		f"(`tabEmployee Profile Change Request`.raised_by = {me} or `tabEmployee Profile Change Request`.employee"
		f" in (select name from `tabEmployee` where user_id = {me}))"
	)


def has_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	if _sees_all(user) or doc.is_new():
		return True
	return user == doc.raised_by or user == frappe.db.get_value("Employee", doc.employee, "user_id")


def delete_with_employee(doc, method=None):
	"""Employee on_trash: an employee who can be deleted at all was a mistake, and the
	requests about them would hold the delete up."""
	for name in frappe.get_all(DOCTYPE, filters={"employee": doc.name}, pluck="name"):
		request = frappe.get_doc(DOCTYPE, name)
		request.flags.with_employee = True
		request.delete(ignore_permissions=True)


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


def hand_over_open_requests():
	"""Daily: a request that waited for an employee who left, or whose login was moved, waits
	for the HR Head or Director from now on, with the signed letter."""
	for name in frappe.get_all(
		DOCTYPE, filters={"status": "Submitted", "waits_for": THE_EMPLOYEE}, pluck="name"
	):
		with on_its_own(f"Handing over {name}"):
			doc = frappe.get_doc(DOCTYPE, name)
			if decider(doc) == THE_EMPLOYEE:
				continue
			doc.db_set("waits_for", THE_APPROVER)
			_tell(
				[doc.raised_by, *approvers(doc.employee, doc.company)],
				_("{0} cannot be approved in the app: {1}. It needs a letter signed by the employee.").format(
					name, why_employee_cannot_decide(_employee(doc.employee), doc.submitted_at)
				),
				doc,
				desk=True,
			)


def approvers(employee, company, but=()) -> list:
	"""Holders of the approver role whose user permissions let them see this employee."""
	request = frappe.new_doc(DOCTYPE)
	request.update({"employee": employee, "company": company})
	return [
		user
		for user in approver_roles.holders(approver_roles.EMPLOYEE_CHANGE)
		if user not in but and frappe.has_permission(DOCTYPE, "read", doc=request, user=user)
	]


def _tell(users, message, doc, desk=False):
	"""In the app, and with ``desk`` in the desk's notifications too: the Director may have
	no employee record, and without one the app does not open."""
	from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

	from indian_hrms_compliance.hr.doctype.hrms_task.hrms_task import _safe_pwa_notification

	users = list(dict.fromkeys(u for u in users if u and u != frappe.session.user))
	for user in users:
		_safe_pwa_notification(to_user=user, message=message, ref_type=DOCTYPE, ref_name=doc.name)
	if desk and users:
		enqueue_create_notification(
			frappe.get_all("User", filters={"name": ("in", users)}, pluck="email"),
			{
				"type": "Alert",
				"document_type": DOCTYPE,
				"document_name": doc.name,
				"subject": frappe.utils.escape_html(message),
				"from_user": frappe.session.user,
			},
		)


def _tell_raised(doc):
	"""Whoever decides, the employee it is about, and for what HR raised the Director too."""
	emp = _employee(doc.employee)
	what = ", ".join(row.label for row in doc.changes)
	raiser = frappe.utils.get_fullname(frappe.session.user)
	if doc.waits_for == THE_EMPLOYEE:
		_tell(
			[emp.user_id],
			_("{0} (HR) asks to change your {1}. Approve or reject it in Profile Updates.").format(raiser, what),
			doc,
		)
		heads = approvers(doc.employee, doc.company)
		mds = [user for user in heads if is_md(user)]
		for users, said in (
			([user for user in heads if user not in mds], _("{0} asked to change {1} of {2}. The employee decides.")),
			(mds, _("{0} asked to change {1} of {2}. The employee decides, or you.")),
		):
			_tell(users, said.format(raiser, what, emp.employee_name), doc, desk=True)
	else:
		themselves = bool(emp.user_id) and approves_alone(emp.user_id)
		deciders = approvers(doc.employee, doc.company, but=() if themselves else (emp.user_id,))
		_tell(
			deciders,
			_("{0} asked to change {1} of {2}. It waits for your approval.").format(raiser, what, emp.employee_name),
			doc,
			desk=True,
		)
		_tell(
			[emp.user_id] if emp.user_id not in deciders else [],
			_("{0} asked to change your {1}. The HR Head or the Director decides. Tell HR if this is wrong.").format(
				raiser, what
			),
			doc,
		)
	_refresh_screens(doc)


def _tell_decided(doc):
	emp = _employee(doc.employee)
	what = ", ".join(row.label for row in doc.changes)
	if doc.status == "Approved":
		own, other = _("Your {0} was changed ({1})."), _("{0} of {2} was approved ({1}).")
	else:
		own, other = _("The change of your {0} was rejected ({1}). {3}"), _("{0} of {2} was rejected ({1}). {3}")
	args = (what, doc.name, emp.employee_name, doc.review_notes or "")
	_tell([emp.user_id], own.format(*args).strip(), doc)
	raiser = doc.raised_by or doc.owner
	if raiser != emp.user_id:
		_tell([raiser], other.format(*args).strip(), doc, desk=True)
	_refresh_screens(doc)


def _refresh_screens(doc):
	"""The employee's Profile Updates and every inbox the request may sit in."""
	from indian_hrms_compliance.api import _INBOX_CACHE_KEYS, _broadcast_hr_inbox_refresh, _pwa_refetch

	user = frappe.db.get_value("Employee", doc.employee, "user_id")
	if user:
		_pwa_refetch(["indian_hrms_compliance:my_profile_change_requests", *_INBOX_CACHE_KEYS], user=user)
	_broadcast_hr_inbox_refresh()
