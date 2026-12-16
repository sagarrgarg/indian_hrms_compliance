# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The audit row of a Salary Structure check must never cost the user their answer.

When a save is rolled back (a HARD issue was thrown), the row is written again from
a background job. That is asked for after the rollback, where an exception would
replace the message the user is waiting for.
"""

import unittest
from unittest.mock import patch

import frappe

from indian_hrms_compliance.hr.doctype.salary_structure_validation_log import (
	salary_structure_validation_log as log,
)

PAYLOAD = {"doctype": "Salary Structure Validation Log", "salary_structure": "X", "issue_code": "Y"}


class TestQueueingTheAuditRow(unittest.TestCase):
	def test_it_is_queued_as_before(self):
		with patch.object(frappe, "enqueue") as enqueue:
			log._requeue_log(PAYLOAD)
		self.assertEqual(enqueue.call_args.kwargs["payload"], PAYLOAD)
		self.assertEqual(enqueue.call_args.kwargs["queue"], "short")

	def test_a_queue_that_takes_no_more_jobs_does_not_raise(self):
		with (
			patch.object(frappe, "enqueue", side_effect=frappe.ValidationError("Too many queued jobs")),
			patch.object(frappe, "log_error") as logged,
		):
			log._requeue_log(PAYLOAD)
		logged.assert_called_once()
		# after a rollback nothing commits: the Error Log row is put aside, not inserted
		self.assertTrue(logged.call_args.kwargs["defer_insert"])

	def test_nor_does_a_log_that_cannot_be_written(self):
		with (
			patch.object(frappe, "enqueue", side_effect=frappe.ValidationError("Too many queued jobs")),
			patch.object(frappe, "log_error", side_effect=Exception("no database")),
		):
			log._requeue_log(PAYLOAD)
