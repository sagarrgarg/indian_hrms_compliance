# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A company policy or an SOP, kept as numbered versions.

A policy is a rule for everybody of the company. An SOP says how the work of one KRA is
done, step by step, and is for whoever holds that KRA: they are asked to read and sign it
when they get the KRA, and no longer when they hand it over.

HR drafts a version; the HR Manager submits it, and from then on it does not change. A
change to a published one is a new version: it names the one it replaces, and submitting
it fills that one's Superseded By. Employees acknowledge a version, so what they signed has
to stay as it was."""

import re
from collections import defaultdict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, cstr, formatdate, getdate, strip_html, today

from indian_hrms_compliance.hr import compliance_owner, work
from indian_hrms_compliance.hr.doctype.employee_policy_acknowledgement.employee_policy_acknowledgement import (
	close_pending,
)
from indian_hrms_compliance.utils.jobs import on_its_own

HR_ROLES = {"HR Manager", "HR User", "System Manager"}
POLICY, SOP = "Policy", "SOP"
# more people than this are asked to sign in the background
AT_ONCE = 50


class HRMSPolicy(Document):
	def before_insert(self):
		self.policy_name = " ".join(cstr(self.policy_name).split())
		self.version = cstr(self.version).strip()
		if self.kind == SOP and self.kra:
			# whatever the form filled in: the name of the record carries the company
			self.company = frappe.db.get_value("KRA", self.kra, "company")
		for field in ("superseded_by", "superseded_date", "retired_on", "retired_reason"):
			self.set(field, None)
		draft = frappe.db.get_value(
			"HRMS Policy", {"company": self.company, "policy_name": self.policy_name, "docstatus": 0}
		)
		if draft:
			frappe.throw(
				_("{0} is already being drafted. Finish that version, or delete it.").format(
					frappe.utils.get_link_to_form("HRMS Policy", draft)
				),
				title=_("Version Already in Draft"),
			)

	def validate(self):
		# the system keeps these: whatever a form or an import brings is not taken
		self.status = "Active" if self.docstatus == 1 else "Draft"
		if cint(self.acknowledgement_due_days) < 0:
			frappe.throw(_("Acknowledgement Due (days) cannot be negative."))
		self._check_kind()
		self._follow_current_version()

	def _check_kind(self):
		if self.kind != SOP:
			self.kind = POLICY
			self.kra = None
			self.set("steps", [])
			if not self.policy_category:
				frappe.throw(_("Choose the Category of the policy."), frappe.MandatoryError)
			return
		self.policy_category = None
		kra = self.kra and frappe.db.get_value("KRA", self.kra, ["company", "status"], as_dict=True)
		if not kra:
			frappe.throw(_("Choose the KRA whose work this SOP describes."), frappe.MandatoryError)
		if kra.company != self.company:
			frappe.throw(
				_("The KRA {0} is of {1}. An SOP is of the same company as its KRA.").format(
					frappe.bold(self.kra), frappe.bold(kra.company)
				),
				title=_("Company Mismatch"),
			)
		if kra.status != "Active":
			frappe.throw(_("The KRA {0} is not active: nobody can hold it.").format(frappe.bold(self.kra)))

	def _follow_current_version(self):
		"""Name the version this one replaces, and stay after it in number and date."""
		current = current_version(self.company, self.policy_name)
		self.supersedes = current.name if current else None
		if not current:
			return
		if (current.kind or POLICY) != self.kind:
			frappe.throw(
				_("{0} is the name of a {1} already. Choose another.").format(
					frappe.bold(self.policy_name), _(current.kind or POLICY)
				)
			)
		if version_key(self.version) <= version_key(current.version):
			frappe.throw(
				_("{0} is at version {1}. A change to it needs a higher version number.").format(
					frappe.bold(self.policy_name), frappe.bold(current.version)
				),
				title=_("Already Published"),
			)
		if (
			self.effective_date
			and current.effective_date
			and getdate(self.effective_date) < getdate(current.effective_date)
		):
			frappe.throw(
				_("This version cannot take effect before version {0} did ({1}).").format(
					current.version, formatdate(current.effective_date)
				)
			)

	def before_submit(self):
		if not self.effective_date:
			frappe.throw(_("Set the Effective Date before submitting it."))
		content = cstr(self.content_html)
		if not (self.steps or self.attachment or strip_html(content).strip() or "<img" in content):
			frappe.throw(
				_("Enter the steps, write the content or attach the PDF before submitting it.")
				if self.kind == SOP
				else _("Write the Policy Content or attach the PDF before submitting the policy.")
			)

	def on_submit(self):
		if self.supersedes:
			frappe.get_doc("HRMS Policy", self.supersedes).db_set(
				{"superseded_by": self.name, "superseded_date": self.effective_date}
			)
			supersede_due_versions(self.supersedes)
		if self.requires_acknowledgement:
			self.create_acknowledgements()

	def before_cancel(self):
		frappe.throw(
			_("What is published is not cancelled. Make a new version of it, or retire it."),
			title=_("Already Published"),
		)

	def create_acknowledgements(self):
		"""A pending acknowledgement for everybody it is for."""
		people = people_of(self)
		if len(people) > AT_ONCE:
			# a row, a notice and a mail for each: a whole company does not wait on the button
			frappe.enqueue(
				enrol_people_of, queue="long", policy=self.name, enqueue_after_commit=True, timeout=3600
			)
			frappe.msgprint(_("{0} people will be asked to read and sign it.").format(len(people)))
			return
		created = enrol_all(people, self)
		if created:
			frappe.msgprint(_("{0} people are asked to read and sign it.").format(created))


def enrol_people_of(policy):
	"""In the background: a pending acknowledgement for everybody the policy is for."""
	doc = frappe.get_doc("HRMS Policy", policy)
	enrol_all(people_of(doc), doc)


def people_of(policy) -> list:
	"""Who reads and signs it: everybody of the company, or whoever holds the KRA of the SOP."""
	filters = {"status": "Active", "company": policy.company, "is_virtual_employee": 0}
	if policy.kind == SOP:
		filters["name"] = ("in", (policy.kra and work.holders(policy.kra)) or [""])
	return frappe.get_all("Employee", filters=filters, fields=["name", "user_id"])


def follow_holders(kras=None):
	"""An SOP is for whoever does the work. When its KRA changes hands the new holder is asked
	to read and sign it, and whoever no longer does the work is not asked any more; what is
	signed stays. Runs when an assignment is approved or cancelled, and every night for those
	that start that day."""
	filters = {"docstatus": 1, "status": "Active", "kind": SOP, "requires_acknowledgement": 1}
	if kras is not None:
		filters["kra"] = ("in", list(kras) or [""])
	for sop in frappe.get_all(
		"HRMS Policy",
		filters=filters,
		fields=["name", "policy_name", "version", "company", "kind", "kra", "superseded_by"],
	):
		with on_its_own(f"Signatures of {sop.name}"):
			people = people_of(sop)
			close_pending(sop.name, keep=[emp.name for emp in people])
			# one already replaced by a version that takes effect later: they sign the later one
			if not sop.superseded_by:
				enrol_all(people, sop)


# ---- versions ----


def current_version(company, policy_name):
	"""The latest published version: the one nothing has replaced yet."""
	return frappe.db.get_value(
		"HRMS Policy",
		{
			"company": company,
			"policy_name": policy_name,
			"docstatus": 1,
			"superseded_by": ("is", "not set"),
		},
		["name", "version", "effective_date", "kind"],
		as_dict=True,
	)


def version_key(version):
	"""1.10 is after 1.9, and 2 is the same as 2.0."""
	numbers = [int(n) for n in re.findall(r"\d+", cstr(version))]
	while numbers and not numbers[-1]:
		numbers.pop()
	return numbers


def next_version(version):
	"""1.0 and 1.3 are both followed by 2.0."""
	first, *rest = re.split(r"(\d+)", cstr(version), maxsplit=1)
	if not rest:
		return "2.0"
	return first + str(int(rest[0]) + 1) + re.sub(r"\d+", "0", rest[1])


@frappe.whitelist()
def next_version_of(name):
	"""The number the New Version dialog suggests."""
	policy = frappe.get_doc("HRMS Policy", name)
	policy.check_permission("read")
	return next_version(policy.version)


@frappe.whitelist()
def make_new_version(name, version=None):
	"""A draft of the policy's next version, with the text of the one in force."""
	current = frappe.get_doc("HRMS Policy", name)
	current.check_permission("read")
	if current.docstatus != 1:
		frappe.throw(_("{0} is not published yet. Change it as it is.").format(frappe.bold(name)))
	if current.superseded_by:
		frappe.throw(
			_("{0} was replaced by {1}. Make the new version from that one.").format(
				frappe.bold(name), frappe.utils.get_link_to_form("HRMS Policy", current.superseded_by)
			)
		)
	new = frappe.copy_doc(current, ignore_no_copy=False)
	new.version = version or next_version(current.version)
	new.insert()
	return new.name


@frappe.whitelist()
def retire_policy(name, reason):
	"""Take a policy out of force without a replacement."""
	policy = frappe.get_doc("HRMS Policy", name)
	policy.check_permission("submit")
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Write why it is retired."))
	if policy.status != "Active":
		frappe.throw(_("Only what is in force can be retired."))
	policy.db_set({"status": "Retired", "retired_on": today(), "retired_reason": reason})
	close_pending(policy.name)
	_move_jobs(policy.name, None)


def supersede_due_versions(name=None):
	"""A version stays in force until the date its replacement takes effect. Runs daily, and
	when a replacement is submitted."""
	filters = {
		"docstatus": 1,
		"status": "Active",
		"superseded_by": ("is", "set"),
		"superseded_date": ("<=", today()),
	}
	if name:
		filters["name"] = name
	for policy in frappe.get_all(
		"HRMS Policy",
		filters=filters,
		fields=["name", "superseded_by"],
		# two that fall due together: the jobs of the first go on to the second and then to the third
		order_by="superseded_date asc, creation asc",
	):
		frappe.db.set_value("HRMS Policy", policy.name, "status", "Superseded")
		close_pending(policy.name)
		_move_jobs(policy.name, policy.superseded_by)


def _move_jobs(old, new):
	"""A job shows the version of its SOP that is in force."""
	for job in frappe.get_all("HRMS Task", filters={"playbook": old}, pluck="name"):
		frappe.db.set_value("HRMS Task", job, "playbook", new)


# ---- who sees a policy ----


def get_permission_query_conditions(user):
	"""HR sees every policy. An employee sees the published ones of their own company, and
	any they were asked to acknowledge."""
	user = user or frappe.session.user
	if HR_ROLES & set(frappe.get_roles(user)):
		return ""
	mine = f"select name from `tabEmployee` where user_id = {frappe.db.escape(user)}"
	kras = ", ".join(frappe.db.escape(kra) for kra in sorted(compliance_owner.kras_around(user))) or "''"
	return f"""`tabHRMS Policy`.docstatus = 1 and (
		`tabHRMS Policy`.kra in ({kras}) or
		`tabHRMS Policy`.company in (select company from `tabEmployee` where name in ({mine}))
		or `tabHRMS Policy`.name in (
			select policy from `tabEmployee Policy Acknowledgement` where employee in ({mine})
		))"""


def has_permission(doc, ptype=None, user=None):
	user = user or frappe.session.user
	if HR_ROLES & set(frappe.get_roles(user)):
		return True
	if doc.docstatus != 1:
		return False
	if doc.kra and doc.kra in compliance_owner.kras_around(user):
		return True  # also through a virtual record in another company
	employees = frappe.get_all("Employee", filters={"user_id": user}, fields=["name", "company"])
	return doc.company in {e.company for e in employees} or bool(
		frappe.db.exists(
			"Employee Policy Acknowledgement",
			{"policy": doc.name, "employee": ("in", [e.name for e in employees] or [""])},
		)
	)


# ---- the steps, inside a job ----


@frappe.whitelist()
def get_sop_steps(sop: str) -> dict:
	"""The SOP of a job, for the app and the desk: a reference to follow while doing it. What
	the job asks for as proof is on the job. ``name`` comes back so that the app can drop an
	answer that arrives after the user has moved on."""
	if not sop or not frappe.db.exists("HRMS Policy", {"name": sop, "kind": SOP}):
		return {"name": sop, "title": None, "version": None, "steps": []}
	doc = frappe.get_cached_doc("HRMS Policy", sop)
	doc.check_permission("read")
	return {
		"name": doc.name,
		"title": doc.policy_name,
		"version": doc.version,
		"content_html": doc.content_html,
		"attachment": doc.attachment,
		"steps": steps_of(doc.name),
	}


def steps_of(sop) -> list:
	return frappe.get_all(
		"SOP Step",
		filters={"parent": sop, "parenttype": "HRMS Policy"},
		fields=["step_text", "is_control_point", "expected_evidence"],
		order_by="idx",
	)


# ---- acknowledgements and their reminders ----


def policies_to_acknowledge(company):
	"""The policies a new employee of the company signs. One already replaced by a version
	that takes effect later is left out: they sign the later one."""
	return frappe.get_all(
		"HRMS Policy",
		filters={
			"docstatus": 1,
			"status": "Active",
			"superseded_by": ("is", "not set"),
			"requires_acknowledgement": 1,
			"company": company,
			"kind": POLICY,  # an SOP comes with its KRA
		},
		fields=["name", "policy_name", "version", "kind"],
		order_by="policy_name asc",
	)


def create_acknowledgements_for_employee(employee_name, only_policies=None):
	"""Pending acknowledgements for one employee, for the policies of their company in force
	when they join. Idempotent.

	``only_policies`` (optional) restricts this to the ones HR picked for the joiner; any
	that are not the company's to acknowledge are ignored."""
	emp = frappe.db.get_value(
		"Employee", employee_name, ["name", "company", "user_id", "status"], as_dict=True
	)
	if not emp or emp.status != "Active" or not emp.company:
		return 0
	return sum(
		_enrol(emp, policy)
		for policy in policies_to_acknowledge(emp.company)
		if only_policies is None or policy.name in only_policies
	)


def enrol_all(people, policy) -> int:
	"""How many were asked: whoever has had it already is not asked again."""
	had = dict(
		frappe.get_all(
			"Employee Policy Acknowledgement",
			filters={"policy": policy.name},
			fields=["employee", "status"],
			as_list=True,
		)
	)
	return sum(_enrol(emp, policy) for emp in people if had.get(emp.name) in (None, "Closed"))


def _enrol(emp, policy):
	"""One pending acknowledgement, and the employee told of it. 1 if made, 0 if they had it."""
	of = {"employee": emp.name, "policy": policy.name}
	had = frappe.db.get_value("Employee Policy Acknowledgement", of, ["name", "status"], as_dict=True)
	if had and had.status != "Closed":
		return 0
	if had:
		# they had handed the KRA over before signing its SOP, and do the work again
		ack = frappe.get_doc("Employee Policy Acknowledgement", had.name)
		ack.ask_again()
	else:
		ack = frappe.get_doc({"doctype": "Employee Policy Acknowledgement", **of}).insert(
			ignore_permissions=True
		)
	if emp.user_id:
		_safe_pwa_notification(
			to_user=emp.user_id,
			message=(
				_("Read the SOP '{0}' (v{1}) of your work and sign it by {2}.")
				if policy.kind == SOP
				else _("New HR Policy '{0}' (v{1}): please review and acknowledge by {2}.")
			).format(policy.policy_name, policy.version, ack.due_date),
			ref_type="Employee Policy Acknowledgement",
			ref_name=ack.name,
		)
		_email_employee_about_policy(
			emp.user_id, policy.policy_name, policy.version, ack.due_date, kind=policy.kind
		)
	return 1


def _safe_pwa_notification(to_user, message, ref_type, ref_name):
	"""Insert a PWA Notification, suppressing/rolling back any messages
	a sibling chain may emit (e.g., Push Notification decryption errors,
	mail dispatch warnings). The Acknowledgement record itself is the
	source of truth; the notification is best-effort."""
	msg_count_before = len(getattr(frappe.local, "message_log", []) or [])
	try:
		frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": to_user,
				"from_user": frappe.session.user or "Administrator",
				"message": message,
				"reference_document_type": ref_type,
				"reference_document_name": ref_name,
			}
		).insert(ignore_permissions=True)
	except Exception:
		try:
			if hasattr(frappe.local, "message_log") and frappe.local.message_log:
				frappe.local.message_log = frappe.local.message_log[:msg_count_before]
		except Exception:
			pass
		frappe.log_error(title="PWA Notification dispatch failed", message=frappe.get_traceback())


def _email_employee_about_policy(emp_user, policy_name, version, due_date, overdue=False, kind=POLICY):
	"""Best-effort email nudging an Employee to acknowledge a policy — sent in
	addition to the in-app PWA Notification, both on assignment and again once
	the acknowledgement is overdue. Gated by the HR Setting
	``notify_employee_policy_email`` (default on).

	The call-to-action deep-links to the PWA Policies dashboard and carries NO
	policy/employee identifiers in the URL — the employee simply lands on their
	own pending-acknowledgement list."""
	if not emp_user or emp_user in ("Administrator", "Guest"):
		return
	if not int(frappe.db.get_single_value("HR Settings", "notify_employee_policy_email") or 0):
		return

	link = frappe.utils.get_url("/indian_hrms_compliance/policies")
	version_label = f" v{version}" if version else ""
	what = _("SOP") if kind == SOP else _("HR policy")
	if overdue:
		subject = _("Overdue: please acknowledge {0} '{1}'").format(what, policy_name)
		intro = _("Your acknowledgement of the {0} '{1}'{2} is overdue — it was due on {3}.").format(
			what, policy_name, version_label, due_date
		)
	else:
		subject = _("Action needed: acknowledge {0} '{1}'").format(what, policy_name)
		intro = _(
			"The {0} '{1}'{2} has been assigned to you for acknowledgement. "
			"Please review and acknowledge it by {3}."
		).format(what, policy_name, version_label, due_date)

	body = (
		f"<p>{frappe.utils.escape_html(intro)}</p>"
		"<p style='margin-top:16px'>"
		f"<a href='{link}' style='background:#171717;color:#fff;padding:10px 18px;"
		"border-radius:6px;text-decoration:none;display:inline-block'>"
		f"{_('Review and Acknowledge')}</a></p>"
		"<p style='margin-top:16px;font-size:12px;color:#777'>"
		f"{_('This is an automated message from your HR system.')}</p>"
	)
	try:
		frappe.sendmail(recipients=[emp_user], subject=subject, message=body, now=False)
	except Exception:
		frappe.log_error(title="HRMS employee policy email failed", message=frappe.get_traceback())


def send_overdue_policy_ack_reminders():
	"""Scheduler (daily): for every Pending Employee Policy Acknowledgement
	whose due_date has passed and that hasn't been reminded today, send:
	  (a) a PWA Notification to the Employee
	  (b) a digest email to HR Manager users covering all overdue acks
	     grouped by company
	"""
	today_d = getdate(today())

	# NULL-safe overdue filter — same pattern as the Task version.
	overdue_names = frappe.db.sql(
		"""
		SELECT ack.name FROM `tabEmployee Policy Acknowledgement` ack
		JOIN `tabEmployee` emp ON emp.name = ack.employee AND emp.status = 'Active'
		WHERE ack.status = 'Pending'
		  AND ack.due_date < %s
		  AND (ack.last_reminder_sent_on IS NULL OR ack.last_reminder_sent_on != %s)
		""",
		(today_d, today_d),
		as_dict=False,
	)
	if not overdue_names:
		return
	overdue = frappe.get_all(
		"Employee Policy Acknowledgement",
		filters={"name": ("in", [r[0] for r in overdue_names])},
		fields=[
			"name",
			"employee",
			"employee_name",
			"company",
			"policy",
			"policy_name_fetched",
			"policy_version",
			"due_date",
		],
	)
	if not overdue:
		return

	# (a) Per-Employee PWA Notification + mark reminded
	for ack in overdue:
		emp_user = frappe.db.get_value("Employee", ack.employee, "user_id")
		if emp_user:
			_safe_pwa_notification(
				to_user=emp_user,
				message=_("Overdue: please acknowledge '{0}' (v{1}) — was due on {2}.").format(
					ack.policy_name_fetched or ack.policy,
					ack.policy_version or "",
					ack.due_date,
				),
				ref_type="Employee Policy Acknowledgement",
				ref_name=ack.name,
			)
			_email_employee_about_policy(
				emp_user,
				ack.policy_name_fetched or ack.policy,
				ack.policy_version or "",
				ack.due_date,
				overdue=True,
				kind=frappe.db.get_value("HRMS Policy", ack.policy, "kind", cache=True),
			)
		frappe.db.set_value(
			"Employee Policy Acknowledgement",
			ack.name,
			"last_reminder_sent_on",
			today_d,
			update_modified=False,
		)

	# (b) Digest email to HR — gated by HR Settings
	if not int(frappe.db.get_single_value("HR Settings", "send_overdue_policy_hr_digest") or 0):
		return
	from indian_hrms_compliance.hr.utils import rows_for_hr
	from indian_hrms_compliance.utils.settings import hr_alerts_role

	for users, rows in rows_for_hr(overdue, hr_alerts_role()):
		_mail_overdue_digest(users, rows, today_d)


def _mail_overdue_digest(hr_users, overdue, today_d):
	by_company = defaultdict(list)
	for ack in overdue:
		by_company[ack.company].append(ack)

	rows_html = []
	for company, items in by_company.items():
		rows_html.append(
			f"<h4 style='margin-top:16px'>{frappe.utils.escape_html(company or '(no company)')}</h4>"
		)
		rows_html.append(
			"<table border='1' cellpadding='6' cellspacing='0' "
			"style='border-collapse:collapse;font-size:13px'>"
			"<tr><th>Employee</th><th>Policy</th><th>Version</th>"
			"<th>Due</th><th>Days Overdue</th></tr>"
		)
		for ack in sorted(items, key=lambda a: a.due_date):
			days_late = (today_d - getdate(ack.due_date)).days
			rows_html.append(
				f"<tr>"
				f"<td>{frappe.utils.escape_html(ack.employee_name or ack.employee)}</td>"
				f"<td>{frappe.utils.escape_html(ack.policy_name_fetched or ack.policy)}</td>"
				f"<td>{frappe.utils.escape_html(ack.policy_version or '')}</td>"
				f"<td>{ack.due_date}</td>"
				f"<td style='color:#c0392b'><strong>{days_late}</strong></td>"
				f"</tr>"
			)
		rows_html.append("</table>")

	body = (
		f"<p>{len(overdue)} policy acknowledgement(s) are overdue across "
		f"{len(by_company)} company(ies) as of {today_d}.</p>"
		+ "".join(rows_html)
		+ "<p style='margin-top:16px;font-size:12px;color:#777'>"
		"This is an automated daily digest from indian_hrms_compliance.</p>"
	)

	try:
		frappe.sendmail(
			recipients=hr_users,
			subject=f"[HRMS] Overdue Policy Acknowledgements — {len(overdue)} pending",
			message=body,
			now=False,
		)
	except Exception:
		frappe.log_error(title="HRMS overdue-policy digest email failed", message=frappe.get_traceback())
