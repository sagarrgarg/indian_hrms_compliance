# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Which ERP is connected, and what each company of it may send and get."""

import json

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, now_datetime
from frappe.utils.caching import request_cache

from indian_hrms_compliance.erp_sync import CONNECTION, LINK, gate, wire

# flow: the switch on ERP Company Link
SWITCH = {"Salary": "send_salary", "Attendance": "receive_attendance", "Expense Claim": "sync_claims"}
# hours after which the ERP sends its names to choose from again
LISTS_EVERY = 12


@request_cache
def link_of(company: str):
	"""The ERP Company Link of an HRMS company, or None. Asked from the hooks of payroll and claims, also
	on a site that has the code but was not migrated yet."""
	if not company or not frappe.db.table_exists(LINK) or not frappe.db.exists(LINK, company):
		return None
	return frappe.get_cached_doc(LINK, company)


def link_for(connection: str, erp_company):
	"""The link of a company of this ERP. One ERP never reaches a company of another."""
	name = isinstance(erp_company, str) and frappe.db.get_value(
		LINK, {"connection": connection, "erp_company": erp_company}, "name"
	)
	if not name:
		frappe.throw(_("The company {0} is not linked to this ERP in the HRMS.").format(str(erp_company)[:140]))
	return frappe.get_cached_doc(LINK, name)


def check_flow(link, flow: str):
	if not cint(link.get(SWITCH[flow])):
		frappe.throw(_("{0} is switched off for {1} in the HRMS.").format(_(flow), link.erp_company))


def currency_of(link) -> str:
	return frappe.get_cached_value("Company", link.company, "default_currency")


# asked by the ERP ------------------------------------------------------------


def connect(request) -> dict:
	row, data = request.connection, request.data
	if data.get("site_url") != row.site_url:
		raise gate.Refused("the address in the body is not that of the sender")
	if row.status != "Connected":
		frappe.db.set_value(
			CONNECTION,
			row.name,
			{
				"public_key": request.public_key,
				"site_code": wire.code_of(request.public_key),
				"requested_on": now_datetime(),
				"status": "Waiting for Approval",
			},
		)
	return {"status": "Connected" if row.status == "Connected" else "Waiting for Approval"}


def config(request) -> dict:
	"""The ERP names its companies; the HRMS says what may pass for each that it linked."""
	name, data = request.connection.name, request.data
	erp_lists = lists_of(name)
	companies = {}
	for row in data.get("companies") or []:
		if isinstance(row, dict) and isinstance(row.get("name"), str):
			companies[row["name"][:140]] = {"currency": str(row.get("currency") or "")[:10]}
	links = [frappe.get_cached_doc(LINK, n) for n in frappe.get_all(LINK, {"connection": name}, pluck="name")]
	for company, row in companies.items():
		row.update({k: v for k, v in (erp_lists.get(company) or {}).items() if k != "currency"})
	received = frappe.db.get_value(CONNECTION, name, "lists_on")
	old = data.get("refresh") or not received or received < add_to_date(now_datetime(), hours=-LISTS_EVERY)
	linked = {link.erp_company for link in links}
	wanted = [company for company in companies if company in linked and (old or not companies[company].get("accounts"))]
	if companies and companies != erp_lists:
		frappe.db.set_value(CONNECTION, name, "erp_lists", json.dumps(companies), update_modified=False)
	return {"companies": [allowed(link) for link in links], "lists_wanted": wanted}


def allowed(link) -> dict:
	"""What the ERP is told about a company: switches, and the names it needs to fill in a claim."""
	from indian_hrms_compliance.erp_sync.claims import expense_types

	return {
		"company": link.erp_company,
		"currency": currency_of(link),
		**{switch: cint(link.get(switch)) for switch in SWITCH.values()},
		"claim_files": cint(link.claim_files),
		"expense_types": expense_types(link.company) if cint(link.sync_claims) else [],
	}


def lists(request) -> dict:
	"""Names to choose from. Kept as the ERP sent them, and used for nothing else."""
	name, sent = request.connection.name, request.data.get("companies")
	known = lists_of(name)
	linked = set(frappe.get_all(LINK, {"connection": name}, pluck="erp_company"))
	for company, row in (sent.items() if isinstance(sent, dict) else ()):
		if company in linked and company in known and isinstance(row, dict):
			known[company]["abbr"] = str(row.get("abbr") or "")[:20]
			for kind in ("accounts", "cost_centers", "dimensions", "employees"):
				known[company][kind] = [r for r in row.get(kind) or [] if isinstance(r, dict) and r.get("name")]
	frappe.db.set_value(
		CONNECTION, name, {"erp_lists": json.dumps(known), "lists_on": now_datetime()}, update_modified=False
	)
	return {"ok": True}


def lists_of(connection: str) -> dict:
	return json.loads(frappe.db.get_value(CONNECTION, connection, "erp_lists") or "{}")
