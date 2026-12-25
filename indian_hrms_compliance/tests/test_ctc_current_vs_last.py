# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The report that puts today's CTC next to the one before."""

import frappe

from indian_hrms_compliance.payroll.report.ctc_current_vs_last.ctc_current_vs_last import execute
from indian_hrms_compliance.tests.pay_fixture import active_structure
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD, HiringFixtures


class TestCTCCurrentVsLast(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.structure = active_structure(cls.company)
		cls.raised = cls.employee("ZZ CTC Raised", cls.dept, cls.op)
		cls.steady = cls.employee("ZZ CTC Steady", cls.other_dept, cls.op)
		cls.unpaid = cls.employee("ZZ CTC Unpaid", cls.dept, cls.op)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("ctc_vs_last")
		for employee, from_date, ctc in (
			(self.raised, "2024-04-01", 200000),
			(self.raised, "2025-04-01", 240000),
			(self.raised, "2026-04-01", 300000),
			(self.raised, "2026-08-01", 300000.5),  # another tax slab, the same pay
			(self.raised, "2031-04-01", 400000),  # not yet
			(self.steady, "2025-04-01", 180000),
			(self.steady, "2026-04-01", 180000),
		):
			self.assignment(employee, from_date, ctc)

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="ctc_vs_last")

	def assignment(self, employee, from_date, ctc, docstatus=1):
		doc = frappe.get_doc(
			{
				"doctype": "Salary Structure Assignment",
				"employee": employee,
				"company": self.company,
				"salary_structure": self.structure,
				"from_date": from_date,
				"currency": "INR",
				"base": 1000,
				"ctc": ctc,
				"docstatus": docstatus,
			}
		)
		doc.name = frappe.generate_hash(length=12)
		doc.flags.name_set = True
		doc.db_insert()
		return doc.name

	def rows(self, **filters):
		data = execute({"company": self.company, "as_on": "2026-12-26", **filters})[1]
		return {row["employee"]: frappe._dict(row) for row in data}

	def test_today_is_compared_with_the_pay_before_the_last_change(self):
		row = self.rows()[self.raised]
		self.assertEqual((row.last_ctc, row.current_ctc), (240000, 300000.5))
		self.assertEqual((str(row.last_from), str(row.changed_on)), ("2025-04-01", "2026-04-01"))
		self.assertEqual((row.change, row.change_percent), (60000.5, 25))

	def test_on_an_earlier_day_it_is_the_pay_of_that_day(self):
		row = self.rows(as_on="2025-12-31")[self.raised]
		self.assertEqual((row.last_ctc, row.current_ctc), (200000, 240000))

	def test_who_never_had_a_change_shows_none(self):
		rows = self.rows()
		self.assertEqual(rows[self.steady].current_ctc, 180000)
		self.assertIsNone(rows[self.steady].last_ctc)
		self.assertIsNone(rows[self.steady].change_percent)
		self.assertNotIn(self.unpaid, rows)
		changed = self.rows(only_changed=1)
		self.assertIn(self.raised, changed)
		self.assertNotIn(self.steady, changed)

	def test_a_ctc_that_was_never_worked_out_is_passed_over(self):
		self.assignment(self.raised, "2025-10-01", 0)
		self.assertEqual(self.rows()[self.raised].last_ctc, 240000)

	def test_drafts_leavers_and_other_departments_are_left_out(self):
		self.assignment(self.steady, "2026-10-01", 999999, docstatus=0)
		self.assertEqual(self.rows()[self.steady].current_ctc, 180000)
		self.assertNotIn(self.steady, self.rows(department=self.dept))
		self.assertIn(self.raised, self.rows(department=self.dept))
		frappe.db.set_value("Employee", self.raised, "status", "Left")
		self.assertNotIn(self.raised, self.rows())

	def test_hr_of_one_person_sees_that_persons_pay_only(self):
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Employee", "for_value": self.steady}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		self.assertEqual(list(self.rows()), [self.steady])
