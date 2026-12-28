# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The door: every request of an ERP is checked here before anything reads it.

The only credential is a signature made with the private key of a connection an administrator approved. The
caller always gets the same 401; the reason is kept on this side (ERP Sync Refusal).
"""

import json
import time
from contextlib import contextmanager
from dataclasses import dataclass

import frappe
from frappe.utils import get_datetime, now_datetime
from frappe.utils.password import get_decrypted_password

from indian_hrms_compliance.erp_sync import CONNECTION, REFUSAL, SETTINGS, wire

# a claim's paper travels in the body, a third larger as base64
MAX_BODY = 9 * 1024 * 1024
SAVEPOINT = "erp_sync_request"
# the same refusal, within a minute, is written down at these counts only
LOG_AT = (1, 10, 100, 1000, 10000)


class Refused(Exception):
	pass


@dataclass
class Request:
	connection: dict
	data: dict
	public_key: str
	nonce: str


def handle(call: str, handler, connecting=False, per_minute=120):
	"""Check the request at hand, run the handler as the system, and sign what it answers."""
	claimed = (frappe.get_request_header(wire.SITE) or "")[:140]
	try:
		frappe.db.savepoint(SAVEPOINT)
		request = check(connecting)
		if over_limit(f"{call}:{request.connection.name}", per_minute):
			return answer(429, "too_many")
		private_key = get_decrypted_password(SETTINGS, SETTINGS, "private_key", raise_exception=False)
		if not private_key:
			raise Refused("this HRMS has no key yet")
		with as_system():
			result = handler(request)
	except Refused as reason:
		frappe.db.rollback(save_point=SAVEPOINT)
		if over_limit(f"{call}:refused", per_minute):
			return answer(429, "too_many")
		write_down(call, claimed, str(reason))
		return answer(401, "not_authorised")
	except Exception:
		# undone as a whole: a deadlock has taken the savepoint with it
		frappe.db.rollback()
		frappe.log_error(title=f"ERP sync: {call} failed")
		return answer(500, "server_error")
	return wire.sign_reply(private_key, request.nonce, {**result, "for_site": request.connection.site_url})


def answer(status: int, error: str) -> dict:
	frappe.local.response["http_status_code"] = status
	return {"ok": False, "error": error}


@contextmanager
def as_system():
	"""What an ERP sends is written by the system, not by a guest."""
	user = frappe.session.user
	frappe.set_user("Administrator")
	try:
		yield
	finally:
		frappe.set_user(user)


def check(connecting=False) -> Request:
	settings = frappe.db.get_value(SETTINGS, SETTINGS, ["site_url", "allow_http"], as_dict=True) or {}
	if not settings.get("site_url"):
		raise Refused("the address of this HRMS is not set in ERP Sync Settings")
	request = frappe.request
	if request.method != "POST":
		raise Refused("only POST is accepted")
	if (request.content_length or 0) > MAX_BODY:
		raise Refused("the body is too large")

	headers = (wire.SITE, wire.KEY, wire.TIME, wire.NONCE, wire.SIGNATURE)
	site, key, timestamp, nonce, signature = (frappe.get_request_header(h) or "" for h in headers)
	if not all((site, key, timestamp, nonce, signature)):
		raise Refused("the request is not signed")
	if not timestamp.isdigit() or not wire.in_time(int(timestamp)):
		raise Refused("the time of the request is more than five minutes off")
	if not wire.NONCE_RE.match(nonce):
		raise Refused("the nonce is not valid")

	connection = frappe.db.get_value(
		CONNECTION,
		{"site_url": site},
		["name", "site_url", "enabled", "status", "public_key", "last_seen"],
		as_dict=True,
	)
	if not connection:
		raise Refused("no ERP Connection has this address")
	if not connection.enabled:
		raise Refused("the connection is switched off")

	body = request.get_data(cache=True)
	if len(body) > MAX_BODY:
		raise Refused("the body is too large")
	try:
		data = json.loads(body or b"{}")
	except ValueError:
		data = None
	if not isinstance(data, dict):
		raise Refused("the body is not a JSON object")

	if connecting:
		# no key is on file yet: the request proves that the caller holds the key it brings, and the
		# administrator, who types the code shown on the ERP, that this key is the ERP's
		public_key = data.get("public_key")
		if not wire.is_public_key(public_key):
			raise Refused("the request to connect brings no valid key")
		if connection.status == "Blocked":
			raise Refused("the connection is blocked")
		if connection.status == "Connected" and public_key != connection.public_key:
			raise Refused("already connected with another key: reset the connection first")
	else:
		if connection.status != "Connected":
			raise Refused(f"the connection is not approved ({connection.status})")
		public_key = connection.public_key

	if key != wire.key_id(public_key):
		raise Refused("signed with another key")
	if not wire.request_is_signed(
		public_key, request.path, settings.site_url, site, timestamp, nonce, body, signature
	):
		raise Refused("the signature does not match")
	if not first_use(site, nonce):
		raise Refused("the request was sent before")

	seen = connection.last_seen
	if not seen or (now_datetime() - get_datetime(seen)).total_seconds() > 60:
		frappe.db.set_value(CONNECTION, connection.name, "last_seen", now_datetime(), update_modified=False)
	return Request(connection, data, public_key, nonce)


def first_use(site: str, nonce: str) -> bool:
	key = frappe.cache.make_key(f"erp_sync:nonce:{site}:{nonce}")
	return bool(frappe.cache.set(key, 1, ex=2 * wire.WINDOW, nx=True))


def over_limit(what: str, per_minute: int) -> bool:
	return _count(f"limit:{what}:{int(time.time() // 60)}") > per_minute


def _count(what: str) -> int:
	key = frappe.cache.make_key(f"erp_sync:{what}")
	frappe.cache.set(key, 0, ex=120, nx=True)
	return frappe.cache.incr(key)


def write_down(call, site, reason):
	"""Keep the reason of a refusal. The site is what the caller says, so repeats are counted without it."""
	count = _count(f"refused:{call}:{reason[:80]}:{int(time.time() // 60)}")
	if count not in LOG_AT:
		return
	frappe.get_doc(
		{
			"doctype": REFUSAL,
			"site_url": site,
			"call": call,
			"reason": reason if count == 1 else f"{reason} ({count} times within a minute)",
			"ip_address": frappe.local.request_ip or "",
		}
	).insert(ignore_permissions=True)
