# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR Command Centre: the one payload behind the desk page HR runs the employee lifecycle from.

Plan, hire, people, attendance, expenses, payroll, exit and statutory dues each show a handful
of figures, and everything that is waiting on someone is collected in one list.

Every figure is a count or a sum over documents and carries the filters it was worked out
from, so the list it opens is the list it counted. The payload is kept for ten minutes per set
of filters; the page shows when it was built and offers a refresh.
"""

from datetime import date, datetime
from functools import partial

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_months,
	cint,
	date_diff,
	flt,
	format_datetime,
	get_datetime,
	get_first_day,
	get_fullname,
	get_last_day,
	getdate,
	now_datetime,
)
from frappe.utils.data import sha256_hash

from indian_hrms_compliance.compat import agg
from indian_hrms_compliance.hr import approvers, employee_papers, work
from indian_hrms_compliance.hr.doctype.exit_request import exit_request
from indian_hrms_compliance.hr.employee_access import people_of_hr
from indian_hrms_compliance.hr.employee_lock import unapproved_accounts
from indian_hrms_compliance.hr.pay_assignment import without_working_assignment
from indian_hrms_compliance.hr.statutory_ids import pf_ceiling_today, without_esi_number, without_uan
from indian_hrms_compliance.hr.untracked import untracked
from indian_hrms_compliance.overrides.employee_master import left_with_login
from indian_hrms_compliance.overrides.salary_structure_validator import enforcement_level

ROLES = ("HR Manager", "HR User", "System Manager")
# Totals of pay are for those who run payroll, not for every HR user.
PAY_ROLES = ("HR Manager", "System Manager")
CACHE_KEY = "ihc_hr_command_centre"
CACHE_SECONDS = 600
OPEN_FILING = ("Pending", "In Progress")
# An approval left this long turns red.
STALE_DAYS = 7
# An advance with money still out. Every other status is unpaid, or claimed and returned in full.
ADVANCE_HELD = ("Paid", "Partially Paid")
# Wages are due within two working days of an exit; exits older than this are history.
EXIT_LOOKBACK_DAYS = 180
NOBODY = ["__none__"]
TONE_ORDER = {"red": 0, "amber": 1, "blue": 2}


@frappe.whitelist()
def get_command_centre(
	company: str | None = None, branch: str | None = None, month: str | None = None, refresh=0
):
	frappe.only_for(ROLES)
	scope = get_scope(company, branch, month)

	asked = [scope.companies, scope.branch, str(scope.month_start), scope.show_pay, str(scope.today), scope.people]
	key = f"{CACHE_KEY}:{sha256_hash(frappe.as_json(asked))}"
	cached = None if cint(refresh) else frappe.cache.get_value(key)
	if cached and (now_datetime() - get_datetime(cached["as_of"])).total_seconds() < CACHE_SECONDS:
		return cached

	payload = build(scope)
	if not payload["failed"]:
		frappe.cache.set_value(key, payload, expires_in_sec=CACHE_SECONDS)
	return payload


def build(scope):
	payload = {
		"as_of": now_datetime().strftime("%Y-%m-%d %H:%M:%S"),
		"filters": {
			"company": scope.company,
			"branch": scope.branch,
			"month": str(scope.month_start),
			"month_label": scope.month_label,
		},
		"companies": scope.companies,
		"show_pay": scope.show_pay,
		"actions": _guarded(_actions, scope) or [],
		"sections": [],
		"failed": scope.failed,
	}
	in_use = {}
	for builder in (_plan, _hire, _people, _today, _expenses, _payroll, _exit, _statutory):
		section = _guarded(builder, scope)
		if section:
			payload["sections"].append(_without_unused(section, in_use))
	return payload


def _without_unused(section, in_use):
	"""Move the figures of features this site has never used out of the way.

	A zero on a document type that holds no rows at all says nothing; the section names such
	types in one line instead, so the page stays short and the feature stays findable.
	"""
	kept, unused = [], {}
	for tile in section["tiles"]:
		route = tile.get("route") or {}
		doctype = route.get("doctype") if route.get("type") == "List" else None
		if doctype and not tile.get("count") and not tile.get("value") and not _in_use(doctype, in_use):
			unused.setdefault(doctype, {"label": _(doctype), "route": list_route(doctype, {})})
		else:
			kept.append(tile)
	section["tiles"] = kept
	section["unused"] = list(unused.values())
	return section


def _in_use(doctype, seen):
	if doctype not in seen:
		seen[doctype] = bool(frappe.get_all(doctype, limit=1))
	return seen[doctype]


def _guarded(builder, scope):
	"""One failing section must not blank the page. The page says which one is missing: an empty
	list would read as "nothing to do"."""
	try:
		return builder(scope)
	except Exception:
		scope.failed.append(_(builder.__name__.strip("_").replace("_", " ").title()))
		frappe.log_error(
			title=f"HR Command Centre: {getattr(builder, '__name__', 'section')} failed",
			message=frappe.get_traceback(),
		)
		return None


# ------------------------------------------------------------------------------ scope


def get_scope(company=None, branch=None, month=None):
	today = getdate()
	permitted = _permitted_companies()
	if company and company not in permitted:
		frappe.throw(_("You do not have access to company {0}.").format(company), frappe.PermissionError)

	if company:
		company_filter = company
	elif len(permitted) >= frappe.db.count("Company"):
		company_filter = None
	else:
		company_filter = ("in", permitted or NOBODY)

	month_start = get_first_day(getdate(month)) if month else get_first_day(today)
	people = people_of_hr(frappe.session.user)
	scope = frappe._dict(
		today=today,
		company=company or None,
		companies=[company] if company else permitted,
		company_filter=company_filter,
		branch=branch or None,
		# the employees the user looks after, when that is less than a company
		people=None if people is None else sorted(people) or NOBODY,
		# set when the view is narrowed, for documents that carry neither company nor branch
		employees=None,
		month_start=month_start,
		month_end=get_last_day(month_start),
		month_label=month_start.strftime("%b %Y"),
		show_pay=bool(set(PAY_ROLES) & set(frappe.get_roles())),
		# the parts of the page that could not be worked out, by name
		failed=[],
	)
	if scope.branch or scope.people or company_filter is not None:
		scope.employees = frappe.get_all("Employee", filters=_employees(scope), pluck="name") or NOBODY
	return scope


def _permitted_companies():
	"""Companies this user may see: user permissions apply, as on any list."""
	try:
		permitted = frappe.get_list("Company", pluck="name", limit_page_length=0, order_by="name asc")
	except frappe.PermissionError:
		permitted = []
	if not permitted:
		own = frappe.db.get_value("Employee", {"user_id": frappe.session.user, "status": "Active"}, "company")
		permitted = [own] if own else []
	return permitted


def _where(scope, base=None, company="company", employee="employee", branch=None):
	"""`base` narrowed to the chosen company and branch.

	Few documents carry a branch, and some no company; those are narrowed to the employees
	in view instead.
	"""
	filters = dict(base or {})
	if company and scope.company_filter is not None:
		filters[company] = scope.company_filter
	if branch and scope.branch:
		filters[branch] = scope.branch
	elif employee and scope.employees is not None and (scope.branch or not company):
		filters[employee] = ("in", scope.employees)
	if employee and scope.people:
		filters[employee] = ("in", scope.employees)
	return filters


def _applicants(scope, base):
	"""An applicant carries neither company nor branch: the job opening they applied for does."""
	if scope.company_filter is None and not scope.branch:
		return base
	openings = frappe.get_all(
		"Job Opening", filters=_where(scope, employee=None, branch="location"), pluck="name"
	)
	return {**base, "job_title": ("in", openings or NOBODY)}


def _records(scope, base=None):
	"""Of the Employee records themselves."""
	filters = _where(scope, base, employee=None, branch="branch")
	return {**filters, "name": ("in", scope.people)} if scope.people else filters


def _employees(scope, base=None):
	from indian_hrms_compliance.overrides.employee_master import exclude_virtual

	# management-only records carry no payroll, leave or attendance
	return exclude_virtual(_records(scope, base))


# ---------------------------------------------------------------------- figures and links


def _plain(value):
	"""A filter value as JSON carries it: dates as text, tuples as lists."""
	if isinstance(value, list | tuple):
		return [_plain(v) for v in value]
	if isinstance(value, date | datetime):
		return str(value)
	return value


def list_route(doctype, filters):
	return {"type": "List", "doctype": doctype, "filters": {k: _plain(v) for k, v in filters.items()}}


def names_route(doctype, names):
	"""The link of a figure that is a set worked out in code: the page lists the documents itself.

	As a list filter the names would stay behind as that list's saved filter, long after the
	figure was looked at.
	"""
	return {"type": "Names", "doctype": doctype, "names": sorted(names)}


def _count(doctype, filters):
	return frappe.db.count(doctype, filters)


def _sum(doctype, field, filters):
	rows = frappe.get_all(doctype, filters=filters, fields=[agg("SUM", field, "total")])
	return flt(rows[0].total) if rows else 0.0


def _money(value):
	return frappe.format_value(flt(value), {"fieldtype": "Currency"})


def _tile(label, doctype, filters, tone="grey", sub=None, money=None):
	"""A figure and the list behind it. `money` names a Currency field to add up instead of counting."""
	count = _count(doctype, filters)
	return {
		"label": label,
		"value": _sum(doctype, money, filters) if money else count,
		"fmt": "currency" if money else "int",
		"count": count,
		"tone": tone if count else "grey",
		"sub": sub,
		"route": list_route(doctype, filters),
	}


def _names_tile(label, doctype, names, tone="grey", sub=None):
	"""A figure that is a set worked out in code (employees without something, say)."""
	names = sorted(names)
	return {
		"label": label,
		"value": len(names),
		"fmt": "int",
		"count": len(names),
		"tone": tone if names else "grey",
		"sub": sub,
		"route": names_route(doctype, names),
	}


def _money_tile(label, value, route, sub=None, tone="grey"):
	return {"label": label, "value": flt(value), "fmt": "currency", "tone": tone, "sub": sub, "route": route}


def _action(actions, scope, label, doctype, filters, tone="amber", age_field=None, money=None, hint=None):
	"""Add a row to the waiting list, when there is anything to do."""
	count = _count(doctype, filters)
	if not count:
		return
	row = {"label": label, "count": count, "tone": tone, "hint": hint, "route": list_route(doctype, filters)}
	if money:
		row["amount"] = _sum(doctype, money, filters)
	if age_field:
		oldest = frappe.get_all(doctype, filters=filters, fields=[agg("MIN", age_field, "oldest")])[0].oldest
		if oldest:
			row["oldest_days"] = max(date_diff(scope.today, getdate(oldest)), 0)
			if row["oldest_days"] >= STALE_DAYS and tone == "amber":
				row["tone"] = "red"
	actions.append(row)


def _names_action(actions, label, doctype, names, tone="amber", hint=None):
	if not names:
		return
	actions.append(
		{
			"label": label,
			"count": len(names),
			"tone": tone,
			"hint": hint,
			"route": names_route(doctype, names),
		}
	)


# ---------------------------------------------------------------------------- waiting list


def _actions(scope):
	"""Everything waiting on someone, in the order of an employee's time with the company."""
	actions = []
	where = partial(_where, scope)
	add = partial(_action, actions, scope)
	onboarding = partial(_where, scope, company="target_company", employee=None, branch="target_branch")
	today, soon = scope.today, add_days(scope.today, 30)

	# pay and statutory registration of the people working now: red, so they lead the list
	people = _records(scope)
	_names_action(
		actions,
		_("Active without a salary structure in force"),
		"Employee",
		_without_salary_structure(scope),
		tone="red",
		hint=_(
			"No assignment on an active salary structure, so their pay is not worked out. "
			"Make a salary structure assignment on an active structure."
		),
	)
	_names_action(
		actions,
		_("No UAN, basic pay within the PF wage ceiling ({0})").format(_money(pf_ceiling_today())),
		"Employee",
		without_uan(people),
		tone="red",
		hint=_(
			"PF is due on them from the day they joined. Get the UAN, or generate one on the EPFO portal."
		),
	)
	_names_action(
		actions,
		_("No ESI number, basic pay within the ESI wage ceiling"),
		"Employee",
		without_esi_number(people),
		tone="red",
		hint=_("Register them with ESIC: it expects the declaration within 10 days of joining."),
	)
	_names_action(
		actions,
		_("Signed papers missing (appointment letter, PF or ESIC forms)"),
		"Employee",
		set(employee_papers.due(people)),
		hint=_(
			"The Documents tab of the employee says which ones, prints the forms and takes the signed copies."
		),
	)

	# hiring (SOP HR-01): each step has its time limit, the age shows who is late
	requisitions = partial(where, employee=None, branch="branch")
	add(
		_("Job requisitions for the HR Head"),
		"Job Requisition",
		requisitions({"status": "Pending"}),
		age_field="creation",
	)
	add(
		_("Job requisitions for the MD"),
		"Job Requisition",
		requisitions({"status": "Waiting for MD"}),
		age_field="hr_approved_on",
	)
	add(
		_("Job requisitions sent back to the requester"),
		"Job Requisition",
		requisitions({"status": "Sent Back"}),
		tone="blue",
	)
	add(
		_("Approved job requisitions open over 30 days"),
		"Job Requisition",
		requisitions({"status": "Open & Approved", "md_approved_on": ("<", add_days(today, -30))}),
		tone="blue",
		hint=_("Tell the Hiring Manager where the search stands."),
	)
	_names_action(
		actions,
		_("Leaving soon, no replacement asked for"),
		"Employee",
		_leaving_without_replacement(scope),
		tone="blue",
		hint=_(
			"Ask for a replacement from the org chart, so the new person can join before the leaver goes."
		),
	)

	# joining
	add(
		_("Onboarding forms to verify"),
		"Employee Onboarding Application",
		onboarding({"status": "Pending Verification"}),
		age_field="creation",
	)
	add(
		_("Verified joiners to make employees"),
		"Employee Onboarding Application",
		onboarding({"status": "Verified"}),
		age_field="creation",
	)
	add(
		_("Onboarding tasks overdue"),
		"Task",
		{
			"project": ("in", _onboarding_projects(scope)),
			"status": ("not in", ("Completed", "Cancelled")),
			"exp_end_date": ("<", today),
		},
		tone="red",
		age_field="exp_end_date",
		hint=_(
			"Each task is with the person its rule found (assigned on the task). Someone who "
			"cannot do it hands it to HR from the app's Approvals."
		),
	)
	add(
		_("Job offers awaiting a reply"),
		"Job Offer",
		where({"docstatus": ("<", 2), "status": "Awaiting Response"}, employee=None, branch="branch"),
		tone="blue",
	)
	add(
		_("Employee changes for the HR Head or Director to approve"),
		"Employee Profile Change Request",
		where({"status": "Submitted", "waits_for": "HR Head or Director"}),
		age_field="creation",
	)
	add(
		_("Employee changes the employee has to approve"),
		"Employee Profile Change Request",
		where({"status": "Submitted", "waits_for": "Employee"}),
		tone="blue",
		age_field="creation",
		hint=_("HR asked for these. The employee approves them in the app, under Profile Updates."),
	)
	_names_action(
		actions,
		_("Bank account changed without an approval"),
		"Employee",
		unapproved_accounts(_records(scope)),
		tone="red",
		hint=_(
			"The account on the record is not the one last approved. Check it with the employee before "
			"paying; a new approved request puts it right."
		),
	)
	if not approvers.holders(approvers.EMPLOYEE_CHANGE):
		_names_action(
			actions,
			_("Nobody can approve changes of an employee"),
			"Role",
			list(approvers.roles(approvers.EMPLOYEE_CHANGE)),
			tone="red",
			hint=_("Give this role to the HR Head and the Director, or choose another under Approvals in HR Settings. Until then no change goes through."),
		)

	# attendance and leave
	add(
		_("Leave applications to approve"),
		"Leave Application",
		where({"docstatus": 0, "status": "Open"}),
		age_field="posting_date",
	)
	add(
		_("Leave approved but not submitted"),
		"Leave Application",
		where({"docstatus": 0, "status": "Approved"}),
		tone="red",
		hint=_("The leave is not booked until the application is submitted."),
	)
	add(
		_("Attendance requests to approve"),
		"Attendance Request",
		where({"docstatus": 0, "status": ("in", ("Open", "Needs Clarification"))}),
		age_field="creation",
	)
	add(
		_("Shift requests to approve"),
		"Shift Request",
		where({"docstatus": 0, "status": "Draft"}),
		age_field="creation",
	)
	add(
		_("Compensatory leave requests to approve"),
		"Compensatory Leave Request",
		where({"docstatus": 0}, company=None),
		age_field="creation",
	)
	_names_action(
		actions,
		_("Branches without a State"),
		"Branch",
		_branches_without_state(scope),
		hint=_(
			"Overtime limits, pay for work on a weekly off, the leave policy, professional tax and the "
			"welfare fund follow the State on the Branch."
		),
	)

	# attendance (SOP HR-03): pay is worked out from attendance, and punches become
	# attendance only for people with a shift
	_names_action(
		actions,
		_("Attendance not tracked"),
		"Employee",
		_not_tracked(scope),
		tone="blue",
		hint=_("Paid every day without attendance. Directors, and anyone the MD exempts in writing."),
	)
	_names_action(
		actions,
		_("People with no shift"),
		"Employee",
		_without_shift(scope),
		tone="red",
		hint=_("Their punches never become attendance. Set a default shift on the employee."),
	)
	_names_action(
		actions,
		_("One punch only, last 7 days"),
		"Employee Checkin",
		_single_punches(scope),
		hint=_("A missed punch in or out: the day turns Absent. Ask for an attendance request now."),
	)
	_names_action(
		actions,
		_("Late three times or more in {0}").format(scope.month_label),
		"Employee",
		_late_often(scope),
		tone="blue",
	)

	# money
	add(
		_("Expense claims to approve"),
		"Expense Claim",
		where({"docstatus": 0, "approval_status": "Draft"}),
		age_field="posting_date",
		money="total_claimed_amount",
	)
	add(
		_("Expense claims to pay"),
		"Expense Claim",
		where({"docstatus": 1, "status": ("in", ("Unpaid", "Partially Paid"))}),
		age_field="posting_date",
		money="grand_total",
	)
	add(
		_("Advances to approve"),
		"Employee Advance",
		where({"docstatus": 0}),
		age_field="posting_date",
		money="advance_amount",
	)
	add(
		_("Advances to pay"),
		"Employee Advance",
		where({"docstatus": 1, "status": "Unpaid"}),
		age_field="posting_date",
		money="advance_amount",
	)
	add(
		_("Salary additions and deductions to approve"),
		"Additional Salary",
		where({"docstatus": 0}),
		age_field="creation",
	)
	for doctype, label, approval, scoped in (
		(
			"Salary Structure",
			_("Salary structures to approve"),
			approvers.SALARY_STRUCTURE,
			partial(where, employee=None),
		),
		(
			"Salary Structure Assignment",
			_("Salaries of employees to approve"),
			approvers.SALARY_ASSIGNMENT,
			where,
		),
	):
		add(
			label,
			doctype,
			scoped({"docstatus": 0, "approval_status": "Pending Approval"}),
			age_field="modified",
			hint=_("Approved by the role {0}. No pay is worked out on it until then.").format(
				approvers.named(approval)
			),
		)
		if not approvers.holders(approval):
			_names_action(
				actions,
				_("Nobody can approve: {0}").format(_(doctype)),
				"Role",
				list(approvers.roles(approval)),
				tone="red",
				hint=_("Give this role to somebody, or choose another under Approvals in HR Settings."),
			)
	_work(actions, scope, add, where)
	add(
		_("Draft salary slips"),
		"Salary Slip",
		where({"docstatus": 0}),
		# wages of a month are due by the 7th of the next (Code on Wages, 2019, s.17)
		age_field="end_date",
		hint=_(
			"Wages are due by the 7th of the next month. Salary is not paid, and PF, ESI and tax "
			"are not counted, until the slips are submitted."
		),
	)

	_names_action(
		actions,
		_("Tax worked out on part of the year"),
		"Employee",
		# works tax out on each slab: a slab it cannot read must not take the list down
		_guarded(_taxed_on_part_of_year, scope) or set(),
		tone="red",
		hint=_(
			"Salary of earlier months of this tax year is not in the system. Enter it, and the tax "
			"deducted on it, as opening balances on the salary structure assignment."
		),
	)

	# confirmation, contract, retirement
	add(
		_("Probation ending within 30 days"),
		"Employee",
		_employees(
			scope,
			{
				"status": "Active",
				"scheduled_confirmation_date": ("<=", soon),
				"final_confirmation_date": ("is", "not set"),
			},
		),
		tone="blue",
	)
	add(
		_("On probation without a confirmation date"),
		"Employee",
		_employees(
			scope,
			{
				"status": "Active",
				"employment_type": "Probation",
				"scheduled_confirmation_date": ("is", "not set"),
				"final_confirmation_date": ("is", "not set"),
			},
		),
		tone="blue",
	)
	add(
		_("Contracts ending within 30 days"),
		"Employee",
		_employees(scope, {"status": "Active", "contract_end_date": ("<=", soon)}),
	)
	add(
		_("Retiring within 90 days"),
		"Employee",
		_employees(scope, {"status": "Active", "date_of_retirement": ("<=", add_days(today, 90))}),
		tone="blue",
	)

	# exit
	add(
		_("Exit requests to approve"),
		"Exit Request",
		where({"status": "Pending Approval"}),
		age_field="submission_date",
	)
	_names_action(
		actions,
		_("Left without a settled full and final"),
		"Employee",
		_left_without_settlement(scope),
		tone="red",
		hint=_("Wages are due within two working days of the last day."),
	)
	add(
		_("Full and final statements to settle"),
		"Full and Final Statement",
		where({"docstatus": 0}),
		age_field="transaction_date",
	)
	add(
		_("Full and final approved, not paid"),
		"Full and Final Statement",
		where({"docstatus": 1, "status": "Unpaid"}),
		tone="red",
		age_field="transaction_date",
		money="total_payable_amount" if scope.show_pay else None,
		hint=_("Wages are due within two working days of the last day. Make the payment entry from the statement."),
	)
	unfinished = exit_request.unfinished(where({}))
	_names_action(
		actions,
		_("Exit letters to give"),
		"Exit Request",
		unfinished["letters"],
		hint=_("Check and print them from the exit, then press Letters Given."),
	)
	late = unfinished["pf_exit_late"]
	_names_action(
		actions,
		_("PF exit date to enter on the EPFO portal"),
		"Exit Request",
		unfinished["pf_exit"],
		tone="red" if late else "amber",
		hint=_("Due by the 15th of the month after the last working day. Then press PF Exit Entered on the exit."),
	)
	_names_action(
		actions,
		_("Left, but can still sign in"),
		"Employee",
		left_with_login(people),
		tone="red",
		hint=_("Disable the User. The login closes by itself when somebody is marked Left; these were not."),
	)
	_names_action(
		actions,
		_("Advances still with people who left"),
		"Employee Advance",
		_advances_with_leavers(scope),
		tone="red",
		hint=_("Recover them through the full and final statement."),
	)

	# conduct
	add(
		_("Grievances open"),
		"Employee Grievance",
		where({"docstatus": ("<", 2), "status": "Open"}, employee="raised_by"),
		age_field="date",
	)
	add(
		_("POSH complaints open"),
		"POSH Complaint",
		where({"closed_on": ("is", "not set")}, employee=None),
		tone="red",
	)
	add(_("Disciplinary actions open"), "Disciplinary Action", where({"closed_on": ("is", "not set")}))

	# statutory
	overdue = where({"filing_status": ("in", OPEN_FILING), "due_date": ("<", today)}, employee=None)
	cost = _sum("Compliance Filing", "penalty_amount", overdue)
	add(
		_("Statutory dues overdue"),
		"Compliance Filing",
		overdue,
		tone="red",
		money="amount_filed",
		hint=_("Interest, damages and fees so far: about {0}").format(_money(cost)) if cost else None,
	)
	add(
		_("Statutory dues in the next 7 days"),
		"Compliance Filing",
		where(
			{"filing_status": ("in", OPEN_FILING), "due_date": ("between", [today, add_days(today, 7)])},
			employee=None,
		),
		money="amount_filed",
	)
	add(
		_("Company documents expired"),
		"Company Document",
		where({"status": "Expired"}, employee=None),
		tone="red",
	)
	add(
		_("Company documents to renew"),
		"Company Document",
		where({"status": "Renewal Due"}, employee=None),
		tone="amber",
	)
	add(
		_("Returns and renewals nobody looks after"),
		"Compliance Filing",
		where(
			{
				"filing_status": ("in", OPEN_FILING),
				"responsible_person": ("is", "not set"),
				"due_date": ("<=", add_days(scope.today, 30)),
			},
			employee=None,
		),
		tone="blue",
		hint=_("Due within 30 days. Put the kind in a KRA, or name a person on the row."),
	)

	_checks_not_enforced(actions)

	return sorted(actions, key=lambda row: TONE_ORDER.get(row["tone"], 3))


def _work(actions, scope, add, where):
	"""Who does which work, on their KRA Assignments."""
	add(
		_("KRA Assignments to approve"),
		work.ASSIGNMENT,
		where({"docstatus": 0, "approval_status": "Pending Approval"}),
		age_field="modified",
		hint=_("Approved by the role {0}. The work starts on its From Date once approved.").format(
			approvers.named(approvers.WORK)
		),
	)
	if not frappe.db.exists(work.ASSIGNMENT, {"docstatus": 1}):
		return  # not started with yet
	people = frappe.get_all(
		"Employee",
		filters=_employees(scope, {"status": "Active", "date_of_joining": ("<=", add_days(scope.today, -7))}),
		fields=["name", "company"],
	)
	present = work.in_force(scope.today, employees=[row.name for row in people])
	companies = {row.company for row in people if row.name in present}
	_names_action(
		actions,
		_("Employees whose work is not written down"),
		"Employee",
		[row.name for row in people if row.name not in present and row.company in companies],
		tone="blue",
		hint=_("They have no KRA Assignment: no jobs, no targets and no score."),
	)
	add(
		_("Work not accepted after a week"),
		work.ASSIGNMENT,
		{
			"name": (
				"in",
				work.not_accepted(
					{"name": ("in", [row.name for row in present.values()] or [""])}, pluck="name"
				)
				or [""],
			),
			"approved_on": ("<", add_days(scope.today, -7)),
		},
		tone="blue",
		hint=_("It counts all the same. Ask them to read and accept it in the app."),
	)


def _checks_not_enforced(actions):
	"""A row for as long as the statutory checks on pay do not refuse a save: a level
	lowered to get one case through is otherwise forgotten. The figure is what the
	checks let through since. It is a setting of the whole site, so the company and
	branch in view do not narrow it."""
	level = enforcement_level()
	if level == "HARD":
		return
	lowered = frappe.get_all(
		"Version",
		filters={
			"ref_doctype": "HR Settings",
			"docname": "HR Settings",
			"data": ("like", '%"wage_code_enforcement"%'),
		},
		fields=["creation", "owner"],
		order_by="creation desc",
		limit=1,
	)
	let_through = {"severity": "HARD"}
	hint = [
		_("Nothing refuses a salary structure, assignment or slip that breaks a rule.")
		if level == "OFF"
		else _("A salary structure, assignment or slip that breaks a rule is saved with a warning.")
	]
	if lowered:
		let_through["creation"] = (">=", lowered[0].creation)
		hint.append(
			_("Since {0}, by {1}.").format(
				format_datetime(lowered[0].creation), get_fullname(lowered[0].owner)
			)
		)
	hint.append(_("The figure is what went through. A System Manager sets Wage Code Enforcement back to HARD in HR Settings."))
	actions.append(
		{
			"label": _("Statutory checks on pay are switched off")
			if level == "OFF"
			else _("Statutory checks on pay only warn"),
			"count": _count("Salary Structure Validation Log", let_through),
			"tone": "red" if level == "OFF" else "amber",
			"hint": " ".join(hint),
			"route": list_route("Salary Structure Validation Log", let_through),
		}
	)


def _onboarding_projects(scope):
	"""The projects of the onboardings in progress in view: one per accepted offer."""
	filters = _where(scope, {"docstatus": 1, "project": ("is", "set")}, employee=None)
	if scope.branch:
		# the onboarding carries no branch: the offer it came from does
		filters["job_offer"] = (
			"in",
			frappe.get_all(
				"Job Offer", filters=_where(scope, {}, employee=None, branch="branch"), pluck="name"
			)
			or NOBODY,
		)
	return frappe.get_all("Employee Onboarding", filters=filters, pluck="project") or NOBODY


def _without_salary_structure(scope):
	"""Active people (not virtual records) whose current assignment is missing or on a
	structure that is no longer active (hr/pay_assignment.py)."""
	active = frappe.get_all(
		"Employee",
		filters=_employees(scope, {"status": "Active", "date_of_joining": ("<=", scope.today)}),
		pluck="name",
	)
	return without_working_assignment(active, scope.today)


def _taxed_on_part_of_year(scope):
	"""Employees who were with the company in months of this tax year that no salary slip
	covers, with no opening figures, where those months at today's pay would raise the year's
	tax. The slips work the tax out on the months they know of."""
	from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import calculate_tax_by_tax_slab

	year_starts = {
		period.company or "": getdate(period.start_date)
		for period in frappe.get_all(
			"Payroll Period",
			filters={"start_date": ("<=", scope.today), "end_date": (">=", scope.today)},
			fields=["company", "start_date"],
		)
	}
	if not year_starts:
		return set()

	first, latest = {}, {}
	for slip in frappe.get_all(
		"Salary Slip",
		filters=_where(scope, {"docstatus": ("<", 2), "start_date": (">=", min(year_starts.values()))}),
		fields=["employee", "company", "start_date", "gross_pay", "annual_taxable_amount"],
		order_by="start_date asc",
	):
		year_start = year_starts.get(slip.company, year_starts.get(""))
		if year_start and getdate(slip.start_date) >= year_start:
			first.setdefault(slip.employee, (getdate(slip.start_date), year_start))
			latest[slip.employee] = slip
	if not first:
		return set()

	# whole months with the company, in this tax year, before the first slip
	months = {}
	for employee in frappe.get_all(
		"Employee",
		filters={"status": "Active", "name": ("in", list(first))},
		fields=["name", "date_of_joining"],
	):
		started, year_start = first[employee.name]
		since = max(year_start, getdate(employee.date_of_joining or year_start))
		gap = (started.year - since.year) * 12 + started.month - since.month
		if gap > 0:
			months[employee.name] = (gap, year_start)
	if not months:
		return set()

	slab_of, with_opening = {}, set()
	for assignment in frappe.get_all(
		"Salary Structure Assignment",
		filters={"docstatus": 1, "employee": ("in", list(months)), "from_date": ("<=", scope.today)},
		fields=[
			"employee",
			"from_date",
			"income_tax_slab",
			"taxable_earnings_till_date",
			"tax_deducted_till_date",
		],
		order_by="from_date desc",
	):
		slab_of.setdefault(assignment.employee, assignment.income_tax_slab)
		if getdate(assignment.from_date) >= months[assignment.employee][1] and (
			flt(assignment.taxable_earnings_till_date) or flt(assignment.tax_deducted_till_date)
		):
			with_opening.add(assignment.employee)

	names = set()
	for employee, (gap, _year_start) in months.items():
		held = flt(latest[employee].annual_taxable_amount)
		if employee in with_opening or not slab_of.get(employee) or not held:
			continue
		slab = frappe.get_cached_doc("Income Tax Slab", slab_of[employee])
		# a slab row may be tied to a condition on the employee
		context = (
			frappe.get_cached_doc("Employee", employee).as_dict()
			if any(row.condition for row in slab.slabs)
			else {}
		)
		whole = held + gap * flt(latest[employee].gross_pay)
		on_whole = calculate_tax_by_tax_slab(whole, slab, None, dict(context))[0]
		if on_whole - calculate_tax_by_tax_slab(held, slab, None, dict(context))[0] >= 1:
			names.add(employee)
	return names


def _active_people(scope):
	return frappe.get_all(
		"Employee",
		filters=_employees(scope, {"status": "Active", "date_of_joining": ("<=", scope.today)}),
		fields=["name", "default_shift"],
	)


def _branches_without_state(scope):
	"""Branches that somebody active works at and nobody gave a State."""
	used = {
		row.branch
		for row in frappe.get_all(
			"Employee",
			filters=_employees(scope, {"status": "Active"}),
			fields=["branch"],
			distinct=True,
		)
		if row.branch
	}
	return used and frappe.get_all(
		"Branch", filters={"name": ("in", list(used)), "indian_state": ("is", "not set")}, pluck="name"
	)


def _tracked_people(scope):
	"""Active people whose attendance is tracked: everyone but directors and the exempt."""
	people = _active_people(scope)
	skip = untracked([p.name for p in people])
	return [p for p in people if p.name not in skip]


def _not_tracked(scope):
	"""Active people whose attendance is not tracked (SOP HR-03): each is paid in full."""
	return sorted(untracked([p.name for p in _active_people(scope)]))


def _without_shift(scope):
	"""Active people with neither a default shift nor a shift assigned for today."""
	people = [p.name for p in _tracked_people(scope) if not p.default_shift]
	if not people:
		return []
	assigned = frappe.db.sql(
		"""select distinct employee from `tabShift Assignment`
		where docstatus = 1 and status = 'Active' and employee in %(people)s
		and start_date <= %(today)s and (end_date is null or end_date >= %(today)s)""",
		{"people": tuple(people), "today": scope.today},
		pluck=True,
	)
	return sorted(set(people) - set(assigned))


def _single_punches(scope):
	"""The lone check-ins of the last seven days (not today): a day with one punch has no hours
	and turns Absent, unless an attendance request or a leave covers it."""
	from indian_hrms_compliance.hr.doctype.employee_checkin.employee_checkin import dedupe_rapid_checkins

	people = [p.name for p in _tracked_people(scope)]
	if not people:
		return []
	start, end = add_days(scope.today, -7), getdate(scope.today)
	logs = {}
	for row in frappe.get_all(
		"Employee Checkin",
		filters=[["employee", "in", people], ["time", ">=", start], ["time", "<", end]],
		fields=["name", "employee", "time"],
		order_by="employee, time",
	):
		logs.setdefault((row.employee, getdate(row.time)), []).append(row)
	window = frappe.db.get_single_value("HR Settings", "duplicate_checkin_window_minutes")
	lone = {key: rows[0].name for key, rows in logs.items() if len(dedupe_rapid_checkins(rows, window)) == 1}
	if not lone:
		return []
	covered = set()
	for doctype, extra in (
		("Attendance Request", {"docstatus": ("<", 2)}),
		("Leave Application", {"docstatus": ("<", 2), "status": ("in", ("Open", "Approved"))}),
	):
		for row in frappe.get_all(
			doctype,
			filters={
				"employee": ("in", sorted({e for e, _d in lone})),
				"from_date": ("<", end),
				"to_date": (">=", start),
				**extra,
			},
			fields=["employee", "from_date", "to_date"],
		):
			for employee, day in lone:
				if employee == row.employee and getdate(row.from_date) <= day <= getdate(row.to_date):
					covered.add((employee, day))
	return sorted(name for key, name in lone.items() if key not in covered)


def _late_often(scope):
	"""People marked late three times or more in the month shown."""
	rows = frappe.get_all(
		"Attendance",
		filters=_where(
			scope,
			{
				"docstatus": 1,
				"late_entry": 1,
				"attendance_date": ("between", [scope.month_start, scope.month_end]),
			},
		),
		fields=["employee", agg("COUNT", "name", "times")],
		group_by="employee",
	)
	return sorted(row.employee for row in rows if row.times >= 3)


def _leaving_without_replacement(scope):
	"""People with a relieving date in the next 60 days and no requisition to replace them."""
	today = getdate(scope.today)
	leaving = frappe.get_all(
		"Employee",
		filters=_employees(
			scope, {"status": "Active", "relieving_date": ("between", [today, add_days(today, 60)])}
		),
		pluck="name",
	)
	if not leaving:
		return []
	replaced = set(
		frappe.get_all(
			"Job Requisition",
			filters={"replaces": ("in", leaving), "status": ("not in", ("Rejected", "Cancelled"))},
			pluck="replaces",
		)
	)
	return sorted(set(leaving) - replaced)


def _left_without_settlement(scope):
	left = set(
		frappe.get_all(
			"Employee",
			filters=_employees(
				scope,
				{
					"status": "Left",
					"relieving_date": ("between", [add_days(scope.today, -EXIT_LOOKBACK_DAYS), scope.today]),
				},
			),
			pluck="name",
		)
	)
	if not left:
		return set()
	settled = set(
		frappe.get_all(
			"Full and Final Statement",
			filters={"docstatus": 1, "employee": ("in", list(left))},
			pluck="employee",
		)
	)
	return left - settled


def _advances_with_leavers(scope):
	"""Advances with money outstanding whose holder has left: nothing recovers them
	once the last salary is paid, unless a full and final statement does."""
	advances = frappe.get_all(
		"Employee Advance",
		filters=_where(
			scope,
			{"docstatus": 1, "status": ("in", ADVANCE_HELD)},
		),
		fields=["name", "employee", "paid_amount", "claimed_amount", "return_amount"],
	)
	holders = {row.employee for row in advances}
	if not holders:
		return set()
	left = set(
		frappe.get_all("Employee", filters={"status": "Left", "name": ("in", list(holders))}, pluck="name")
	)
	return {
		row.name
		for row in advances
		if row.employee in left
		and flt(row.paid_amount) - flt(row.claimed_amount) - flt(row.return_amount) > 0
	}


# -------------------------------------------------------------------------------- sections


def _plan(scope):
	"""Headcount against the staffing plan, and salary committed against salary paid."""
	month = [scope.month_start, scope.month_end]
	active = _tile(_("Active employees"), "Employee", _employees(scope, {"status": "Active"}), tone="brand")
	joined = _count("Employee", _employees(scope, {"date_of_joining": ("between", month)}))
	left = _count("Employee", _employees(scope, {"status": "Left", "relieving_date": ("between", month)}))
	active["sub"] = _("{0} joined, {1} left in {2}").format(joined, left, scope.month_label)
	tiles = [active]

	plans = frappe.get_all(
		"Staffing Plan",
		filters=_where(
			scope,
			{"docstatus": 1, "from_date": ("<=", scope.today), "to_date": (">=", scope.today)},
			employee=None,
		),
		pluck="name",
	)
	if plans:
		planned = cint(_sum("Staffing Plan Detail", "number_of_positions", {"parent": ("in", plans)}))
		gap = planned - active["value"]
		tiles.append(
			{
				"label": _("Planned positions"),
				"value": planned,
				"fmt": "int",
				"tone": "amber" if gap < 0 else "grey",
				"sub": (_("{0} over plan") if gap < 0 else _("{0} still to fill")).format(abs(gap)),
				"route": list_route("Staffing Plan", {"name": ("in", plans)}),
			}
		)
	else:
		tiles.append(
			{
				"label": _("Planned positions"),
				"value": None,
				"fmt": "text",
				"text": _("No plan"),
				"tone": "grey",
				"sub": _("Add a Staffing Plan to compare headcount with it."),
				"route": list_route("Staffing Plan", _where(scope, {}, employee=None)),
			}
		)

	openings = _where(scope, {"status": "Open"}, employee=None)
	tile = _tile(_("Open job openings"), "Job Opening", openings, tone="blue")
	tile["sub"] = _("{0} vacancies").format(cint(_sum("Job Opening", "vacancies", openings)))
	tiles.append(tile)

	if scope.show_pay:
		tiles.extend(_salary_cost(scope))
	return {"key": "plan", "title": _("Plan"), "tiles": tiles}


def _salary_cost(scope):
	"""Gross salary committed by the current assignments, against gross paid in the month."""
	active = frappe.get_all("Employee", filters=_employees(scope, {"status": "Active"}), pluck="name")
	latest = {}
	if active:
		for row in frappe.get_all(
			"Salary Structure Assignment",
			filters={"docstatus": 1, "employee": ("in", active), "from_date": ("<=", scope.month_end)},
			fields=["name", "employee", "annual_gross_earning", "ctc"],
			order_by="from_date desc",
		):
			latest.setdefault(row.employee, row)
	committed = sum(flt(row.annual_gross_earning) for row in latest.values()) / 12
	ctc = sum(flt(row.ctc) for row in latest.values()) / 12
	assignments = sorted(row.name for row in latest.values())

	slips = _where(scope, {"docstatus": 1, "start_date": ("between", [scope.month_start, scope.month_end])})
	paid = _sum("Salary Slip", "gross_pay", slips)
	return [
		{
			"label": _("Gross salary committed per month"),
			"value": committed,
			"fmt": "currency",
			"count": len(assignments),
			"tone": "grey",
			"sub": _("Assignments in force: {0}; cost to company {1} a month").format(
				len(assignments), _money(ctc)
			),
			"route": names_route("Salary Structure Assignment", assignments),
		},
		_money_tile(
			_("Gross salary paid in {0}").format(scope.month_label),
			paid,
			list_route("Salary Slip", slips),
			sub=_("{0}% of what is committed").format(round(paid / committed * 100))
			if committed and paid
			else None,
		),
	]


def _hire(scope):
	month = [scope.month_start, scope.month_end]
	company_only = partial(_where, scope, employee=None)
	onboarding = partial(_where, scope, company="target_company", employee=None, branch="target_branch")
	return {
		"key": "hire",
		"title": _("Hire and onboard"),
		"link": {
			"label": _("Hiring and Onboarding, step by step"),
			"route": {"type": "Page", "page": "hiring-and-onboarding"},
		},
		"tiles": [
			_tile(
				_("Job requisitions open"),
				"Job Requisition",
				company_only(
					{"status": ("in", ("Pending", "Waiting for MD", "Sent Back", "Open & Approved"))}
				),
				tone="blue",
			),
			_tile(
				_("Applicants in the pipeline"),
				"Job Applicant",
				_applicants(scope, {"status": ("in", ("Open", "Replied", "Shortlisted", "Hold"))}),
				tone="blue",
			),
			_tile(
				_("Offers awaiting a reply"),
				"Job Offer",
				_where(
					scope,
					{"docstatus": ("<", 2), "status": "Awaiting Response"},
					employee=None,
					branch="branch",
				),
				tone="amber",
			),
			_tile(
				_("Onboarding in progress"),
				"Employee Onboarding Application",
				onboarding({"status": ("in", ("Draft", "Pending Verification", "Verified"))}),
				tone="amber",
			),
			_tile(
				_("Joined in {0}").format(scope.month_label),
				"Employee",
				_employees(scope, {"date_of_joining": ("between", month)}),
				tone="green",
			),
		],
	}


def _people(scope):
	active = {"status": "Active"}
	tiles = [
		_tile(
			_("On probation"),
			"Employee",
			_employees(scope, {**active, "employment_type": "Probation"}),
			tone="blue",
		),
		_tile(
			_("Without a reporting manager"),
			"Employee",
			_employees(scope, {**active, "reports_to": ("is", "not set")}),
			tone="amber",
			sub=_("Approvals and the organisation chart follow this."),
		),
		_tile(
			_("Without a department"),
			"Employee",
			_employees(scope, {**active, "department": ("is", "not set")}),
			tone="amber",
		),
		_tile(
			_("Without a login"),
			"Employee",
			_employees(scope, {**active, "user_id": ("is", "not set")}),
			tone="amber",
			sub=_("They cannot use the employee app."),
		),
		_tile(
			_("Organisation gaps found"),
			"Org Integrity Finding",
			_where(scope, {"status": "Open"}, employee=None),
			tone="amber",
		),
	]

	# headcount by company when several are in view, otherwise by department
	by = "company" if not scope.company and len(scope.companies) > 1 else "department"
	groups = frappe.get_all(
		"Employee",
		filters=_employees(scope, active),
		fields=[by, agg("COUNT", "name", "total")],
		group_by=by,
	)
	rows = [
		{
			"label": row.get(by) or _("Not set"),
			"value": row.total,
			"fmt": "int",
			"route": list_route(
				"Employee", _employees(scope, {**active, by: row.get(by) or ("is", "not set")})
			),
		}
		for row in sorted(groups, key=lambda row: -row.total)[:8]
	]
	return {
		"key": "people",
		"title": _("People and organisation"),
		"tiles": tiles,
		"rows": rows,
		"rows_title": _("Active employees by company")
		if by == "company"
		else _("Active employees by department"),
		"link": {"label": _("Organisation chart"), "route": {"type": "Page", "page": "organizational-chart"}},
	}


def _today(scope):
	today = scope.today
	where = partial(_where, scope)
	marked = {"docstatus": 1, "attendance_date": today}
	checkins = where({"time": ("between", [today, today])}, company=None)
	people_in = len(set(frappe.get_all("Employee Checkin", filters=checkins, pluck="employee")))
	records = _count("Employee Checkin", checkins)
	return {
		"key": "today",
		"title": _("Today"),
		"tiles": [
			{
				"label": _("People checked in"),
				"value": people_in,
				"fmt": "int",
				"count": records,
				"tone": "green" if people_in else "grey",
				"sub": _("{0} check-in records").format(records),
				"route": list_route("Employee Checkin", checkins),
			},
			_tile(
				_("On leave"),
				"Leave Application",
				where(
					{
						"docstatus": 1,
						"status": "Approved",
						"from_date": ("<=", today),
						"to_date": (">=", today),
					}
				),
				tone="amber",
			),
			_tile(
				_("Marked present"),
				"Attendance",
				where({**marked, "status": ("in", ("Present", "Work From Home"))}),
				tone="green",
			),
			_tile(_("Marked absent"), "Attendance", where({**marked, "status": "Absent"}), tone="red"),
			_tile(
				_("Attendance requests waiting"),
				"Attendance Request",
				where({"docstatus": 0, "status": ("in", ("Open", "Needs Clarification"))}),
				tone="amber",
			),
		],
	}


def _expenses(scope):
	where = partial(_where, scope)
	month = [scope.month_start, scope.month_end]
	with_employees = where({"docstatus": 1, "status": ("in", ADVANCE_HELD)})
	advances = frappe.get_all(
		"Employee Advance",
		filters=with_employees,
		fields=[
			agg("SUM", "paid_amount", "paid"),
			agg("SUM", "claimed_amount", "claimed"),
			agg("SUM", "return_amount", "returned"),
		],
	)[0]
	outstanding = flt(advances.paid) - flt(advances.claimed) - flt(advances.returned)
	return {
		"key": "expenses",
		"title": _("Expenses and advances"),
		"tiles": [
			_tile(
				_("Claimed in {0}").format(scope.month_label),
				"Expense Claim",
				where({"docstatus": 1, "posting_date": ("between", month)}),
				money="total_claimed_amount",
			),
			_tile(
				_("Claims waiting for approval"),
				"Expense Claim",
				where({"docstatus": 0, "approval_status": "Draft"}),
				tone="amber",
				money="total_claimed_amount",
			),
			_tile(
				_("Claims approved, not paid"),
				"Expense Claim",
				where({"docstatus": 1, "status": ("in", ("Unpaid", "Partially Paid"))}),
				tone="amber",
				money="grand_total",
			),
			_money_tile(
				_("Advances with employees"),
				outstanding,
				list_route("Employee Advance", with_employees),
				sub=_("Paid out, not yet claimed against or returned"),
				tone="amber" if outstanding else "grey",
			),
		],
	}


def _payroll(scope):
	where = partial(_where, scope)
	month = {"start_date": ("between", [scope.month_start, scope.month_end])}
	submitted = where({"docstatus": 1, **month})
	tiles = [
		_tile(_("Slips submitted for {0}").format(scope.month_label), "Salary Slip", submitted, tone="green"),
		_tile(
			_("Slips in draft for {0}").format(scope.month_label),
			"Salary Slip",
			where({"docstatus": 0, **month}),
			tone="amber",
		),
	]
	last = frappe.get_all(
		"Salary Slip", filters=where({"docstatus": 1}), fields=[agg("MAX", "start_date", "start")]
	)[0].start
	tiles[0]["sub"] = (
		_("Last submitted run: {0}").format(getdate(last).strftime("%b %Y"))
		if last
		else _("No payroll submitted yet")
	)

	on_payroll = set(
		frappe.get_all("Salary Slip", filters=where({"docstatus": ("<", 2), **month}), pluck="employee")
	)
	if on_payroll:
		due = set(
			frappe.get_all(
				"Employee",
				filters=_employees(scope, {"status": "Active", "date_of_joining": ("<=", scope.month_end)}),
				pluck="name",
			)
		)
		tiles.append(
			_names_tile(
				_("Active without a slip for {0}").format(scope.month_label),
				"Employee",
				due - on_payroll,
				tone="red",
			)
		)
	if scope.show_pay:
		tiles.append(
			_tile(_("Net pay for {0}").format(scope.month_label), "Salary Slip", submitted, money="net_pay")
		)
	tiles.append(
		_tile(
			_("Additions and deductions in {0}").format(scope.month_label),
			"Additional Salary",
			where({"docstatus": 1, "payroll_date": ("between", [scope.month_start, scope.month_end])}),
		)
	)
	return {
		"key": "payroll",
		"title": _("Payroll"),
		"tiles": tiles,
		"link": {
			"label": _("Payroll Control Center"),
			"route": {"type": "Page", "page": "payroll-control", "shell": "Payroll"},
		},
	}


def _exit(scope):
	where = partial(_where, scope)
	month = [scope.month_start, scope.month_end]
	return {
		"key": "exit",
		"title": _("Exit and full and final"),
		"tiles": [
			_tile(
				_("Serving notice"),
				"Exit Request",
				where({"status": "Approved", "intended_last_working_date": (">=", scope.today)}),
				tone="amber",
			),
			_tile(
				_("Last day in {0}").format(scope.month_label),
				"Exit Request",
				where(
					{
						"status": ("in", ("Approved", "Completed")),
						"intended_last_working_date": ("between", month),
					}
				),
				tone="amber",
			),
			_tile(
				_("Left in {0}").format(scope.month_label),
				"Employee",
				_employees(scope, {"status": "Left", "relieving_date": ("between", month)}),
			),
			_names_tile(
				_("Left without a settled full and final"),
				"Employee",
				_left_without_settlement(scope),
				tone="red",
				sub=_("Exits of the last {0} days").format(EXIT_LOOKBACK_DAYS),
			),
			_tile(
				_("Full and final unpaid"),
				"Full and Final Statement",
				where({"docstatus": 1, "status": "Unpaid"}),
				tone="red",
				money="total_payable_amount" if scope.show_pay else None,
			),
		],
	}


def _statutory(scope):
	from indian_hrms_compliance.overrides.statutory_dues import PAYMENT_RETURN_TYPES

	where = partial(_where, scope, employee=None)
	today = scope.today
	open_rows = {"filing_status": ("in", OPEN_FILING)}
	overdue = where({**open_rows, "due_date": ("<", today)})
	tiles = [
		_tile(_("Overdue"), "Compliance Filing", overdue, tone="red", money="amount_filed"),
		_tile(
			_("Due in the next 30 days"),
			"Compliance Filing",
			where({**open_rows, "due_date": ("between", [today, add_days(today, 30)])}),
			tone="amber",
			money="amount_filed",
		),
		_tile(
			_("Paid or filed in {0}").format(scope.month_label),
			"Compliance Filing",
			where(
				{
					"filing_status": ("in", ("Filed", "Late Filed")),
					"filed_on": ("between", [scope.month_start, scope.month_end]),
				}
			),
			tone="green",
			money="amount_filed",
		),
		_tile(
			_("Cost of filing late, last 12 months"),
			"Compliance Filing",
			where({"filing_status": "Late Filed", "filed_on": (">=", add_months(today, -12))}),
			tone="amber",
			money="penalty_amount",
		),
	]
	tiles[0]["sub"] = (
		_("{0} returns; cost of delay so far about {1}").format(
			tiles[0]["count"], _money(_sum("Compliance Filing", "penalty_amount", overdue))
		)
		if tiles[0]["count"]
		else _("Nothing overdue")
	)
	tiles[1]["sub"] = _("{0} returns").format(tiles[1]["count"])
	tiles[2]["sub"] = _("{0} returns").format(tiles[2]["count"])
	tiles[3]["sub"] = _("{0} returns; interest, damages and fees").format(tiles[3]["count"])

	rows = []
	for row in frappe.get_all(
		"Compliance Filing",
		filters=where(open_rows),
		fields=["name", "return_type", "period_label", "company", "due_date", "amount_filed"],
		order_by="due_date asc",
		limit_page_length=8,
	):
		days = date_diff(row.due_date, today)
		if days < 0:
			note = _("{0} days late").format(-days)
		else:
			note = _("in {0} days").format(days) if days else _("today")
		amount = flt(row.amount_filed)
		if amount:
			figure = {"value": amount, "fmt": "currency"}
		else:
			# no figure is not a figure of nil: a payment's amount comes with the period's payroll
			unknown = row.return_type in PAYMENT_RETURN_TYPES
			figure = {"fmt": "text", "text": _("amount not known yet") if unknown else ""}
		rows.append(
			{
				"label": f"{row.return_type} · {row.period_label}",
				"sub": None if scope.company else row.company,
				**figure,
				"note": note,
				"tone": "red" if days < 0 else ("amber" if days <= 7 else "grey"),
				"route": {"type": "Form", "doctype": "Compliance Filing", "name": row.name},
			}
		)
	return {
		"key": "statutory",
		"title": _("Statutory dues"),
		"tiles": tiles,
		"rows": rows,
		"rows_title": _("Next to pay or file"),
	}
