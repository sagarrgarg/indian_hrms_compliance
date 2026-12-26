# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Mail addresses do not leave the HR documents where Frappe itself would show them: in a file,
in the history of a form, in a search result and in a message.

The address of somebody with a login becomes the name, any other one is covered. The User ID of
an employee stays. A System Manager, who looks after the logins, gets files and messages as they
are. On the forms themselves public/js/utils/addresses.js covers the contact fields."""

import json
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, cstr, escape_html

from indian_hrms_compliance.hr.people import is_ours, records, shown_name, shows_login

COVERED = "••••••••"
ADDRESS = re.compile(r"[\w.+'%-]+@[\w-]+(?:\.[\w-]+)+")
_FLAG = "_ihc_covers_addresses"


def looks_after_logins() -> bool:
	return "System Manager" in frappe.get_roles()


def holds_address(df) -> bool:
	"""A contact address, or the login of a person."""
	if not df or shows_login(df.parent, df.fieldname):
		return False
	return df.options == "Email" or (df.fieldtype == "Link" and df.options == "User")


def names_in(texts) -> dict:
	"""{address in lower case: the name}, for the addresses in these texts that are logins."""
	found = {address.lower() for text in texts if "@" in text for address in ADDRESS.findall(text)}
	if not found:
		return {}
	users = frappe.get_all(
		"User",
		or_filters={"name": ("in", list(found)), "email": ("in", list(found))},
		fields=["name", "email", "full_name"],
	)
	employees = records([user.name for user in users if "@" in cstr(user.full_name)])
	names = {}
	for user in users:
		name = shown_name(user.full_name, employees.get(user.name) or frappe._dict())
		names[user.name.lower()] = names[cstr(user.email).lower()] = name
	return names


def cover(text, names, others=COVERED):
	"""The text with a name for every login in it. `others`: what an address of nobody here
	becomes; None leaves it."""
	return ADDRESS.sub(
		lambda found: names.get(found[0].lower()) or (found[0] if others is None else others), text
	)


# --- in a file -----------------------------------------------------------------------------


def install():
	"""before_request and before_job: wrap Frappe's own functions once per worker process. Both
	exports of a list or a report end in one of two writers, in the request and in the job."""
	from frappe.desk import query_report, reportview, utils
	from frappe.desk.form import load
	from frappe.utils import xlsxutils

	_wrap(reportview, "_export_query", _of_hr)
	_wrap(query_report, "_export_query", _of_hr)
	_wrap(utils, "get_csv_bytes", _written)
	_wrap(xlsxutils, "make_xlsx", _written)
	_wrap(load, "get_docinfo", _with_history)


def _wrap(module, name, maker):
	original = getattr(module, name, None)
	if original is None or getattr(original, _FLAG, False):
		return
	wrapper = maker(original)
	if original in frappe.whitelisted:  # get_docinfo is called by its name too
		wrapper = frappe.whitelist()(wrapper)
	setattr(wrapper, _FLAG, True)
	setattr(module, name, wrapper)


def _of_hr(original):
	def _export_query(form_params, *args, **kwargs):
		about = form_params.get("doctype") or frappe.db.get_value(
			"Report", form_params.get("report_name"), "ref_doctype"
		)
		if looks_after_logins() or not is_ours(about):
			return original(form_params, *args, **kwargs)
		frappe.flags.addresses_covered = True
		try:
			return original(form_params, *args, **kwargs)
		finally:
			frappe.flags.addresses_covered = False

	return _export_query


def _written(original):
	def write(data, *args, **kwargs):
		return original(rows_covered(data) if frappe.flags.addresses_covered else data, *args, **kwargs)

	return write


def rows_covered(rows) -> list:
	"""Rows of a file, the header among them: the column User ID stays."""
	rows = [list(row) for row in rows]
	names = names_in(value for row in rows for value in row if isinstance(value, str))
	stays, titles = set(), {"User ID", _("User ID")}
	for row in rows:
		stays.update(at for at, value in enumerate(row) if isinstance(value, str) and value in titles)
		for at, value in enumerate(row):
			if at not in stays and isinstance(value, str) and "@" in value:
				row[at] = cover(value, names)
	return rows


@frappe.whitelist()
def download_template(
	doctype: str,
	export_fields: str | dict | None = None,
	export_records: str | None = None,
	export_filters: str | dict | list | None = None,
	file_type: str = "CSV",
):
	"""Frappe's file for Data Import. It is read in again, so a name in place of a login would
	be refused: with records in it, the columns of addresses are left out."""
	from frappe.core.doctype.data_import.data_import import download_template as of_frappe

	fields = frappe.parse_json(export_fields)
	if (
		export_records != "blank_template"
		and isinstance(fields, dict)
		and is_ours(doctype)
		and not looks_after_logins()
	):
		meta = frappe.get_meta(doctype)
		for table, names in fields.items():
			df = None if table == doctype else meta.get_field(table)
			columns = meta if table == doctype else df and frappe.get_meta(df.options)
			if columns and isinstance(names, list):
				fields[table] = [name for name in names if not holds_address(columns.get_field(name))]
	return of_frappe(
		doctype,
		export_fields=fields,
		export_records=export_records,
		export_filters=export_filters,
		file_type=file_type,
	)


# --- in the history of a form, and in a search -----------------------------------------------


def _with_history(original):
	def get_docinfo(
		doc: Document | dict | str | None = None,
		doctype: str | None = None,
		name: str | int | None = None,
	):
		out = original(doc, doctype, name)
		docinfo = frappe.response.get("docinfo")
		if docinfo and is_ours(docinfo.get("doctype")):
			_cover_history(docinfo)
		return out

	return get_docinfo


def _cover_history(docinfo):
	versions = [row for row in docinfo.get("versions") or [] if "@" in cstr(row.get("data"))]
	messages = docinfo.get("automated_messages") or []
	names = names_in(
		[row.data for row in versions]
		+ [cstr(row.get(part)) for row in messages for part in ("recipients", "cc", "bcc")]
	)
	for row in versions:
		data = json.loads(row.data)
		for change in data.get("changed") or []:
			if not shows_login(docinfo.get("doctype"), change[0]):
				change[1:] = _covered(change[1:], names)
		for part in ("row_changed", "added", "removed"):
			if data.get(part):
				data[part] = _covered(data[part], names)
		row.data = json.dumps(data)
	for row in messages:  # "Notification sent to ..."
		for part in ("recipients", "cc", "bcc"):
			if row.get(part):
				row[part] = cover(row[part], names)


def _covered(value, names):
	if isinstance(value, str):
		return cover(value, names)
	if isinstance(value, list):
		return [_covered(part, names) for part in value]
	if isinstance(value, dict):
		return {key: _covered(part, names) for key, part in value.items()}
	return value


@frappe.whitelist()
def search(text: str, start: int = 0, limit: int = 20, doctype: str = ""):
	"""Frappe's search over everything: a document is found by its address and does not show it."""
	from frappe.utils.global_search import search as of_frappe

	rows = of_frappe(text, start=cint(start), limit=cint(limit), doctype=doctype) or []
	ours = [row for row in rows if "@" in cstr(row.content) and is_ours(row.doctype)]
	names = names_in([row.content for row in ours])
	for row in ours:
		row.content = cover(row.content, names)
	return rows


# --- in a message ----------------------------------------------------------------------------

MESSAGES = ("_server_messages", "_error_message", "exception", "exc")


def name_people(response, request):
	"""after_request: Frappe's own messages ("User ... does not have access to this document")
	carry the login. An address that is nobody's login is what the user typed, and stays."""
	if (
		response.mimetype != "application/json"
		or response.is_streamed
		or frappe.session.user == "Guest"  # who may not learn whose an address is
	):
		return
	body = response.get_data()
	if b"@" not in body or (response.status_code < 400 and b'"_server_messages"' not in body):
		return
	data = json.loads(body)
	texts = {key: data[key] for key in MESSAGES if isinstance(data, dict) and isinstance(data.get(key), str)}
	if not any("@" in text for text in texts.values()) or looks_after_logins():
		return
	# into HTML, and into JSON that is packed in a string of JSON
	names = {
		address: escape_html(name).replace("\\", "") for address, name in names_in(texts.values()).items()
	}
	if names:
		data.update({key: cover(text, names, others=None) for key, text in texts.items()})
		response.set_data(json.dumps(data))
