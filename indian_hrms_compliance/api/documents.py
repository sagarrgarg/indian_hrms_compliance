"""The employee's own documents in the app: what they have given, what HR asked for or sent
back, and uploads for HR to verify (Employee.documents, Frappe HR v16 Employee Document).

An employee may read their Employee record but not write it, so these methods change only
the one document row, below the Employee's validations and hooks, and leave a comment on the
Employee for the audit trail. HR verifies or rejects the row on the Employee form."""

import frappe
from frappe import _
from frappe.utils import getdate, now

from indian_hrms_compliance.api import get_current_employee
from indian_hrms_compliance.hr.utils import notify_hr

FIELDS = [
	"name",
	"document_type",
	"attachment",
	"document_number",
	"expiry_date",
	"status",
	"due_date",
	"remarks",
	"verified_on",
]
# HR asked for these, or sent them back: an upload of the same type answers them
OPEN_STATUSES = ("Pending", "Rejected")


@frappe.whitelist()
def get_my_documents() -> dict:
	employee = get_current_employee()
	types = frappe.get_all(
		"Employee Document Type",
		fields=["name", "is_required", "has_number", "has_expiry", "description"],
		order_by="name",
	)
	documents = get_rows(employee)
	for row in documents:
		row.document_number = mask(row.document_number)
		row.can_remove = can_remove(row)
	given = {row.document_type for row in documents}
	missing = [t.name for t in types if t.is_required and t.name not in given]
	return {"documents": documents, "missing": missing, "types": types}


@frappe.whitelist(methods=["POST"])
def upload_my_document(
	document_type: str,
	file_url: str,
	document_number: str | None = None,
	expiry_date: str | None = None,
) -> dict:
	"""Give HR a document to verify. It answers HR's request for this type, or replaces the one
	HR sent back; otherwise it is added."""
	employee = get_current_employee()
	kind = frappe.get_cached_doc("Employee Document Type", document_type)
	file = get_own_upload(file_url)

	document_number = (document_number or "").strip()[:140] or None if kind.has_number else None
	if kind.has_number and not document_number:
		frappe.throw(_("Enter the {0} number").format(kind.name))
	expiry_date = getdate(expiry_date) if expiry_date and kind.has_expiry else None

	open_row = next((r for r in get_rows(employee) if r.document_type == kind.name and r.status in OPEN_STATUSES), None)
	row = frappe.get_doc("Employee Document", open_row.name) if open_row else new_row(employee, kind.name)
	replaced = row.attachment if open_row and row.attachment != file_url else None
	row.update(
		{
			"attachment": file_url,
			"document_number": document_number,
			"expiry_date": expiry_date,
			"status": "Submitted",
			"remarks": None,
			"verified_on": None,
		}
	)
	if open_row:
		row.db_update()
	else:
		row.db_insert()
	frappe.db.set_value(
		"File", file, {"attached_to_doctype": "Employee", "attached_to_name": employee, "attached_to_field": "documents"}
	)
	if replaced:
		# the rejected file this one replaces
		delete_own_files(replaced, employee)
	touch(employee)

	emp = frappe.get_doc("Employee", employee)
	emp.add_comment("Info", _("Uploaded {0} for verification").format(kind.name))
	notify_hr(emp, _("{0} uploaded {1} for verification").format(emp.employee_name, kind.name))
	return get_my_documents()


@frappe.whitelist(methods=["POST"])
def remove_my_document(row: str) -> dict:
	"""Take back an upload HR has not verified. One HR asked for goes back to asked for."""
	employee = get_current_employee()
	doc = frappe.get_doc("Employee Document", row)
	if doc.parenttype != "Employee" or doc.parent != employee or doc.parentfield != "documents":
		frappe.throw(_("Not your document"), frappe.PermissionError)
	if not can_remove(doc):
		if doc.status == "Pending":
			frappe.throw(_("{0} has not been uploaded yet").format(doc.document_type))
		frappe.throw(_("HR has verified {0}. Ask HR to remove it.").format(doc.document_type), frappe.PermissionError)

	attachment = doc.attachment
	if doc.due_date:
		doc.update({"attachment": None, "document_number": None, "expiry_date": None, "status": "Pending", "remarks": None})
		doc.db_update()
	else:
		frappe.db.delete("Employee Document", {"name": doc.name})
	if attachment:
		delete_own_files(attachment, employee)
	touch(employee)
	frappe.get_doc("Employee", employee).add_comment("Info", _("Took back {0}").format(doc.document_type))
	return get_my_documents()


def delete_own_files(file_url: str, employee: str) -> None:
	"""Delete the user's own upload of this file on their Employee record."""
	for file in frappe.get_all(
		"File",
		filters={
			"file_url": file_url,
			"owner": frappe.session.user,
			"attached_to_doctype": "Employee",
			"attached_to_name": employee,
		},
		pluck="name",
	):
		frappe.delete_doc("File", file, ignore_permissions=True)


def touch(employee: str) -> None:
	"""The rows are written directly, so mark the Employee changed: HR's open form then asks
	to reload instead of saving its stale copy over the upload."""
	frappe.db.set_value(
		"Employee", employee, {"modified": now(), "modified_by": frappe.session.user}, update_modified=False
	)


def get_rows(employee: str) -> list:
	return frappe.get_all(
		"Employee Document",
		filters={"parent": employee, "parenttype": "Employee", "parentfield": "documents"},
		fields=FIELDS,
		order_by="idx",
	)


def new_row(employee: str, document_type: str):
	idx = frappe.db.count("Employee Document", {"parent": employee, "parenttype": "Employee", "parentfield": "documents"})
	return frappe.get_doc(
		{
			"doctype": "Employee Document",
			"parenttype": "Employee",
			"parent": employee,
			"parentfield": "documents",
			"idx": idx + 1,
			"document_type": document_type,
		}
	)


def can_remove(row) -> bool:
	return row.status in ("Submitted", "Rejected") and not row.verified_on


def get_own_upload(file_url: str) -> str:
	"""The File the session user uploaded that nothing holds yet."""
	file = frappe.db.get_value(
		"File",
		{
			"file_url": str(file_url or ""),
			"owner": frappe.session.user,
			"attached_to_doctype": ["is", "not set"],
			"is_folder": 0,
		},
		"name",
	)
	if not file:
		frappe.throw(_("Upload the file from the app first"))
	return file


def mask(number: str | None) -> str | None:
	return f"••••{number[-4:]}" if number else None
