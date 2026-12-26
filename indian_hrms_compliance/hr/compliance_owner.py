# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who looks after a return, a payment or a company document.

A KRA lists the kinds it handles (its Returns and Documents), and whoever holds the KRA looks
after them. Giving the KRA to somebody else hands over everything open. Where no KRA handles a
kind, it is the person on the Compliance Return Definition. HR may name another person on one
record. With none of these, HR gets the reminders.
"""

import frappe
from frappe import _
from frappe.permissions import get_doc_permissions
from frappe.utils import cint, getdate, today

from indian_hrms_compliance.hr import work
from indian_hrms_compliance.hr.virtual_employee import virtual_records_of

FILING = "Compliance Filing"
DOCUMENT = "Company Document"
DEFINITION = "Compliance Return Definition"
KIND_FIELD = {FILING: "return_type", DOCUMENT: "document_type"}
OPEN_FILING = ("Pending", "In Progress")
OWNER_FIELDS = ("kra", "employee", "employee_name", "responsible_person")
HR_ROLES = {"HR Manager", "HR User", "System Manager"}


def kra_for(company: str, kind: str) -> str | None:
	"""The KRA that handles this kind for this company. There is one at most: kra.py."""
	rows = frappe.db.sql(
		"""
		SELECT k.name FROM `tabKRA` k
		JOIN `tabKRA Compliance Type` t ON t.parent = k.name AND t.parenttype = 'KRA'
		WHERE k.status = 'Active' AND t.for_company = %s AND t.compliance_type = %s
		ORDER BY k.creation LIMIT 1
		""",
		(company, kind),
	)
	return rows[0][0] if rows else None


def whose(company: str, kind: str, due=None, state: str | None = None) -> dict:
	"""{kra, employee, responsible_person} of something of this kind. ``due``: a return is for
	whoever holds the KRA on its due date, one that is late for whoever holds it now."""
	kra = kra_for(company, kind)
	if kra:
		employee = work.responsible(kra, max(getdate(today()), getdate(due or today())))
		return {"kra": kra, "employee": employee, "responsible_person": _login_of(employee)}
	user = _login(
		frappe.db.get_value(
			DEFINITION,
			{"company": company, "return_type": kind, **({"state": state} if state else {})},
			"responsible_person",
		)
	)
	return {"kra": None, "employee": _employee_of(user, company), "responsible_person": user}


def _login(user) -> str | None:
	"""The user, when they can still sign in."""
	return user if user and frappe.db.get_value("User", user, "enabled") else None


def _login_of(employee) -> str | None:
	"""The user of the employee. A virtual record is the same person as the real one."""
	if not employee:
		return None
	row = frappe.db.get_value("Employee", employee, ["user_id", "virtual_of"], as_dict=True)
	user = row.user_id or (row.virtual_of and frappe.db.get_value("Employee", row.virtual_of, "user_id"))
	return _login(user)


def _employee_of(user, company) -> str | None:
	if not user:
		return None
	people = frappe.get_all(
		"Employee", filters={"user_id": user, "status": "Active"}, fields=["name", "company"]
	)
	people.sort(key=lambda row: row.company != company)
	return people[0].name if people else None


def set_owner(doc):
	"""validate of a filing that is open, or of a document that is not closed. A person HR
	writes on it stays; taking the name off gives it back to the KRA."""
	before = doc.get_doc_before_save()
	if not before or (doc.responsible_person or None) != (before.responsible_person or None):
		doc.named_by_hand = 1 if doc.responsible_person else 0
	due = doc.due_date if doc.doctype == FILING else None
	found = whose(doc.company, doc.get(KIND_FIELD[doc.doctype]), due, doc.get("state"))
	if cint(doc.named_by_hand):
		found["employee"] = _employee_of(doc.responsible_person, doc.company)
		found["responsible_person"] = doc.responsible_person
	doc.update(_with_name(found))


def _with_name(found) -> dict:
	"""The name goes with the employee: a fetched field follows only when the form is saved."""
	employee = found.get("employee")
	found["employee_name"] = (
		frappe.db.get_value("Employee", employee, "employee_name", cache=True) if employee else None
	)
	return found


def refresh(companies=None) -> int:
	"""Everything open goes to whoever looks after it now. Runs before the daily reminders, and
	when a KRA changes hands or the kinds it handles change. Returns how many moved."""
	if companies is not None and not companies:
		return 0
	moved = 0
	known = {}
	for doctype, open_rows in (
		(FILING, {"filing_status": ("in", OPEN_FILING)}),
		(DOCUMENT, {"status": ("!=", "Closed")}),
	):
		filing = doctype == FILING
		filters = dict(open_rows)
		if companies is not None:
			filters["company"] = ("in", list(companies))
		fields = ["name", "company", f"{KIND_FIELD[doctype]} as kind", "named_by_hand", *OWNER_FIELDS]
		if filing:
			fields += ["due_date", "state"]
		for row in frappe.get_all(doctype, filters=filters, fields=fields):
			due = max(getdate(row.due_date), getdate(today())) if filing else None
			key = (row.company, row.kind, due, row.get("state"))
			if key not in known:
				known[key] = whose(*key)
			now = {**known[key], "named_by_hand": 0}
			# somebody named by hand who can no longer sign in looks after nothing
			if row.named_by_hand and _login(row.responsible_person):
				now.update(
					employee=row.employee, responsible_person=row.responsible_person, named_by_hand=1
				)
			_with_name(now)
			if all((row[field] or None) == (value or None) for field, value in now.items()):
				continue
			if filing and (row.responsible_person or None) != now["responsible_person"]:
				# the new person hears of it with the next reminders, whatever the old one got
				now["last_reminder_sent_on"] = None
				_close_todos(row.name, row.responsible_person)
			# modified changes too: a form open with the old person on it must not write them back
			frappe.db.set_value(doctype, row.name, now)
			moved += 1
	return moved


def companies_of(kras) -> set:
	"""The companies these KRAs handle something for."""
	return set(
		frappe.get_all(
			"KRA Compliance Type",
			filters={"parent": ("in", list(kras) or [""]), "parenttype": "KRA"},
			pluck="for_company",
		)
	)


def kinds_changed(kra, before=None):
	"""A KRA was given other kinds, archived, or answers to somebody else: what is due goes on
	the calendar, and everything open goes to whoever looks after it now."""
	from indian_hrms_compliance.overrides.compliance_calendar import start_returns

	had = {(row.compliance_type, row.for_company) for row in before.compliance_types} if before else set()
	has = {(row.compliance_type, row.for_company) for row in kra.compliance_types}
	if kra.status == "Active":
		returns = {}
		for kind, company in sorted(has):
			if frappe.db.get_value("Compliance Type", kind, "kind") == "Return":
				returns.setdefault(company, []).append(kind)
		for company, kinds in returns.items():
			start_returns(company, kinds)
	refresh({company for _kind, company in had | has})


def overview(kra) -> list:
	"""For the KRA form: each kind it handles, what of it is open and when it is due next."""
	rows = []
	for row in kra.compliance_types:
		is_return = row.kind == "Return"
		if is_return:
			found = frappe.get_all(
				FILING,
				filters={
					"company": row.for_company,
					"return_type": row.compliance_type,
					"filing_status": ("in", OPEN_FILING),
				},
				fields=["name", "period_label as label", "due_date as day"],
				order_by="due_date",
			)
		else:
			found = frappe.get_all(
				DOCUMENT,
				filters={
					"company": row.for_company,
					"document_type": row.compliance_type,
					"status": ("!=", "Closed"),
				},
				fields=["name", "title as label", "valid_till as day"],
			)
			found.sort(key=lambda doc: (doc.day is None, str(doc.day)))
		rows.append(
			{
				"kind": row.compliance_type,
				"company": row.for_company,
				"doctype": FILING if is_return else DOCUMENT,
				"count": len(found),
				"next": found[0] if found else None,
				# a return nobody has given due dates never comes on the calendar
				"no_dates": is_return
				and not frappe.db.exists(
					DEFINITION,
					{"company": row.for_company, "return_type": row.compliance_type, "applicable": 1},
				),
			}
		)
	return rows


def _close_todos(filing, user):
	for todo in frappe.get_all(
		"ToDo",
		filters={
			"reference_type": FILING,
			"reference_name": filing,
			"allocated_to": user or "",
			"status": "Open",
		},
		pluck="name",
	):
		frappe.db.set_value("ToDo", todo, "status", "Closed")


# ----------------------------------------------------------------------- who sees it


def _is_hr(user) -> bool:
	return user == "Administrator" or bool(HR_ROLES & set(frappe.get_roles(user)))


def may_change(doc) -> bool:
	"""Whether the user may change the record itself. Asked while a form loads, so without
	Frappe's message that they may not."""
	return bool(get_doc_permissions(doc, ptype="write").get("write"))


def kras_around(user) -> set:
	"""The KRAs the user does, stands in for, or is accountable for."""
	kras = set()
	for employee in frappe.get_all("Employee", filters={"user_id": user, "status": "Active"}, pluck="name"):
		for record in (employee, *virtual_records_of(employee)):
			kras |= work.kras_around(record)
	return kras


def looks_after(doc, user=None) -> bool:
	"""Whether it is the user's to do: named on it, or one of the people of its KRA."""
	user = user or frappe.session.user
	if doc.get("responsible_person") == user:
		return True
	return bool(doc.get("kra")) and doc.get("kra") in kras_around(user)


def may_act(doc) -> bool:
	"""HR, and whoever looks after it, say that it is filed or renewed."""
	return may_change(doc) or looks_after(doc)


def check_may_act(doc):
	if not may_act(doc):
		frappe.throw(
			_("Only HR or whoever looks after {0} does this.").format(doc.name), frappe.PermissionError
		)


def take_file(doc, field, url):
	"""The copy sent with a button: the user's own private upload, or on this record already. A
	link to somebody else's private file would otherwise open it to all who may see the record."""
	files = frappe.get_all(
		"File",
		filters={"file_url": url},
		fields=["name", "owner", "is_private", "attached_to_doctype", "attached_to_name"],
	)
	if any((row.attached_to_doctype, row.attached_to_name) == (doc.doctype, doc.name) for row in files):
		return
	mine = next(
		(row for row in files if row.owner == frappe.session.user and not row.attached_to_name), None
	)
	if not mine:
		frappe.throw(_("Upload the copy here."), frappe.PermissionError)
	if not mine.is_private:
		frappe.throw(_("Upload the copy as a private file."))
	frappe.db.set_value(
		"File",
		mine.name,
		{"attached_to_doctype": doc.doctype, "attached_to_name": doc.name, "attached_to_field": field},
	)


def has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	"""HR by their roles. Anybody else reads what they look after; they change it with the
	buttons only, which check for themselves."""
	user = user or frappe.session.user
	if _is_hr(user):
		return True
	return ptype in (None, "read", "select", "print") and looks_after(doc, user)


def _conditions(doctype, user) -> str:
	user = user or frappe.session.user
	if _is_hr(user):
		return ""
	mine = f"`tab{doctype}`.responsible_person = {frappe.db.escape(user)}"
	kras = kras_around(user)
	if kras:
		mine += f" OR `tab{doctype}`.kra IN ({', '.join(frappe.db.escape(k) for k in sorted(kras))})"
	return f"({mine})"


def filing_conditions(user=None) -> str:
	return _conditions(FILING, user)


def document_conditions(user=None) -> str:
	return _conditions(DOCUMENT, user)
