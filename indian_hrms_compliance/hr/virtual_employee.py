# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Virtual records: a person's standing in another company of the group, without pay there.

HR makes one from the person's real Employee record (button "Create Virtual Record"),
never through onboarding. HR gives only the place: company, designation, department,
branch, reports-to and the date. Everything that describes the person (name, user, PAN,
Aadhaar, UAN, ESI number, date of birth, gender, photo, contact) is copied from the real
record, cannot be changed on the virtual one, and follows the real record when it changes.

A virtual record is linked to exactly one real employee (virtual_of) for good; it draws
no salary (employee_master.block_salary_for_virtual_employee), its attendance is not
tracked, and it is left out of headcount, statutory lists and the payroll run. There is
at most one open virtual record per person and company. When the real employee leaves,
their virtual records close with them; HR can also close one on its own.

Only an HR Manager makes, converts or closes one.
"""

import frappe
from frappe import _
from frappe.utils import getdate, today

from indian_hrms_compliance.hr.employee_lock import approved_change, is_approved
from indian_hrms_compliance.overrides.employee_master import PERSON_LEVEL_FIELDS

MAKERS = frozenset({"HR Manager", "System Manager"})
IDENTITY_FIELDS = (
	"salutation",
	"first_name",
	"middle_name",
	"last_name",
	"gender",
	"date_of_birth",
	"user_id",
	"image",
	"cell_number",
	"personal_email",
	"marital_status",
	"blood_group",
	*PERSON_LEVEL_FIELDS,
	"differently_abled",
	"self_photo_checked",
)


def _has_field(field) -> bool:
	return frappe.get_meta("Employee").has_field(field)


def identity_fields() -> list:
	meta = frappe.get_meta("Employee")
	return [f for f in dict.fromkeys(IDENTITY_FIELDS) if meta.has_field(f)]


def identity_of(employee) -> dict:
	return frappe.db.get_value("Employee", employee, identity_fields(), as_dict=True) or {}


def _check_maker():
	user = frappe.session.user
	if user == "Administrator" or MAKERS & set(frappe.get_roles(user)):
		return
	frappe.throw(
		_("Only an HR Manager can make, change or close a virtual record."),
		frappe.PermissionError,
		title=_("Not allowed"),
	)


def virtual_records_of(employee, open_only=True) -> list:
	if not _has_field("virtual_of"):
		return []
	filters = {"virtual_of": employee}
	if open_only:
		filters["status"] = ("!=", "Left")
	return frappe.get_all("Employee", filters=filters, pluck="name")


@frappe.whitelist(methods=["POST"])
def create_virtual_record(
	employee: str,
	company: str,
	designation: str,
	department: str | None = None,
	branch: str | None = None,
	reports_to: str | None = None,
	date_of_joining: str | None = None,
) -> str:
	"""Make the virtual record of a real, active employee in another company."""
	from indian_hrms_compliance.hr.joiner_gate import approved_path

	from indian_hrms_compliance.api import _hr_company_scope

	_check_maker()
	original = frappe.get_doc("Employee", employee)
	original.check_permission("read")
	scope = _hr_company_scope(frappe.session.user)
	if scope is not None and company and company not in scope:
		frappe.throw(_("You do not look after {0}.").format(company), frappe.PermissionError)
	if original.status != "Active":
		frappe.throw(_("Only an active employee can have a virtual record."))
	if original.get("is_virtual_employee"):
		frappe.throw(
			_("{0} is itself a virtual record. Make the new one from the real employee {1}.").format(
				original.name, original.get("virtual_of") or ""
			)
		)
	if not company or not frappe.db.exists("Company", company):
		frappe.throw(_("Pick the company the virtual record is for."))
	if company == original.company:
		frappe.throw(
			_("{0} already works for {1}. A virtual record is for another company of the group.").format(
				original.employee_name, company
			)
		)
	existing = frappe.db.get_value(
		"Employee", {"virtual_of": employee, "company": company, "status": ("!=", "Left")}, "name"
	)
	if existing:
		frappe.throw(
			_("{0} already has the virtual record {1} in {2}.").format(
				original.employee_name, existing, company
			)
		)
	if not designation:
		frappe.throw(_("Pick the designation in {0}.").format(company))

	doc = frappe.new_doc("Employee")
	doc.update(identity_of(employee))
	doc.update(
		{
			"company": company,
			"designation": designation,
			"department": department or None,
			"branch": branch or None,
			"reports_to": reports_to or None,
			"date_of_joining": getdate(date_of_joining or today()),
			"status": "Active",
			"is_virtual_employee": 1,
			"virtual_of": employee,
			# a login that is not kept to the real record is not kept to this one either
			"create_user_permission": original.create_user_permission,
		}
	)
	if _has_field("attendance_not_tracked"):
		doc.attendance_not_tracked = 1
	if _has_field("confirmation_status"):
		doc.confirmation_status = "Confirmed"
		doc.final_confirmation_date = doc.date_of_joining
	doc.flags.making_virtual_record = True
	# no leave policy, policy acknowledgements or probation for a record that is not employment
	previous = frappe.flags.get("in_new_employee_setup")
	frappe.flags.in_new_employee_setup = True
	try:
		with approved_path():
			doc.insert()
	finally:
		frappe.flags.in_new_employee_setup = previous
	doc.add_comment(
		"Info",
		_("Virtual record of {0} ({1}), made by {2}.").format(
			original.employee_name, original.name, frappe.utils.get_fullname(frappe.session.user)
		),
	)
	return doc.name


@frappe.whitelist(methods=["POST"])
def close_virtual_record(employee: str, relieving_date: str | None = None) -> str:
	"""HR closes a virtual record on its own (the person keeps their real employment)."""
	_check_maker()
	doc = frappe.get_doc("Employee", employee)
	if not doc.get("is_virtual_employee"):
		frappe.throw(
			_("{0} is not a virtual record. A real employee leaves through an Exit Request.").format(employee)
		)
	if doc.status == "Left":
		return doc.name
	doc.status = "Left"
	doc.relieving_date = getdate(relieving_date or today())
	doc.flags.closing_virtual_record = True
	with approved_change():
		doc.save()
	return doc.name


def _real_sibling(doc):
	"""The real record a converted record stands for: the person's primary employer, or
	their only real record."""
	from indian_hrms_compliance.overrides.employee_master import _identity_siblings

	siblings = _identity_siblings(doc) or []
	real = [s.name for s in siblings if not s.is_virtual_employee]
	if len(real) == 1:
		return real[0]
	primary = (
		frappe.get_all(
			"Employee",
			filters={"name": ("in", real), "is_primary_employer": 1, "status": "Active"},
			pluck="name",
		)
		if real and _has_field("is_primary_employer")
		else []
	)
	return primary[0] if len(primary) == 1 else None


def keep_virtual_identity(doc, method=None):
	"""Employee validate (runs first): a virtual record is the real employee's person.

	- the link to the real employee is set once and never changed;
	- a virtual record stays virtual (close it instead);
	- ticking 'Virtual' on an existing record is for an HR Manager, and links it to the
	  person's real record;
	- the person's details are always the real record's, whatever was typed here.
	"""
	if not (_has_field("virtual_of") and _has_field("is_virtual_employee")):
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	if before and before.get("virtual_of") and doc.get("virtual_of") != before.virtual_of:
		frappe.throw(_("The employee a virtual record stands for cannot be changed."))
	if doc.get("virtual_of") and not doc.get("is_virtual_employee"):
		frappe.throw(_("A virtual record stays virtual. Close it with 'Close Virtual Record' instead."))
	if not doc.get("is_virtual_employee"):
		return

	ticked_now = doc.is_new() or not (before and before.get("is_virtual_employee"))
	if ticked_now and not doc.flags.get("making_virtual_record") and not is_approved():
		_check_maker()
	if not doc.get("virtual_of"):
		real = _real_sibling(doc)
		if not real:
			if ticked_now:
				frappe.throw(
					_(
						"Make a virtual record with 'Create Virtual Record' on the person's real employee "
						"record, so it is linked to it."
					),
					title=_("Not linked to a real employee"),
				)
			return  # an old virtual record nobody linked yet: left as it was
		doc.virtual_of = real
	if doc.virtual_of == doc.name:
		frappe.throw(_("A virtual record cannot stand for itself."))
	doc.update(identity_of(doc.virtual_of))


def follow_original(doc, method=None):
	"""Employee on_update of a real employee: its virtual records keep its person, and
	close when it leaves."""
	if doc.get("is_virtual_employee") or not _has_field("virtual_of"):
		return
	records = virtual_records_of(doc.name, open_only=False)
	if not records:
		return
	fields = identity_fields()
	if doc.is_new() or any(doc.has_value_changed(f) for f in fields):
		values = {f: doc.get(f) for f in fields}
		for name in records:
			frappe.db.set_value("Employee", name, values)
	if doc.status == "Left" and doc.has_value_changed("status"):
		for name in virtual_records_of(doc.name):
			frappe.db.set_value(
				"Employee", name, {"status": "Left", "relieving_date": doc.relieving_date or getdate(today())}
			)
			frappe.get_doc("Employee", name).add_comment(
				"Info", _("Closed: {0} left on {1}.").format(doc.employee_name, doc.relieving_date or today())
			)


def link_virtual_records():
	"""after_migrate: link each virtual record made before the link existed to the person's
	real record, when that is clear (their only real record, or their primary employer).
	Blank-only and safe to run again; the details are copied over on the record's next save."""
	if not (_has_field("virtual_of") and _has_field("is_virtual_employee")):
		return
	for name in frappe.get_all(
		"Employee", filters={"is_virtual_employee": 1, "virtual_of": ("in", ("", None))}, pluck="name"
	):
		doc = frappe.get_doc("Employee", name)
		real = _real_sibling(doc)
		if real and real != name:
			frappe.db.set_value("Employee", name, "virtual_of", real, update_modified=False)
