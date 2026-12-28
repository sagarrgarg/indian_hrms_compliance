# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What an ERP calls. Open to guests, because the signature is the login (gate.py)."""

import frappe
from frappe.rate_limiter import rate_limit

from indian_hrms_compliance.erp_sync import SETTINGS, claims, connections, gate, messages, wire


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=30, seconds=60)
def identity() -> dict:
	"""The address and the public key of this HRMS. Nothing secret, and nothing is written."""
	settings = frappe.db.get_value(SETTINGS, SETTINGS, ["site_url", "public_key"], as_dict=True) or {}
	if not settings.get("site_url") or not settings.get("public_key"):
		return gate.answer(404, "not_set_up")
	return {
		"protocol": wire.PROTOCOL,
		"site_url": settings.site_url,
		"public_key": settings.public_key,
		"code": wire.code_of(settings.public_key),
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=10, seconds=60)
def connect() -> dict:
	"""An ERP on the list asks to be connected; it waits until an administrator approves it."""
	return gate.handle("connect", connections.connect, connecting=True, per_minute=30)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=120, seconds=60)
def config() -> dict:
	"""What the HRMS lets this ERP send and get, per company."""
	return gate.handle("config", connections.config)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=30, seconds=60)
def lists() -> dict:
	"""The accounts, cost centres and employees to choose from in ERP Company Link."""
	return gate.handle("lists", connections.lists, per_minute=30)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=60)
def push() -> dict:
	"""Entries from the ERP. Each gets its own answer."""
	return gate.handle("push", messages.push, per_minute=600)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=60)
def pull() -> dict:
	"""The next entries for the ERP."""
	return gate.handle("pull", messages.pull, per_minute=600)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=60)
def paper() -> dict:
	"""One paper of an expense claim the ERP is about to book."""
	return gate.handle("paper", claims.paper, per_minute=600)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=60)
def report() -> dict:
	"""What became of the entries the ERP got."""
	return gate.handle("report", messages.report, per_minute=600)
