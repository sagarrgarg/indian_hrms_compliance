# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What an employee sees of the records of others.

Frappe keeps a person to their own records through User Permissions. Three gaps are closed here:

- a User Permission on an employee takes in everybody below them in the reporting lines, so a
  manager could open the payslips, tax papers and grievances of the team (OWN);
- a login without a User Permission saw everybody's records of every kind (TEAM);
- HR of one company saw the punches and the erasure requests of all: a User Permission on a company
  is held against the Company field, and those records have none (NO_COMPANY).

The first two apply to whoever may read the document only because they are an employee, or a leave
or expense approver. HR, accounts and any other role a site gives read to are kept to their User
Permissions, as before. A document shared with somebody, as a request is with its approver,
stays open to them: Frappe adds shares on its own.
"""

from functools import wraps

import frappe
from frappe import _
from frappe.permissions import AUTOMATIC_ROLES, get_valid_perms
from frappe.utils.caching import request_cache

from indian_hrms_compliance.hr.doctype.employee_document_type.employee_document_type import PAPERS
from indian_hrms_compliance.hr.employee_records import BELOW, NO_COMPANY, OWN, TEAM, WRITTEN_BY

# what accounts pay, whether or not the site gives their roles read
PAID_BY_ACCOUNTS = {"Expense Claim", "Employee Advance"}
ACCOUNTS = {"Accounts User", "Accounts Manager"}
# roles that make nobody more than an employee
ORDINARY = {*AUTOMATIC_ROLES, "Employee", "Employee Self Service", "Leave Approver", "Expense Approver"}


@request_cache
def as_employee_only(doctype: str, user: str) -> bool:
	"""Whether nothing but being an employee (or an approver) lets the user read the doctype."""
	if user == "Administrator":
		return False
	if doctype in PAID_BY_ACCOUNTS and not ACCOUNTS.isdisjoint(frappe.get_roles(user)):
		return False
	giving = {p.role for p in get_valid_perms(doctype, user) if p.read and not p.permlevel}
	return giving <= ORDINARY


@request_cache
def own(user: str) -> frozenset:
	return frozenset(frappe.get_all("Employee", filters={"user_id": user}, pluck="name"))


@request_cache
def team(user: str) -> frozenset:
	"""The user's own records and everybody below them."""
	from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import team_of

	return frozenset(team_of(own(user)))


def seen(doctype: str, user: str) -> frozenset:
	"""The employees whose records of this kind the user sees: for TEAM also whoever a User
	Permission names, as for an assistant who keeps the attendance of somebody else's team."""
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions

	if doctype in OWN:
		return own(user)
	named = {
		row.get("doc")
		for row in get_user_permissions(user).get("Employee") or []
		if row.get("applicable_for") in (None, "", doctype)
	}
	return team(user) | named


def companies_of(user: str, doctype: str) -> set:
	"""The companies User Permissions limit the user to in this doctype; empty without a limit."""
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions

	return {
		row.get("doc")
		for row in get_user_permissions(user).get("Company") or []
		if row.get("applicable_for") in (None, "", doctype)
	}


def query_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	if not as_employee_only(doctype, user):
		companies = doctype in NO_COMPANY and companies_of(user, doctype)
		if not companies:
			return ""
		companies = ", ".join(frappe.db.escape(company) for company in sorted(companies))
		return f"""`tab{doctype}`.`{NO_COMPANY[doctype]}` in (
			select name from `tabEmployee` where company in ({companies}) or user_id = {frappe.db.escape(user)})"""
	if doctype not in OWN and doctype not in TEAM:
		return ""
	rules = []
	names = seen(doctype, user)
	if names:
		field = OWN.get(doctype) or TEAM[doctype]
		rules.append(f"`tab{doctype}`.`{field}` in ({', '.join(frappe.db.escape(n) for n in sorted(names))})")
	if doctype in WRITTEN_BY:
		rules.append(f"`tab{doctype}`.`{WRITTEN_BY[doctype]}` = {frappe.db.escape(user)}")
	return f"({' or '.join(rules)})" if rules else "1=0"


def has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	if not as_employee_only(doc.doctype, user):
		employee = doc.get(NO_COMPANY.get(doc.doctype, ""))
		companies = employee and companies_of(user, doc.doctype)
		return (
			not companies
			or frappe.db.get_value("Employee", employee, "company", cache=True) in companies
			or employee in own(user)
		)
	if doc.doctype not in OWN and doc.doctype not in TEAM:
		return True
	employee = doc.get(OWN.get(doc.doctype) or TEAM[doc.doctype])
	if not employee:
		return True  # a new form, before the employee is chosen
	if doc.doctype in WRITTEN_BY and doc.get(WRITTEN_BY[doc.doctype]) == user:
		return True
	return employee in seen(doc.doctype, user)


def guard_company(doc, method=None):
	"""validate of every document that names an employee: whoever is limited to some companies
	writes about the people of those only. Frappe checks the right to create before the server
	fills in the company of the employee, so a request without a company passed that check."""
	user = frappe.session.user
	if doc.flags.ignore_permissions or frappe.flags.in_migrate or user == "Administrator":
		return
	fieldname = {**OWN, **TEAM, **BELOW}.get(doc.doctype, "employee")
	df = doc.meta.get_field(fieldname)
	employee = df and df.options == "Employee" and doc.get(fieldname)
	if not employee or not (doc.is_new() or doc.has_value_changed(fieldname)) or employee in own(user):
		return

	limits = companies_of(user, doc.doctype)
	company = limits and frappe.db.get_value("Employee", employee, "company")
	if company and company not in limits:
		frappe.throw(_("You do not look after {0}.").format(company), frappe.PermissionError)


def own_team_only(execute, doctype="Employee"):
	"""Around the execute of a report the Employee role may run: rows of the employees the user
	sees. The chart and the totals go too, unless every row is of these employees: they are worked
	out over everybody. The rows of a report are read past permissions. ``doctype`` is what the
	report lists."""

	@wraps(execute)
	def limited(filters=None):
		result = execute(filters)
		user = frappe.session.user
		if not as_employee_only(doctype, user):
			return _readable_rows(result)
		names = seen("Employee", user)
		if all(employee in names for employee in _employees_of(result)):
			return result
		return _rows_of(result, names)

	return limited


def readable_only(execute):
	"""Around the execute of a report that reads past permissions and whose rows Frappe cannot
	judge: they name the employee and the company, not the department or the branch."""

	@wraps(execute)
	def limited(filters=None):
		return _readable_rows(execute(filters))

	return limited


def narrowed(user: str) -> frozenset | None:
	"""The employees of whoever User Permissions keep to less than a company: a department, a
	branch, certain people. None for everybody else. A company alone is held against the Company
	filter: the register of a month keeps whoever moved to a sister company since."""
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions

	if _narrowing_doctypes().isdisjoint(get_user_permissions(user)):
		return None
	return frozenset(frappe.get_list("Employee", pluck="name", limit_page_length=0, user=user))


def _narrowing_doctypes() -> set:
	links = {df.options for df in frappe.get_meta("Employee").get_link_fields() if not df.ignore_user_permissions}
	return {"Employee", *links} - {"Company"}


@request_cache
def people_of_hr(user: str) -> frozenset | None:
	"""The employees whose requests an HR user decides, when User Permissions keep them to less
	than a company; None for no such limit. The permission on one's own record, which ERPNext
	gives a login together with the employee, is not one: nobody decides about themselves, and
	the requests would wait for good without anybody seeing them."""
	rows = frappe.get_all(
		"User Permission",
		filters={"user": user, "allow": ("in", sorted(_narrowing_doctypes()))},
		fields=["allow", "for_value"],
	)
	mine = own(user)
	if all(row.allow == "Employee" and row.for_value in mine for row in rows):
		return None
	return narrowed(user)


def looks_after(doc, user=None) -> bool:
	"""Whether User Permissions leave the company and the employee of a record to this HR user."""
	from indian_hrms_compliance.api import _hr_company_scope

	user = user or frappe.session.user
	scope, people = _hr_company_scope(user), people_of_hr(user)
	return (scope is None or doc.get("company") in scope) and (
		people is None or doc.get("employee") in people
	)


def _readable_rows(result):
	names = narrowed(frappe.session.user)
	if names is None or all(employee in names for employee in _employees_of(result) if employee):
		return result
	return _rows_of(result, names)


def _rows_of(result, names):
	"""The rows of these employees, without the chart and the totals."""
	columns, data = result[0], result[1] or []
	return columns, [
		row for row, employee in zip(data, _employees_of(result), strict=True) if employee in names
	]


def _employees_of(result) -> list:
	columns, data = result[0], result[1] or []
	at = next((i for i, column in enumerate(columns) if _is_employee_column(column)), None)
	return [row.get("employee") if isinstance(row, dict) else (at is not None and row[at]) for row in data]


def within_companies(execute):
	"""Around the execute of a report without a Company column. By that column Frappe drops the
	rows of other companies for whoever is limited to some by User Permissions; without it the
	limit is on the Company filter: one of theirs, and theirs without asking if it is only one."""

	@wraps(execute)
	def limited(filters=None):
		return _readable_rows(execute(with_own_company(filters)))

	return limited


def with_own_company(filters):
	"""The filters with a company the user may see; refused when they name another one."""
	from indian_hrms_compliance.api import _hr_company_scope

	scope = _hr_company_scope(frappe.session.user)
	if scope is None:
		return filters
	filters = frappe._dict(filters or {})
	if not filters.company and len(scope) > 1:
		frappe.throw(_("Choose the Company first."))
	filters.company = filters.company or scope[0]
	if filters.company not in scope:
		frappe.throw(
			_("You do not have access to company {0}.").format(filters.company), frappe.PermissionError
		)
	return filters


def whole_company_only():
	"""For what cannot be split by employee: a return of the company, a payroll run."""
	if people_of_hr(frappe.session.user) is not None:
		frappe.throw(
			_("This is for the whole company, and your User Permissions show you only some of its employees."),
			frappe.PermissionError,
		)


def only_readable(filters: dict, field: str = "name") -> dict:
	"""The filters of a query that reads past permissions, kept to the people of an HR user who
	looks after less than a company."""
	names = people_of_hr(frappe.session.user)
	return filters if names is None else {**filters, field: ("in", sorted(names) or [""])}


def may_be_read(Employee):
	"""Of a query on Employee, the records the user may read. ERPNext's build_qb_match_conditions
	compares the manager, and not the employee, where a User Permission names employees."""
	return Employee.name.isin(frappe.get_list("Employee", pluck="name", limit_page_length=0) or [""])


def _is_employee_column(column) -> bool:
	if isinstance(column, dict):
		return column.get("options") == "Employee" and column.get("fieldtype") == "Link"
	return ":Link/Employee" in column


# --------------------------------------------------------------------------- #
# The app's notifications: for the person they were sent to, whatever roles others hold
# --------------------------------------------------------------------------- #
def notification_conditions(user=None, doctype=None) -> str:
	user = user or frappe.session.user
	return "" if user == "Administrator" else f"`tabPWA Notification`.to_user = {frappe.db.escape(user)}"


def notification_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	return user == "Administrator" or doc.get("to_user") == user


# --------------------------------------------------------------------------- #
# The private fields of the Employee record
# --------------------------------------------------------------------------- #
PRIVATE_LEVEL = 1
# bank, identity numbers, home, family and health: for HR. The app shows people their own.
PRIVATE_FIELDS = (
	"ctc",
	"salary_currency",
	"salary_mode",
	"payroll_cost_center",
	"pan_number",
	"aadhaar_number",
	"aadhaar_last_4",
	"provident_fund_account",
	"uan_number",
	"uan_aadhaar_linked",
	"uan_linking_date",
	"uan_seeding_status",
	"uan_seeding_attempts",
	"esic_ip_number",
	"esic_dispensary",
	"nps_pran",
	"eps_member",
	"eps_exclusion_reason",
	"earlier_epf_member",
	"earlier_eps_member",
	"previous_pf_account_number",
	"scheme_certificate_number",
	"previous_employment_doj",
	"previous_employment_doe",
	"ppo_number",
	"is_international_worker",
	"country_of_origin",
	"bank_name",
	"bank_ac_no",
	"ifsc_code",
	"micr_code",
	"iban",
	"approved_bank_key",
	"current_address",
	"current_accommodation_type",
	"permanent_address",
	"permanent_address_same_as_current",
	"permanent_accommodation_type",
	"marital_status",
	"father_or_husband_name",
	"father_spouse_relation",
	"family_background",
	"family_members",
	"health_details",
	"health_insurance_provider",
	"health_insurance_no",
	"differently_abled",
	"documents",
	*PAPERS,
	"passport_number",
	"valid_upto",
	"date_of_issue",
	"place_of_issue",
	"reason_for_leaving",
	"feedback",
	"new_workplace",
	"leave_encashed",
	"encashment_date",
)


def file_permission(doc, ptype=None, user=None, debug=False) -> bool:
	"""has_permission of File. Frappe opens a file to whoever opens the record it hangs on, so a
	manager could read the identity papers and the signed appointment letter, with the pay in it,
	of the team. The files of an Employee are for who sees the private fields, and the person. The
	photo stays with the record."""
	user = user or frappe.session.user
	if doc.attached_to_doctype != "Employee" or not doc.is_private or user == "Administrator":
		return True
	if doc.owner == user or doc.attached_to_name in own(user):
		return True
	if PRIVATE_LEVEL in frappe.get_meta("Employee").get_permlevel_access("read", user=user):
		return True
	return bool(doc.file_url) and doc.file_url == frappe.db.get_value(
		"Employee", doc.attached_to_name, "image"
	)


def hide_private_fields():
	"""after_migrate and after_install: put the private fields a level up. A site that moved
	one of them to a level of its own keeps it."""
	from frappe.custom.doctype.property_setter.property_setter import make_property_setter

	meta = frappe.get_meta("Employee")
	for fieldname in PRIVATE_FIELDS:
		field = meta.get_field(fieldname)
		if field and not field.permlevel:
			make_property_setter(
				"Employee", fieldname, "permlevel", PRIVATE_LEVEL, "Int", validate_fields_for_doctype=False
			)


def let_hr_see_private_fields():
	"""Once, before the fields move: every role that reads the Employee record for its work keeps
	reading, or writing, all of it."""
	from frappe.permissions import add_permission, update_permission_property

	for rule in get_valid_perms("Employee", roles=frappe.get_all("Role", pluck="name")):
		if rule.permlevel or not rule.read or rule.role in ORDINARY:
			continue
		if frappe.db.exists(
			"Custom DocPerm", {"parent": "Employee", "role": rule.role, "permlevel": PRIVATE_LEVEL}
		):
			continue
		add_permission("Employee", rule.role, PRIVATE_LEVEL)
		if rule.write:
			update_permission_property("Employee", rule.role, PRIVATE_LEVEL, "write", 1)
