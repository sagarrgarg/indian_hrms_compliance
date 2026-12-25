# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The notice board.

HR writes a notice; the HR Manager submits it, and the people it is for see it on the Home
screen of the employee app and get a notification. It leaves the board after its last day, or
when it is cancelled. Something people have to agree to is an HRMS Policy, not a notice.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr, escape_html, getdate, now_datetime, strip_html, today
from frappe.utils.nestedset import get_ancestors_of, get_descendants_of

from indian_hrms_compliance.mixins.pwa_notifications import tell
from indian_hrms_compliance.overrides.employee_master import exclude_virtual

HR_ROLES = {"HR Manager", "HR User", "System Manager"}
# Not named company, branch and department: Frappe fills a field of such a name with the default
# of the site or the user on every insert, and blank has to stay blank here.
PLACE = {"for_company": "company", "for_branch": "branch", "for_department": "department"}


class HRMSNotice(Document):
	def validate(self):
		self.published_on = None
		self._check_last_day()
		self._check_audience()

	def before_update_after_submit(self):
		self._check_last_day()

	def _check_last_day(self):
		if self.show_until and self.has_value_changed("show_until") and getdate(self.show_until) < getdate():
			frappe.throw(_("Show Until cannot be in the past. Cancel the notice to take it down."))

	def _check_audience(self):
		if self.for_department:
			company = frappe.db.get_value("Department", self.for_department, "company")
			if self.for_company and company and company != self.for_company:
				frappe.throw(
					_("Department {0} is not one of {1}.").format(self.for_department, self.for_company)
				)
			self.for_company = self.for_company or company
		if not self.for_company and _limited_to_companies(frappe.session.user):
			frappe.throw(_("Choose the company: you do not look after all of them."))

	def before_submit(self):
		message = cstr(self.message)
		if not (self.attachment or strip_html(message).strip() or "<img" in message):
			frappe.throw(_("Write the message or attach a file before publishing the notice."))
		self.published_on = now_datetime()

	def on_submit(self):
		tell(
			[person.user_id for person in audience(self)],
			_("Notice: {0}").format(escape_html(self.title)),
			self,
			refetch="indian_hrms_compliance:notices",
		)


def _limited_to_companies(user) -> bool:
	from frappe.core.doctype.user_permission.user_permission import get_user_permissions

	return user != "Administrator" and any(
		row.get("applicable_for") in (None, "", "HRMS Notice")
		for row in get_user_permissions(user).get("Company") or []
	)


# ---- who it is for ----


def audience(notice) -> list:
	"""The active employees a notice is for."""
	filters = {"status": "Active"}
	for field, of_employee in PLACE.items():
		if notice.get(field):
			filters[of_employee] = notice.get(field)
	if notice.for_department:
		below = get_descendants_of("Department", notice.for_department, ignore_permissions=True)
		filters["department"] = ("in", [notice.for_department, *below])
	return frappe.get_all(
		"Employee",
		filters=exclude_virtual(filters),
		fields=["name", "employee_name", "department", "user_id"],
		order_by="employee_name",
	)


def on_the_board(user) -> str:
	"""The SQL condition of the notices a person sees: published, not past their last day, and
	for a place the person works at. Somebody employed by two companies sees those of both."""
	places = []
	for person in frappe.get_all(
		"Employee",
		filters=exclude_virtual({"user_id": user, "status": "Active"}),
		fields=list(PLACE.values()),
	):
		own = {field: [person[place]] if person[place] else [] for field, place in PLACE.items()}
		if person.department:
			own["for_department"] += get_ancestors_of("Department", person.department)
		places.append(
			" and ".join(
				"ifnull(`tabHRMS Notice`.{}, '') in ({})".format(
					field, ", ".join(frappe.db.escape(value) for value in ("", *values))
				)
				for field, values in own.items()
			)
		)
	if not places:
		return "1=0"
	return """`tabHRMS Notice`.docstatus = 1
		and (`tabHRMS Notice`.show_until is null or `tabHRMS Notice`.show_until >= {today})
		and ({places})""".format(
		today=frappe.db.escape(today()), places=" or ".join(f"({place})" for place in places)
	)


def get_permission_query_conditions(user=None, doctype=None):
	"""HR sees every notice, an employee what is on the board for them."""
	user = user or frappe.session.user
	return "" if HR_ROLES & set(frappe.get_roles(user)) else on_the_board(user)


def has_permission(doc, ptype=None, user=None, debug=False):
	"""Also decides who opens the attachment of a notice."""
	user = user or frappe.session.user
	return bool(HR_ROLES & set(frappe.get_roles(user))) or is_on_the_board(doc.name, user)


def is_on_the_board(name, user) -> bool:
	return bool(
		name
		and frappe.db.sql(
			f"select name from `tabHRMS Notice` where name = %s and ({on_the_board(user)})", (name,)
		)
	)


# ---- who has read it ----


def readers(name) -> set:
	return set(
		frappe.get_all(
			"View Log",
			filters={"reference_doctype": "HRMS Notice", "reference_name": name},
			pluck="viewed_by",
		)
	)


def note_reader(name, user):
	"""Once for each person. Desk views are not noted: HR opens a notice to edit it."""
	if user not in readers(name):
		frappe.get_doc(
			{
				"doctype": "View Log",
				"viewed_by": user,
				"reference_doctype": "HRMS Notice",
				"reference_name": name,
			}
		).insert(ignore_permissions=True)


@frappe.whitelist()
def get_reach(name):
	"""For the form: how many of the people it is for have read it, and who has not."""
	notice = frappe.get_doc("HRMS Notice", name)
	notice.check_permission("write")
	people, read = audience(notice), readers(name)
	unread = [person for person in people if not person.user_id or person.user_id not in read]
	return {"people": len(people), "read": len(people) - len(unread), "unread": unread}
