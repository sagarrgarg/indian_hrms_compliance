# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What a browser can ask for by name: an ordinary login gets nobody else's pay, days or
details, and starts nothing on somebody else's salary."""

import frappe

from indian_hrms_compliance.hr import employee_access
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD, MANAGER, HiringFixtures

STAFF = "private.staff@example.com"


class TestPayIsPrivate(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(STAFF, ["Employee"])
		cls.staff = cls.employee("ZZ Private Staff", cls.dept, cls.op, cls.manager, STAFF)
		frappe.get_doc("User", MANAGER).add_roles("Employee")
		frappe.db.delete("User Permission", {"user": ("in", (STAFF, MANAGER))})

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("pay_is_private")
		frappe.local.request_cache.clear()

	def tearDown(self):
		super().tearDown()
		frappe.db.rollback(save_point="pay_is_private")
		frappe.local.request_cache.clear()

	def as_staff(self):
		frappe.set_user(STAFF)
		frappe.local.request_cache.clear()

	def refused(self, path, *args, **kwargs):
		with self.subTest(path):
			self.assertRaises(frappe.PermissionError, frappe.get_attr(f"indian_hrms_compliance.{path}"), *args, **kwargs)

	def test_the_salary_register_is_for_whoever_may_run_the_report(self):
		filters = {"company": self.company, "from_date": "2026-04-01", "to_date": "2026-04-30"}
		self.as_staff()
		for name in (
			"get_wages_register_html",
			"download_wages_register_xlsx",
			"get_payroll_summary_html",
			"download_payroll_summary_xlsx",
		):
			self.refused(f"payroll.report.salary_register.salary_register.{name}", filters)
		frappe.set_user(HR_HEAD)
		from indian_hrms_compliance.payroll.report.salary_register.salary_register import _check_may_see_pay

		_check_may_see_pay()

	def test_other_functions_that_show_or_change_pay(self):
		structure = frappe.db.get_value("Salary Structure", {"docstatus": 1}, "name") or "None"
		self.as_staff()
		module = "payroll.doctype.salary_structure"
		self.refused(f"{module}.salary_structure.make_salary_slip", structure, employee=self.sub)
		self.refused("payroll.doctype.salary_slip.salary_slip.enqueue_email_salary_slips", ["x"])
		self.refused(
			"hr.doctype.full_and_final_statement.full_and_final_statement.get_account_and_amount",
			"Salary Slip",
			"x",
			self.company,
		)
		self.refused(
			"overrides.employee_payment_entry.get_payment_reference_details", "Expense Claim", "x", "INR"
		)
		self.refused("hr.doctype.form_16.form_16.bulk_generate_form_16", self.company, "2026-2027")
		self.refused("hr.doctype.exit_interview.exit_interview.send_exit_questionnaire", "[]")
		self.refused("overrides.employee_master.get_employee_readiness", self.outsider)
		if structure != "None":
			self.refused(f"{module}.salary_structure.get_ctc_preview", structure)
			self.refused(
				"payroll.doctype.salary_structure_assignment.salary_structure_assignment.preview_salary", structure
			)

	def test_a_browser_cannot_ask_to_skip_the_permissions(self):
		import inspect

		from indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure import make_salary_slip

		self.assertNotIn("ignore_permissions", inspect.signature(make_salary_slip).parameters)

	def test_the_advances_of_somebody_else(self):
		self.as_staff()
		self.refused("hr.doctype.expense_claim.expense_claim.get_advances", self.outsider)
		frappe.get_attr("indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.get_advances")(self.staff)

	def test_the_roster_shows_the_people_one_may_see(self):
		from unittest.mock import patch

		from indian_hrms_compliance.api import roster

		rows = {self.staff: [{"leave": "A"}], self.outsider: [{"leave": "B"}]}
		with (
			patch.object(roster, "get_leaves", return_value=rows),
			patch.object(roster, "get_shifts", return_value={}),
			patch.object(roster, "get_holidays", return_value={}),
		):
			self.as_staff()
			self.assertEqual(set(roster.get_events("2026-04-01", "2026-04-30", {}, {})), {self.staff})
			frappe.set_user(HR_HEAD)
			frappe.local.request_cache.clear()
			self.assertEqual(len(roster.get_events("2026-04-01", "2026-04-30", {}, {})), 2)

	def test_a_report_shows_the_team_only(self):
		from indian_hrms_compliance.hr.report.employee_birthday import employee_birthday

		filters = frappe._dict(month="May", company=self.company)
		self.as_staff()
		self.assertEqual({r[0] if not isinstance(r, dict) else r.name for r in employee_birthday.execute(filters)[1]} - {self.staff}, set())
		frappe.set_user(HR_HEAD)
		frappe.local.request_cache.clear()
		self.assertGreater(len(employee_birthday.execute(filters)[1]), 1)

	def test_a_limited_report_has_no_chart_over_everybody(self):
		@employee_access.own_team_only
		def execute(filters=None):
			columns = [{"fieldtype": "Link", "options": "Employee", "fieldname": "employee"}]
			return columns, [[self.staff, 1], [self.outsider, 2]], None, {"chart": 1}

		self.as_staff()
		self.assertEqual(execute()[1:], ([[self.staff, 1]],))
		frappe.set_user(HR_HEAD)
		frappe.local.request_cache.clear()
		self.assertEqual(len(execute()), 4)

	def test_a_report_of_the_own_rows_only_keeps_its_chart(self):
		def report(rows, columns=None):
			columns = columns or [{"fieldtype": "Link", "options": "Employee", "fieldname": "employee"}]
			return employee_access.own_team_only(lambda filters=None: (columns, rows, None, {"chart": 1}))()

		self.as_staff()
		self.assertEqual(report([[self.staff, 1], [self.staff, 2]])[3], {"chart": 1})
		self.assertEqual(report([])[3], {"chart": 1})
		# a row that does not say whose it is, and a report that has no column for it
		self.assertEqual(report([[self.staff, 1], [None, 2]])[1:], ([[self.staff, 1]],))
		no_column = [{"fieldtype": "Data", "fieldname": "name"}]
		self.assertEqual(report([["ZZ", 1]], no_column)[1:], ([],))

	def test_every_report_the_employee_role_runs_is_limited(self):
		"""A new report for employees has to say whose rows it shows."""
		from frappe.modules import scrub

		for report in frappe.get_all(
			"Has Role",
			filters={"parenttype": "Report", "role": ("in", ("Employee", "Employee Self Service"))},
			pluck="parent",
			distinct=True,
		):
			row = frappe.db.get_value("Report", report, ["module", "report_type", "is_standard"], as_dict=True)
			if row.module not in ("HR", "Payroll") or row.report_type != "Script Report":
				continue
			with self.subTest(report):
				name = scrub(report)
				module = frappe.get_module(
					f"indian_hrms_compliance.{scrub(row.module)}.report.{name}.{name}"
				)
				self.assertTrue(hasattr(module.execute, "__wrapped__"))

	def test_a_posh_notice_does_not_say_who_filed(self):
		from indian_hrms_compliance.hr.doctype.posh_complaint.posh_complaint import _tell

		self.as_staff()
		_tell(MANAGER, "ZZ posh notice", "POSH Complaint", None)
		frappe.set_user("Administrator")
		row = frappe.get_all("PWA Notification", {"message": "ZZ posh notice"}, ["from_user", "owner"])[0]
		self.assertEqual((row.from_user, row.owner), ("Administrator", "Administrator"))
