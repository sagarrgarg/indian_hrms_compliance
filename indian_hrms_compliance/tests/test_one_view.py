# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The app shows what a person has to do in all their companies together. Pay, leave and
attendance belong to one employment, and a virtual record is never one of those."""

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance import api
from indian_hrms_compliance.api.my_work import get_my_work
from indian_hrms_compliance.hr.doctype.hrms_policy import hrms_policy as policies
from indian_hrms_compliance.hr.page.organizational_chart.organizational_chart import get_my_team as place_of
from indian_hrms_compliance.hr.virtual_employee import create_virtual_record
from indian_hrms_compliance.tests.test_sop import ACK, SOPFixtures
from indian_hrms_compliance.tests.test_work import ANNA, BINA, CARL, MANAGER
from indian_hrms_compliance.tests.utils import HRMSTestSuite


class TestOneView(SOPFixtures, HRMSTestSuite):
	def setUp(self):
		super().setUp()
		self.sister = self.other_company()
		self.virtual = create_virtual_record(self.anna, self.sister, self.title)

	def second_job(self):
		"""Anna is employed by the sister company as well."""
		frappe.db.set_value("Employee", self.virtual, "status", "Left")
		return self.employee("ZZ Anna", None, self.title, None, ANNA, company=self.sister)

	def give(self, employee, title, user=ANNA):
		before = frappe.session.user
		frappe.set_user(user)
		try:
			return api.create_team_task(employee, title, add_days(today(), 2))["name"]
		finally:
			frappe.set_user(before)

	def test_jobs_of_all_companies(self):
		here, there = self.give(self.anna, "ZZ Here"), self.give(self.virtual, "ZZ There")
		others = self.give(self.bina, "ZZ Not Mine", MANAGER)
		frappe.set_user(ANNA)
		rows = {row.name: row.company for row in api.get_my_tasks_dashboard()["adhoc"]}
		self.assertEqual((rows.get(here), rows.get(there)), (self.company, self.sister))
		self.assertNotIn(others, rows)
		self.assertLessEqual({here, there}, {row.name for row in api.get_my_task_instances()})
		# a notification opens it, and it is done, without choosing a company
		self.assertEqual(api.get_my_task_instance(there)["goal_name"], "ZZ There")
		api.complete_task_instance(there)
		self.assertEqual(frappe.db.get_value("Goal", there, "status"), "Completed")
		api.reopen_task_instance(there)
		self.assertEqual(frappe.db.get_value("Goal", there, "status"), "Pending")
		self.assertEqual(api.get_my_task_instance(others), {})
		with self.assertRaises(frappe.PermissionError):
			api.complete_task_instance(others)

	def test_a_virtual_record_is_not_one_to_choose(self):
		frappe.set_user(ANNA)
		frappe.defaults.set_user_default("active_employee", self.virtual)  # chosen before
		info = api.get_current_employee_info()
		self.assertEqual(
			(info.name, info["has_multiple_employments"], info["company_count"]), (self.anna, False, 2)
		)

	def test_two_employments_are(self):
		second = self.second_job()
		frappe.set_user(ANNA)
		self.assertTrue(api.get_current_employee_info()["has_multiple_employments"])
		self.assertEqual(api.set_active_employee(second)["name"], second)
		self.assertEqual(api.get_current_employee(), second)

	def test_work_names_its_company(self):
		self.sheet(self.anna, {self.gst: 100})
		frappe.set_user(ANNA)
		page = get_my_work()
		sheets = page["to_accept"] + page["assigned"]
		self.assertEqual([sheet["company"] for sheet in sheets], [self.company])
		self.assertTrue(all(row["company"] for part in ("scores", "notes") for row in page[part]))

	def test_policies_of_both_employments(self):
		second = self.second_job()
		names = []
		for employee, company in ((self.anna, self.company), (second, self.sister)):
			policy = self.sop(f"ZZ Rules {company}", kind="Policy", policy_category="Safety", content_html="x y",
				company=company, submit=False)  # fmt: skip
			policy.db_set({"docstatus": 1, "status": "Active"})
			policies.enrol_all([frappe._dict(name=employee, user_id=ANNA)], policy)
			names.append(frappe.db.get_value(ACK, {"policy": policy.name, "employee": employee}))
		frappe.set_user(ANNA)
		mine = {row.name: row["company"] for row in api.get_pending_policy_acknowledgements()}
		self.assertEqual([mine.get(name) for name in names], [self.company, self.sister])
		api.acknowledge_policy(names[1])
		self.assertEqual(frappe.db.get_value(ACK, names[1], "status"), "Acknowledged")
		frappe.set_user(BINA)
		self.assertEqual(api.get_policy_acknowledgement(names[0]), {})
		with self.assertRaises(frappe.PermissionError):
			api.acknowledge_policy(names[0])

	def test_the_team_in_every_company(self):
		frappe.db.set_value("Employee", self.bina, "reports_to", self.anna)
		carl = create_virtual_record(self.carl, self.sister, self.title, reports_to=self.virtual)
		frappe.set_user(ANNA)
		people = {row["name"]: row["company"] for row in api.get_my_team()}
		self.assertEqual(
			people,
			{self.anna: self.company, self.virtual: self.sister, self.bina: self.company, carl: self.sister},
		)
		self.assertEqual(frappe.db.get_value("Goal", self.give(carl, "ZZ For Carl"), "employee"), carl)
		place = place_of(self.virtual)
		self.assertEqual((place["me"], [p["id"] for p in place["reports"]]), (self.virtual, [carl]))
		self.assertEqual({p["id"] for p in place_of()["places"]}, {self.anna, self.virtual})
		frappe.set_user(CARL)
		with self.assertRaises(frappe.PermissionError):
			place_of(self.virtual)

	def test_taking_a_job_over(self):
		frappe.db.set_value("Employee", self.bina, "reports_to", self.anna)
		job = self.give(self.bina, "ZZ Take It")
		frappe.set_user(ANNA)
		self.assertEqual(api.reassign_task_instance(job)["mode"], "assigned_to_self")
		self.assertEqual(frappe.db.get_value("Goal", job, "employee"), self.anna)
