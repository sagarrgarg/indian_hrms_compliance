# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Salary Structure Validation Log — Phase 6A.

Append-only audit trail of every issue raised by the validator on a
Salary Structure save. Records are intentionally write-once: HR Users
can create (via the validator) and read, but only HR Manager can
delete (for cleanup of historical noise).

Each row = one issue (not one validation run). A single save can
generate multiple log rows (one per check that fired).
"""

from functools import partial

import frappe
from frappe.model.document import Document

from indian_hrms_compliance import compat


class SalaryStructureValidationLog(Document):
	pass


def record_issue(salary_structure, severity, code, message):
	"""Insert a log row. Used by the validator. Never raises — log
	failures must not block the user's actual save.

	IMPORTANT: log rows must survive even when the calling save throws
	(e.g. HARD wage_code validation fails → frappe.throw rolls back the
	transaction). We use db.commit() after the insert so the audit trail
	persists regardless of what happens to the parent save."""
	try:
		payload = {
			"doctype": "Salary Structure Validation Log",
			"salary_structure": salary_structure,
			"severity": severity,
			"issue_code": code,
			"message": message,
			"triggered_by": frappe.session.user,
		}
		doc = _new_log(payload)
		doc.insert(ignore_permissions=True)
		if compat.commit_is_ignored():
			# v16 ignores commit() inside doc_events. If the save then rolls back, write the row
			# again from a background job; on success it commits with the request.
			frappe.db.after_rollback.add(partial(_requeue_log, payload))
		else:
			# Persist immediately so a subsequent HARD throw doesn't roll
			# the audit row back along with the user's save.
			frappe.db.commit()
		return doc.name
	except Exception:
		frappe.log_error(
			title=f"Salary Structure Validation Log insert failed for {salary_structure}",
			message=frappe.get_traceback(),
		)
		return None


def _requeue_log(payload):
	"""Runs after the rollback of a save that threw. Nothing may raise here: a queue
	that takes no more jobs costs this audit row, not the message the user is
	waiting for."""
	try:
		frappe.enqueue(
			"indian_hrms_compliance.hr.doctype.salary_structure_validation_log.salary_structure_validation_log.insert_log",
			queue="short",
			payload=payload,
		)
	except Exception:
		try:
			# deferred: a row inserted here, after the rollback, sits in a transaction
			# nothing commits any more
			frappe.log_error(
				title="Salary Structure Validation Log could not be queued",
				message=frappe.get_traceback(),
				defer_insert=True,
			)
		except Exception:
			pass


def _new_log(payload):
	doc = frappe.get_doc(payload)
	# the structure being validated may not be in the database: a new one is not inserted
	# yet, and a save that throws is rolled back. The audit row must still be written.
	doc.flags.ignore_links = True
	return doc


def insert_log(payload):
	_new_log(payload).insert(ignore_permissions=True)
