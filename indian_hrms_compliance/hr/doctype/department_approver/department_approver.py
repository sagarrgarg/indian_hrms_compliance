# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_link_to_form

from indian_hrms_compliance.hr.request_approvers import KINDS, choices


class DepartmentApprover(Document):
	pass


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_approvers(doctype, txt, searchfield, start, page_len, filters):
	if not filters.get("employee"):
		frappe.throw(_("Please select Employee first."))
	frappe.has_permission("Employee", "read", doc=filters.get("employee"), throw=True)

	doctype = filters.get("doctype")
	if doctype not in KINDS:
		return []
	found = choices(doctype, filters.get("employee"))
	if not found:
		frappe.throw(
			_("Please set an approver for the Employee: {0}, or for the department.").format(
				get_link_to_form("Employee", filters.get("employee"))
			),
			title=_("Approver Missing"),
		)
	txt = (txt or "").lower()
	return [
		(c.name, c.full_name)
		for c in found
		# the desk checks a chosen value by searching for its login
		if txt in f"{c.full_name} {c.designation or ''}".lower() or txt == c.name.lower()
	]
