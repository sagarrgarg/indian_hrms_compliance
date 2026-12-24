"""Hiring from the org chart: a requisition raised for a place in the tree, approved by the
HR Head and then the MD, opens the job; the person who joins through it fills it.

Built on its own departments, users and people, so it runs on any site with a company.
"""

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import (
	allowed_actions,
	decide,
	get_permission_query_conditions,
	team_of,
)
from indian_hrms_compliance.hr.page.organizational_chart.organizational_chart import get_org_chart
from indian_hrms_compliance.tests.utils import HRMSTestSuite

HR_HEAD = "hire.head@example.com"
HR_EXEC = "hire.exec@example.com"
MD = "hire.md@example.com"
MANAGER = "hire.mgr@example.com"
OTHER_MANAGER = "hire.other@example.com"
PLAIN = "hire.plain@example.com"


class HiringFixtures(HRMSTestSuite):
	"""Departments, users and people for hiring tests (also used by test_offer_flow)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = frappe.db.get_value("Company", {}, "name", order_by="creation asc")
		cls.dept = cls.department("ZZ Hire Floor")
		cls.other_dept = cls.department("ZZ Hire Office")
		cls.op = cls.designation("ZZ Hire Operator")
		cls.lead = cls.designation("ZZ Hire Lead")
		for email, roles in (
			(HR_HEAD, ["HR Manager"]),
			(HR_EXEC, ["HR User"]),
			(MD, ["Hiring Approver"]),
			(MANAGER, ["Hiring Manager"]),
			(OTHER_MANAGER, ["Hiring Manager"]),
			(PLAIN, []),
		):
			cls.user(email, roles)
		boss = cls.employee("ZZ Boss", cls.dept, cls.lead)
		cls.manager = cls.employee("ZZ Manager", cls.dept, cls.lead, boss, MANAGER)
		cls.sub = cls.employee("ZZ Sub", cls.dept, cls.op, cls.manager)
		cls.sub2 = cls.employee("ZZ Sub Two", cls.dept, cls.op, cls.manager)
		cls.outsider = cls.employee("ZZ Outsider", cls.other_dept, cls.lead, None, OTHER_MANAGER)
		cls.employee("ZZ Plain", cls.other_dept, cls.op, cls.outsider, PLAIN)
		frappe.flags.mute_emails = True

	def tearDown(self):
		frappe.set_user("Administrator")

	# ----------------------------------------------------------------- builders
	@classmethod
	def department(cls, name):
		existing = frappe.db.get_value("Department", {"department_name": name, "company": cls.company})
		if existing:
			return existing
		return (
			frappe.get_doc({"doctype": "Department", "department_name": name, "company": cls.company})
			.insert()
			.name
		)

	@staticmethod
	def designation(name):
		if not frappe.db.exists("Designation", name):
			frappe.get_doc({"doctype": "Designation", "designation_name": name}).insert()
		return name

	@staticmethod
	def user(email, roles):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": email.split("@")[0],
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		if roles:
			frappe.get_doc("User", email).add_roles(*roles)

	@classmethod
	def employee(cls, first_name, department, designation, reports_to=None, user_id=None, **extra):
		return (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": first_name,
					"company": cls.company,
					"date_of_birth": "1990-05-08",
					"date_of_joining": "2024-01-01",
					"gender": "Female",
					"status": "Active",
					"department": department,
					"designation": designation,
					"reports_to": reports_to,
					"user_id": user_id,
					**extra,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def requisition(self, **fields):
		doc = {
			"doctype": "Job Requisition",
			"no_of_positions": 1,
			"expected_compensation": 50000,
			"reason_for_requesting": "More orders",
			"description": "Runs the line. Must have: two years on a line.",
			**fields,
		}
		return frappe.get_doc(doc).insert()

	def raised(self, **fields):
		frappe.set_user(MANAGER)
		doc = self.requisition(**{"reports_to": self.sub, "designation": self.op, **fields})
		frappe.set_user("Administrator")
		return doc

	def approved(self, **fields):
		doc = self.raised(**fields)
		frappe.set_user(HR_HEAD)
		decide(doc.name, "approve")
		frappe.set_user(MD)
		decide(doc.name, "approve")
		frappe.set_user("Administrator")
		doc.reload()
		return doc

	def plan(self, department, designation, vacancies, name):
		doc = frappe.get_doc(
			{
				"doctype": "Staffing Plan",
				"name": name,
				"company": self.company,
				"department": department,
				"from_date": add_days(today(), -10),
				"to_date": add_days(today(), 300),
				"staffing_details": [
					{"designation": designation, "vacancies": vacancies, "estimated_cost_per_position": 1}
				],
			}
		).insert()
		doc.submit()
		return doc


class TestHiringFlow(HiringFixtures):
	def test_the_chart_decides_company_and_department(self):
		doc = self.raised()
		self.assertEqual(doc.status, "Pending")
		self.assertEqual(doc.requested_by, self.manager)
		self.assertEqual((doc.company, doc.department), (self.company, self.dept))

	def test_a_hiring_manager_asks_only_for_their_own_team(self):
		self.assertEqual(team_of([self.manager]), {self.manager, self.sub, self.sub2})
		frappe.set_user(MANAGER)
		self.assertRaises(
			frappe.PermissionError, self.requisition, reports_to=self.outsider, designation=self.op
		)

	def test_a_new_post_needs_a_description_a_replacement_does_not(self):
		frappe.set_user(MANAGER)
		self.assertRaises(
			frappe.ValidationError, self.requisition, reports_to=self.sub, designation=self.op, description=""
		)
		doc = self.requisition(
			reports_to=self.sub2, request_type="Replacement", replaces=self.sub2, description=""
		)
		self.assertEqual(doc.designation, self.op)

	def test_a_save_cannot_change_the_status(self):
		doc = self.raised()
		# HR may edit a requisition at any step, but not move it
		frappe.set_user(HR_HEAD)
		doc.status = "Open & Approved"
		self.assertRaisesRegex(frappe.ValidationError, "only through the buttons", doc.save)

	def test_whoever_holds_the_role_decides_their_own_requisition_too(self):
		# the HR Head raises one and approves it as HR Head; the MD still decides
		frappe.set_user(HR_HEAD)
		doc = self.requisition(reports_to=self.sub, designation=self.op)
		self.assertIn("approve", allowed_actions(doc))
		decide(doc.name, "approve")
		doc.reload()
		self.assertEqual((doc.status, doc.hr_approver), ("Waiting for MD", HR_HEAD))
		self.assertNotIn("approve", allowed_actions(doc))
		self.assertRaises(frappe.PermissionError, decide, doc.name, "approve")
		# a Hiring Manager without an approver's role cannot approve their own
		raised = self.raised()
		frappe.set_user(MANAGER)
		self.assertNotIn("approve", allowed_actions(raised))
		self.assertRaises(frappe.PermissionError, decide, raised.name, "approve")

	def test_one_person_with_both_roles_takes_both_steps(self):
		frappe.get_doc("User", HR_HEAD).add_roles("Hiring Approver")
		try:
			doc = self.raised()
			frappe.set_user(HR_HEAD)
			decide(doc.name, "approve")
			doc.reload()
			self.assertEqual(doc.status, "Waiting for MD")
			self.assertIn("approve", allowed_actions(doc))
			decide(doc.name, "approve")
			doc.reload()
			self.assertEqual(
				(doc.status, doc.hr_approver, doc.md_approver), ("Open & Approved", HR_HEAD, HR_HEAD)
			)
			self.assertTrue(doc.job_opening)
		finally:
			frappe.set_user("Administrator")
			frappe.get_doc("User", HR_HEAD).remove_roles("Hiring Approver")

	def test_both_steps_on_what_one_raised_take_a_second_person(self):
		frappe.get_doc("User", HR_HEAD).add_roles("Hiring Approver")
		try:
			frappe.set_user(HR_HEAD)
			doc = self.requisition(reports_to=self.sub, designation=self.op)
			decide(doc.name, "approve")
			doc.reload()
			self.assertNotIn("approve", allowed_actions(doc))
			with self.assertRaisesRegex(frappe.PermissionError, "another person gives the final approval"):
				decide(doc.name, "approve")
			# they may still send it back or reject it
			self.assertIn("reject", allowed_actions(doc))
			frappe.set_user(MD)
			decide(doc.name, "approve")
			doc.reload()
			self.assertEqual((doc.status, doc.md_approver), ("Open & Approved", MD))
		finally:
			frappe.set_user("Administrator")
			frappe.get_doc("User", HR_HEAD).remove_roles("Hiring Approver")

	def test_two_levels_in_order(self):
		doc = self.raised()
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.PermissionError, decide, doc.name, "approve")
		frappe.set_user(MD)
		self.assertRaises(frappe.PermissionError, decide, doc.name, "approve")
		frappe.set_user(HR_EXEC)
		self.assertRaises(frappe.PermissionError, decide, doc.name, "approve")

		frappe.set_user(HR_HEAD)
		decide(doc.name, "approve")
		doc.reload()
		self.assertEqual(doc.status, "Waiting for MD")
		self.assertEqual(doc.hr_approver, HR_HEAD)

		# the HR Head alone cannot give the MD's step
		self.assertRaises(frappe.PermissionError, decide, doc.name, "approve")

		frappe.set_user(MD)
		decide(doc.name, "approve")
		doc.reload()
		self.assertEqual((doc.status, doc.md_approver), ("Open & Approved", MD))
		opening = frappe.get_doc("Job Opening", doc.job_opening)
		self.assertEqual((opening.job_requisition, opening.vacancies, opening.status), (doc.name, 1, "Open"))
		self.assertFalse(opening.publish)

	def test_send_back_needs_a_reason_and_comes_back_pending(self):
		doc = self.raised()
		frappe.set_user(HR_HEAD)
		self.assertRaises(frappe.ValidationError, decide, doc.name, "send_back")
		decide(doc.name, "send_back", "Say which line")
		doc.reload()
		self.assertEqual((doc.status, doc.decision_note), ("Sent Back", "Say which line"))
		frappe.set_user(MANAGER)
		decide(doc.name, "resubmit")
		self.assertEqual(frappe.db.get_value("Job Requisition", doc.name, "status"), "Pending")

	def test_the_approved_post_cannot_change(self):
		doc = self.approved()
		frappe.set_user(HR_HEAD)
		doc.designation = self.lead
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_the_plan_check_counts_one_department(self):
		# a designation of its own, so the other tests' requisitions do not count against the plan
		packer = self.designation("ZZ Hire Packer")
		self.plan(self.dept, packer, 2, "ZZ Hire Plan Floor")
		# the same designation in another department is a plan of its own
		self.plan(self.other_dept, packer, 1, "ZZ Hire Plan Office")
		inside = self.raised(designation=packer)
		self.assertTrue(inside.in_plan, inside.plan_note)
		outside = self.raised(designation=packer, no_of_positions=2)
		self.assertFalse(outside.in_plan, outside.plan_note)
		# outside the plan, it is still decided by both and opens the job
		frappe.set_user(HR_HEAD)
		decide(outside.name, "approve")
		frappe.set_user(MD)
		decide(outside.name, "approve")
		self.assertTrue(frappe.db.get_value("Job Requisition", outside.name, "job_opening"))

	def test_the_offer_follows_the_requisition_and_the_joiner_fills_it(self):
		doc = self.approved()
		applicant = frappe.get_doc(
			{
				"doctype": "Job Applicant",
				"applicant_name": "ZZ Joiner",
				"email_id": "zz.joiner@example.com",
				"job_title": doc.job_opening,
				"status": "Shortlisted",
			}
		).insert()
		offer = frappe.get_doc(
			{
				"doctype": "Job Offer",
				"job_applicant": applicant.name,
				"applicant_name": "ZZ Joiner",
				"company": self.company,
				"offer_date": today(),
				"designation": self.op,
			}
		).insert()
		self.assertEqual((offer.reports_to, offer.department), (self.sub, self.dept))
		self.assertEqual(offer.job_requisition, doc.name)
		# the pay band and the answers are tested in test_offer_flow

		frappe.set_user("Administrator")
		self.employee("ZZ Joiner", self.dept, self.op, self.sub, job_applicant=applicant.name)
		doc.reload()
		self.assertEqual(doc.status, "Filled")
		self.assertEqual(frappe.db.get_value("Job Opening", doc.job_opening, "status"), "Closed")

	def test_cancel_closes_the_opening_and_is_not_filled(self):
		doc = self.approved()
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.PermissionError, decide, doc.name, "cancel", "No need")
		frappe.set_user(HR_HEAD)
		self.assertRaises(frappe.ValidationError, decide, doc.name, "hold")
		decide(doc.name, "hold", "Budget review")
		decide(doc.name, "resume")
		decide(doc.name, "cancel", "Order cancelled")
		doc.reload()
		self.assertEqual(doc.status, "Cancelled")
		self.assertEqual(frappe.db.get_value("Job Opening", doc.job_opening, "status"), "Closed")

	def test_a_manager_sees_only_their_own_requisitions(self):
		doc = self.raised()
		self.assertTrue(get_permission_query_conditions(MANAGER))
		frappe.set_user(MANAGER)
		self.assertIn(doc.name, frappe.get_list("Job Requisition", pluck="name"))
		frappe.set_user(OTHER_MANAGER)
		self.assertNotIn(doc.name, frappe.get_list("Job Requisition", pluck="name"))
		self.assertFalse(frappe.has_permission("Job Requisition", "read", doc.name))

	def test_the_chart_shows_each_role_what_it_may_see(self):
		doc = self.raised()
		frappe.set_user(MANAGER)
		data = get_org_chart(self.company)
		self.assertTrue({self.manager, self.sub, self.sub2} <= set(data["can_ask"]))
		self.assertNotIn(self.outsider, data["can_ask"])
		self.assertIn(doc.name, {s.name for s in data["seats"]})
		self.assertTrue(all(s.reports_to in data["can_ask"] for s in data["seats"]))
		frappe.set_user(PLAIN)
		data = get_org_chart(self.company)
		self.assertEqual((data["seats"], data["can_ask"]), ([], []))
		frappe.set_user(HR_HEAD)
		data = get_org_chart(self.company)
		self.assertEqual(data["can_ask"], "all")
		self.assertIn(doc.name, {s.name for s in data["seats"]})
