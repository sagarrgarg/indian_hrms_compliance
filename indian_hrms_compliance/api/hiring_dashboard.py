# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Hiring and Onboarding: the one payload behind the desk page HR runs hiring and joining from.

The chain it follows (hiring SOP HR-01):

	job requisition (the HR Head, then the MD approve) -> job opening -> applicants ->
	job offer -> the candidate accepts and fills the joining form -> HR checks the form and
	the onboarding tasks are done -> the employee is made

The page walks that chain step by step: how many documents wait at each step, who acts on
them, how long the oldest has waited and what to do next. Below it are the figures and
charts of the period chosen, and a short list of what is waiting on someone.

Every figure is a count over documents and carries the filters it was worked out from, so
the list it opens is the list it counted. A figure that is a set worked out in code (offers
nobody joined on, say) carries the names instead. The payload is kept for ten minutes per
set of filters and companies; the page shows when it was built and offers a refresh.
"""

from collections import Counter
from datetime import date, datetime
from functools import partial

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_months,
	cint,
	date_diff,
	get_datetime,
	get_first_day,
	get_last_day,
	getdate,
	now_datetime,
)
from frappe.utils.data import sha256_hash

from indian_hrms_compliance.compat import agg

ROLES = ("HR Manager", "HR User", "System Manager")
CACHE_KEY = "ihc_hiring_and_onboarding"
CACHE_SECONDS = 600
# a step whose oldest document has waited longer than this turns red
STALE_DAYS = 7
# an approved requisition open this long: the Hiring Manager wants to know where it stands
SLOW_FILL_DAYS = 30
# people leaving this soon need their replacement asked for now
LEAVING_DAYS = 60
NOBODY = ["__none__"]
TONE_ORDER = {"red": 0, "amber": 1, "blue": 2}

# the period the figures and charts cover: this month, or this month and the months before it
PERIODS = {"this_month": 1, "last_3_months": 3, "last_6_months": 6, "last_12_months": 12}
DEFAULT_PERIOD = "last_3_months"

# Statuses. "Lapsed" and "Did Not Join" are new on the Job Offer: until a site has them no
# offer carries them, so the figures that name them count nothing for them.
REQUISITION_OPEN = ("Pending", "Waiting for MD", "Sent Back", "Open & Approved", "On Hold")
APPLICANT_ACTIVE = ("Open", "Replied", "Shortlisted", "Hold")
OFFER_UNSENT = ("Draft", "Ready to Send")
# accepted, whether or not the candidate then joined
OFFER_ACCEPTED = ("Accepted", "Did Not Join")
# the candidate gave an answer, or let the offer run out
OFFER_ANSWERED = ("Accepted", "Did Not Join", "Rejected", "Lapsed")
OFFER_LOST = ("Lapsed", "Did Not Join")
TASK_CLOSED = ("Completed", "Cancelled", "Template")


@frappe.whitelist()
def get_hiring_dashboard(
	company: str | None = None, branch: str | None = None, period: str | None = None, refresh=0
):
	"""The Hiring and Onboarding page: steps, figures, charts and the waiting list."""
	# the role and the company are checked before anything is read, from the cache too
	frappe.only_for(ROLES)
	scope = get_scope(company, branch, period)

	asked = [scope.company, scope.companies, scope.branch, scope.period, str(scope.today)]
	key = f"{CACHE_KEY}:{sha256_hash(frappe.as_json(asked))}"
	cached = None if cint(refresh) else frappe.cache.get_value(key)
	if cached and (now_datetime() - get_datetime(cached["as_of"])).total_seconds() < CACHE_SECONDS:
		return cached

	payload = build(scope)
	if not payload["failed"]:
		frappe.cache.set_value(key, payload, expires_in_sec=CACHE_SECONDS)
	return payload


def build(scope):
	return {
		"as_of": now_datetime().strftime("%Y-%m-%d %H:%M:%S"),
		"filters": {
			"company": scope.company,
			"branch": scope.branch,
			"period": scope.period,
			"period_label": scope.period_label,
			"from_date": str(scope.period_start),
			"to_date": str(scope.period_end),
		},
		"companies": scope.companies,
		"stale_days": STALE_DAYS,
		"steps": [step for step in (_guarded(build_step, scope) for build_step in STEPS) if step],
		"tiles": [tile for tile in (_guarded(build_tile, scope) for build_tile in TILES) if tile],
		"charts": [chart for chart in (_guarded(build_chart, scope) for build_chart in CHARTS) if chart],
		"actions": _guarded(_actions, scope) or [],
		"failed": scope.failed,
	}


def _guarded(builder, scope):
	"""One failing figure must not blank the page; the page says which one is missing."""
	try:
		return builder(scope)
	except Exception:
		name = getattr(builder, "__name__", "figure")
		scope.failed.append(_(name.strip("_").replace("_", " ").title()))
		frappe.log_error(
			title=f"Hiring and Onboarding: {getattr(builder, '__name__', 'figure')} failed",
			message=frappe.get_traceback(),
		)
		return None


# ------------------------------------------------------------------------------ scope


def get_scope(company=None, branch=None, period=None):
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

	period = period if period in PERIODS else DEFAULT_PERIOD
	start = getdate(get_first_day(add_months(today, 1 - PERIODS[period])))
	scope = frappe._dict(
		today=today,
		company=company or None,
		companies=[company] if company else permitted,
		company_filter=company_filter,
		branch=branch or None,
		period=period,
		period_start=start,
		period_end=today,
		period_label=_period_label(period, start, today),
		# set when the view is narrowed: applicants carry neither company nor branch, the
		# job opening they applied for does
		openings=None,
		# sets worked out once per build and read by more than one figure
		memo={},
		# the figures that could not be worked out, by name
		failed=[],
	)
	if company_filter is not None or scope.branch:
		scope.openings = (
			frappe.get_all("Job Opening", filters=_where(scope, {}, branch="location"), pluck="name")
			or NOBODY
		)
	return scope


def _period_label(period, start, end):
	if period == "this_month":
		return _("This month ({0})").format(end.strftime("%b %Y"))
	return _("Last {0} months ({1} to {2})").format(
		PERIODS[period], start.strftime("%b %Y"), end.strftime("%b %Y")
	)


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


def _where(scope, base=None, company="company", branch=None):
	"""`base` narrowed to the chosen company and branch, under the document's own fields."""
	filters = dict(base or {})
	if company and scope.company_filter is not None:
		filters[company] = scope.company_filter
	if branch and scope.branch:
		filters[branch] = scope.branch
	return filters


def _requisitions(scope, base):
	return _where(scope, base, branch="branch")


def _openings(scope, base):
	return _where(scope, base, branch="location")


def _applicants(scope, base):
	filters = dict(base)
	if scope.openings is not None:
		filters["job_title"] = ("in", scope.openings)
	return filters


def _offers(scope, base):
	return _where(scope, base, branch="branch")


def _forms(scope, base):
	"""Employee Onboarding Application: the joining form the candidate fills."""
	return _where(scope, base, company="target_company", branch="target_branch")


def _employees(scope, base):
	from indian_hrms_compliance.overrides.employee_master import exclude_virtual

	# management-only records are not hires
	return exclude_virtual(_where(scope, base, branch="branch"))


def _tasks(scope, base):
	"""Tasks of the onboarding projects in view: each Employee Onboarding makes one project."""
	return {**base, "project": ("in", _onboarding_projects(scope) or NOBODY)}


def _onboarding_projects(scope):
	if "projects" not in scope.memo:
		filters = _where(scope, {"docstatus": 1, "project": ("is", "set")})
		if scope.branch:
			# the onboarding carries no branch: the offer it came from does
			filters["job_offer"] = (
				"in",
				frappe.get_all("Job Offer", filters=_offers(scope, {}), pluck="name") or NOBODY,
			)
		scope.memo["projects"] = sorted(
			set(frappe.get_all("Employee Onboarding", filters=filters, pluck="project"))
		)
	return scope.memo["projects"]


def _has_field(doctype, fieldname):
	"""Fields being added to the hiring documents are read only once the site has them."""
	return frappe.get_meta(doctype).has_field(fieldname)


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


def _days(days):
	return _("1 day") if days == 1 else _("{0} days").format(days)


def _oldest(scope, doctype, filters, age_field):
	"""Days since the earliest `age_field` of the documents, never below zero."""
	oldest = frappe.get_all(doctype, filters=filters, fields=[agg("MIN", age_field, "oldest")])[0].oldest
	return max(date_diff(scope.today, getdate(oldest)), 0) if oldest else None


def _tile(key, label, doctype, filters, tone="grey", sub=None):
	count = _count(doctype, filters)
	return {
		"key": key,
		"label": label,
		"value": count,
		"fmt": "int",
		"count": count,
		"tone": tone if count else "grey",
		"sub": sub,
		"route": list_route(doctype, filters),
	}


def _names_tile(key, label, doctype, names, tone="grey", sub=None):
	names = sorted(names)
	return {
		"key": key,
		"label": label,
		"value": len(names),
		"fmt": "int",
		"count": len(names),
		"tone": tone if names else "grey",
		"sub": sub,
		"route": names_route(doctype, names),
	}


# ------------------------------------------------------------------------------ the steps


def _step(scope, key, title, who, doctype, filters, todo, age_field, late=False):
	"""One step of the chain: what waits there, who acts, the oldest, and what to do next.

	`late` reads the age as days past a due date (a task's expected end) instead of days
	waited since the document arrived at the step.
	"""
	count = _count(doctype, filters)
	step = {
		"key": key,
		"title": title,
		"who": who,
		"doctype": doctype,
		"count": count,
		"next": todo,
		"tone": "amber" if count else "grey",
		"oldest_days": None,
		"age_text": None,
		"route": list_route(doctype, filters),
	}
	days = _oldest(scope, doctype, filters, age_field) if count else None
	if days is not None:
		step["oldest_days"] = days
		if late:
			step["age_text"] = _("{0} late").format(_days(days)) if days else _("none late")
		else:
			step["age_text"] = _("oldest {0}").format(_days(days))
		if days > STALE_DAYS:
			step["tone"] = "red"
	return step


def _step_hr_head(scope):
	return _step(
		scope,
		"hr_head",
		_("HR Head approves the job requisition"),
		[_("HR Head")],
		"Job Requisition",
		_requisitions(scope, {"status": "Pending"}),
		_(
			"Open each requisition, read the job and the staffing plan note, then press Approve, "
			"Send back or Reject."
		),
		age_field="creation",
	)


def _step_md(scope):
	return _step(
		scope,
		"md",
		_("MD approves the job requisition"),
		[_("MD")],
		"Job Requisition",
		_requisitions(scope, {"status": "Waiting for MD"}),
		_("The MD presses Approve or Reject. The job opening is made by itself once the MD approves."),
		age_field="hr_approved_on",
	)


def _step_opening(scope):
	return _step(
		scope,
		"opening",
		_("Find candidates for the job opening"),
		[_("HR")],
		"Job Opening",
		_openings(scope, {"status": "Open"}),
		_(
			"Share the opening on job sites, with consultants and for referrals, and add every "
			"candidate as a Job Applicant for it."
		),
		age_field="posted_on",
	)


def _step_applicants(scope):
	return _step(
		scope,
		"applicants",
		_("Screen and interview the applicants"),
		[_("HR"), _("Hiring Manager")],
		"Job Applicant",
		_applicants(scope, {"status": ("in", APPLICANT_ACTIVE)}),
		_(
			"Call each applicant and set up interviews with the Hiring Manager. Mark each one "
			"Shortlisted, Hold or Rejected."
		),
		age_field="creation",
	)


def _step_offer(scope):
	return _step(
		scope,
		"offer",
		_("Make and send the job offer"),
		[_("HR"), _("HR Head and MD above the pay band")],
		"Job Offer",
		_offers(scope, {"docstatus": ("<", 2), "status": ("in", OFFER_UNSENT)}),
		_(
			"Pick the salary structure and enter the CTC, and check the pay breakup. Pay above "
			"the band needs the HR Head and then the MD to approve it. Submit the offer, then "
			"send the candidate the link: Candidate, then Candidate Link, by email or copied."
		),
		age_field="creation",
	)


def _step_accept(scope):
	return _step(
		scope,
		"accept",
		_("Candidate accepts the offer"),
		[_("Candidate")],
		"Job Offer",
		_offers(scope, {"docstatus": 1, "status": "Awaiting Response"}),
		_(
			"The candidate opens the link, sees the pay in full and accepts or declines. "
			"Accepting opens their joining form. A walk-in accepts in person with the signed "
			"offer. No answer in two or three days? Call them; on the valid-till date it lapses."
		),
		age_field="offer_date",
	)


def _step_form(scope):
	return _step(
		scope,
		"form",
		_("Candidate fills the joining form"),
		[_("Candidate")],
		"Employee Onboarding Application",
		_forms(scope, {"status": "Draft"}),
		_(
			"The candidate fills the form from the Invite Link. If they are in the office, fill "
			"it in with them and press Send for Verification."
		),
		age_field="creation",
	)


def _step_verify(scope):
	return _step(
		scope,
		"verify",
		_("HR checks the joining form"),
		[_("HR")],
		"Employee Onboarding Application",
		_forms(scope, {"status": "Pending Verification"}),
		_(
			"Check PAN, Aadhaar, bank details and the photo against the documents uploaded. "
			"Then press Mark Verified, or Reject with the reason."
		),
		age_field="submitted_on",
	)


def _step_tasks(scope):
	return _step(
		scope,
		"tasks",
		_("Finish the onboarding tasks"),
		[_("HR"), _("Task owners")],
		"Task",
		_tasks(scope, {"status": ("not in", TASK_CLOSED)}),
		_(
			"Accepting the offer starts the Employee Onboarding: the company's onboarding "
			"template gives the tasks (laptop, email, ID card, induction), each sent to the "
			"person its rule finds, such as the reporting manager or IT in the branch. They "
			"close it from Approvals in the app, or hand it to HR. Someone who leaves hands "
			"theirs on."
		),
		age_field="exp_end_date",
		late=True,
	)


def _step_employee(scope):
	return _step(
		scope,
		"employee",
		_("Create the employee"),
		[_("HR")],
		"Employee Onboarding Application",
		_forms(scope, {"status": "Verified"}),
		_(
			"Open the verified form and press Create Employee, once the tasks marked required "
			"before joining are done. It makes the employee, the login and the salary "
			"structure assignment."
		),
		age_field="verified_on",
	)


STEPS = (
	_step_hr_head,
	_step_md,
	_step_opening,
	_step_applicants,
	_step_offer,
	_step_accept,
	_step_form,
	_step_verify,
	_step_tasks,
	_step_employee,
)


# ----------------------------------------------------------------------------- the figures


def _in_period(scope):
	return ("between", [scope.period_start, scope.period_end])


def joined_by_requisition(requisitions):
	"""People who joined through each requisition, by name of requisition.

	Through the applicant and the job opening they applied for, as `job_requisition.joined`
	counts them, and through an offer made for the requisition once offers carry one. A
	person reached both ways counts once. One query a way, for all the requisitions.
	"""
	if not requisitions:
		return Counter()
	names = tuple(requisitions)
	pairs = set()
	if _has_field("Employee", "job_applicant"):
		pairs.update(
			tuple(row)
			for row in frappe.db.sql(
				"""select jo.job_requisition, e.name
				from `tabEmployee` e
				join `tabJob Applicant` ja on ja.name = e.job_applicant
				join `tabJob Opening` jo on jo.name = ja.job_title
				where jo.job_requisition in %(names)s""",
				{"names": names},
			)
		)
	if _has_field("Employee", "job_offer") and _has_field("Job Offer", "job_requisition"):
		pairs.update(
			tuple(row)
			for row in frappe.db.sql(
				"""select jof.job_requisition, e.name
				from `tabEmployee` e
				join `tabJob Offer` jof on jof.name = e.job_offer
				where jof.job_requisition in %(names)s""",
				{"names": names},
			)
		)
	return Counter(requisition for requisition, _employee in pairs)


def _open_positions(scope):
	"""People still to hire on the approved requisitions: asked for, less those who joined."""
	filters = _requisitions(scope, {"status": "Open & Approved"})
	approved = frappe.get_all("Job Requisition", filters=filters, fields=["name", "no_of_positions"])
	joined = joined_by_requisition([row.name for row in approved])
	asked = sum(cint(row.no_of_positions) for row in approved)
	came = sum(min(joined.get(row.name, 0), cint(row.no_of_positions)) for row in approved)
	on_hold = _count("Job Requisition", _requisitions(scope, {"status": "On Hold"}))
	sub = _("{0} asked for on {1} approved requisitions, {2} joined").format(asked, len(approved), came)
	if on_hold:
		sub += "; " + _("{0} more requisitions on hold").format(on_hold)
	return {
		"key": "open_positions",
		"label": _("Open positions"),
		"value": asked - came,
		"fmt": "int",
		"count": len(approved),
		"tone": "blue" if asked - came else "grey",
		"sub": sub,
		"route": list_route("Job Requisition", filters),
	}


def _awaiting_reply(scope):
	tile = _tile(
		"awaiting_reply",
		_("Offers awaiting a reply"),
		"Job Offer",
		_offers(scope, {"docstatus": 1, "status": "Awaiting Response"}),
		tone="amber",
	)
	expired = _count(
		"Job Offer",
		_offers(
			scope,
			{"docstatus": 1, "status": "Awaiting Response", "offer_valid_till": ("<", scope.today)},
		),
	)
	if expired:
		tile["sub"] = _("{0} past the valid-till date").format(expired)
		tile["tone"] = "red"
	return tile


def accepted_not_joined(scope):
	"""Accepted offers no employee has come from yet: none carries the offer or its applicant."""
	if "accepted_not_joined" in scope.memo:
		return scope.memo["accepted_not_joined"]
	offers = frappe.get_all(
		"Job Offer",
		filters=_offers(scope, {"docstatus": 1, "status": "Accepted"}),
		fields=["name", "job_applicant", "applicant_email", "date_of_joining"],
	)
	joined = set()
	if offers and _has_field("Employee", "job_offer"):
		joined.update(
			frappe.get_all(
				"Employee", filters={"job_offer": ("in", [row.name for row in offers])}, pluck="job_offer"
			)
		)
	by_applicant = {}
	for row in offers:
		if row.job_applicant:
			by_applicant.setdefault(row.job_applicant, []).append(row.name)
	if by_applicant and _has_field("Employee", "job_applicant"):
		for applicant in frappe.get_all(
			"Employee", filters={"job_applicant": ("in", list(by_applicant))}, pluck="job_applicant"
		):
			joined.update(by_applicant.get(applicant, []))
	scope.memo["accepted_not_joined"] = [row for row in offers if row.name not in joined]
	return scope.memo["accepted_not_joined"]


def _accepted_waiting(scope):
	waiting = accepted_not_joined(scope)
	late = [row for row in waiting if row.date_of_joining and getdate(row.date_of_joining) < scope.today]
	return _names_tile(
		"accepted_not_joined",
		_("Accepted, not joined yet"),
		"Job Offer",
		[row.name for row in waiting],
		tone="amber" if late else "blue",
		sub=_("{0} past the joining date").format(len(late)) if late else None,
	)


def _lost(scope):
	return _tile(
		"lost",
		_("Offers lapsed or not joined"),
		"Job Offer",
		_offers(scope, {"docstatus": 1, "status": ("in", OFFER_LOST), "offer_date": _in_period(scope)}),
		tone="red",
		sub=_("Of the offers made in the period"),
	)


def _joined(scope):
	return _tile(
		"joined",
		_("Joined"),
		"Employee",
		_employees(scope, {"date_of_joining": _in_period(scope)}),
		tone="green",
		sub=scope.period_label,
	)


def _tasks_overdue(scope):
	return _tile(
		"tasks_overdue",
		_("Onboarding tasks overdue"),
		"Task",
		_tasks(scope, {"status": ("not in", TASK_CLOSED), "exp_end_date": ("<", scope.today)}),
		tone="red",
		sub=_("Open tasks past their expected end date"),
	)


def _time_to_fill(scope):
	"""Days from the MD's approval to the day the last person joined, over the requisitions
	filled in the period. One with no MD approval date (approved before the date was kept)
	counts from the day it was raised."""
	filters = _requisitions(scope, {"status": "Filled", "completed_on": _in_period(scope)})
	rows = frappe.get_all(
		"Job Requisition", filters=filters, fields=["md_approved_on", "posting_date", "completed_on"]
	)
	days = [
		max(date_diff(row.completed_on, row.md_approved_on or row.posting_date), 0)
		for row in rows
		if row.completed_on and (row.md_approved_on or row.posting_date)
	]
	tile = {
		"key": "time_to_fill",
		"label": _("Average time to fill"),
		"value": None,
		"fmt": "text",
		"text": _("Nothing filled"),
		"count": len(rows),
		"tone": "grey",
		"sub": _("{0} requisitions filled, from the MD's approval to the last joiner").format(len(rows)),
		"route": list_route("Job Requisition", filters),
	}
	if days:
		tile.update(value=round(sum(days) / len(days), 1), fmt="days", tone="blue")
	return tile


def _acceptance_rate(scope):
	"""Accepted, of the offers made in the period that were answered or ran out."""
	made = {"docstatus": 1, "offer_date": _in_period(scope)}
	answered = _offers(scope, {**made, "status": ("in", OFFER_ANSWERED)})
	total = _count("Job Offer", answered)
	accepted = _count("Job Offer", _offers(scope, {**made, "status": ("in", OFFER_ACCEPTED)}))
	tile = {
		"key": "acceptance_rate",
		"label": _("Offer acceptance rate"),
		"value": None,
		"fmt": "text",
		"text": _("No answers yet"),
		"count": total,
		"accepted": accepted,
		"tone": "grey",
		"sub": _("{0} of {1} answered offers accepted").format(accepted, total),
		"route": list_route("Job Offer", answered),
	}
	if total:
		rate = round(accepted * 100 / total)
		tile.update(
			value=rate, fmt="percent", tone="green" if rate >= 70 else "amber" if rate >= 50 else "red"
		)
	return tile


TILES = (
	_open_positions,
	_awaiting_reply,
	_accepted_waiting,
	_lost,
	_joined,
	_tasks_overdue,
	_time_to_fill,
	_acceptance_rate,
)


# ------------------------------------------------------------------------------ the charts


def _chart(key, title, kind, points, sub=None, color="blue"):
	"""A chart and, for each point, the list it counted, so a click on it opens that list."""
	return {
		"key": key,
		"title": title,
		"type": kind,
		"sub": sub,
		"color": color,
		"labels": [point["label"] for point in points],
		"values": [point["value"] for point in points],
		"points": points,
	}


def _point(label, doctype, filters):
	return {"label": label, "value": _count(doctype, filters), "route": list_route(doctype, filters)}


def _funnel(scope):
	period = _in_period(scope)
	made = {"docstatus": 1, "offer_date": period}
	return _chart(
		"funnel",
		_("From applicant to employee"),
		"bar",
		[
			_point(_("Applicants"), "Job Applicant", _applicants(scope, {"creation": period})),
			_point(_("Offers made"), "Job Offer", _offers(scope, made)),
			_point(
				_("Offers accepted"), "Job Offer", _offers(scope, {**made, "status": ("in", OFFER_ACCEPTED)})
			),
			_point(_("Joined"), "Employee", _employees(scope, {"date_of_joining": period})),
		],
		sub=scope.period_label,
	)


def _joiners_by_month(scope):
	"""Joiners in each of the last twelve months: one query, grouped here."""
	first = getdate(get_first_day(add_months(scope.today, -11)))
	joined = Counter(
		getdate(day).strftime("%Y-%m")
		for day in frappe.get_all(
			"Employee",
			filters=_employees(scope, {"date_of_joining": ("between", [first, scope.today])}),
			pluck="date_of_joining",
		)
		if day
	)
	points = []
	for i in range(12):
		start = getdate(add_months(first, i))
		end = min(getdate(get_last_day(start)), scope.today)
		points.append(
			{
				"label": start.strftime("%b %y"),
				"value": joined.get(start.strftime("%Y-%m"), 0),
				"route": list_route(
					"Employee", _employees(scope, {"date_of_joining": ("between", [start, end])})
				),
			}
		)
	return _chart("joiners", _("Joiners per month"), "bar", points, sub=_("Last 12 months"), color="green")


def _requisitions_by_department(scope):
	base = {"status": ("in", REQUISITION_OPEN)}
	rows = frappe.get_all(
		"Job Requisition",
		filters=_requisitions(scope, base),
		fields=["department", agg("COUNT", "name", "total")],
		group_by="department",
	)
	points = [
		{
			"label": row.department or _("No department"),
			"value": row.total,
			"route": list_route(
				"Job Requisition",
				_requisitions(scope, {**base, "department": row.department or ("is", "not set")}),
			),
		}
		for row in sorted(rows, key=lambda row: (-row.total, row.department or ""))[:10]
	]
	return _chart(
		"departments",
		_("Open job requisitions by department"),
		"bar",
		points,
		sub=_("Not yet filled, rejected or cancelled"),
		color="orange",
	)


CHARTS = (_funnel, _joiners_by_month, _requisitions_by_department)


# ---------------------------------------------------------------------------- waiting list


def _action(
	actions,
	scope,
	key,
	label,
	doctype,
	filters,
	tone="amber",
	who=None,
	age_field=None,
	late=False,
	hint=None,
):
	"""Add a row to the waiting list, when there is anything to do."""
	count = _count(doctype, filters)
	if not count:
		return
	row = {
		"key": key,
		"label": label,
		"count": count,
		"tone": tone,
		"who": who,
		"hint": hint,
		"route": list_route(doctype, filters),
	}
	days = _oldest(scope, doctype, filters, age_field) if age_field else None
	if days:
		row["oldest_days"] = days
		row["age_text"] = (_("{0} late") if late else _("oldest {0}")).format(_days(days))
		if days > STALE_DAYS and tone == "amber":
			row["tone"] = "red"
	actions.append(row)


def _names_action(actions, key, label, doctype, names, tone="amber", who=None, hint=None):
	if not names:
		return
	actions.append(
		{
			"key": key,
			"label": label,
			"count": len(names),
			"tone": tone,
			"who": who,
			"hint": hint,
			"route": names_route(doctype, names),
		}
	)


def _actions(scope):
	"""What waits on someone in hiring and onboarding, most urgent first."""
	actions = []
	today = scope.today
	add = partial(_action, actions, scope)
	requisitions = partial(_requisitions, scope)
	forms = partial(_forms, scope)

	add(
		"hr_head",
		_("Job requisitions for the HR Head"),
		"Job Requisition",
		requisitions({"status": "Pending"}),
		who=_("HR Head"),
		age_field="creation",
	)
	add(
		"md",
		_("Job requisitions for the MD"),
		"Job Requisition",
		requisitions({"status": "Waiting for MD"}),
		who=_("MD"),
		age_field="hr_approved_on",
	)
	add(
		"sent_back",
		_("Job requisitions sent back to the requester"),
		"Job Requisition",
		requisitions({"status": "Sent Back"}),
		tone="blue",
		who=_("Hiring Manager"),
		hint=_("The requester changes what the approver asked for and sends it again."),
	)
	add(
		"slow_to_fill",
		_("Approved job requisitions open over {0} days").format(SLOW_FILL_DAYS),
		"Job Requisition",
		requisitions(
			{"status": "Open & Approved", "md_approved_on": ("<", add_days(today, -SLOW_FILL_DAYS))}
		),
		tone="blue",
		who=_("HR"),
		hint=_("Tell the Hiring Manager where the search stands."),
	)
	_names_action(
		actions,
		"no_replacement",
		_("Leaving soon, no replacement asked for"),
		"Employee",
		_leaving_without_replacement(scope),
		tone="blue",
		who=_("Hiring Manager"),
		hint=_("Ask for a replacement from the org chart, so the new person joins before the leaver goes."),
	)
	_names_action(
		actions,
		"above_band",
		_("Draft offers above the pay band, not yet approved"),
		"Job Offer",
		_offers_above_band(scope),
		who=_("HR Head and MD"),
		hint=_(
			"The pay is above the job opening's pay band, so the HR Head and then the MD "
			"approve it on the offer before it is sent."
		),
	)
	add(
		"offer_expired",
		_("Offers past their valid-till date, no answer"),
		"Job Offer",
		_offers(scope, {"docstatus": 1, "status": "Awaiting Response", "offer_valid_till": ("<", today)}),
		tone="red",
		who=_("HR"),
		hint=_("Call the candidate. Extend the offer, or mark it lapsed."),
	)
	waiting = accepted_not_joined(scope)
	_names_action(
		actions,
		"joining_date_passed",
		_("Joining date passed, not an employee yet"),
		"Job Offer",
		[row.name for row in waiting if row.date_of_joining and getdate(row.date_of_joining) < today],
		tone="red",
		who=_("HR"),
		hint=_(
			"If they joined, finish the joining form and create the employee. If they did not, "
			"mark the offer Did Not Join."
		),
	)
	_names_action(
		actions,
		"no_joining_form",
		_("Accepted offers with no joining form"),
		"Job Offer",
		_without_joining_form(waiting),
		who=_("HR"),
		hint=_(
			"Open the offer and press Candidate, then Joining Form. On the form, press Invite Link "
			"and send it to the candidate."
		),
	)
	add(
		"forms_to_check",
		_("Joining forms to check"),
		"Employee Onboarding Application",
		forms({"status": "Pending Verification"}),
		who=_("HR"),
		age_field="submitted_on",
	)
	add(
		"to_make_employees",
		_("Verified joiners to make employees"),
		"Employee Onboarding Application",
		forms({"status": "Verified"}),
		who=_("HR"),
		age_field="verified_on",
	)
	add(
		"tasks_overdue",
		_("Onboarding tasks overdue"),
		"Task",
		_tasks(scope, {"status": ("not in", TASK_CLOSED), "exp_end_date": ("<", today)}),
		tone="red",
		who=_("Task owners"),
		age_field="exp_end_date",
		late=True,
	)
	return sorted(actions, key=lambda row: TONE_ORDER.get(row["tone"], 3))


def _leaving_without_replacement(scope):
	"""People with a relieving date in the next 60 days and no requisition to replace them."""
	leaving = frappe.get_all(
		"Employee",
		filters=_employees(
			scope,
			{
				"status": "Active",
				"relieving_date": ("between", [scope.today, add_days(scope.today, LEAVING_DAYS)]),
			},
		),
		pluck="name",
	)
	if not leaving or not _has_field("Job Requisition", "replaces"):
		return []
	replaced = set(
		frappe.get_all(
			"Job Requisition",
			filters={"replaces": ("in", leaving), "status": ("not in", ("Rejected", "Cancelled"))},
			pluck="replaces",
		)
	)
	return sorted(set(leaving) - replaced)


def _offers_above_band(scope):
	"""Draft offers above the pay band without both approvals. Each save marks the offer
	(offer_flow.mark_band); the HR Head and then the MD approve it."""
	rows = frappe.get_all(
		"Job Offer",
		filters=_offers(scope, {"docstatus": 0, "above_band": 1}),
		fields=["name", "band_approved_by", "band_md_approved_by"],
	)
	return [row.name for row in rows if not (row.band_approved_by and row.band_md_approved_by)]


def _without_joining_form(offers):
	"""Of accepted offers, those with no joining form yet, matched by applicant or by email
	as `start_onboarding_from_offer` matches them."""
	if not offers:
		return []
	applicants = sorted({row.job_applicant for row in offers if row.job_applicant})
	emails = sorted({(row.applicant_email or "").strip().lower() for row in offers} - {""})
	have_form = set()
	if applicants:
		have_form.update(
			frappe.get_all(
				"Employee Onboarding Application",
				filters={"job_applicant": ("in", applicants), "status": ("!=", "Rejected")},
				pluck="job_applicant",
			)
		)
	if emails:
		have_form.update(
			(email or "").strip().lower()
			for email in frappe.get_all(
				"Employee Onboarding Application",
				filters={"personal_email": ("in", emails), "status": ("!=", "Rejected")},
				pluck="personal_email",
			)
		)
	return [
		row.name
		for row in offers
		if row.job_applicant not in have_form and (row.applicant_email or "").strip().lower() not in have_form
	]
