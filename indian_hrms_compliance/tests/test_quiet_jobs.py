# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Jobs and reports that did a thing once per row: a message, a query, a lock on a table."""

from datetime import date
from unittest.mock import patch

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance import setup
from indian_hrms_compliance.api import cockpit
from indian_hrms_compliance.hr import work
from indian_hrms_compliance.hr.doctype.employee_attendance_tool.employee_attendance_tool import (
	mark_employee_attendance,
)
from indian_hrms_compliance.hr.doctype.hrms_task import hrms_task
from indian_hrms_compliance.overrides import labour_code_applicability
from indian_hrms_compliance.payroll.report.salary_register.salary_register import _paid_leave_days
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD
from indian_hrms_compliance.tests.test_work import ANNA, WorkFixtures


class TestQuietJobs(WorkFixtures):
	def messages(self, user=ANNA):
		return frappe.get_all(
			"PWA Notification",
			filters={"to_user": user, "from_user": ("is", "set")},
			fields=["message", "reference_document_name"],
			order_by="creation",
		)

	def three_jobs(self):
		self.sheet(self.anna, {self.gst: 100})
		return [self.job(task_name=f"ZZ Job {n}", frequency="Daily") for n in (1, 2, 3)]

	# ------------------------------------------------------------------ messages
	def test_new_tasks_are_told_in_one_message(self):
		self.three_jobs()
		frappe.db.delete("PWA Notification", {"to_user": ANNA})
		self.night("2025-06-02")
		told = self.messages()
		self.assertEqual(len(told), 1)
		for n in (1, 2, 3):
			self.assertIn(f"ZZ Job {n}", told[0].message)

	def test_overdue_tasks_are_told_in_one_message(self):
		self.three_jobs()
		self.night(add_days(today(), -3))
		frappe.db.delete("PWA Notification", {"to_user": ANNA})
		hrms_task.send_overdue_task_reminders()
		late = [row for row in self.messages() if "overdue" in row.message.lower()]
		self.assertEqual(len(late), 1)
		self.assertIn("ZZ Job 1", late[0].message)

	def test_one_task_opens_from_its_message(self):
		self.sheet(self.anna, {self.gst: 100})
		job = self.job()
		frappe.db.delete("PWA Notification", {"to_user": ANNA})
		self.night("2025-06-02")
		(told,) = self.messages()
		self.assertEqual(frappe.db.get_value("Goal", told.reference_document_name, "task_template"), job.name)

	def test_labour_code_gaps_are_one_message_a_person(self):
		other = self.other_company()
		frappe.db.delete("PWA Notification", {"to_user": HR_HEAD})
		with (
			patch.object(labour_code_applicability, "_worker_count", return_value=5),
			patch.object(labour_code_applicability, "hr_managers", return_value=[HR_HEAD]),
		):
			labour_code_applicability.monthly_labour_code_compliance_check()
		(told,) = self.messages(HR_HEAD)
		for company in (self.company, other):
			self.assertIn(frappe.utils.escape_html(company), told.message)

	# ----------------------------------------------------------- once, not per row
	def test_a_task_is_placed_in_no_tree(self):
		self.sheet(self.anna, {self.gst: 100})
		job = self.job()
		with patch("frappe.utils.nestedset.update_nsm") as placed:
			self.night("2025-06-02")
		self.assertFalse(placed.called)
		(goal,) = frappe.get_all("Goal", {"task_template": job.name}, pluck="name")
		frappe.delete_doc("Goal", goal, force=True, ignore_permissions=True)

	def test_work_somebody_does_is_not_shown_as_nobodys(self):
		self.sheet(self.anna, {self.gst: 100})
		held, loose = self.job(), self.job(self.tds, task_name="ZZ Loose")
		shown = str(cockpit._build_coverage(frappe._dict(company=self.company, employees=[self.anna])))
		self.assertNotIn(held.name, shown)
		self.assertIn(loose.name, shown)

	def test_since_when_each_holds_the_work(self):
		with patch.object(work, "first_open_day", return_value=date(2025, 1, 1)):
			self.sheet(self.anna, {self.gst: 100}, "2025-01-01")
			self.sheet(self.anna, {self.gst: 50, self.tds: 50}, "2025-02-01")
			self.sheet(self.bina, {self.gst: 100}, "2025-01-01")
			self.sheet(self.bina, {self.tds: 100}, "2025-02-01")
			self.sheet(self.bina, {self.gst: 100}, "2025-03-01")
		since = work._since({self.anna: "2025-02-01", self.bina: "2025-03-01"}, self.gst)
		self.assertEqual(
			{employee: str(day) for employee, day in since.items()},
			{self.anna: "2025-01-01", self.bina: "2025-03-01"},
		)

	def test_paid_leave_of_every_slip(self):
		def leave(employee, from_date, to_date, days):
			doc = frappe.new_doc("Leave Application")
			doc.update(
				{
					"employee": employee,
					"leave_type": "ZZ Quiet Leave",
					"from_date": from_date,
					"to_date": to_date,
					"total_leave_days": days,
					"status": "Approved",
					"docstatus": 1,
				}
			)
			doc.name = "ZZ-QJ-" + frappe.generate_hash(length=8)
			doc.db_insert()

		def slip(name, employee, start, end):
			return frappe._dict(name=name, employee=employee, start_date=start, end_date=end)

		leave(self.anna, "2025-06-29", "2025-07-02", 4)
		leave(self.anna, "2025-06-02", "2025-06-02", 0.5)
		leave(self.bina, "2025-06-10", "2025-06-11", 2)
		slips = [
			slip("A6", self.anna, "2025-06-01", "2025-06-30"),
			slip("A7", self.anna, "2025-07-01", "2025-07-31"),
			slip("B6", self.bina, "2025-06-01", "2025-06-30"),
			slip("C6", self.carl, "2025-06-01", "2025-06-30"),
		]
		self.assertEqual(_paid_leave_days(slips, set()), {"A6": 2.5, "A7": 2, "B6": 2, "C6": 0})
		self.assertEqual(set(_paid_leave_days(slips, {"ZZ Quiet Leave"}).values()), {0})
		self.assertEqual(_paid_leave_days([], set()), {})

	def test_every_index_is_there(self):
		setup.add_indexes()
		for doctype, indexes in setup.INDEXES.items():
			there = {}
			for row in frappe.db.sql(f"SHOW INDEX FROM `tab{doctype}`", as_dict=True):
				there.setdefault(row.Key_name, []).append((row.Seq_in_index, row.Column_name))
			columns = [[name for _seq, name in sorted(parts)] for parts in there.values()]
			for fields in indexes:
				self.assertIn(fields, [c[: len(fields)] for c in columns], doctype)

	# -------------------------------------------------------------- attendance tool
	def test_a_leave_marked_by_hand_keeps_its_type(self):
		frappe.get_doc({"doctype": "Leave Type", "leave_type_name": "ZZ Quiet Leave"}).insert()
		mark_employee_attendance([self.anna], "On Leave", "2025-06-03", "ZZ Quiet Leave")
		self.assertEqual(
			frappe.db.get_value(
				"Attendance", {"employee": self.anna, "attendance_date": "2025-06-03"}, "leave_type"
			),
			"ZZ Quiet Leave",
		)
