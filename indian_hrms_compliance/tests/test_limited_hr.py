# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""HR whom User Permissions keep to one company, or to some of its employees, gets nobody else
from the prints, the reports of sums and the screens of a whole company."""

from unittest.mock import patch

import frappe
from frappe.utils import today

from indian_hrms_compliance import api
from indian_hrms_compliance.api import cockpit, command_centre, org_graph, payroll_desk
from indian_hrms_compliance.hr import approvers, employee_access, onboarding_hub, task_moves
from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import team_query
from indian_hrms_compliance.hr.page.organizational_chart import organizational_chart
from indian_hrms_compliance.hr.report.project_profitability import project_profitability
from indian_hrms_compliance.overrides import org_tree
from indian_hrms_compliance.overrides.employee_master import get_employee_readiness_summary
from indian_hrms_compliance.payroll.report.salary_payments_based_on_payment_mode import (
	salary_payments_based_on_payment_mode as payment_mode,
)
from indian_hrms_compliance.payroll.report.salary_register import salary_register
from indian_hrms_compliance.payroll.report.statutory_annual_reconciliation import (
	statutory_annual_reconciliation,
)
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD
from indian_hrms_compliance.tests.test_work import WorkFixtures

MONTH = {"from_date": "2026-10-01", "to_date": "2026-10-31"}


class TestLimitedHR(WorkFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.delete("User Permission", {"user": HR_HEAD})
		self.forget()
		self.addCleanup(self.forget)

	def limited(self, allow, *values):
		frappe.set_user("Administrator")
		frappe.db.delete("User Permission", {"user": HR_HEAD})
		for value in values:
			frappe.get_doc(
				{"doctype": "User Permission", "user": HR_HEAD, "allow": allow, "for_value": value}
			).insert(ignore_permissions=True)
		self.forget()
		frappe.set_user(HR_HEAD)

	def forget(self):
		frappe.clear_cache(user=HR_HEAD)
		frappe.local.request_cache.clear()

	def pay(self, **more):
		"""A slip of 100 for Anna and one of 1000 for Bina."""
		for employee, amount in ((self.anna, 100), (self.bina, 1000)):
			slip = frappe.new_doc("Salary Slip")
			slip.update({"employee": employee, "employee_name": employee, "company": self.company})
			slip.update({"start_date": "2026-10-01", "end_date": "2026-10-31", "mode_of_payment": "Cash"})
			slip.update({"status": "Submitted", "docstatus": 1, "gross_pay": amount, "net_pay": amount})
			slip.update({"base_gross_pay": amount, "base_net_pay": amount, **more})
			slip.name = f"ZZLIMIT-{employee}"
			slip.db_insert()

	def prints(self, company):
		"""The employees each print of the register was made for."""
		found = []
		made = salary_register.get_salary_slips

		def noted(*args):
			slips = made(*args)
			found.append({s.employee for s in slips})
			return slips

		with patch.object(salary_register, "get_salary_slips", noted):
			for name in (
				"get_wages_register_html",
				"get_payroll_summary_html",
				"download_wages_register_xlsx",
				"download_payroll_summary_xlsx",
			):
				getattr(salary_register, name)({"company": company, **MONTH})
		self.assertEqual(len(found), 4)
		return found

	# --------------------------------------------------------------------- pay
	def test_the_register_is_printed_for_the_own_company(self):
		self.pay()
		self.limited("Company", self.other_company())
		for name in (
			"get_wages_register_html",
			"get_payroll_summary_html",
			"download_wages_register_xlsx",
			"download_payroll_summary_xlsx",
		):
			with self.subTest(name):
				with self.assertRaisesRegex(frappe.PermissionError, "do not have access to company"):
					getattr(salary_register, name)({"company": self.company, **MONTH})
		self.limited("Company", self.company)
		self.assertEqual(self.prints(self.company), [{self.anna, self.bina}] * 4)
		self.assertEqual(self.prints(None), [{self.anna, self.bina}] * 4)

	def test_the_register_is_printed_for_the_employees_one_may_see(self):
		self.pay()
		self.limited("Employee", self.anna)
		self.assertEqual(self.prints(self.company), [{self.anna}] * 4)

	def test_sums_by_payment_mode(self):
		self.pay()
		frappe.set_user(HR_HEAD)
		filters = frappe._dict(company=self.company, month="10", year="2026", **MONTH)

		def paid():
			return [row for row in payment_mode.execute(filters)[1] if row and row.get("total")]

		everybody = paid()
		self.limited("Employee", self.anna)
		mine = paid()
		self.assertEqual({row["total"] for row in mine}, {100})
		self.assertIn(1100, {row["total"] for row in everybody})

	def test_what_is_of_the_whole_company_only(self):
		self.limited("Employee", self.anna)
		for run in (
			lambda: statutory_annual_reconciliation.execute({"company": self.company, **MONTH}),
			lambda: payroll_desk.run_payroll(self.company, "2026-10-01", "2026-10-31"),
		):
			self.assertRaisesRegex(frappe.PermissionError, "for the whole company", run)

	# ------------------------------------------------------------------ screens
	def test_the_lists_of_people(self):
		def shown():
			roll = api.get_org_attendance_today(company=self.company)
			return {
				"roll-call": {
					p["employee"] for k in ("in_now", "out", "on_leave", "not_yet_in") for p in roll[k]
				},
				"grants": {e.name for e in api.get_grant_form_options()["employees"]},
				"chart": set(organizational_chart.get_chart_attendance(self.company)["people"]),
				"cockpit": set(cockpit._company_employees(self.company)),
				"graph": {n["id"] for n in org_graph.get_org_graph(self.company)["nodes"]} & everybody,
			}

		everybody = {self.anna, self.bina, self.carl}
		frappe.db.set_value("Employee", self.carl, "user_id", HR_HEAD)
		frappe.set_user(HR_HEAD)
		for screen, people in shown().items():
			self.assertGreaterEqual(people, everybody, screen)
		self.limited("Employee", self.anna)
		for screen, people in shown().items():
			self.assertEqual(people, {self.anna}, screen)
		self.assertEqual(cockpit._company_employees(None), [self.anna])
		self.assertEqual(get_employee_readiness_summary(self.company)["total"], 1)

	def test_who_can_be_named_in_a_requisition(self):
		def named(company):
			rows = team_query("Employee", "ZZ", "name", 0, 500, {"company": company} if company else {})
			return {row[0] for row in rows} & {self.anna, self.bina}

		frappe.set_user(HR_HEAD)
		self.assertEqual((named(self.company), named(None)), ({self.anna, self.bina},) * 2)
		self.limited("Company", self.other_company())
		self.assertEqual((named(self.company), named(None)), (set(), set()))

	def test_an_onboarding_task_of_another_company(self):
		hub = frappe.new_doc("Employee Onboarding")
		hub.update({"company": self.company, "employee_name": "ZZ", "boarding_status": "In Process"})
		hub.name = "ZZLIMIT-HUB"
		hub.db_insert()
		task = frappe.get_doc({"doctype": "Task", "subject": "ZZ"}).insert(ignore_permissions=True).name
		row = frappe._dict(parent=hub.name, activity_name="ZZ")
		with patch.object(onboarding_hub, "_rows_of", return_value={task: row}):
			self.limited("Company", self.company)
			self.assertEqual(onboarding_hub._row_for_action(task), row)
			self.limited("Company", self.other_company())
			with self.assertRaisesRegex(frappe.PermissionError, "do not look after"):
				onboarding_hub._row_for_action(task)

	def test_the_command_centre(self):
		self.pay()

		def figures():
			payload = command_centre.get_command_centre(company=self.company, month="2026-10-01", refresh=1)
			self.assertFalse(payload["failed"])
			tiles = [t for s in payload["sections"] for t in s["tiles"]]
			active = next(t["count"] for t in tiles if t["label"] == "Active employees")
			return active, {t["value"] for t in tiles if t["fmt"] == "currency"}

		frappe.set_user(HR_HEAD)
		active, sums = figures()
		self.assertGreater(active, 2)
		self.assertIn(1100, sums)
		self.limited("Employee", self.anna)
		active, sums = figures()
		self.assertEqual(active, 1)
		self.assertIn(100, sums)
		self.assertNotIn(1100, sums)

	def test_the_command_centre_kept_for_one_is_not_shown_to_another(self):
		frappe.set_user(HR_HEAD)
		everybody = command_centre.get_command_centre(company=self.company)
		self.limited("Employee", self.anna)
		self.assertNotEqual(
			everybody["sections"], command_centre.get_command_centre(company=self.company)["sections"]
		)

	def test_the_departments(self):
		frappe.db.set_value("Employee", self.manager, "user_id", None)
		frappe.db.set_value("Employee", self.carl, "user_id", HR_HEAD)

		def members():
			departments = org_tree.get_my_department()["departments"]
			return {m["name"] for d in departments for m in d["members"]}

		frappe.set_user(HR_HEAD)
		self.assertGreaterEqual(members(), {self.anna, self.bina})
		self.limited("Employee", self.anna)
		self.assertEqual(members(), {self.anna})
		with self.assertRaisesRegex(frappe.PermissionError, "do not look after"):
			org_tree.set_reports_to(self.bina, self.anna)
		self.limited("Company", self.other_company())
		self.assertEqual(members(), set())
		with self.assertRaisesRegex(frappe.PermissionError, "do not look after"):
			org_tree.set_reports_to(self.bina, self.anna)
		# the head of a department has all of it, whatever the permissions say
		frappe.set_user("Administrator")
		frappe.db.set_value("Department", self.dept, "department_head", self.carl)
		self.limited("Employee", self.anna)
		self.assertGreaterEqual(members(), {self.anna, self.bina})

	# ---------------------------------------------------------------- approvals
	def requests(self):
		for employee in (self.anna, self.bina):
			for doctype, values in {
				"Attendance Request": {"employee": employee, "status": "Open", "reason": "On Duty"},
				"Employee Grievance": {"raised_by": employee, "status": "Open", "subject": "ZZ"},
			}.items():
				doc = frappe.new_doc(doctype)
				doc.update({**values, "company": self.company, "from_date": today(), "to_date": today()})
				doc.name = f"ZZLIMIT-{doctype}-{employee}"
				doc.db_insert()

	def waiting(self):
		rows = api._pending_attendance_approvals(HR_HEAD) + api._pending_grievance_approvals(HR_HEAD)
		return {row["name"] for row in rows if row["name"].startswith("ZZLIMIT-")}

	def test_the_inbox(self):
		self.requests()
		both = {
			f"ZZLIMIT-{doctype}-{employee}"
			for doctype in ("Attendance Request", "Employee Grievance")
			for employee in (self.anna, self.bina)
		}
		frappe.set_user(HR_HEAD)
		self.assertEqual(self.waiting(), both)
		self.limited("Employee", self.anna)
		self.assertEqual(self.waiting(), {name for name in both if name.endswith(self.anna)})
		theirs = frappe._dict(employee=self.bina, company=self.company)
		with self.assertRaisesRegex(frappe.PermissionError, "do not look after"):
			api._assert_hr_company(theirs)
		api._assert_hr_company(frappe._dict(theirs, employee=self.anna))

	def test_the_permission_on_ones_own_record_leaves_the_inbox_alone(self):
		"""ERPNext gives it to every login made with an employee."""
		self.requests()
		frappe.db.set_value("Employee", self.carl, "user_id", HR_HEAD)
		self.limited("Employee", self.carl)
		self.assertEqual(len(self.waiting()), 4)
		api._assert_hr_company(frappe._dict(employee=self.bina, company=self.company))
		employee_access.whole_company_only()
		# nor the screens, which would show HR nothing but themselves
		self.assertEqual(employee_access.only_readable({"status": "Active"}), {"status": "Active"})
		self.assertGreaterEqual(set(cockpit._company_employees(self.company)), {self.anna, self.bina})
		offered = {e.name for e in api.get_grant_form_options()["employees"]}
		self.assertGreaterEqual(offered, {self.anna, self.bina})
		seen = []
		with patch.object(command_centre, "_people", side_effect=lambda scope: seen.append(scope.people)):
			command_centre.get_command_centre(company=self.company, month="2026-10-01", refresh=1)
		self.assertEqual(seen, [None])
		# it covers whoever reports to them as well, and is still no more than their own
		frappe.set_user("Administrator")
		assistant = self.employee("ZZ Assistant", self.dept, self.title, self.carl)
		self.limited("Employee", self.carl)
		self.assertEqual(employee_access.narrowed(HR_HEAD), {self.carl, assistant})
		self.assertEqual(len(self.waiting()), 4)

	def test_whose_exit_and_work_one_decides(self):
		for name, company, employee in (
			("ZZLIMIT-A", self.company, self.anna),
			("ZZLIMIT-B", self.company, self.bina),
		):
			doc = frappe.new_doc("Exit Request")
			doc.update({"employee": employee, "employee_name": employee, "company": company})
			doc.update({"request_type": "Termination", "status": "Pending Approval"})
			doc.update({"owner": "Administrator", "name": name})
			doc.db_insert()

		def exits():
			with patch.object(approvers, "holds", return_value=True):
				rows = api._pending_resignation_approvals(HR_HEAD)
			return {row["name"] for row in rows if row["name"].startswith("ZZLIMIT-")}

		frappe.set_user(HR_HEAD)
		self.assertEqual(exits(), {"ZZLIMIT-A", "ZZLIMIT-B"})
		job = frappe._dict(company=self.company, employee=self.anna)
		self.assertGreaterEqual(set(task_moves.may_have(job)), {self.bina, self.carl})
		self.limited("Employee", self.anna, self.carl)
		self.assertEqual(exits(), {"ZZLIMIT-A"})
		self.assertEqual(set(task_moves.may_have(job)), {self.carl})
		self.assertEqual(task_moves.may_have(frappe._dict(job, employee=self.bina)), {})
		self.assertFalse(employee_access.looks_after(frappe._dict(job, employee=self.bina)))
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.carl, "user_id", HR_HEAD)
		frappe.db.set_value("Employee", self.anna, "reports_to", None)
		frappe.db.set_value("Employee", self.bina, "reports_to", None)
		self.limited("Employee", self.anna)
		with self.assertRaisesRegex(frappe.PermissionError, "do not look after"):
			api.create_team_task(employee=self.bina, title="ZZ")

	def test_the_counts_and_findings_of_the_cockpit(self):
		for employee in (self.anna, self.bina):
			doc = frappe.new_doc("Attendance")
			doc.update({"employee": employee, "company": self.company, "status": "Present", "docstatus": 1})
			doc.update({"attendance_date": today(), "name": f"ZZLIMIT-{employee}"})
			doc.db_insert()
			doc = frappe.new_doc("Org Integrity Finding")
			doc.update(
				{"status": "Open", "severity": "High", "company": self.company, "subject_label": employee}
			)
			doc.update({"reference_doctype": "Employee", "reference_name": employee})
			doc.name = f"ZZLIMIT-{employee}"
			doc.db_insert()

		def shown():
			with patch.object(cockpit, "_scope_company", return_value=self.company):
				figures = {k["key"]: k["value"] for k in cockpit.get_hr_cockpit()["kpis"]}
				found = cockpit.get_org_integrity_summary()
			return figures["headcount"], figures["present"], {row.subject_label for row in found["findings"]}

		frappe.set_user(HR_HEAD)
		people, present, findings = shown()
		self.assertGreater(people, 2)
		self.assertEqual(present, 2)
		self.assertGreaterEqual(findings, {self.anna, self.bina})
		self.limited("Employee", self.anna)
		self.assertEqual(shown(), (1, 1, {self.anna}))

	# ------------------------------------------------------------------- others
	def test_the_profit_of_a_slip_without_working_days(self):
		frappe.db.set_single_value("HR Settings", "standard_working_hours", 8)
		row = {"total_billed_hours": 4, "base_gross_pay": 100, "base_grand_total": 500}
		none, one = project_profitability.calculate_cost_and_profit(
			[frappe._dict(row, total_working_days=days) for days in (0, 1)]
		)
		self.assertEqual((none.utilization, none.fractional_cost), (0, 0))
		self.assertEqual((one.utilization, one.fractional_cost), (0.5, 50))
