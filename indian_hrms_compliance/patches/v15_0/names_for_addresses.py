# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""People whose name is an email address: a login made from an address alone, an employee or an
applicant entered that way. The name is shown everywhere, so the address was too. It becomes the
name another record of the person has, or one made from the address, with a comment on the
employee's record for HR to write the right one."""

import frappe
from frappe import _
from frappe.utils import cstr

from indian_hrms_compliance.hr.people import name_from_address

PARTS = ("first_name", "middle_name", "last_name")
# {the field a name is fetched from: its doctype}
SOURCES = {"employee_name": "Employee", "applicant_name": "Job Applicant", "full_name": "User"}


def execute():
	renamed = {}
	employees(renamed)
	logins(renamed)
	applications()
	applicants(renamed)
	copies(renamed)


def is_name(text) -> bool:
	return bool(cstr(text).strip()) and "@" not in text


def holding(doctype, fields, more=()):
	return frappe.get_all(
		doctype,
		or_filters=[[field, "like", "%@%"] for field in fields],
		fields=["name", *fields, *more],
	)


def name_of(row, *others) -> str:
	"""What is left of the name without the address; where it begins with the address, the first
	other name, else one made."""
	whole = " ".join(cstr(row.get(part)).strip() for part in PARTS if row.get(part)) or next(
		cstr(row[field]) for field in row if field != "name" and "@" in cstr(row[field])
	)
	other = next((name for name in others if is_name(name)), None)
	return other if other and "@" in whole.split()[0] else name_from_address(whole)


def write(doctype, name, new, full=None):
	values = {"first_name": new, "middle_name": None, "last_name": None}
	if full:
		values[full] = new
	frappe.db.set_value(doctype, name, values, update_modified=False)


def employees(renamed):
	for row in holding("Employee", (*PARTS, "employee_name"), ["user_id"]):
		login = row.pop("user_id")
		new = name_of(row, login and frappe.db.get_value("User", login, "full_name"))
		write("Employee", row.name, new, "employee_name")
		renamed[row.employee_name] = new
		frappe.get_doc("Employee", row.name).add_comment(
			"Comment",
			_(
				"The name of this employee was an email address. {0} stands in its place. Check it, "
				"and correct it by an Employee Profile Change Request."
			).format(frappe.bold(frappe.utils.escape_html(new))),
		)


def logins(renamed):
	for row in holding("User", (*PARTS, "full_name")):
		employee = frappe.db.get_value("Employee", {"user_id": row.name}, "employee_name")
		new = name_of(row, employee)
		write("User", row.name, new, "full_name")
		renamed.setdefault(row.full_name, new)


def applications():
	for row in holding("Employee Onboarding Application", PARTS):
		write("Employee Onboarding Application", row.name, name_of(row))


def applicants(renamed):
	for row in holding("Job Applicant", ("applicant_name",)):
		new = renamed.get(row.applicant_name) or name_from_address(row.applicant_name)
		frappe.db.set_value("Job Applicant", row.name, "applicant_name", new, update_modified=False)


def copies(renamed):
	"""The name as other documents hold it: of the person's record, or, where that is gone or was
	never named, what the same address became above. A field of another app is one of these only
	by its link to that record: an address may be the right name of something else there."""
	for doctype, field, link, source in name_fields():
		if link:
			frappe.db.sql(
				f"""update `tab{doctype}` d join `tab{SOURCES[source]}` s on s.name = d.`{link}`
				set d.`{field}` = s.`{source}`
				where d.`{field}` like '%%@%%' and s.`{source}` not like '%%@%%'"""
			)
		for value in frappe.get_all(
			doctype, {field: ("like", "%@%")}, pluck=field, distinct=True, order_by=None
		):
			frappe.db.set_value(
				doctype,
				{field: value},
				field,
				renamed.get(value) or name_from_address(value),
				update_modified=False,
			)


def name_fields():
	"""(doctype, field, the link it is of, the field of that record) of every copy of a name."""
	ours = set(frappe.get_module_list("indian_hrms_compliance"))
	for doctype, module in frappe.get_all(
		"DocType", {"issingle": 0, "is_virtual": 0}, ["name", "module"], as_list=True
	):
		if doctype in SOURCES.values() or not frappe.db.table_exists(doctype):
			continue
		meta = frappe.get_meta(doctype)
		for df in meta.fields:
			link, _dot, source = cstr(df.fetch_from).partition(".")
			if source not in SOURCES:
				if df.fieldname not in ("employee_name", "applicant_name"):
					continue
				link, source = "employee", "employee_name"
			target = meta.get_field(link)
			if not (target and target.fieldtype == "Link" and target.options == SOURCES[source]):
				if module not in ours:
					continue
				link = None
			if df.fieldtype in ("Data", "Read Only", "Small Text") and frappe.db.has_column(
				doctype, df.fieldname
			):
				yield doctype, df.fieldname, link, source
