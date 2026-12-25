# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The notice board in the employee app. Everybody sees it as an employee here, HR included:
drafts and notices for other places are on the desk."""

import frappe
from frappe.utils import cstr, strip_html

from indian_hrms_compliance.hr.doctype.hrms_notice.hrms_notice import (
	is_on_the_board,
	note_reader,
	on_the_board,
)


@frappe.whitelist()
def get_notices() -> list[dict]:
	"""What is on the board for the person signed in, notices kept on top first."""
	user = frappe.session.user
	rows = frappe.db.sql(
		f"""select name, title, message, attachment, pinned, published_on
		from `tabHRMS Notice` where {on_the_board(user)}
		order by pinned desc, published_on desc limit 100""",
		as_dict=True,
	)
	read = set(
		frappe.get_all(
			"View Log",
			filters={
				"reference_doctype": "HRMS Notice",
				"reference_name": ("in", [row.name for row in rows] or [""]),
				"viewed_by": user,
			},
			pluck="reference_name",
		)
	)
	return [
		{
			"name": row.name,
			"title": row.title,
			"excerpt": " ".join(strip_html(cstr(row.message)).split())[:140],
			"has_attachment": bool(row.attachment),
			"pinned": row.pinned,
			"published_on": row.published_on,
			"is_new": row.name not in read,
		}
		for row in rows
	]


@frappe.whitelist(methods=["POST"])
def open_notice(name: str) -> dict | None:
	"""One notice in full, noted as read. None when it is not, or no longer, on the board."""
	user = frappe.session.user
	if not is_on_the_board(name, user):
		return None
	note_reader(name, user)
	return frappe.db.get_value(
		"HRMS Notice",
		name,
		["name", "title", "message", "attachment", "pinned", "published_on"],
		as_dict=True,
	)
