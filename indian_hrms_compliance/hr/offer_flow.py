# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Job offers: every offer is for an approved requisition, and the candidate answers it
on a private link.

- An offer is made to a Job Applicant of a job opening raised from a requisition the HR
  Head and the MD approved. Company, designation, department, branch and reporting are
  the requisition's.
- Before it is sent: an active salary structure and pay, a joining date and a date the
  offer is valid till; no more offers out, or people joined, than the positions asked for.
- Gross pay a month above the band (the expected pay approved on the requisition, or the
  opening's upper range where that is lower): the HR Head and then the MD approve it before
  HR sends it. Below the band is fine.
- The candidate opens the private link: the offer and its pay breakup, Accept or Decline.
  Accepting opens the joining form, with company, designation, department, joining date,
  pay, email and mobile fixed. A walk-in candidate accepts in person: HR attaches the
  signed offer.
- The link ends with the valid-till date and the offer lapses. An accepted offer whose
  candidate does not come is marked Did Not Join; the HR Manager takes an offer back by
  cancelling it. Each frees the position, and ends the joining form and the onboarding.
- The offer's status, answer and approvals are written here only: a save never moves them.

Offers made before requisitions were required (no requisition behind the applicant's
opening) finish the way they started.
"""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import (
	add_days,
	cint,
	flt,
	fmt_money,
	get_link_to_form,
	get_url,
	getdate,
	now_datetime,
	today,
)

from indian_hrms_compliance.hr import approvers, onboarding_hub
from indian_hrms_compliance.utils.jobs import on_its_own

HR_ROLES = ("HR Manager", "HR User", "System Manager")
# sent, or about to be, and not answered
AWAITING = ("Ready to Send", "Awaiting Response")
# an offer that holds a position until the person joins, or the offer ends
HOLDING = (*AWAITING, "Accepted")
LINK_ROUTE = "/offer"
OPEN_APPLICATION = ("Draft", "Pending Verification", "Verified")


# ---------------------------------------------------------------------------- requisition


def requisition_of(job_applicant: str | None):
	"""The requisition behind the applicant's job opening, with the opening's pay band."""
	opening = job_applicant and frappe.db.get_value("Job Applicant", job_applicant, "job_title")
	if not opening:
		return None
	band = frappe.db.get_value(
		"Job Opening",
		opening,
		["name", "job_requisition", "upper_range", "salary_per"],
		as_dict=True,
	)
	if not band or not band.job_requisition:
		return None
	req = frappe.db.get_value(
		"Job Requisition",
		band.job_requisition,
		[
			"name",
			"status",
			"company",
			"designation",
			"department",
			"branch",
			"reports_to",
			"no_of_positions",
			"expected_compensation",
		],
		as_dict=True,
	)
	if req:
		req.opening = band.name
		req.upper_range = flt(band.upper_range) / (12 if band.salary_per == "Year" else 1)
	return req


def apply_requisition(offer):
	"""Job Offer validate: the offer is for the requisition behind the applicant, and takes
	its place in the organisation from it. On sending too: what was typed after the last save
	of the draft counts then."""
	req = requisition_of(offer.job_applicant)
	if offer.is_new():
		if not offer.job_applicant:
			frappe.throw(
				_(
					"Make the offer from the candidate's Job Applicant. Every offer is for a job "
					"opening of an approved job requisition."
				),
				title=_("Job Applicant needed"),
			)
		if not req:
			opening = frappe.db.get_value("Job Applicant", offer.job_applicant, "job_title")
			frappe.throw(
				_(
					"The job opening {0} was not raised from a job requisition. Raise a requisition, "
					"have the HR Head and the MD approve it, and add the candidate to its opening."
				).format(frappe.bold(opening or _("(none)"))),
				title=_("No approved requisition"),
			)
		check_requisition_open(req)
		check_applicant(offer)
	if not req:
		before = offer.get_doc_before_save()
		if before and before.job_requisition:
			frappe.throw(
				_("This offer is for Job Requisition {0}: choose an applicant of its job opening.").format(
					before.job_requisition
				),
				title=_("No approved requisition"),
			)
		offer.job_requisition = None
		return
	offer.job_requisition = req.name
	for field in ("company", "designation", "department", "branch", "reports_to"):
		if req.get(field):
			offer.set(field, req.get(field))


def check_applicant(offer):
	"""An applicant turned down or kept waiting is not offered the job."""
	status = offer.job_applicant and frappe.db.get_value("Job Applicant", offer.job_applicant, "status")
	if status in ("Rejected", "Hold"):
		frappe.throw(
			_("Job Applicant {0} is {1}. Mark them Shortlisted before you offer the job.").format(
				get_link_to_form("Job Applicant", offer.job_applicant), frappe.bold(_(status))
			),
			title=_("Applicant not shortlisted"),
		)


def live_offer_of(job_applicant: str | None):
	"""The applicant's submitted offer that is out or accepted, if any."""
	if not job_applicant:
		return None
	return frappe.db.get_value(
		"Job Offer",
		{"job_applicant": job_applicant, "docstatus": 1, "status": ("in", HOLDING)},
		["name", "status"],
		as_dict=True,
		order_by="creation desc",
	)


def check_requisition_open(req):
	if req.status != "Open & Approved":
		frappe.throw(
			_("Job Requisition {0} is {1}. Offers are made only while it is Open & Approved.").format(
				get_link_to_form("Job Requisition", req.name), frappe.bold(_(req.status))
			),
			title=_("Requisition not open"),
		)


def joined_through(requisition: str) -> set:
	"""Employees who joined through the requisition: by their applicant's job opening, by
	the offer they accepted, or by the requisition set on them."""
	people = set(
		frappe.db.sql_list(
			"""select e.name
			from `tabEmployee` e
			join `tabJob Applicant` ja on ja.name = e.job_applicant
			join `tabJob Opening` jo on jo.name = ja.job_title
			where jo.job_requisition = %s""",
			requisition,
		)
	)
	if frappe.get_meta("Employee").has_field("job_offer"):
		people.update(
			frappe.db.sql_list(
				"""select e.name
				from `tabEmployee` e
				join `tabJob Offer` jof on jof.name = e.job_offer
				where jof.job_requisition = %s""",
				requisition,
			)
		)
	if frappe.get_meta("Employee").has_field("job_requisition"):
		# stamped from the offer, or set by a System Manager adding someone directly
		people.update(frappe.get_all("Employee", filters={"job_requisition": requisition}, pluck="name"))
	return people


def joining_problem(job_offer: str) -> str:
	"""Why the offer cannot make an employee now, or "": it must be accepted, and its
	requisition must have a position nobody has joined in yet."""
	offer = frappe.db.get_value(
		"Job Offer", job_offer, ["docstatus", "status", "job_requisition"], as_dict=True
	)
	if not offer:
		return _("Job Offer {0} does not exist.").format(job_offer)
	if offer.docstatus != 1 or offer.status != "Accepted":
		return _("Job Offer {0} is {1}: only an accepted offer makes an employee.").format(
			job_offer, _(offer.status or "Draft")
		)
	if not offer.job_requisition:
		return ""
	positions = cint(frappe.db.get_value("Job Requisition", offer.job_requisition, "no_of_positions"))
	if len(joined_through(offer.job_requisition)) >= positions:
		return _(
			"All {0} positions of Job Requisition {1} are filled: raise one for another position."
		).format(positions, offer.job_requisition)
	return ""


def offers_holding(requisition: str, exclude: str | None = None, lock: bool = False) -> list:
	"""Submitted offers of the requisition that hold a position: not answered yet, or
	accepted by someone who has not joined. With lock, those sent by others since this
	request began count too: a plain read sees the database as it was then."""
	offers = frappe.db.get_values(
		"Job Offer",
		{
			"job_requisition": requisition,
			"docstatus": 1,
			"status": ("in", HOLDING),
			"name": ("!=", exclude or ""),
		},
		["name", "job_applicant"],
		as_dict=True,
		order_by="creation desc",
		for_update=lock,
	)
	return [o.name for o in offers if not _employee_of(o)]


def _employee_of(offer) -> str | None:
	employee = None
	if frappe.get_meta("Employee").has_field("job_offer"):
		employee = frappe.db.get_value("Employee", {"job_offer": offer.name}, "name")
	if not employee and offer.get("job_applicant"):
		employee = frappe.db.get_value("Employee", {"job_applicant": offer.job_applicant}, "name")
	return employee


def joined_and_left(offer) -> bool:
	employee = _employee_of(offer)
	return bool(employee) and frappe.db.get_value("Employee", employee, "status") == "Left"


@contextmanager
def _somebody_first(message):
	"""A locking read of a record another user changed since this request began: newer
	MariaDB versions refuse it with an error, older ones return it as it is now."""
	try:
		yield
	except frappe.QueryDeadlockError:
		frappe.throw(message, title=_("Changed just now"))


def check_positions(offer):
	# two offers sent at once: the second waits here, and counts the first
	req = frappe.db.get_value(
		"Job Requisition",
		offer.job_requisition,
		["name", "no_of_positions", "status"],
		as_dict=True,
		for_update=True,
	)
	check_requisition_open(req)
	positions = cint(req.no_of_positions)
	joined = len(joined_through(req.name))
	with _somebody_first(
		_("Another offer of this requisition was sent just now. Reload and send yours again.")
	):
		holding = len(offers_holding(req.name, exclude=offer.name, lock=True))
	if joined + holding >= positions:
		frappe.throw(
			_(
				"All {0} positions of Job Requisition {1} are taken: {2} joined and {3} offers out. "
				"Wait for an answer, or raise a requisition for another position."
			).format(positions, get_link_to_form("Job Requisition", req.name), joined, holding),
			title=_("No position left"),
		)


# ---------------------------------------------------------------------------- pay band


def band_ceiling(offer) -> float:
	"""Gross pay a month above which the offer needs the HR Head and the MD: what they
	approved on the requisition. HR edits the opening's range, so it only lowers it."""
	req = requisition_of(offer.job_applicant)
	if req:
		limits = [flt(pay) for pay in (req.upper_range, req.expected_compensation) if flt(pay)]
		return min(limits, default=0.0)
	opening = offer.job_applicant and frappe.db.get_value("Job Applicant", offer.job_applicant, "job_title")
	band = opening and frappe.db.get_value(
		"Job Opening", opening, ["upper_range", "salary_per"], as_dict=True
	)
	return flt(band.upper_range) / (12 if band.salary_per == "Year" else 1) if band else 0


BAND_APPROVALS = ("band_approved_by", "band_approved_on", "band_md_approved_by", "band_md_approved_on")


def mark_band(offer):
	"""Job Offer validate: flag pay above the band; a change of pay takes back the
	approvals. On sending too, or pay raised together with it would pass."""
	ceiling = band_ceiling(offer)
	offer.band_ceiling = ceiling
	offer.above_band = 1 if ceiling and flt(offer.gross) > ceiling else 0
	before = None if offer.is_new() else offer.get_doc_before_save()
	pay_changed = before is not None and flt(before.gross) != flt(offer.gross)
	if not offer.above_band or pay_changed:
		for field in BAND_APPROVALS:
			offer.set(field, None)


def check_pay_band(offer):
	"""Job Offer before_submit: pay above the band is sent once the HR Head and the MD
	approved it."""
	mark_band(offer)
	if not offer.above_band or (offer.band_approved_by and offer.band_md_approved_by):
		return
	waiting = _("the HR Head") if not offer.band_approved_by else _("the MD")
	frappe.throw(
		_(
			"The gross pay {0} a month is above the pay band ({1} a month). The HR Head and then "
			"the MD approve it before it is sent (Approve Above Band). Waiting for {2}."
		).format(
			fmt_money(offer.gross, currency=offer.currency),
			fmt_money(offer.band_ceiling, currency=offer.currency),
			waiting,
		),
		title=_("Above the pay band"),
	)


def _nobody_else(offer, user=None) -> bool:
	"""The final approval by the person who made the offer and gave the first one too: then
	nobody else has looked at the pay."""
	return (user or frappe.session.user) == offer.owner == offer.band_approved_by


def may_approve_band(offer, user=None) -> bool:
	"""Whether the user is the one the pay above the band waits for: the button on the form."""
	if offer.docstatus != 0 or not offer.above_band or offer.band_md_approved_by:
		return False
	if not offer.band_approved_by:
		return approvers.holds(approvers.HIRING_FIRST, user)
	return approvers.holds(approvers.HIRING_FINAL, user) and not _nobody_else(offer, user)


@frappe.whitelist(methods=["POST"])
def approve_above_band(job_offer: str) -> dict:
	"""Pay above the band: the HR Head approves, then the MD. One person with both roles
	takes both steps, unless they made the offer. HR then sends the offer."""
	first = approvers.holds(approvers.HIRING_FIRST)
	final = approvers.holds(approvers.HIRING_FINAL)
	if not (first or final):
		frappe.throw(_("Only the HR Head and the MD approve pay above the band."), frappe.PermissionError)
	offer = frappe.get_doc("Job Offer", job_offer)
	offer.check_permission("read")
	if offer.docstatus != 0:
		frappe.throw(_("Only a draft offer is approved."))
	mark_band(offer)
	if not offer.above_band:
		frappe.throw(_("The pay is within the band: no approval is needed."))
	pay = _("{0} a month, above the band of {1}").format(
		fmt_money(offer.gross, currency=offer.currency),
		fmt_money(offer.band_ceiling, currency=offer.currency),
	)
	said = []
	if not offer.band_approved_by and first:
		offer.band_approved_by, offer.band_approved_on = frappe.session.user, now_datetime()
		said.append(_("HR Head approved the pay of {0}.").format(pay))
	if offer.band_approved_by and not offer.band_md_approved_by and final and not _nobody_else(offer):
		offer.band_md_approved_by, offer.band_md_approved_on = frappe.session.user, now_datetime()
		said.append(_("MD approved the pay of {0}.").format(pay))
	if not said:
		frappe.throw(
			_("The HR Head approves first, then the MD.")
			if not offer.band_approved_by
			else _("You made this offer and approved its pay as the HR Head, so another person gives the final approval.")
			if final and _nobody_else(offer)
			else _("Waiting for the MD (role {0}).").format(approvers.named(approvers.HIRING_FINAL))
		)
	offer.flags.ignore_permissions = True
	offer.flags.band_approval = True
	offer.save()
	for line in said:
		offer.add_comment("Info", line)
	if not offer.band_md_approved_by:
		_tell(
			set(approvers.holders(approvers.HIRING_FINAL)),
			_("Pay above the band to approve: {0} for {1}.").format(offer.applicant_name, offer.designation),
			offer,
		)
	else:
		_tell(
			{offer.owner},
			_("Pay above the band approved: you can send the offer to {0}.").format(offer.applicant_name),
			offer,
		)
	return {field: str(offer.get(field) or "") for field in BAND_APPROVALS}


# ---------------------------------------------------------------------------- before sending


def check_before_sending(offer):
	"""Job Offer before_submit."""
	from indian_hrms_compliance.hr.pay_assignment import check_structure_usable

	missing = [
		label
		for label, value in (
			(_("Salary Structure"), offer.salary_structure),
			(_("Date of Joining"), offer.date_of_joining),
			(_("Offer Valid Till"), offer.offer_valid_till),
		)
		if not value
	]
	if missing:
		frappe.throw(_("Fill these before sending the offer: {0}.").format(", ".join(missing)))
	check_structure_usable(offer.salary_structure)
	if flt(offer.ctc) <= 0:
		frappe.throw(_("The offer has no pay: enter the CTC or the base pay."))
	if getdate(offer.offer_valid_till) < getdate(today()):
		frappe.throw(_("Offer Valid Till is in the past."))
	if getdate(offer.offer_valid_till) < getdate(offer.offer_date):
		frappe.throw(_("Offer Valid Till is before the offer date."))
	if getdate(offer.date_of_joining) < getdate(offer.offer_date):
		frappe.throw(_("The Date of Joining is before the offer date."))
	if getdate(offer.offer_valid_till) > getdate(offer.date_of_joining):
		frappe.throw(
			_("Offer Valid Till is after the Date of Joining: the candidate answers before joining.")
		)
	check_applicant(offer)
	if offer.reports_to and frappe.db.get_value("Employee", offer.reports_to, "status") != "Active":
		frappe.throw(
			_("{0} is not an active employee. Set who the joiner reports to on Job Requisition {1}.").format(
				frappe.bold(offer.reports_to), offer.job_requisition or "-"
			)
			if offer.job_requisition
			else _("{0} is not an active employee: choose who the joiner reports to.").format(
				frappe.bold(offer.reports_to)
			),
			title=_("Reports To has left"),
		)
	if offer.job_requisition:
		check_requisition_open(
			frappe.db.get_value("Job Requisition", offer.job_requisition, ["name", "status"], as_dict=True)
		)
		check_positions(offer)
	check_pay_band(offer)
	offer.response_token = frappe.generate_hash(length=48)


# ---------------------------------------------------------------------------- the link


def link_of(offer) -> str:
	return get_url(f"{LINK_ROUTE}?token={offer.response_token}") if offer.response_token else ""


@frappe.whitelist(methods=["POST"])
def candidate_link(job_offer: str) -> dict:
	"""The candidate's private link, for HR to email or share. Made for a submitted offer
	that has none yet (one sent before the links)."""
	frappe.only_for(HR_ROLES)
	offer = frappe.get_doc("Job Offer", job_offer)
	offer.check_permission("read")
	if offer.docstatus != 1:
		frappe.throw(_("Submit the offer first."))
	if not offer.response_token:
		offer.db_set("response_token", frappe.generate_hash(length=48), update_modified=False)
	return {"url": link_of(offer), "valid_till": str(offer.offer_valid_till or "")}


@frappe.whitelist(methods=["POST"])
def mark_sent(job_offer: str):
	"""HR copied the link to send it another way (WhatsApp, SMS): the offer is out, as an
	emailed one is (JobOffer.on_communication_update)."""
	frappe.only_for(HR_ROLES)
	offer = frappe.get_doc("Job Offer", job_offer)
	offer.check_permission("read")
	if offer.docstatus == 1 and offer.status == "Ready to Send":
		offer.db_set("status", "Awaiting Response")
		offer.add_comment("Info", _("Link copied to send to the candidate."))


def offer_of_token(token: str | None):
	token = (token or "").strip()
	if len(token) < 32:
		return None
	name = frappe.db.get_value("Job Offer", {"response_token": token, "docstatus": 1}, "name")
	return frappe.get_doc("Job Offer", name) if name else None


def candidate_view(offer) -> dict:
	"""What the candidate sees on the link: the offer, and what they can do now."""
	from indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application import (
		_onboarding_theme,
	)

	lapse_if_ran_out(offer)
	status = offer.status
	application = open_application_of(offer)
	rows = [
		{
			"label": row.fixed_components or "",
			"monthly": fmt_money(row.per_cycle, currency=offer.currency),
			"annual": fmt_money(row.yearly, currency=offer.currency),
			"total": cint(row.is_summary),
		}
		for row in offer.get("ctc_breakup") or []
	]
	return {
		"applicant_name": offer.applicant_name,
		"company": offer.company,
		"designation": offer.designation,
		"department": offer.department or "",
		"branch": offer.branch or "",
		"date_of_joining": frappe.format(offer.date_of_joining, {"fieldtype": "Date"}),
		"valid_till": frappe.format(offer.offer_valid_till, {"fieldtype": "Date"}),
		"ctc": fmt_money(offer.ctc, currency=offer.currency),
		"gross": fmt_money(offer.gross, currency=offer.currency),
		"rows": rows,
		"status": status,
		"can_answer": status in AWAITING,
		"joining_form": joining_form_url(application) if status == "Accepted" else "",
		"form_with_hr": bool(application and application.status != "Draft"),
		**_onboarding_theme(offer.company),
	}


def lapse_if_ran_out(offer) -> bool:
	if (
		offer.status in AWAITING
		and offer.offer_valid_till
		and getdate(offer.offer_valid_till) < getdate(today())
	):
		offer.db_set("status", "Lapsed")
		offer.add_comment(
			"Info",
			_("Lapsed: no answer by {0}.").format(
				frappe.format(offer.offer_valid_till, {"fieldtype": "Date"})
			),
		)
		return True
	return False


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60)
def answer_offer(token: str, answer: str, reason: str | None = None) -> dict:
	"""The candidate's answer on the private link."""
	offer = offer_of_token(token)
	if not offer:
		frappe.throw(_("This link is not valid. Ask HR for a new one."), frappe.PermissionError)
	if answer == "accept":
		application = accept(offer, _("On the Link"))
		return {"status": "Accepted", "url": joining_form_url(application)}
	if answer == "decline":
		decline(offer, reason)
		return {"status": "Rejected"}
	frappe.throw(_("Answer Accept or Decline."))


def _check_answerable(offer):
	# two answers at once (a double click, two tabs): the second waits, and sees the first
	with _somebody_first(_("This offer was answered just now. Please open it again.")):
		offer.status = frappe.db.get_value("Job Offer", offer.name, "status", for_update=True)
	if lapse_if_ran_out(offer):
		frappe.throw(
			_("This offer ran out on {0}. Ask HR if you are still interested.").format(
				frappe.format(offer.offer_valid_till, {"fieldtype": "Date"})
			)
		)
	if offer.status not in AWAITING:
		frappe.throw(_("This offer was already answered ({0}).").format(_(offer.status)))
	if offer.job_requisition and frappe.db.get_value("Job Requisition", offer.job_requisition, "status") in (
		"Cancelled",
		"Rejected",
	):
		frappe.throw(_("This position is closed. Please ask HR."))


def accept(offer, via: str, signed_offer: str | None = None):
	"""Accepted: the joining form is made with what the offer fixed."""
	_check_answerable(offer)
	values = {"status": "Accepted", "responded_on": now_datetime(), "response_via": via}
	if signed_offer:
		values["signed_offer"] = signed_offer
	_applicant_status(offer, "Accepted")
	offer.db_set(values)
	offer.add_comment("Info", _("Accepted {0}.").format(via.lower()))
	application = joining_form_for(offer)
	# the onboarding of the hire: its tasks go out now (hr/onboarding_hub.py)
	onboarding_hub.start(offer, application.name)
	_tell_hr(offer, _("{0} accepted the offer for {1}.").format(offer.applicant_name, offer.designation))
	return application


def decline(offer, reason: str | None):
	_check_answerable(offer)
	reason = (reason or "").strip()[:500]
	_applicant_status(offer, "Rejected")
	offer.db_set(
		{
			"status": "Rejected",
			"responded_on": now_datetime(),
			"response_via": _("On the Link"),
			"outcome_reason": reason,
		}
	)
	offer.add_comment("Info", _("Declined on the link.") + (f" {reason}" if reason else ""))
	_tell_hr(offer, _("{0} declined the offer for {1}.").format(offer.applicant_name, offer.designation))


def _applicant_status(offer, status):
	if offer.job_applicant:
		frappe.db.set_value("Job Applicant", offer.job_applicant, "status", status)


def _tell_hr(offer, subject):
	_tell({offer.owner} | set(approvers.holders(approvers.HIRING_FIRST)), subject, offer)


def _tell(users, subject, offer):
	from frappe.desk.doctype.notification_log.notification_log import enqueue_create_notification

	users = sorted(u for u in users if u)
	if not users:
		return
	enqueue_create_notification(
		users,
		{
			"subject": subject,
			"document_type": "Job Offer",
			"document_name": offer.name,
			"from_user": "Administrator",
			"type": "Alert",
		},
	)


# ---------------------------------------------------------------------------- the joining form


def open_application_of(offer):
	name = frappe.db.get_value(
		"Employee Onboarding Application",
		{"job_offer": offer.name, "status": ("in", OPEN_APPLICATION)},
		"name",
		order_by="creation desc",
	)
	return frappe.get_doc("Employee Onboarding Application", name) if name else None


def joining_form_url(application) -> str:
	if not application or application.status != "Draft" or not application.invite_token:
		return ""
	return get_url(f"/onboarding/new?invite_token={frappe.utils.quote(application.invite_token)}")


def joining_form_for(offer):
	"""The Draft joining form of an accepted offer, with what the offer fixed and a live
	invite token. An open one is reused."""
	from indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application import (
		_validity_days,
	)

	application = open_application_of(offer)
	if application and application.status != "Draft":
		return application
	email = (offer.applicant_email or "").strip().lower()
	if not application:
		existing = frappe.db.get_value(
			"Employee Onboarding Application", {"personal_email": email, "status": "Draft"}, "name"
		)
		application = (
			frappe.get_doc("Employee Onboarding Application", existing)
			if existing
			else frappe.new_doc("Employee Onboarding Application")
		)
	applicant = (
		frappe.db.get_value(
			"Job Applicant", offer.job_applicant, ["applicant_name", "phone_number"], as_dict=True
		)
		if offer.job_applicant
		else None
	) or frappe._dict(applicant_name=offer.applicant_name)
	parts = (applicant.applicant_name or offer.applicant_name or "").split()
	expires = max(getdate(offer.date_of_joining or today()), getdate(add_days(today(), _validity_days())))
	application.update(
		{
			"status": "Draft",
			"first_name": application.first_name or (parts[0] if parts else email.split("@")[0]),
			"last_name": application.last_name or " ".join(parts[1:]),
			"personal_email": email,
			"mobile_no": applicant.get("phone_number") or application.mobile_no,
			"job_applicant": offer.job_applicant,
			"job_offer": offer.name,
			"invited": 1,
			"invite_email": email,
			"invite_token": frappe.generate_hash(length=48),
			"invite_expires_on": expires,
		}
	)
	application.flags.ignore_permissions = True
	application.flags.from_offer_acceptance = True
	# validate fills what the offer fixed (keep_offer_values)
	application.save()
	return application


def offer_fixed_values(offer) -> dict:
	"""What the accepted offer fixes on the joining form: the candidate cannot change it,
	HR changes it on the offer."""
	values = {
		"target_company": offer.company,
		"target_designation": offer.designation,
		"target_department": offer.department,
		"target_branch": offer.branch,
		"reports_to": offer.reports_to,
		"date_of_joining": offer.date_of_joining,
		"salary_structure": offer.salary_structure,
		"base": offer.base,
	}
	if offer.get("employment_type"):
		values["employment_type"] = offer.employment_type
	if offer.get("grade"):
		values["grade"] = offer.grade
	return values


def keep_offer_values(application):
	"""Employee Onboarding Application validate: an application of an accepted offer keeps
	what the offer fixed, and the candidate's email and mobile as HR has them."""
	if not application.get("job_offer"):
		return
	offer = frappe.get_doc("Job Offer", application.job_offer)
	for field, value in offer_fixed_values(offer).items():
		if value or field in ("salary_structure", "base"):
			application.set(field, value)
	before = None if application.is_new() else application.get_doc_before_save()
	if before and not frappe.flags.in_web_form:
		return
	# the candidate's contact details come from the applicant HR keeps
	email = (offer.applicant_email or "").strip().lower()
	if email:
		application.personal_email = email
	phone = offer.job_applicant and frappe.db.get_value("Job Applicant", offer.job_applicant, "phone_number")
	if phone:
		application.mobile_no = phone


# ---------------------------------------------------------------------------- HR's answers


@frappe.whitelist(methods=["POST"])
def accept_in_person(job_offer: str, signed_offer: str) -> dict:
	"""A walk-in candidate signs the offer at the desk; HR attaches it."""
	frappe.only_for(HR_ROLES)
	offer = frappe.get_doc("Job Offer", job_offer)
	offer.check_permission("write")
	if offer.docstatus != 1:
		frappe.throw(_("Submit the offer first."))
	if not (signed_offer or "").strip():
		frappe.throw(_("Attach the offer the candidate signed."))
	_check_answerable(offer)
	application = accept(offer, _("In Person"), _file_signed_offer(offer, signed_offer.strip()))
	return {"application": application.name, "url": joining_form_url(application)}


def _file_signed_offer(offer, file_url) -> str:
	"""The signed copy HR uploaded, filed with the offer and private. Returns where it is."""
	name = next(
		(
			f.name
			for f in frappe.get_all(
				"File",
				filters={"file_url": file_url},
				fields=["name", "attached_to_doctype", "attached_to_name"],
			)
			if not f.attached_to_name
			or (f.attached_to_doctype, f.attached_to_name) == ("Job Offer", offer.name)
		),
		None,
	)
	if not name:
		frappe.throw(_("Upload the offer the candidate signed."), title=_("Signed offer missing"))
	file = frappe.get_doc("File", name)
	file.check_permission("read")
	file.update({"attached_to_doctype": "Job Offer", "attached_to_name": offer.name, "is_private": 1})
	file.flags.ignore_permissions = True
	# a public upload moves to the private folder here, so its address changes
	file.save()
	return file.file_url


@frappe.whitelist(methods=["POST"])
def mark_did_not_join(job_offer: str, reason: str) -> str:
	"""The candidate accepted but did not come: the position is free again."""
	frappe.only_for(HR_ROLES)
	offer = frappe.get_doc("Job Offer", job_offer)
	offer.check_permission("write")
	if offer.docstatus != 1 or offer.status != "Accepted":
		frappe.throw(_("Only an accepted offer is marked Did Not Join."))
	if _employee_of(offer):
		frappe.throw(_("The candidate joined: {0}.").format(_employee_of(offer)))
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Say why, for the record."))
	offer.db_set({"status": "Did Not Join", "outcome_reason": reason[:500]})
	_applicant_status(offer, "Rejected")
	_end_joining(offer, _("Did not join: {0}").format(reason[:400]))
	offer.add_comment("Info", _("Did not join: {0}").format(reason))
	return offer.status


def _end_joining(offer, why):
	"""An accepted offer came to nothing: its joining form is closed, and the onboarding
	and its tasks stop."""
	for name in frappe.get_all(
		"Employee Onboarding Application",
		filters={"job_offer": offer.name, "status": ("in", OPEN_APPLICATION)},
		pluck="name",
	):
		# no email: HR and the candidate have spoken
		frappe.db.set_value(
			"Employee Onboarding Application", name, {"status": "Rejected", "rejection_reason": why}
		)
	onboarding_hub.stop(offer.name, why)


def check_may_cancel(offer):
	"""Job Offer before_cancel: an offer somebody joined on stays."""
	employee = _employee_of(offer)
	if employee:
		frappe.throw(
			_("{0} joined on this offer, so it stays as it is.").format(
				get_link_to_form("Employee", employee)
			),
			title=_("Candidate has joined"),
		)


def take_back(offer):
	"""Job Offer on_cancel: an offer that was out or accepted ends here. One the candidate
	declined, or that lapsed, keeps saying so."""
	if offer.status not in HOLDING:
		return
	accepted = offer.status == "Accepted"
	offer.db_set("status", "Cancelled")
	if accepted:
		_applicant_status(offer, "Shortlisted")
		_end_joining(offer, _("Job Offer {0} was cancelled.").format(offer.name))


def lapse_offers():
	"""Daily: offers nobody answered by their valid-till date lapse and free the position."""
	for name in frappe.get_all(
		"Job Offer",
		filters={"docstatus": 1, "status": ("in", AWAITING), "offer_valid_till": ("<", today())},
		pluck="name",
	):
		with on_its_own(f"Lapse of {name}"):
			lapse_if_ran_out(frappe.get_doc("Job Offer", name))


@frappe.whitelist(allow_guest=True)
def offer_letter(token: str):
	"""The offer letter as a PDF, for the holder of the link."""
	offer = offer_of_token(token)
	if not offer:
		frappe.throw(_("This link is not valid."), frappe.PermissionError)
	frappe.flags.ignore_print_permissions = True
	try:
		pdf = frappe.get_print(
			"Job Offer",
			offer.name,
			print_format=offer.offer_letter_print_format or "Job Offer Classic",
			doc=offer,
			as_pdf=True,
			letterhead=offer.letter_head,
		)
	finally:
		frappe.flags.ignore_print_permissions = False
	frappe.local.response.filename = f"Offer Letter - {offer.applicant_name}.pdf"
	frappe.local.response.filecontent = pdf
	frappe.local.response.type = "pdf"
