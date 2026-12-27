# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""People are shown by their name and designation, not by their login.

A login is an email address. A field that names a person (approver, responsible person, decided
by) keeps the login as its value, and shows the name everywhere: `User` gives its full name as
the title of its links (setup.apply_property_setters), and the search below puts the
designation where Frappe puts the address.

The only fields that show the login are those which are about the login itself: the User ID of
an Employee, and the User fields of Frappe's own access records.

A person field of an HR document offers the active people of the document's company. A field that
names an approver offers only people with an employee record there, virtual ones included.
"""

import re

import frappe
from frappe import _
from frappe.query_builder.functions import Max
from frappe.utils import cint, cstr

APP = "indian_hrms_compliance"
# ERPNext's own documents with a person field that HR fills
OF_ERPNEXT = {"Employee", "Department"}
LOGIN_FIELDS = {("Employee", "user_id")}


def shows_login(doctype, fieldname) -> bool:
	"""Whether the field is about the login itself."""
	if (doctype, fieldname) in LOGIN_FIELDS:
		return True
	return fieldname == "user" and _is_of("frappe", doctype)


def may_see_login(doctype, fieldname) -> bool:
	"""Whether this user is shown the login there: only somebody who may change such records. Any
	other user can name the field in a search as well, and would get everybody's address."""
	return shows_login(doctype, fieldname) and bool(frappe.has_permission(doctype, "write"))


def is_ours(doctype) -> bool:
	return doctype in OF_ERPNEXT or _is_of(APP, doctype)


def _is_of(app, doctype) -> bool:
	module = doctype and frappe.db.get_value("DocType", doctype, "module", cache=True)
	return bool(module) and module in frappe.get_module_list(app)


@frappe.whitelist()
def search_link(doctype: str, txt: str = "", **kwargs):
	"""Frappe's search behind every link field; for a person the name and the designation."""
	from frappe.desk.search import search_link as search

	kwargs.pop("cmd", None)
	rows = frappe.call(search, doctype=doctype, txt=txt, **kwargs)
	if doctype != "User" or may_see_login(kwargs.get("reference_doctype"), kwargs.get("link_fieldname")):
		return rows
	return _by_name(rows, _company_in(kwargs.get("filters")))


def _by_name(rows, company=None) -> list:
	found = records([row["value"] for row in rows], company)
	shown = [(row, found.get(row["value"]) or frappe._dict()) for row in rows]
	names = dict(
		frappe.get_all(
			"User",
			{"name": ("in", [row["value"] for row in rows] or [""])},
			["name", "full_name"],
			as_list=True,
		)
	)
	seen = {}
	for row, record in shown:
		row["label"] = shown_name(names.get(row["value"]), record)
		row["description"] = cstr(record.designation)
		seen.setdefault((row["label"], row["description"]), []).append((row, record))
	for same in seen.values():
		if len(same) > 1:  # two people of one name and one designation: their employee numbers
			for row, record in same:
				row["description"] = ", ".join(filter(None, [record.designation, record.name]))
	return rows


def shown_name(full_name, record) -> str:
	"""A login made from an address alone has that address for a name: the employee's then."""
	for name in (cstr(full_name), cstr(record.employee_name)):
		if name and "@" not in name:
			return name
	return _("Name not available")


def refuse_address_as_name(doc, method=None):
	"""A person is shown by their name everywhere, so an address typed as the name would be shown
	everywhere. What a record had before does not stop its other changes."""
	# ERPNext's test helper names its people by their login
	if frappe.flags.in_test and not frappe.flags.get("check_names"):
		return
	for field in ("first_name", "middle_name", "last_name", "employee_name"):
		if "@" in cstr(doc.get(field)) and (doc.is_new() or doc.has_value_changed(field)):
			frappe.throw(
				_("{0} is the person's name, not an email address.").format(_(doc.meta.get_label(field))),
				title=_("Write the name"),
			)


def name_from_address(text) -> str:
	"""ravi.kumar12@example.com reads Ravi Kumar: a name to show until somebody writes the right one.
	Of a name with an address in it the name stays: "Ravi Kumar (rk@example.com)", and
	"ravi@example.com Kumar" reads Ravi Kumar."""
	before, address, after = re.match(r"(.*?)(\S*@\S*|$)(.*)", cstr(text).strip(), re.DOTALL).groups()
	before, after = (
		re.sub(r"\S*@\S*", " ", part).strip(" ()<>[]{},;:|/-\"'") for part in (before, after)
	)
	if re.search(r"[^\W\d_]", before):
		return " ".join(f"{before} {after}".split())
	made = [word.capitalize() for word in re.findall(r"[^\W\d_]+", address.split("@")[0])]
	known = {word.lower() for word in made}
	return " ".join([*made, *(word for word in after.split() if word.lower() not in known)]) or _(
		"Name not available"
	)


def name_instead_of_address(doc, method=None):
	"""validate of User: a login made from an address alone, by an invitation or a mail program, is
	shown by the name of its employee, or by one made from the address."""
	if frappe.flags.in_test and not frappe.flags.get("check_names"):
		return
	if "@" not in cstr(doc.full_name):
		return
	record = records([doc.name]).get(doc.name) or frappe._dict()
	name = cstr(record.employee_name)
	doc.first_name = name if name and "@" not in name else name_from_address(doc.full_name)
	doc.middle_name = doc.last_name = None
	doc.full_name = doc.first_name


def records(users, company=None) -> dict:
	"""{login: its active employee record}, the one in the company first, then the main one."""
	users = [user for user in set(users or []) if user]
	if not users:
		return {}
	found = {}
	for row in frappe.get_all(
		"Employee",
		filters={"user_id": ("in", users), "status": "Active"},
		fields=["name", "user_id", "employee_name", "designation", "company", "image"],
		order_by="creation",
	):
		if row.user_id not in found or (company and row.company == company != found[row.user_id].company):
			found[row.user_id] = row
	return found


def name_of(user) -> str:
	"""The name of whoever has this login, for a message; never the login."""
	return person(user).get("full_name") or _("Name not available")


def person(user) -> dict:
	"""Name, designation and photo of one login; empty for one that is not there."""
	full_name = user and frappe.db.get_value("User", user, "full_name")
	if not full_name:
		return {}
	record = records([user]).get(user) or frappe._dict()
	return {
		"full_name": shown_name(full_name, record),
		"designation": record.designation,
		"image": record.image,
	}


def _company_in(filters) -> str | None:
	filters = frappe.parse_json(filters) if isinstance(filters, str) and filters else filters
	if not isinstance(filters, dict):
		return None
	company, employee = filters.get("company"), filters.get("employee")
	if not company and isinstance(employee, str) and employee:
		company = frappe.db.get_value("Employee", employee, "company")
	return company if isinstance(company, str) else None


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def user_query(
	doctype, txt, searchfield, start, page_len, filters, reference_doctype=None, link_fieldname=None
):
	"""Who can be chosen in a person field. In an HR document: whoever works in its company (the
	form sends it), or for it by a User Permission, and can sign in. Everywhere else Frappe's own
	answer."""
	filters = frappe._dict(filters) if isinstance(filters, dict) else frappe._dict()
	if not is_ours(reference_doctype) or may_see_login(reference_doctype, link_fieldname):
		from frappe.core.doctype.user.user import user_query as of_frappe

		filters.pop("company", None)
		return of_frappe("User", txt, searchfield, start, page_len, filters)

	frappe.has_permission("User", "select", throw=True)
	if names_approver(link_fieldname):
		companies = _companies(filters, own=True)
		return people(txt, companies=companies, start=start, limit=page_len, let_into=companies is None)
	return people(txt, companies=_companies(filters), start=start, limit=page_len)


def names_approver(fieldname) -> bool:
	"""Whether the field names somebody who decides: only people with a record in the company."""
	return "approver" in cstr(fieldname) or fieldname == "reviewer"


def _companies(filters, own=False) -> list | None:
	"""The company of the document, or of its employee; else those the user is kept to. own: else
	those the user works in themselves, before anything is filled in."""
	if company := _company_in(filters):
		return [company]
	if own:
		mine = frappe.get_all(
			"Employee", {"user_id": frappe.session.user, "status": "Active"}, pluck="company", distinct=True
		)
		if mine:
			return mine
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions

	allowed = get_user_permissions(frappe.session.user).get("Company")
	return [row.get("doc") for row in allowed] if allowed else None


def _let_into(companies) -> list:
	"""Who works for these companies from another one of the group: a User Permission names the
	company, or one above it."""
	above = set()
	for company in companies:
		lft, rgt = frappe.db.get_value("Company", company, ["lft", "rgt"]) or (0, 0)
		above.update(frappe.get_all("Company", {"lft": ("<", lft), "rgt": (">", rgt)}, pluck="name"))
	rows = frappe.get_all(
		"User Permission",
		filters={
			"allow": "Company",
			"for_value": ("in", [*companies, *above] or [""]),
			"applicable_for": ("is", "not set"),
		},
		fields=["user", "for_value", "hide_descendants"],
	)
	return list({row.user for row in rows if row.for_value in companies or not row.hide_descendants})


def people(txt="", companies=None, start=0, limit=20, let_into=True) -> list:
	"""[(login, name, designation)] of the active employees who can sign in, by name. let_into:
	also who works for the companies by a User Permission, without a record there."""
	Employee, User = frappe.qb.DocType("Employee"), frappe.qb.DocType("User")
	query = (
		frappe.qb.from_(Employee)
		.join(User)
		.on(User.name == Employee.user_id)
		.select(User.name, User.full_name, Max(Employee.designation))
		.where((Employee.status == "Active") & (User.enabled == 1))
		.groupby(User.name, User.full_name)
		.orderby(User.full_name)
		.orderby(User.name)
		.limit(cint(limit) or 20)
		.offset(cint(start))
	)
	if companies is not None:
		works_there = Employee.company.isin(companies or [""])
		if let_into:
			works_there |= User.name.isin(_let_into(companies) or [""])
		query = query.where(works_there)
	if txt := cstr(txt).strip():
		like = f"%{txt}%"
		query = query.where(
			User.full_name.like(like)
			| Employee.employee_name.like(like)
			| Employee.designation.like(like)
			| Employee.name.like(like)
			| (User.name == txt)  # the desk checks a chosen value by searching for it
		)
	return query.run()
