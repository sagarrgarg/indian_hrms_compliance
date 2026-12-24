# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import today

from indian_hrms_compliance.hr.employee_lock import is_approved


class EmployeeDocument(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		attachment: DF.Attach | None
		document_number: DF.Data | None
		document_type: DF.Link
		due_date: DF.Date | None
		expiry_date: DF.Date | None
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		remarks: DF.SmallText | None
		status: DF.Literal["Pending", "Submitted", "Verified", "Rejected"]
		verified_on: DF.Date | None
	# end: auto-generated types

	_DOCTYPE_NAME = "Employee Document"


HR_ROLES = {"HR User", "HR Manager", "System Manager"}
HR_FIELDS = ("status", "verified_on", "due_date", "remarks")


def validate_documents(doc, method=None):
	"""Employee validate: a document HR verifies records the day, and a submitted or verified
	document has its file. Only HR verifies or rejects."""
	validate_hr_only_changes(doc)
	for row in doc.get("documents") or []:
		if row.status in ("Submitted", "Verified") and not row.attachment:
			frappe.throw(
				_("Row {0}: attach the {1} before marking it {2}").format(row.idx, row.document_type, _(row.status)),
				title=_("Document Missing"),
			)
		if row.status == "Verified" and not row.verified_on:
			row.verified_on = today()


def validate_hr_only_changes(doc):
	"""An employee may save their own Employee record (Employee Self Service grants write),
	so the document rows are checked here: without an HR role, nothing HR decides (status
	Verified/Rejected, the verification date, the due date, HR's remarks) may change, and a
	verified document may not be removed. Uploads go through api/documents.py."""
	if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch or is_approved():
		return
	if HR_ROLES & set(frappe.get_roles()):
		return

	before = doc.get_doc_before_save()
	old_rows = {row.name: row for row in (before.get("documents") if before else None) or []}
	new_names = set()
	for row in doc.get("documents") or []:
		old = old_rows.get(row.name)
		new_names.add(row.name)
		if old is None:
			if row.status in ("Verified", "Rejected") or row.verified_on:
				_not_permitted(row)
			continue
		changed = {f for f in HR_FIELDS if (row.get(f) or None) != (old.get(f) or None)}
		# the one move an employee makes: hand in a pending or rejected document
		handed_in = changed == {"status"} and old.status in ("Pending", "Rejected") and row.status == "Submitted"
		if changed and not handed_in:
			_not_permitted(row)

	for name, old in old_rows.items():
		if name not in new_names and old.status == "Verified":
			_not_permitted(old)


def _not_permitted(row):
	frappe.throw(
		_("Row {0}: only HR can verify, reject or change the review of the {1}").format(row.idx, row.document_type),
		frappe.PermissionError,
		title=_("Not Permitted"),
	)
