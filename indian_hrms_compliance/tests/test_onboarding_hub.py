"""The onboarding hub (hr/onboarding_hub.py): one Employee Onboarding per accepted offer,
its tasks handed out by rule, handed on when someone leaves, required ones done before
the employee is made, and closed by their holders from the app.
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate, today

from indian_hrms_compliance.api import approve_request, command_centre, reject_request
from indian_hrms_compliance.hr import offer_flow, onboarding_hub
from indian_hrms_compliance.hr.doctype.employee_onboarding_application import (
	employee_onboarding_application as eoa,
)
from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import decide
from indian_hrms_compliance.tests.pay_fixture import active_structure
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MANAGER, HiringFixtures

IT_ROLE = "ZZ Hub IT"
IT_A = "hub.it.a@example.com"
IT_B = "hub.it.b@example.com"
IT_ELSEWHERE = "hub.it.far@example.com"
NAMED = "hub.named@example.com"
BRANCH_A = "ZZ Hub Branch A"
BRANCH_B = "ZZ Hub Branch B"


class TestOnboardingHub(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Role", IT_ROLE):
			frappe.get_doc({"doctype": "Role", "role_name": IT_ROLE, "desk_access": 1}).insert()
		for branch in (BRANCH_A, BRANCH_B):
			if not frappe.db.exists("Branch", branch):
				frappe.get_doc({"doctype": "Branch", "branch": branch}).insert()
		for email in (IT_A, IT_B, IT_ELSEWHERE):
			cls.user(email, [IT_ROLE])
		cls.user(NAMED, [])
		# the HR Head works in the company; IT has one person in each branch, and one elsewhere
		# no user permission: it would keep the HR Head to their own record
		free = {"create_user_permission": 0}
		cls.head_employee = cls.employee("ZZ Hub HR Head", cls.dept, cls.lead, None, HR_HEAD, **free)
		cls.it_a = cls.employee("ZZ Hub IT A", cls.other_dept, cls.op, None, IT_A, branch=BRANCH_A, **free)
		cls.it_b = cls.employee("ZZ Hub IT B", cls.other_dept, cls.op, None, IT_B, branch=BRANCH_B, **free)
		elsewhere = frappe.db.get_value("Company", {"name": ("!=", cls.company)}, "name")
		frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "ZZ Hub IT Far",
				"company": elsewhere,
				"date_of_birth": "1990-05-08",
				"date_of_joining": "2024-01-01",
				"gender": "Female",
				"status": "Active",
				"user_id": IT_ELSEWHERE,
				"create_user_permission": 0,
			}
		).insert(ignore_permissions=True)
		cls.named = cls.employee("ZZ Hub Named", cls.other_dept, cls.op, None, NAMED, **free)
		frappe.db.set_value("Department", cls.dept, "department_head", cls.manager)
		# the company's HR Managers: the HR Head, and any the site has already
		cls.hr = onboarding_hub.hr_managers(cls.company)
		assert HR_HEAD in cls.hr
		cls.structure = active_structure(cls.company)

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("hub")
		# the requisition's place reports to the manager (a login)
		self.req = self.approved(reports_to=self.manager, no_of_positions=3)
		# the offer takes its branch from the requisition
		self.req.db_set("branch", BRANCH_A)
		self.template = self.make_template(
			[
				("Welcome call", "Reporting Manager", None, None, 1),
				("Plan the first week", "Department Head", None, None, 0),
				("Laptop and email", "Role in the Company", IT_ROLE, None, 1),
				("Branch desk", "Role in the Branch", IT_ROLE, None, 0),
				("Canteen card", "Named User", None, NAMED, 0),
				("Old style role row", "", IT_ROLE, None, 0),
				("Nobody does this", "Role in the Company", "Hiring Approver", None, 0),
			]
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="hub")

	# ------------------------------------------------------------------ builders
	def make_template(self, rows, **where):
		return frappe.get_doc(
			{
				"doctype": "Employee Onboarding Template",
				"title": "ZZ Hub " + frappe.generate_hash(length=5),
				"company": self.company,
				"department": self.dept,
				"designation": self.op,
				**where,
				"activities": [
					{
						"activity_name": name,
						"assign_to": rule,
						"role": role,
						"user": user,
						"required_for_employee_creation": required,
						"begin_on": 0,
						"duration": 2,
					}
					for name, rule, role, user, required in rows
				],
			}
		).insert()

	def accepted(self, name="ZZ Hub Joiner"):
		applicant = frappe.get_doc(
			{
				"doctype": "Job Applicant",
				"applicant_name": name,
				"email_id": f"zz.{frappe.generate_hash(length=6)}@example.com",
				"phone_number": "9876500022",
				"job_title": self.req.job_opening,
			}
		).insert(ignore_permissions=True)
		offer = frappe.get_doc(
			{
				"doctype": "Job Offer",
				"job_applicant": applicant.name,
				"applicant_name": applicant.applicant_name,
				"applicant_email": applicant.email_id,
				"company": self.company,
				"offer_date": today(),
				"designation": self.op,
				"salary_structure": self.structure,
				"calculate_component_amount_from": "Base and Variable",
				"base": 20000,
				"date_of_joining": add_days(today(), 10),
				"offer_valid_till": add_days(today(), 5),
			}
		).insert(ignore_permissions=True)
		offer.submit()
		frappe.set_user("Guest")
		offer_flow.answer_offer(offer.response_token, "accept")
		frappe.set_user("Administrator")
		offer.reload()
		hub = frappe.get_doc("Employee Onboarding", onboarding_hub.hub_of(offer.name))
		return offer, hub

	def holders(self, hub, activity_name):
		row = next(a for a in hub.activities if a.activity_name == activity_name)
		return onboarding_hub.task_holders(row.task)

	def row(self, hub, activity_name):
		return next(a for a in hub.activities if a.activity_name == activity_name)

	# --------------------------------------------------------------- the template
	def test_the_most_specific_template_wins(self):
		self.make_template([("Company wide", "", None, NAMED, 0)], department=None, designation=None)
		self.make_template([("Other designation", "", None, NAMED, 0)], designation=self.lead)
		self.assertEqual(onboarding_hub.template_for(self.company, self.dept, self.op), self.template.name)
		# a department of its own: the company-wide one
		self.assertNotEqual(
			onboarding_hub.template_for(self.company, self.other_dept, self.op), self.template.name
		)
		self.assertIsNone(onboarding_hub.template_for("ZZ No Such Company", None, None))

	# --------------------------------------------------- made on acceptance
	def test_accepting_makes_the_onboarding_with_its_tasks(self):
		offer, hub = self.accepted()
		app = offer_flow.open_application_of(offer)
		self.assertEqual(hub.docstatus, 1)
		self.assertEqual((hub.onboarding_application, app.employee_onboarding), (app.name, hub.name))
		self.assertEqual(hub.employee_onboarding_template, self.template.name)
		self.assertEqual((hub.company, hub.department, hub.designation), (self.company, self.dept, self.op))
		self.assertTrue(hub.project)
		self.assertEqual(len(hub.activities), 7)
		self.assertTrue(all(a.task for a in hub.activities))
		self.assertEqual(
			getdate(frappe.db.get_value("Task", self.row(hub, "Welcome call").task, "exp_end_date")),
			getdate(add_days(today(), 2)),
		)
		# once only, also when HR opens the joining form again
		frappe.set_user(HR_EXEC)
		eoa.start_onboarding_from_offer(offer.name)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count("Employee Onboarding", {"job_offer": offer.name}), 1)

	def test_a_wider_template_keeps_the_joiners_own_details(self):
		# a company-wide template fills only what the hub lacks
		frappe.delete_doc("Employee Onboarding Template", self.template.name)
		wide = self.make_template(
			[("Company wide", "Named User", None, NAMED, 0)], department=None, designation=None
		)
		offer, hub = self.accepted()
		self.assertEqual(hub.employee_onboarding_template, wide.name)
		self.assertEqual((hub.department, hub.designation), (offer.department, offer.designation))
		self.assertTrue(hub.designation)

	def test_no_template_no_tasks(self):
		frappe.delete_doc("Employee Onboarding Template", self.template.name)
		offer, hub = self.accepted()
		self.assertEqual(hub.activities, [])
		self.assertEqual(offer_flow.open_application_of(offer).employee_onboarding, hub.name)

	# ------------------------------------------------------- who gets each task
	def test_each_task_goes_to_whoever_its_rule_finds(self):
		_offer, hub = self.accepted()
		self.assertEqual(self.holders(hub, "Welcome call"), [MANAGER])
		self.assertEqual(self.holders(hub, "Plan the first week"), [MANAGER])
		# the role in this company: both IT people, not the one in another company
		self.assertEqual(self.holders(hub, "Laptop and email"), [IT_A, IT_B])
		# the role in the joiner's branch (the opening's location)
		self.assertEqual(self.holders(hub, "Branch desk"), [IT_A])
		self.assertEqual(self.holders(hub, "Canteen card"), [NAMED])
		# a row from before the rules: its role, in the company only
		self.assertEqual(self.holders(hub, "Old style role row"), [IT_A, IT_B])
		# nobody with the role here: the company's HR Manager, with a note
		self.assertEqual(self.holders(hub, "Nobody does this"), self.hr)
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{"reference_name": hub.name, "content": ("like", "%Nobody found for Nobody does this%")},
			)
		)
		hub.reload()
		self.assertEqual(self.row(hub, "Laptop and email").assigned_to, f"{IT_A}\n{IT_B}")

	def test_a_named_user_who_left_is_not_given_the_task(self):
		frappe.db.set_value("Employee", self.named, "status", "Left")
		_offer, hub = self.accepted()
		self.assertEqual(self.holders(hub, "Canteen card"), self.hr)

	def test_acting_department_head_gets_the_task(self):
		frappe.db.set_value(
			"Department", self.dept, {"acting_head": self.it_b, "acting_until": add_days(today(), 3)}
		)
		_offer, hub = self.accepted()
		self.assertEqual(self.holders(hub, "Plan the first week"), [IT_B])

	# ----------------------------------------------------- someone who leaves
	def test_a_leaver_hands_the_task_on(self):
		_offer, hub = self.accepted()
		# one of two IT people leaves: the other keeps it alone
		frappe.get_doc("Employee", self.it_a).update({"status": "Left", "relieving_date": today()}).save()
		self.assertEqual(self.holders(hub, "Laptop and email"), [IT_B])
		# the branch task had only them: nobody else in the branch, so HR
		self.assertEqual(self.holders(hub, "Branch desk"), self.hr)
		hub.reload()
		self.assertEqual(self.row(hub, "Branch desk").assigned_to, "\n".join(self.hr))
		# inactive: ERPNext 16 disables the login, and the task goes on
		frappe.get_doc("Employee", self.it_b).update({"status": "Inactive"}).save()
		self.assertEqual(self.holders(hub, "Laptop and email"), self.hr)

	def test_the_employee_hook_alone_hands_the_task_on(self):
		# ERPNext 15 leaves the login enabled: the Employee hook does it by itself
		_offer, hub = self.accepted()
		leaver = frappe._dict(
			name=frappe.db.get_value("Employee", {"user_id": IT_A}),
			user_id=IT_A,
			status="Inactive",
			has_value_changed=lambda field: True,
		)
		onboarding_hub.on_employee_update(leaver)
		self.assertEqual(self.holders(hub, "Laptop and email"), [IT_B])

	def test_a_disabled_login_hands_the_task_on(self):
		_offer, hub = self.accepted()
		user = frappe.get_doc("User", NAMED)
		user.enabled = 0
		user.save(ignore_permissions=True)
		self.assertEqual(self.holders(hub, "Canteen card"), self.hr)

	def test_a_leaver_with_nobody_to_take_over_is_said_so(self):
		_offer, hub = self.accepted()
		task = self.row(hub, "Canteen card").task
		with patch.object(onboarding_hub, "hr_managers", return_value=[]):
			onboarding_hub.reassign_from(NAMED)
		self.assertEqual(onboarding_hub.task_holders(task), [])
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{"reference_name": hub.name, "content": ("like", "%Canteen card goes to nobody: assign it%")},
			)
		)

	def test_the_daily_sweep_catches_a_change_made_without_hooks(self):
		_offer, hub = self.accepted()
		frappe.db.set_value("Employee", self.manager, "status", "Left")
		self.assertEqual(self.holders(hub, "Welcome call"), [MANAGER])
		onboarding_hub.reassign_orphaned()
		self.assertEqual(self.holders(hub, "Welcome call"), self.hr)

	# ------------------------------------------------ before the employee is made
	def test_required_tasks_come_before_the_employee(self):
		offer, hub = self.accepted()
		app = offer_flow.open_application_of(offer)
		self.assertEqual(onboarding_hub.open_before_joining(hub.name), ["Welcome call", "Laptop and email"])
		check = next(c for c in eoa.setup_checks(app) if c["label"] == "Before-joining tasks done")
		self.assertFalse(check["ok"])
		self.assertIn("Welcome call", check["fix"])
		# whichever way the employee is made
		with self.assertRaises(onboarding_hub.IncompleteTaskError):
			self.employee("ZZ Hub Early", self.dept, self.op, self.manager, job_offer=offer.name)
		# cancelling a required task is no way round it
		onboarding_hub.complete_task(self.row(hub, "Welcome call").task)
		laptop = self.row(hub, "Laptop and email").task
		frappe.db.set_value("Task", laptop, "status", "Cancelled")
		self.assertEqual(onboarding_hub.open_before_joining(hub.name), ["Laptop and email (cancelled)"])
		frappe.db.set_value("Task", laptop, "status", "Completed")
		self.assertEqual(onboarding_hub.open_before_joining(hub.name), [])
		joined = self.employee("ZZ Hub On Time", self.dept, self.op, self.manager, job_offer=offer.name)
		self.assertEqual(frappe.db.get_value("Employee Onboarding", hub.name, "employee"), joined)
		# an existing employee saves as before, even with a required task open again
		frappe.db.set_value("Task", self.row(hub, "Welcome call").task, "status", "Open")
		frappe.get_doc("Employee", joined).save()

	# ------------------------------------------------------------ the app's inbox
	def test_the_holder_closes_it_from_the_app(self):
		_offer, hub = self.accepted()
		task = self.row(hub, "Welcome call").task
		frappe.set_user(MANAGER)
		items = {i["name"]: i for i in onboarding_hub.inbox_items(MANAGER)}
		self.assertIn(task, items)
		self.assertEqual(items[task]["title"], "Welcome call for ZZ Hub Joiner")
		self.assertEqual((items[task]["approve_label"], items[task]["reject_label"]), ("Done", "Hand to HR"))
		fmt = lambda day: frappe.format(day, {"fieldtype": "Date"})  # noqa: E731
		due = frappe.db.get_value("Task", task, "exp_end_date")
		self.assertEqual(
			items[task]["subtitle"], f"{hub.designation}, joining {fmt(hub.date_of_joining)} · due {fmt(due)}"
		)
		self.assertEqual(items[task]["date"], today())
		frappe.db.set_value("Employee Onboarding", hub.name, "designation", None)
		self.assertTrue(onboarding_hub.inbox_items(MANAGER)[0]["subtitle"].startswith("Joining "))
		with patch("frappe.db.commit"):
			approve_request("Task", task, "Called them")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Task", task, "status"), "Completed")
		self.assertEqual(onboarding_hub.task_holders(task), [])
		self.assertNotIn(task, {i["name"] for i in onboarding_hub.inbox_items(MANAGER)})
		frappe.set_user(MANAGER)
		with self.assertRaisesRegex(frappe.ValidationError, "closed already"):
			onboarding_hub.complete_task(task)

	def test_only_the_holder_or_hr_closes_it(self):
		_offer, hub = self.accepted()
		task = self.row(hub, "Canteen card").task
		frappe.set_user(IT_A)
		with self.assertRaises(frappe.PermissionError):
			onboarding_hub.complete_task(task)
		frappe.set_user(HR_EXEC)
		onboarding_hub.complete_task(task)
		self.assertEqual(frappe.db.get_value("Task", task, "status"), "Completed")

	def test_handing_it_to_hr_needs_a_reason(self):
		_offer, hub = self.accepted()
		task = self.row(hub, "Canteen card").task
		frappe.set_user(NAMED)
		with self.assertRaisesRegex(frappe.ValidationError, "comment is required"):
			reject_request("Task", task, " ")
		with self.assertRaisesRegex(frappe.ValidationError, "Say why"):
			onboarding_hub.hand_to_hr(task, "<p> </p>")
		with patch("frappe.db.commit"):
			reject_request("Task", task, "On leave that week")
		frappe.set_user("Administrator")
		self.assertEqual(onboarding_hub.task_holders(task), self.hr)
		self.assertEqual(frappe.db.get_value("Task", task, "status"), "Open")
		self.assertTrue(
			frappe.db.exists(
				"Comment", {"reference_name": hub.name, "content": ("like", "%On leave that week%")}
			)
		)
		# the only one left in HR cannot hand it on to nobody
		frappe.db.set_value(
			"ToDo",
			{"reference_name": task, "allocated_to": ("!=", HR_HEAD), "status": "Open"},
			"status",
			"Cancelled",
		)
		frappe.set_user(HR_HEAD)
		with (
			patch.object(onboarding_hub, "hr_managers", return_value=[HR_HEAD]),
			self.assertRaisesRegex(frappe.ValidationError, "Nobody else in HR"),
		):
			onboarding_hub.hand_to_hr(task, "Too busy")
		frappe.set_user("Administrator")
		self.assertEqual(onboarding_hub.task_holders(task), [HR_HEAD])

	# ---------------------------------------------------------- no-show, overdue
	def test_a_no_show_cancels_the_onboarding(self):
		offer, hub = self.accepted()
		tasks = [a.task for a in hub.activities]
		frappe.set_user(HR_EXEC)
		offer_flow.mark_did_not_join(offer.name, "ZZ stayed put")
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Employee Onboarding", hub.name, "docstatus"), 2)
		self.assertEqual(
			frappe.db.count(
				"ToDo", {"reference_type": "Task", "reference_name": ("in", tasks), "status": "Open"}
			),
			0,
		)
		self.assertFalse(frappe.db.exists("Task", {"name": ("in", tasks)}))

	# ------------------------------------------------------------------ deleting
	def cancelled(self):
		"""A hire that ended with its offer: the joining form still names the onboarding."""
		offer, hub = self.accepted()
		form = hub.onboarding_application
		self.assertEqual(
			frappe.db.get_value("Employee Onboarding Application", form, "employee_onboarding"), hub.name
		)
		offer.reload()
		offer.cancel()
		hub.reload()
		self.assertEqual(hub.docstatus, 2)
		return offer, hub, form

	def test_a_cancelled_onboarding_is_deleted_though_the_form_names_it(self):
		_offer, hub, form = self.cancelled()
		frappe.delete_doc("Employee Onboarding", hub.name)
		self.assertFalse(frappe.db.exists("Employee Onboarding", hub.name))
		self.assertFalse(
			frappe.db.get_value("Employee Onboarding Application", form, "employee_onboarding")
		)

	def test_hr_deletes_the_form_of_a_cancelled_onboarding(self):
		_offer, hub, form = self.cancelled()
		frappe.set_user(HR_HEAD)
		frappe.delete_doc("Employee Onboarding Application", form)
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Employee Onboarding Application", form))
		self.assertFalse(frappe.db.get_value("Employee Onboarding", hub.name, "onboarding_application"))

	def test_an_onboarding_in_progress_keeps_its_form(self):
		_offer, hub = self.accepted()
		form = hub.onboarding_application
		with self.assertRaises(frappe.LinkExistsError):
			frappe.delete_doc("Employee Onboarding Application", form)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Employee Onboarding", hub.name)
		self.assertEqual(
			frappe.db.get_value("Employee Onboarding", hub.name, "onboarding_application"), form
		)
		self.assertEqual(
			frappe.db.get_value("Employee Onboarding Application", form, "employee_onboarding"), hub.name
		)

	def test_a_cancelled_hire_is_deleted_from_the_onboarding_back_to_the_requisition(self):
		offer, hub, form = self.cancelled()
		frappe.delete_doc("Employee Onboarding", hub.name)
		frappe.delete_doc("Employee Onboarding Application", form)
		frappe.delete_doc("Job Offer", offer.name)
		frappe.delete_doc("Job Applicant", offer.job_applicant)
		opening = self.req.job_opening
		decide(self.req.name, "cancel", "ZZ not needed")
		frappe.delete_doc("Job Opening", opening)
		frappe.delete_doc("Job Requisition", self.req.name)
		self.assertFalse(frappe.db.exists("Job Requisition", self.req.name))

	def test_the_opening_of_a_live_requisition_stays(self):
		opening = self.req.job_opening
		with self.assertRaises(frappe.LinkExistsError):
			frappe.delete_doc("Job Opening", opening)
		self.assertEqual(frappe.db.get_value("Job Requisition", self.req.name, "job_opening"), opening)
		decide(self.req.name, "hold", "ZZ wait")
		with self.assertRaises(frappe.LinkExistsError):
			frappe.delete_doc("Job Opening", opening)

	def test_an_opening_closed_with_nobody_hired_is_deleted_then_its_requisition(self):
		opening = frappe.get_doc("Job Opening", self.req.job_opening)
		opening.status = "Closed"
		opening.save()
		# nobody joined, so the requisition is not filled: it still hires until it is cancelled
		self.assertEqual(frappe.db.get_value("Job Requisition", self.req.name, "status"), "Open & Approved")
		with self.assertRaises(frappe.LinkExistsError):
			frappe.delete_doc("Job Opening", opening.name)
		decide(self.req.name, "cancel", "ZZ not needed")
		frappe.delete_doc("Job Opening", opening.name)
		frappe.delete_doc("Job Requisition", self.req.name)
		self.assertFalse(frappe.db.exists("Job Requisition", self.req.name))

	def test_overdue_tasks_show_on_the_command_centre(self):
		_offer, hub = self.accepted()
		label = "Onboarding tasks overdue"

		def overdue():
			rows = command_centre._actions(command_centre.get_scope(company=self.company))
			return next((r["count"] for r in rows if r["label"] == label), 0)

		self.assertEqual(overdue(), 0)
		# a task that ran from three days ago to yesterday
		task = self.row(hub, "Canteen card").task
		frappe.db.set_value("Project", hub.project, "expected_start_date", add_days(today(), -3))
		frappe.db.set_value(
			"Task", task, {"exp_start_date": add_days(today(), -3), "exp_end_date": add_days(today(), -1)}
		)
		self.assertEqual(overdue(), 1)
		onboarding_hub.complete_task(task)
		self.assertEqual(overdue(), 0)
