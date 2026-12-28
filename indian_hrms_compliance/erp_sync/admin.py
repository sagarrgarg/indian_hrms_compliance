# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""For the forms: the health view, and the names of the ERP to choose from."""

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, now_datetime

from indian_hrms_compliance.compat import agg
from indian_hrms_compliance.erp_sync import CONNECTION, LINK, MESSAGE
from indian_hrms_compliance.erp_sync.connections import SWITCH, lists_of

# an ERP calls every five minutes
SILENT_AFTER = 60
TROUBLE = ("On Hold", "Refused", "Failed")


@frappe.whitelist()
def health() -> list:
	frappe.only_for(("System Manager", "HR Manager"))
	rows = frappe.get_all(CONNECTION, fields=["name", "status", "enabled", "last_seen"], order_by="name")
	counts = {}
	for row in frappe.get_all(
		MESSAGE,
		# what was refused on its way in is shown in the ERP, where it is corrected
		filters={"status": ("in", ("Waiting", "Sent", *TROUBLE)), "direction": "Out"},
		fields=["connection", "status", agg("COUNT", "name", "number")],
		group_by="connection, status",
	):
		counts.setdefault(row.connection, {})[row.status] = row.number
	links = frappe.get_all(LINK, fields=["connection", "company", *SWITCH.values()], order_by="company")
	for row in rows:
		row.counts = counts.get(row.name, {})
		row.companies = [
			{"company": link.company, "flows": [_(flow) for flow, switch in SWITCH.items() if cint(link[switch])]}
			for link in links
			if link.connection == row.name
		]
		row.state, row.colour = _state(row)
	return rows


def _state(row) -> tuple:
	if not row.enabled:
		return _("Switched Off"), "gray"
	if row.status != "Connected":
		return _(row.status), "orange"
	if not row.last_seen or row.last_seen < add_to_date(now_datetime(), minutes=-SILENT_AFTER):
		return _("Not Heard From"), "red"
	if any(row.counts.get(status) for status in TROUBLE):
		return _("Needs a Look"), "orange"
	return _("Working"), "green"


@frappe.whitelist()
def names_in_erp(connection: str, erp_company: str | None = None) -> dict:
	"""The companies of the ERP, and the accounts, cost centres and employees of one of them."""
	frappe.has_permission(LINK, "write", throw=True)
	known = lists_of(connection)
	return {"companies": sorted(known), **(known.get(erp_company) or {})}
