# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""One employee's acknowledgement of one version of a policy or an SOP.

It is made for a published policy and stays a draft (Pending) until it is signed, which
submits it. The employee signs it for themselves, in the employee app or on the desk; HR can
only record a paper copy the employee signed, with the copy attached. Nothing on it is typed
by hand except the notes, and a signed one is not cancelled: it is the evidence."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, cstr, getdate, now, today

HR_ROLES = {"HR Manager", "HR User", "System Manager"}

# Written when the record is made or signed, never by hand.
RECORD_FIELDS = (
	"status",
	"due_date",
	"acknowledged_at",
	"acknowledged_by",
	"acknowledged_via",
	"ip_address",
	"signed_text",
	"signed_copy",
)


class EmployeePolicyAcknowledgement(Document):
	def onload(self):
		self.set_onload("is_own", _is_own(self))

	def before_insert(self):
		for field in RECORD_FIELDS:
			self.set(field, None)
		self.status = "Pending"

		policy = frappe.db.get_value(
			"HRMS Policy",
			self.policy,
			[
				"policy_name",
				"version",
				"company",
				"status",
				"docstatus",
				"effective_date",
				"acknowledgement_due_days",
				"kind",
			],
			as_dict=True,
		)
		if not policy or policy.docstatus != 1 or policy.status != "Active":
			frappe.throw(_("Only a policy in force can be acknowledged."))
		if frappe.db.get_value("Employee", self.employee, "company") != policy.company:
			frappe.throw(_("This policy is of {0}, not of the employee's company.").format(policy.company))
		if frappe.db.exists(
			"Employee Policy Acknowledgement", {"employee": self.employee, "policy": self.policy}
		):
			frappe.throw(_("This employee already has an acknowledgement for this policy version."))

		self.due_date = _due_date(policy)
		self.signed_text = (
			_(
				"I acknowledge that I have read and understood the SOP '{0}' version {1} "
				"effective {2}, and agree to work by it."
			)
			if policy.kind == "SOP"
			else _(
				"I acknowledge that I have read and understood the policy '{0}' version {1} "
				"effective {2}, and agree to abide by it."
			)
		).format(policy.policy_name, policy.version, policy.effective_date)

	def ask_again(self):
		"""The employee holds the KRA of the SOP again: it is theirs to sign after all."""
		policy = frappe.db.get_value(
			"HRMS Policy", self.policy, ["effective_date", "acknowledgement_due_days"], as_dict=True
		)
		self.db_set({"status": "Pending", "due_date": _due_date(policy), "last_reminder_sent_on": None})

	def validate(self):
		before = self.get_doc_before_save()
		if not before or self.flags.signing:
			return
		changed = [f for f in RECORD_FIELDS if cstr(before.get(f)) != cstr(self.get(f))]
		if changed:
			frappe.throw(
				_("{0} cannot be changed by hand.").format(
					frappe.bold(", ".join(_(self.meta.get_label(f)) for f in changed))
				)
			)

	def before_submit(self):
		if not self.flags.signing:
			frappe.throw(_("Use Acknowledge, or Record Signed Copy for a copy signed on paper."))

	def before_cancel(self):
		frappe.throw(
			_("A signed acknowledgement is not cancelled. A change to the policy is a new version of it.")
		)

	def acknowledge(self, via="Desk", signed_copy=None):
		"""Sign this acknowledgement: it is submitted and no longer changes. Idempotent."""
		if self.status == "Acknowledged":
			return
		if self.status != "Pending":
			frappe.throw(_("This policy version is no longer in force, so it needs no acknowledgement."))
		self.status = "Acknowledged"
		self.acknowledged_at = now()
		self.acknowledged_by = frappe.session.user
		self.acknowledged_via = via
		self.ip_address = _client_ip()
		self.signed_copy = signed_copy
		self.flags.signing = True
		self.flags.ignore_permissions = True
		self.submit()


def _due_date(policy):
	days = policy.acknowledgement_due_days
	if days is None:
		days = frappe.db.get_single_value("HR Settings", "default_policy_ack_due_days") or 7
	# whoever joins long after the policy took effect gets the same days from today
	return add_days(max(getdate(policy.effective_date), getdate(today())), cint(days))


def _client_ip():
	if not getattr(frappe.local, "request", None):
		return None
	xff = frappe.local.request.headers.get("X-Forwarded-For")
	if xff:
		return xff.split(",")[0].strip()
	return frappe.local.request.remote_addr


def _is_own(ack, user=None):
	return frappe.db.get_value("Employee", ack.employee, "user_id") == (user or frappe.session.user)


@frappe.whitelist()
def acknowledge_policy(name):
	"""The current user signs their own acknowledgement on the desk. (The employee app has its
	own call, api.acknowledge_policy.)"""
	ack = frappe.get_doc("Employee Policy Acknowledgement", name)
	if not _is_own(ack):
		frappe.throw(_("Only the employee can acknowledge this policy."), frappe.PermissionError)
	ack.acknowledge(via="Desk")
	return {"name": ack.name, "status": ack.status, "acknowledged_at": str(ack.acknowledged_at)}


@frappe.whitelist()
def record_signed_copy(name, signed_copy):
	"""HR records the copy an employee signed on paper, for those without a login."""
	ack = frappe.get_doc("Employee Policy Acknowledgement", name)
	ack.check_permission("write")
	if not HR_ROLES & set(frappe.get_roles()):
		frappe.throw(_("Only HR can record a signed copy."), frappe.PermissionError)
	if _is_own(ack):
		frappe.throw(_("Acknowledge your own policies with the Acknowledge button."))
	if not signed_copy or not frappe.db.exists("File", {"file_url": signed_copy}):
		frappe.throw(_("Attach the copy the employee signed."))
	ack.acknowledge(via="In-Person", signed_copy=signed_copy)
	return {"name": ack.name, "status": ack.status, "acknowledged_at": str(ack.acknowledged_at)}


@frappe.whitelist()
def get_my_pending_acknowledgements():
	"""Return Pending acknowledgements for the current user's Active Employee(s)."""
	employees = frappe.get_all(
		"Employee",
		filters={"user_id": frappe.session.user, "status": "Active"},
		pluck="name",
	)
	if not employees:
		return []
	return frappe.get_all(
		"Employee Policy Acknowledgement",
		filters={"employee": ("in", employees), "status": "Pending"},
		fields=[
			"name",
			"employee",
			"company",
			"policy",
			"policy_name_fetched",
			"policy_version",
			"policy_category",
			"due_date",
			"signed_text",
		],
		order_by="due_date asc",
	)


def close_pending(policy, keep=()):
	"""The version went out of force, or is not for them any more: whoever has not signed it no
	longer needs to. ``keep``: the employees it is still for."""
	filters = {"policy": policy, "status": "Pending"}
	if keep:
		filters["employee"] = ("not in", list(keep))
	for name in frappe.get_all("Employee Policy Acknowledgement", filters=filters, pluck="name"):
		frappe.db.set_value("Employee Policy Acknowledgement", name, "status", "Closed")


def get_permission_query_conditions(user):
	"""Employees see only their own acknowledgements; HR roles see everything."""
	user = user or frappe.session.user
	if HR_ROLES & set(frappe.get_roles(user)):
		return ""
	return f"""`tabEmployee Policy Acknowledgement`.employee in (
		select name from `tabEmployee` where user_id = {frappe.db.escape(user)})"""


def has_permission(doc, ptype=None, user=None):
	"""The same rule for one record: the list conditions do not cover opening it by name."""
	user = user or frappe.session.user
	if HR_ROLES & set(frappe.get_roles(user)) or not doc.get("employee"):
		return True
	return _is_own(doc, user)
