# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A company policy or an SOP, kept as numbered versions.

A policy is a rule for everybody of the company. An SOP says how the work of one KRA is
done, step by step, and is for whoever holds that KRA: they are asked to read and sign it
when they get the KRA, and no longer when they hand it over.

An SOP without a KRA is for what is done now and then, as the bill of an import. It is
nobody's task: it is kept in the SOP Library of the app (api/sop_library.py) for whoever may
see it. Who Can See It counts for an SOP with a KRA as well.

HR drafts a version, and the head of a department an SOP; the HR Manager submits it, and from then on it does not change. A
change to a published one is a new version: it names the one it replaces, and submitting
it fills that one's Superseded By. Employees acknowledge a version, so what they signed has
to stay as it was."""

import re
from collections import defaultdict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, cstr, formatdate, getdate, strip_html, today
from frappe.utils.nestedset import get_ancestors_of, get_descendants_of

from indian_hrms_compliance.hr import compliance_owner, work
from indian_hrms_compliance.hr.doctype.employee_policy_acknowledgement.employee_policy_acknowledgement import (
	close_pending,
)
from indian_hrms_compliance.hr.virtual_employee import virtual_records_of
from indian_hrms_compliance.mixins.pwa_notifications import tell, tell_quietly
from indian_hrms_compliance.overrides.org_tree import department_head_of
from indian_hrms_compliance.utils.jobs import on_its_own

HR_ROLES = {"HR Manager", "HR User", "System Manager"}
POLICY, SOP = "Policy", "SOP"
EVERYBODY, CHOSEN = "Everybody in the Company", "Chosen People"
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
		self._check_readers()
		self._check_steps()
		self._follow_current_version()
		self._check_author()

	def before_update_after_submit(self):
		self._check_readers()

	def _check_kind(self):
		if self.kind != SOP:
			self.kind = POLICY
			self.kra = self.topic = self.keywords = self.seen_by = None
			self.set("steps", [])
			self.set("readers", [])
			if not self.policy_category:
				frappe.throw(_("Choose the Category of the policy."), frappe.MandatoryError)
			return
		self.policy_category = None
		if not self.kra:
			return
		kra = frappe.db.get_value("KRA", self.kra, ["company", "status"], as_dict=True)
		if not kra:
			frappe.throw(_("The KRA {0} does not exist.").format(frappe.bold(self.kra)))
		if kra.company != self.company:
			frappe.throw(
				_("The KRA {0} is of {1}. An SOP is of the same company as its KRA.").format(
					frappe.bold(self.kra), frappe.bold(kra.company)
				),
				title=_("Company Mismatch"),
			)
		if kra.status != "Active":
			frappe.throw(_("The KRA {0} is not active: nobody can hold it.").format(frappe.bold(self.kra)))

	def _check_readers(self):
		if self.kind != SOP:
			return
		self.topic = " ".join(cstr(self.topic).split())
		if not self.seen_by:
			if not self.kra:
				frappe.throw(_("Choose who can see this SOP."), frappe.MandatoryError)
			self.seen_by = EVERYBODY
		if self.seen_by != CHOSEN:
			self.set("readers", [])
			return
		rows = {(row.for_type, row.reader): row for row in self.readers if row.reader}
		if not rows:
			frappe.throw(_("Add the departments, designations or people who can see it."), frappe.MandatoryError)
		if len(rows) != len(self.readers):
			self.set("readers", list(rows.values()))

	def _check_steps(self):
		for row in self.steps:
			row.link = cstr(row.link).strip()
			if row.link and not re.match(r"(https?://|/(?!/))", row.link):
				frappe.throw(
					_("Step {0}: the link has to start with / or https://").format(row.idx),
					title=_("Link Not Understood"),
				)

	def _check_author(self):
		"""HR writes everything; the head of a department drafts SOPs, of what is theirs to change."""
		user = frappe.session.user
		if is_hr(user) or self.flags.ignore_permissions:
			return
		if self.kind != SOP or self.company not in {d.company for d in headed_departments(user)}:
			frappe.throw(
				_("The head of a department drafts SOPs for the own company. Everything else is written by HR."),
				frappe.PermissionError,
			)
		if self.supersedes and not may_revise(self.supersedes, user):
			frappe.throw(
				_("{0} is kept by somebody else. Tell them what has to change.").format(
					frappe.bold(self.policy_name)
				),
				frappe.PermissionError,
			)
		self.policy_owner = self.policy_owner or user

	def after_insert(self):
		if not is_hr(frappe.session.user):
			from indian_hrms_compliance.hr.onboarding_hub import hr_managers

			tell(
				hr_managers(self.company),
				_("{0} has started the SOP {1}. Look at it and publish it.").format(
					frappe.utils.escape_html(frappe.utils.get_fullname()),
					frappe.utils.escape_html(self.policy_name),
				),
				self,
			)

	def on_update(self):
		self._carry_files()

	def _carry_files(self):
		"""A new version shows the pictures of the one it replaces. Whoever may see this version
		opens them through it, so they are attached to it as well."""
		if not self.supersedes:
			return
		urls = {row.file for row in self.steps if row.file}
		urls |= set(re.findall(r"/private/files/[^\"'?<>\s]+", cstr(self.content_html)))
		mine = {"attached_to_doctype": self.doctype, "attached_to_name": self.name}
		have = set(frappe.get_all("File", filters=mine, pluck="file_url"))
		for file in frappe.get_all(
			"File",
			filters={
				"attached_to_doctype": self.doctype,
				"attached_to_name": self.supersedes,
				"file_url": ("in", list(urls - have) or [""]),
			},
			fields=["file_name", "file_url", "is_private"],
		):
			frappe.get_doc({"doctype": "File", **file, **mine}).insert(ignore_permissions=True)

	def on_update_after_submit(self):
		if self.kind == SOP and self.requires_acknowledgement and self.status == "Active":
			frappe.enqueue(follow_one, queue="long", sop=self.name, enqueue_after_commit=True, timeout=3600)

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
	"""Who reads and signs it: everybody of the company, whoever holds the KRA of the SOP, or
	for an SOP without a KRA whoever it is shown to."""
	filters = {"status": "Active", "company": policy.company, "is_virtual_employee": 0}
	if policy.kind == SOP and policy.kra:
		filters["name"] = ("in", work.holders(policy.kra) or [""])
	elif policy.kind == SOP and policy.seen_by == CHOSEN:
		return _chosen_people(policy)
	return frappe.get_all("Employee", filters=filters, fields=["name", "user_id"])


def _chosen_people(policy) -> list:
	"""The employees the rows of Chosen People fit. A department or employee may be of another
	company of the group; a designation counts within the company of the SOP."""
	active = {"status": "Active", "is_virtual_employee": 0}
	found = {}
	for row in frappe.get_all(
		"SOP Reader",
		filters={"parent": policy.name, "parenttype": "HRMS Policy"},
		fields=["for_type", "reader"],
	):
		if row.for_type == "Department":
			below = get_descendants_of("Department", row.reader, ignore_permissions=True)
			where = {"department": ("in", [row.reader, *below])}
		elif row.for_type == "Designation":
			where = {"designation": row.reader, "company": policy.company}
		else:
			where = {"name": row.reader}
		for emp in frappe.get_all("Employee", filters={**active, **where}, fields=["name", "user_id"]):
			found[emp.name] = emp
	return list(found.values())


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
		pluck="name",
	):
		with on_its_own(f"Signatures of {sop}"):
			follow_one(sop)


def follow_one(sop):
	"""The signatures of one SOP brought in step with whom it is for."""
	doc = frappe.get_doc("HRMS Policy", sop)
	people = people_of(doc)
	close_pending(doc.name, keep=[emp.name for emp in people])
	# one already replaced by a version that takes effect later: they sign the later one
	if not doc.superseded_by:
		enrol_all(people, doc)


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
def get_topics() -> list:
	"""The topics in use, for the form to offer, so that one is not written in two ways."""
	rows = frappe.get_list("HRMS Policy", filters={"topic": ("is", "set")}, fields=["topic"], distinct=True, limit=0)
	return sorted({row.topic for row in rows})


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


def is_hr(user) -> bool:
	return bool(HR_ROLES & set(frappe.get_roles(user)))


def records_of(user) -> list:
	"""The active employee records of a login, with the virtual ones in other companies."""
	fields = ["name", "company", "department", "designation"]
	own = frappe.get_all("Employee", filters={"user_id": user, "status": "Active"}, fields=fields)
	virtual = [name for emp in own for name in virtual_records_of(emp.name)]
	if virtual:
		own += frappe.get_all("Employee", filters={"name": ("in", virtual)}, fields=fields)
	return own


def headed_departments(user) -> list:
	"""The departments the login is the head of today, an acting head included."""
	mine = [emp.name for emp in records_of(user)]
	if not mine or not frappe.get_meta("Department").has_field("department_head"):
		return []
	return [
		row
		for row in frappe.get_all(
			"Department",
			or_filters={"department_head": ("in", mine), "acting_head": ("in", mine)},
			fields=["name", "company"],
		)
		if department_head_of(row.name) in mine
	]


def may_revise(name, user) -> bool:
	"""A head changes the SOPs they keep, and those shown to a department of theirs."""
	if user in frappe.db.get_value("HRMS Policy", name, ["owner", "policy_owner"]):
		return True
	return bool(
		frappe.db.exists(
			"SOP Reader",
			{
				"parent": name,
				"parenttype": "HRMS Policy",
				"for_type": "Department",
				"reader": ("in", [d.name for d in headed_departments(user)] or [""]),
			},
		)
	)


def _in(values) -> str:
	return ", ".join(frappe.db.escape(value) for value in sorted({v for v in values if v})) or "''"


def _shown_to(user) -> str:
	"""The SQL condition of what is published and shown to somebody who is not HR.

	A policy, and an SOP for everybody, by the company. An SOP for chosen people by its rows; to
	those who hold its KRA, keep it up to date, were given a job that follows it, or were asked to
	sign it and still are."""
	records = records_of(user)
	departments = {emp.department for emp in records if emp.department}
	for department in list(departments):
		departments |= set(get_ancestors_of("Department", department))
	rows = [
		f"r.for_type = 'Employee' and r.reader in ({_in(emp.name for emp in records)})",
		f"r.for_type = 'Department' and r.reader in ({_in(departments)})",
		*(
			f"r.for_type = 'Designation' and r.reader = {frappe.db.escape(emp.designation)}"
			f" and `tabHRMS Policy`.company = {frappe.db.escape(emp.company)}"
			for emp in records
			if emp.designation
		),
	]
	mine = f"select name from `tabEmployee` where user_id = {frappe.db.escape(user)}"
	chosen = f"`tabHRMS Policy`.kind = '{SOP}' and ifnull(`tabHRMS Policy`.seen_by, '') = '{CHOSEN}'"
	return f"""`tabHRMS Policy`.docstatus = 1 and (
		`tabHRMS Policy`.kra in ({_in(compliance_owner.kras_around(user))})
		or `tabHRMS Policy`.policy_owner = {frappe.db.escape(user)}
		or (not ({chosen}) and `tabHRMS Policy`.company in (
			select company from `tabEmployee` where name in ({mine})))
		or `tabHRMS Policy`.name in (
			select policy from `tabEmployee Policy Acknowledgement`
			where employee in ({mine}) and (status != 'Closed' or not ({chosen})))
		or `tabHRMS Policy`.name in (
			select job.playbook from `tabHRMS Task` job join `tabGoal` g on g.task_template = job.name
			where g.employee in ({mine}) and ifnull(job.playbook, '') != '')
		or ({chosen} and exists (
			select r.name from `tabSOP Reader` r
			where r.parent = `tabHRMS Policy`.name and r.parenttype = 'HRMS Policy'
			and ({" or ".join(f"({row})" for row in rows)}))))"""


def get_permission_query_conditions(user):
	"""HR sees everything. An employee sees what is published and shown to them, and the head of
	a department their own drafts as well."""
	user = user or frappe.session.user
	if is_hr(user):
		return ""
	return f"""(({_shown_to(user)})
		or (`tabHRMS Policy`.docstatus = 0 and `tabHRMS Policy`.owner = {frappe.db.escape(user)}))"""


def has_permission(doc, ptype=None, user=None):
	"""Also decides who opens the files of an SOP. What the head of a department may write is
	looked at again when it is saved (_check_author)."""
	user = user or frappe.session.user
	if is_hr(user):
		return True
	if ptype == "create":
		return bool(headed_departments(user))
	if doc.docstatus == 0:
		return doc.owner == user and bool(headed_departments(user))
	if ptype not in (None, "read", "select", "print", "email", "export", "report"):
		return False
	return bool(
		frappe.db.sql(f"select name from `tabHRMS Policy` where name = %s and ({_shown_to(user)})", (doc.name,))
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
		fields=["step_text", "is_control_point", "expected_evidence", "file", "link"],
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
		tell_quietly(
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
			tell_quietly(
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
