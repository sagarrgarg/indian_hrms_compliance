# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What goes to and comes from the ERPs, one row each (ERP Sync Message).

Out: a row is written together with the change that causes it. What is sent is worked out when the ERP
fetches it, and then kept. The rows of one record go in order: the second waits for the answer to the first.
In: every entry has its own id. An entry that was taken is answered the same way when it comes again, and
does nothing twice. What cannot be taken is answered with the reason in plain words.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, cint, cstr, now_datetime, strip_html

from indian_hrms_compliance.erp_sync import LINK, MESSAGE
from indian_hrms_compliance.erp_sync.connections import check_flow, link_for, link_of

# flow: the module with prepare(message, link), receive(action, data, link, key) and answered(message)
FLOWS = {
	"Salary": "indian_hrms_compliance.erp_sync.salary",
	"Attendance": "indian_hrms_compliance.erp_sync.attendance",
	"Expense Claim": "indian_hrms_compliance.erp_sync.claims",
}
# still on its way
OPEN = ("Waiting", "Sent", "On Hold")
# passes with the kind switched off too, or what was exchanged before would stay wrong on one side
ALWAYS = ("cancel", "removed", "rejected", "withdraw", "state")
BATCH = 20
# answers "try again" before a person has to look
TRIES = 10


class NeedsYes(frappe.ValidationError):
	"""Somebody has to look at the entry and may let it go."""


def _module(flow):
	if flow not in FLOWS:
		frappe.throw(_("This HRMS does not know entries of the kind {0}.").format(cstr(flow)[:40]))
	return frappe.get_module(FLOWS[flow])


# out ------------------------------------------------------------------------


def send(flow, action, company, doctype, name, payload=None):
	"""Put an entry in line for the ERP of the company. Part of the transaction of the caller. With a
	payload when the record will be gone by the time the ERP asks."""
	link = link_of(company)
	return frappe.get_doc(
		{
			"doctype": MESSAGE,
			"uid": frappe.generate_hash(length=32),
			"direction": "Out",
			"flow": flow,
			"action": action,
			"company": company,
			"connection": link.connection,
			"reference_doctype": doctype,
			"reference_name": name,
			"payload": payload and json.dumps(payload, indent=1, default=str),
			"status": "Waiting",
		}
	).insert(ignore_permissions=True)


def last_sent(flow, name, actions=None):
	"""The newest entry about a record on its way out or gone, those never needed left out."""
	filters = {"flow": flow, "direction": "Out", "reference_name": name, "status": ("!=", "Not Needed")}
	if actions:
		filters["action"] = ("in", actions)
	fields = ["name", "action", "status", "sent_on", "erp_document", "erp_status"]
	rows = frappe.get_all(MESSAGE, filters, fields, order_by="name desc", limit=1)
	return rows[0] if rows else None


def pull(request) -> dict:
	"""The next entries for this ERP, at most one for each record."""
	connection = request.connection.name
	links = {n: frappe.get_cached_doc(LINK, n) for n in frappe.get_all(LINK, {"connection": connection}, pluck="name")}
	for flow in FLOWS:
		queue_due = getattr(_module(flow), "queue_due", None)
		for link in links.values() if queue_due else ():
			queue_due(link)

	# what the ERP refused and could take now, because somebody there corrected the cause
	for uid in (request.data.get("again") or [])[:100]:
		name = frappe.db.get_value(
			MESSAGE, {"uid": cstr(uid), "connection": connection, "direction": "Out", "status": "Refused"}, "name"
		)
		if name:
			message = frappe.get_doc(MESSAGE, name, for_update=True)
			if not newer_than(message):
				start_again(message)

	entries, seen = [], set()
	rows = frappe.get_all(
		MESSAGE,
		{"direction": "Out", "status": ("in", OPEN), "company": ("in", list(links) or [""])},
		["name", "flow", "reference_name"],
		order_by="name asc",
	)
	for row in rows:
		if (row.flow, row.reference_name) in seen:
			continue
		seen.add((row.flow, row.reference_name))
		message = frappe.get_doc(MESSAGE, row.name, for_update=True)
		if message.status not in OPEN or not fill(message, links[message.company]):
			continue
		message.db_set({"status": "Sent", "sent_on": now_datetime(), "attempts": cint(message.attempts) + 1})
		entries.append(
			{
				"uid": message.uid,
				"flow": message.flow,
				"action": message.action,
				"company": links[message.company].erp_company,
				"data": json.loads(message.payload),
			}
		)
		if len(entries) == BATCH:
			break
	return {"entries": entries}


def fill(message, link) -> bool:
	"""Work out what is sent. False when the entry waits for somebody, with the reason on it."""
	if message.payload:
		return True
	frappe.db.savepoint("erp_sync_fill")
	try:
		if message.action not in ALWAYS:
			check_flow(link, message.flow)
		payload = _module(message.flow).prepare(message, link)
	except frappe.ValidationError as reason:
		frappe.db.rollback(save_point="erp_sync_fill")
		frappe.clear_messages()
		message.db_set(
			{
				"status": "On Hold",
				"message": plain(reason),
				"may_be_released": cint(isinstance(reason, NeedsYes)),
			}
		)
		return False
	except Exception:
		# one entry that cannot be worked out does not stop the others
		frappe.db.rollback(save_point="erp_sync_fill")
		frappe.log_error(title="ERP sync: an entry could not be prepared")
		message.db_set({"status": "On Hold", "message": _("An error in the HRMS. See the Error Log.")})
		return False
	if payload is None:
		message.db_set({"status": "Not Needed", "message": None})
		return False
	message.db_set(
		{"payload": json.dumps(payload, indent=1, default=str), "message": None, "may_be_released": 0}
	)
	return True


def report(request) -> dict:
	"""What the ERP did with the entries it fetched."""
	for row in request.data.get("results") or []:
		name = isinstance(row, dict) and frappe.db.get_value(
			MESSAGE,
			{"uid": cstr(row.get("uid")), "direction": "Out", "connection": request.connection.name},
			"name",
		)
		if not name:
			continue
		message = frappe.get_doc(MESSAGE, name, for_update=True)
		if message.status != "Sent":
			continue
		status, said = row.get("status"), cstr(row.get("message"))[:1000]
		if status == "Done":
			message.db_set(
				{
					"status": "Done",
					"message": said or None,
					"answered_on": now_datetime(),
					"erp_document": cstr(row.get("document"))[:140] or None,
					"erp_status": cstr(row.get("document_status"))[:140] or None,
					"erp_total": cstr(row.get("total"))[:40] or None,
					"erp_net": cstr(row.get("net"))[:40] or None,
				}
			)
			_module(message.flow).answered(message)
			settle_older(message)
		elif status == "Refused":
			message.db_set({"status": "Refused", "message": said, "answered_on": now_datetime()})
		else:
			gone = cint(message.attempts) >= TRIES
			message.db_set({"status": "Failed" if gone else "Waiting", "message": said})
	return {"ok": True}


# in -------------------------------------------------------------------------


def push(request) -> dict:
	"""Take the entries one by one. What fails for a moment is left to the next run, and what follows it
	about the same record waits with it."""
	results, waiting = [], set()
	for entry in (request.data.get("entries") or [])[:100]:
		if not isinstance(entry, dict) or not isinstance(entry.get("uid"), str) or not entry["uid"]:
			raise_bad_request()
		about = (entry.get("flow"), entry.get("key"))
		if about in waiting:
			result = {"status": "Error", "message": _("An earlier entry about the same record comes first.")}
		else:
			result = take(request.connection.name, entry)
		if result["status"] == "Error":
			waiting.add(about)
		results.append({"uid": entry["uid"], **result})
	return {"results": results}


def raise_bad_request():
	from indian_hrms_compliance.erp_sync.gate import Refused

	raise Refused("an entry without an id")


def take(connection: str, entry: dict) -> dict:
	uid, flow, key = entry["uid"][:64], entry.get("flow"), cstr(entry.get("key"))[:140]
	before = frappe.db.get_value(MESSAGE, {"uid": uid}, ["name", "connection", "direction"], as_dict=True)
	if before and (before.connection != connection or before.direction != "In"):
		return {"status": "Refused", "message": _("The id of this entry is taken.")}
	message = frappe.get_doc(MESSAGE, before.name, for_update=True) if before else frappe.new_doc(MESSAGE)
	if before and message.status == "Done":
		return _answer(message)

	link, result = None, {}
	frappe.db.savepoint("erp_sync_take")
	try:
		module = _module(flow)
		link = link_for(connection, entry.get("company"))
		if entry.get("action") not in ALWAYS:
			check_flow(link, flow)
		data = entry.get("data")
		if not isinstance(data, dict):
			frappe.throw(_("The entry is empty."))
		result = module.receive(cstr(entry.get("action")), data, link, key) or {}
		status = "Done"
	except (frappe.ValidationError, frappe.PermissionError) as reason:
		if isinstance(reason, frappe.QueryTimeoutError | frappe.QueryDeadlockError):
			raise
		frappe.db.rollback(save_point="erp_sync_take")
		status, result = "Refused", {"message": plain(reason) or _("The HRMS refused it without a reason.")}
	except (frappe.QueryTimeoutError, frappe.QueryDeadlockError):
		raise
	except Exception:
		frappe.db.rollback(save_point="erp_sync_take")
		frappe.log_error(title="ERP sync: an entry could not be taken")
		return {"status": "Error", "message": _("An error in the HRMS. It is tried again.")}
	finally:
		frappe.clear_messages()

	message.update(
		{
			"uid": uid,
			"direction": "In",
			"flow": flow if flow in FLOWS else None,
			"action": cstr(entry.get("action"))[:40],
			"connection": connection,
			"company": link and link.company,
			"record_key": key,
			"payload": json.dumps(without_files(entry.get("data")), indent=1, default=str),
			"status": status,
			"message": result.get("message"),
			"reference_doctype": result.get("doctype"),
			"reference_name": result.get("document"),
			"attempts": cint(message.attempts) + 1,
			"answered_on": now_datetime(),
		}
	)
	message.flags.ignore_links = True
	message.save(ignore_permissions=True)
	return _answer(message)


def _answer(message) -> dict:
	return {
		"status": message.status,
		"message": message.message or "",
		"document": message.reference_name or "",
	}


def without_files(data):
	return {k: v for k, v in data.items() if k != "content"} if isinstance(data, dict) else {}


def plain(reason) -> str:
	return strip_html(cstr(reason).replace("<br>", " ")).strip()[:1000]


# a person looks -------------------------------------------------------------


def retry(message):
	"""Send it again, worked out afresh. Not when something newer about the record is on its way."""
	if message.direction != "Out" or message.status not in ("Refused", "Failed"):
		frappe.throw(_("Only an entry the ERP refused can be sent again. The ERP sends its own again."))
	if newer_than(message):
		frappe.throw(_("There is a newer entry about {0}.").format(message.reference_name))
	start_again(message)


def newer_than(message) -> bool:
	about = {"direction": "Out", "flow": message.flow, "reference_name": message.reference_name}
	return bool(
		frappe.get_all(
			MESSAGE, {**about, "name": (">", message.name), "status": ("!=", "Not Needed")}, limit=1, pluck="name"
		)
	)


def settle_older(message):
	"""This entry went through, so nobody has to look at a refused one before it any more."""
	about = {"direction": "Out", "flow": message.flow, "reference_name": message.reference_name}
	older = {**about, "name": ("<", message.name), "status": ("in", ("Refused", "Failed"))}
	frappe.db.set_value(MESSAGE, older, "status", "Not Needed")


def start_again(message):
	kept = message.payload if message.action in ("cancel", "removed") else None
	message.db_set({"status": "Waiting", "message": None, "payload": kept, "attempts": 0})


def clear_old():
	"""Daily: punches that were taken are Employee Checkins; their rows here go after half a year."""
	if frappe.db.table_exists(MESSAGE):
		frappe.db.delete(
			MESSAGE,
			{"flow": "Attendance", "status": "Done", "creation": ("<", add_days(now_datetime(), -180))},
		)
