# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A KRA is a piece of work, and the approved KRA Assignment says who does it (hr/work.py).
Jobs, targets and leave cover follow it."""

from datetime import date
from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, get_first_day, getdate, today

from indian_hrms_compliance import api
from indian_hrms_compliance.api.accountability import compute_accountability
from indian_hrms_compliance.api.kra_tasks import save_hrms_task
from indian_hrms_compliance.hr import approvers, salary_approval, work
from indian_hrms_compliance.hr.doctype.hrms_task import hrms_task
from indian_hrms_compliance.hr.doctype.org_integrity_finding import org_integrity_finding as findings
from indian_hrms_compliance.hr.kpi import compute_kpis
from indian_hrms_compliance.patches.v15_0 import work_by_kra
from indian_hrms_compliance.tests.test_approvers import ApproverFixtures
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MANAGER, MD, PLAIN

SHEET = work.ASSIGNMENT
ANNA, BINA, CARL = (f"work.{name}@example.com" for name in ("anna", "bina", "carl"))
JUNE = ("2025-06-01", "2025-06-30")
OTHER_COMPANY = "ZZ Work Other"


class WorkFixtures(ApproverFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# others on the site who hold the roles would be asked as well
		for role, keep in (("Hiring Approver", MD), ("HR Manager", HR_HEAD)):
			frappe.db.delete(
				"Has Role", {"role": role, "parenttype": "User", "parent": ("not in", (keep, "Administrator"))}
			)
		cls.title = cls.designation("ZZ Accounts Executive")
		for user in (ANNA, BINA, CARL):
			cls.user(user, ["Employee"])
		cls.anna, cls.bina, cls.carl = (
			cls.employee(f"ZZ {user[5:9].title()}", cls.dept, cls.title, cls.manager, user)
			for user in (ANNA, BINA, CARL)
		)
		cls.gst, cls.tds, cls.bills = (cls.kra(title) for title in ("ZZ GST", "ZZ TDS", "ZZ Billing"))
		frappe.clear_cache()

	@classmethod
	def kra(cls, title, **extra):
		return (
			frappe.get_doc(
				{
					"doctype": "KRA",
					"title": title,
					"company": cls.company,
					"status": "Active",
					"dri": cls.manager,
					**extra,
				}
			)
			.insert()
			.name
		)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		frappe.flags.check_salary_approval = False
		commit = patch.object(frappe.db, "commit")  # the inbox and the nightly jobs commit
		commit.start()
		self.addCleanup(commit.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.flags.check_salary_approval = False
		super().tearDown()

	# ----------------------------------------------------------------- helpers
	def sheet(self, employee, kras, from_date="2025-01-01", submit=True, targets=None, backup=None):
		"""``kras``: {kra: weight}."""
		doc = frappe.get_doc(
			{
				"doctype": SHEET,
				"employee": employee,
				"from_date": from_date,
				"kras": [{"kra": k, "weight": w, "backup": backup} for k, w in kras.items()],
				"targets": [{"task": t, "target_value": v} for t, v in (targets or {}).items()],
			}
		).insert()
		if submit:
			doc.submit()
		return doc

	def other_company(self):
		if not frappe.db.exists("Company", OTHER_COMPANY):
			doc = frappe.new_doc("Company")
			doc.update({"company_name": OTHER_COMPANY, "abbr": "ZZWO", "default_currency": "INR"})
			doc.name = OTHER_COMPANY
			doc.db_insert()
		return OTHER_COMPANY

	def job(self, kra=None, **values):
		return frappe.get_doc(
			{
				"doctype": "HRMS Task",
				"task_name": "ZZ Reconcile",
				"kra": kra or self.gst,
				"status": "Active",
				"effective_from": "2025-01-01",
				"frequency": "Monthly",
				"completion_type": "Checkbox",
				"task_owner": "Administrator",
				**values,
			}
		).insert()

	def night(self, day, kras=None):
		"""The nightly job of that day, for the jobs of this test only."""
		return hrms_task.instantiate_due_tasks(day, kras or [self.gst, self.tds, self.bills])

	def given(self, job, **filters):
		rows = frappe.get_all(
			"Goal", filters={"task_template": job.name, **filters}, pluck="employee", order_by="due_date, employee"
		)
		return sorted(rows)

	def refused(self, fn, *args, says=None, exc=frappe.ValidationError, **kw):
		with self.assertRaises(exc) as caught:
			fn(*args, **kw)
		if says:
			self.assertIn(says, str(caught.exception))


class TestKRA(WorkFixtures):
	def test_two_companies_may_have_the_same_work(self):
		self.assertEqual(self.gst, "ZZ GST")
		self.refused(self.kra, " ZZ  GST ", says="has this KRA already")
		other = self.other_company()
		twin = self.kra("ZZ GST", company=other, dri=None, status="Archived")
		self.assertEqual(twin, "ZZ GST - ZZWO")

	def test_work_in_use_is_not_archived(self):
		self.sheet(self.anna, {self.tds: 100}, add_days(today(), 20))
		doc = frappe.get_doc("KRA", self.tds)
		doc.status = "Archived"
		self.refused(doc.save, says="Take it off their KRA Assignment")
		job = self.job(self.bills)
		doc = frappe.get_doc("KRA", self.bills)
		doc.status = "Archived"
		self.refused(doc.save, says="Retire them first")
		job.status = "Retired"
		job.save()
		doc.reload()
		doc.status = "Archived"
		doc.save()

	def test_the_form_shows_who_and_what(self):
		self.sheet(self.anna, {self.gst: 100}, backup=self.bina)
		job = self.job()
		shown = frappe.get_doc("KRA", self.gst).who_and_what()
		self.assertEqual([(r.employee, r.weight) for r in shown["holders"]], [(self.anna, 100)])
		self.assertTrue(shown["holders"][0].backup_name)
		self.assertEqual([r.name for r in shown["jobs"]], [job.name])


class TestAssignment(WorkFixtures):
	def test_only_work_of_the_company_once_with_all_the_weight(self):
		self.refused(self.sheet, self.anna, {self.gst: 60, self.tds: 30}, says="90%, not 100%")
		self.refused(self.sheet, self.anna, {self.gst: 100, self.tds: 0}, says="Give a weight in row 2")
		self.refused(self.sheet, self.anna, {}, says="Choose the KRAs")
		doc = frappe.get_doc(
			{
				"doctype": SHEET,
				"employee": self.anna,
				"from_date": "2025-01-01",
				"kras": [{"kra": self.gst, "weight": 50}, {"kra": self.gst, "weight": 50}],
			}
		)
		self.refused(doc.insert, says="there twice")
		frappe.db.set_value("KRA", self.tds, "status", "Archived")
		self.refused(self.sheet, self.anna, {self.tds: 100}, says="archived")
		other = self.kra("ZZ GST", company=self.other_company(), dri=None, status="Archived")
		self.refused(self.sheet, self.anna, {other: 100}, says="is not a KRA of")
		self.refused(self.sheet, self.anna, {self.gst: 100}, backup=self.anna, says="another active employee")
		# a draft may be unfinished
		self.assertEqual(self.sheet(self.anna, {self.gst: 60}, submit=False).total_weight, 60)

	def test_the_latest_one_that_started_counts(self):
		first = self.sheet(self.anna, {self.gst: 100})
		self.refused(self.sheet, self.anna, {self.tds: 100}, "2025-01-01", says="Choose a later date")
		self.refused(self.sheet, self.anna, {self.tds: 100}, "2025-03-01", says="are fixed")
		start = getdate(today())
		second = self.sheet(self.anna, {self.tds: 100}, start)
		self.assertEqual(work.in_force(add_days(start, -1), [self.anna])[self.anna].name, first.name)
		self.assertEqual(work.in_force(start, [self.anna])[self.anna].name, second.name)
		self.assertEqual((work.holders(self.gst), work.holders(self.tds)), ([], [self.anna]))
		second.cancel()
		self.assertEqual((work.holders(self.gst), work.holders(self.tds)), ([self.anna], []))

	def test_scores_already_fixed_are_not_touched(self):
		self.assertEqual(work.first_open_day("2025-06-04"), date(2025, 5, 1))
		self.assertEqual(work.first_open_day("2025-06-05"), date(2025, 6, 1))

	def test_whoever_left_holds_nothing(self):
		self.sheet(self.anna, {self.gst: 100})
		frappe.db.set_value("Employee", self.anna, "status", "Left")
		self.assertEqual(work.holders(self.gst), [])

	def test_all_work_can_be_taken_from_somebody(self):
		self.sheet(self.anna, {self.gst: 100})
		self.sheet(self.anna, {}, today())
		self.assertEqual(work.holders(self.gst), [])

	def test_who_answers_for_it(self):
		self.assertEqual(work.responsible(self.gst), self.manager)  # nobody does it: the accountable one
		self.sheet(self.bina, {self.gst: 100}, "2025-02-01")
		self.sheet(self.anna, {self.gst: 100}, "2025-03-01")
		self.assertEqual(work.holders(self.gst), [self.bina, self.anna])
		self.assertEqual(work.responsible(self.gst), self.bina)
		# a new assignment with the same work goes on from the old one
		self.sheet(self.bina, {self.gst: 50, self.tds: 50}, today())
		self.assertEqual(work.holders(self.gst), [self.bina, self.anna])
		frappe.db.set_value("KRA", self.gst, "dri", self.anna)
		self.assertEqual(work.responsible(self.gst), self.anna)
		frappe.db.set_value("KRA", self.tds, "dri", None)
		self.assertIsNone(work.responsible(self.tds, "2025-02-01"))

	def test_targets_belong_to_the_work(self):
		number = self.job(completion_type="Numeric Entry", target_value=100, measurement_unit="bills")
		tick = self.job(self.tds, task_name="ZZ Tick")
		doc = self.sheet(self.anna, {self.gst: 100}, targets={number.name: 80, tick.name: 5}, submit=False)
		self.assertEqual(
			[(r.task_name, r.standard_target, r.target_value) for r in doc.targets], [("ZZ Reconcile", 100, 80)]
		)
		doc.append("targets", {"task": number.name, "target_value": 70})
		self.refused(doc.save, says="two targets")
		doc.reload()
		doc.append("kras", {"kra": self.tds, "weight": 0})
		doc.append("targets", {"task": tick.name, "target_value": 5})
		self.refused(doc.save, says="does not ask for a number")


class TestApproval(WorkFixtures):
	def setUp(self):
		super().setUp()
		frappe.flags.check_salary_approval = True

	def prepared(self, by=HR_EXEC, employee=None):
		frappe.set_user(by)
		doc = self.sheet(employee or self.anna, {self.gst: 60, self.tds: 40}, submit=False)
		salary_approval.send_for_approval(SHEET, doc.name)
		return doc.reload()

	def approve(self, doc, by):
		frappe.set_user(by)
		salary_approval.approve(SHEET, doc.name)
		return doc.reload()

	def test_hr_prepares_and_the_hr_head_approves(self):
		doc = self.prepared()
		self.assertEqual(doc.approval_status, "Pending Approval")
		for user in (HR_EXEC, MD, MANAGER, PLAIN, ANNA):
			frappe.set_user(user)
			self.refused(salary_approval.approve, SHEET, doc.name, exc=frappe.PermissionError)
		self.approve(doc, HR_HEAD)
		self.assertEqual((doc.docstatus, doc.approved_by), (1, HR_HEAD))
		asked = {"to_user": ANNA, "reference_document_name": doc.name}
		self.assertIn("accept it in the app", frappe.db.get_value("PWA Notification", asked, "message"))

	def test_nothing_unfinished_is_sent(self):
		frappe.set_user(HR_EXEC)
		doc = self.sheet(self.anna, {self.gst: 60}, submit=False)
		self.refused(salary_approval.send_for_approval, SHEET, doc.name, says="60%, not 100%")

	def test_the_md_stands_in_when_the_hr_head_prepared_it(self):
		doc = self.prepared(by=HR_HEAD)
		self.refused(self.approve, doc, HR_HEAD, exc=frappe.PermissionError)
		self.approve(doc, MD)
		self.assertEqual(doc.approved_by, MD)

	def test_nobody_approves_their_own_work(self):
		head = self.employee("ZZ Head", self.dept, self.op, self.manager, HR_HEAD, create_user_permission=0)
		own = self.prepared(employee=head)
		self.assertIn("your own work", salary_approval.why_not(own, HR_HEAD))
		self.refused(self.approve, own, HR_HEAD, says="about yourself", exc=frappe.PermissionError)
		self.approve(own, MD)

	def test_hr_cannot_submit_change_or_cancel_it_alone(self):
		doc = self.prepared()
		self.refused(frappe.get_doc(SHEET, doc.name).submit, exc=frappe.PermissionError)
		self.approve(doc, HR_HEAD)
		frappe.set_user(HR_EXEC)
		self.refused(frappe.get_doc(SHEET, doc.name).cancel, exc=frappe.PermissionError)
		frappe.set_user(HR_HEAD)
		changed = frappe.get_doc(SHEET, doc.name)
		changed.kras[0].weight = 10
		self.refused(changed.save, exc=frappe.UpdateAfterSubmitError)

	def test_it_waits_in_the_inbox_with_what_changes(self):
		self.sheet_of_before()
		doc = self.prepared_for(self.bina)
		frappe.set_user(HR_HEAD)
		row = next(r for r in salary_approval.waiting_for(HR_HEAD) if r["name"] == doc.name)
		self.assertEqual((row["category"], row["title"]), ("Task", "Work: ZZ Bina"))
		self.assertIn("ZZ GST 100%", row["subtitle"])
		self.assertIn("ZZ TDS 100%", row["subtitle"])
		self.assertIn(doc.name, [r["name"] for r in api.get_pending_approvals()])
		api.approve_request(SHEET, doc.name)
		self.assertEqual(frappe.db.get_value(SHEET, doc.name, "docstatus"), 1)

	def sheet_of_before(self):
		frappe.flags.check_salary_approval = False
		self.sheet(self.bina, {self.tds: 100})
		frappe.flags.check_salary_approval = True

	def prepared_for(self, employee):
		frappe.set_user(HR_EXEC)
		doc = self.sheet(employee, {self.gst: 100}, today(), submit=False)
		salary_approval.send_for_approval(SHEET, doc.name)
		return doc.reload()

	def test_hr_settings_names_the_approvers(self):
		self.assertEqual(set(approvers.roles(approvers.WORK)), {"HR Manager"})

	def test_the_employee_accepts_and_nobody_else(self):
		doc = self.approve(self.prepared(), HR_HEAD)
		self.assertEqual([r.name for r in work.to_accept(self.anna)], [doc.name])
		for user in (HR_HEAD, BINA, MANAGER):
			frappe.set_user(user)
			self.refused(work.accept, doc.name, exc=frappe.PermissionError)
		frappe.set_user(ANNA)
		work.accept(doc.name)
		self.assertTrue(doc.reload().accepted_on)
		self.assertEqual(work.to_accept(self.anna), [])

	def test_who_may_read_it(self):
		doc = self.approve(self.prepared(), HR_HEAD)
		for user, may in ((ANNA, True), (MANAGER, True), (BINA, False), (PLAIN, False), (MD, True)):
			self.assertEqual(bool(frappe.has_permission(SHEET, "read", doc.name, user=user)), may, user)


class TestJobs(WorkFixtures):
	def test_a_job_follows_its_kra_unless_a_rule_is_given(self):
		job = self.job()
		self.assertEqual((job.done_by, job.company), ("KRA Holders", self.company))
		ruled = self.job(task_name="ZZ Ruled", company=self.company, assigned_to_designation=self.title)
		self.assertEqual(ruled.done_by, "By Rule")
		ruled.done_by = "KRA Holders"
		ruled.save()
		self.assertFalse(ruled.assigned_to_designation)
		self.refused(self.job, done_by="By Rule", says="Choose the rule")

	def test_only_the_holders_get_it(self):
		job = self.job()
		self.night("2025-06-10")
		self.assertEqual(self.given(job), [])  # same designation, but nobody has the KRA
		self.sheet(self.anna, {self.gst: 60, self.tds: 40})
		self.sheet(self.bina, {self.tds: 100})
		self.night("2025-06-10")
		self.assertEqual(self.given(job), [self.anna])

	def test_only_the_hr_head_makes_a_job_active(self):
		frappe.set_user(HR_EXEC)
		self.refused(self.job, exc=frappe.PermissionError)
		job = self.job(status="Draft")
		job.status = "Active"
		self.refused(job.save, says="HR Manager", exc=frappe.PermissionError)
		frappe.set_user(HR_HEAD)
		job.reload()
		job.status = "Active"
		job.save()
		frappe.set_user(HR_EXEC)
		job.reload()
		job.target_value = 5
		self.refused(job.save, exc=frappe.PermissionError)
		job.reload()
		job.status = "Paused"
		self.refused(job.save, exc=frappe.PermissionError)

	def test_open_work_goes_to_the_new_holder(self):
		job = self.job()
		start = getdate(get_first_day(today()))
		self.sheet(self.anna, {self.gst: 100}, add_months(start, -3))
		self.night(start)
		self.assertEqual(self.given(job), [self.anna])
		# from now on the work is somebody else's
		self.sheet(self.anna, {self.tds: 100}, start)
		self.sheet(self.bina, {self.gst: 100}, start)
		self.night(start)
		self.assertEqual(self.given(job), [self.bina])

	def test_work_started_stays_and_is_not_asked_twice(self):
		job = self.job()
		start = getdate(get_first_day(today()))
		self.sheet(self.anna, {self.gst: 100}, add_months(start, -3))
		self.night(start)
		frappe.db.set_value("Goal", {"task_template": job.name}, "task_notes", "half done")
		self.sheet(self.anna, {self.tds: 100}, add_days(start, 1))
		self.sheet(self.bina, {self.gst: 100}, add_days(start, 1))
		self.night(add_days(start, 1))
		self.assertEqual(self.given(job), [self.anna])
		# somebody who joins the work of a third is asked for theirs
		self.sheet(self.carl, {self.gst: 100}, add_months(start, -2))
		self.night(add_days(start, 1))
		self.assertEqual(self.given(job), [self.anna, self.carl])

	def test_work_is_never_left_with_nobody(self):
		job = self.job()
		start = getdate(get_first_day(today()))
		self.sheet(self.anna, {self.gst: 100}, add_months(start, -3))
		self.night(start)
		self.sheet(self.anna, {self.tds: 100}, start)
		self.night(start)
		self.assertEqual(self.given(job), [self.manager])  # who is accountable for the KRA
		self.sheet(self.bina, {self.gst: 100}, start)
		self.night(start)
		self.assertEqual(self.given(job), [self.bina])

	def test_with_nobody_to_give_it_to_it_stays(self):
		job = self.job()
		start = getdate(get_first_day(today()))
		self.sheet(self.anna, {self.gst: 100}, add_months(start, -3))
		self.night(start)
		frappe.db.set_value("KRA", self.gst, "dri", None)
		self.sheet(self.anna, {self.tds: 100}, start)
		self.night(start)
		self.assertEqual(self.given(job), [self.anna])

	def test_hr_hears_of_work_nobody_does(self):
		def found():
			return {f["reference_name"]: f["detail"] for f in findings._check_kra_without_holder()}

		self.job()
		self.assertIn("given to nobody", found()[self.gst])
		self.assertNotIn(self.tds, found())  # no jobs
		first = self.sheet(self.anna, {self.gst: 100})
		self.assertNotIn(self.gst, found())
		self.sheet(self.anna, {self.tds: 100}, today())
		self.assertIn("accountable person", found()[self.gst])
		self.assertEqual(first.docstatus, 1)

	def test_a_leaver_shows_what_only_they_do(self):
		self.sheet(self.anna, {self.gst: 60, self.tds: 40})
		self.sheet(self.bina, {self.gst: 100})
		held = {row["name"]: row["others"] for row in compute_accountability(self.anna)["held_kras"]}
		self.assertEqual(held, {self.gst: 1, self.tds: 0})

	def test_an_approval_hands_the_work_over(self):
		self.sheet(self.anna, {self.gst: 100})
		with patch("frappe.enqueue") as enqueue:
			self.sheet(self.anna, {self.tds: 100}, today())
		call = next(c for c in enqueue.call_args_list if c.args and c.args[0].endswith("work.pass_on"))
		self.assertEqual(call.kwargs["kras"], sorted([self.gst, self.tds]))
		job = self.job(self.tds)
		work.pass_on([self.tds])
		self.assertEqual(self.given(job), [self.anna])

	def test_somebody_stands_in_during_leave(self):
		self.job()
		self.sheet(self.anna, {self.gst: 50, self.tds: 50}, backup=self.bina)
		self.assertEqual(hrms_task.cover_of(self.anna, self.gst, *JUNE), self.bina)
		with patch.object(hrms_task, "_away", side_effect=lambda people, *a: set(people)):
			self.assertEqual(hrms_task.cover_of(self.anna, self.gst, *JUNE), self.manager)
			covers = hrms_task._leave_covers([self.anna], *JUNE, self.gst)
			self.assertEqual(covers, {self.anna: self.manager})
		self.assertEqual(hrms_task.cover_of(self.anna, self.bills, *JUNE), self.manager)
		frappe.db.set_value("Employee", self.bina, "status", "Left")
		self.assertEqual(hrms_task.cover_of(self.anna, self.gst, *JUNE), self.manager)

	def test_leave_sends_open_work_to_the_backup(self):
		job, other = self.job(), self.job(self.bills, task_name="ZZ Bill", done_by="By Rule",
			company=self.company, assigned_to_designation=self.title)
		self.sheet(self.anna, {self.gst: 100}, backup=self.bina)
		self.night("2025-06-10")
		leave = frappe.new_doc("Leave Application")
		leave.update({"employee": self.anna, "status": "Approved", "from_date": JUNE[0], "to_date": "2025-07-31"})
		leave.delegate_tasks_for_leave_cover()

		def held(task):
			return frappe.db.get_value(
				"Goal", {"task_template": task.name, "delegated_from": self.anna}, "employee"
			)

		self.assertEqual((held(job), held(other)), (self.bina, self.manager))

	def test_a_task_that_changes_hands_twice_stays_theirs(self):
		job = self.job()
		self.sheet(self.anna, {self.gst: 100})
		self.night("2025-06-10")
		goal = frappe.db.get_value("Goal", {"task_template": job.name})
		frappe.set_user(MANAGER)
		api.reassign_task_instance(goal, self.manager)
		api.reassign_task_instance(goal, self.bina)
		row = frappe.db.get_value("Goal", goal, ["employee", "delegated_from"])
		self.assertEqual(row, (self.bina, self.anna))
		frappe.set_user("Administrator")
		self.night("2025-06-11")
		self.assertEqual(self.given(job), [self.bina])
		frappe.set_user(MANAGER)
		api.reassign_task_instance(goal, self.manager)
		api.reassign_task_instance(goal, self.anna)
		self.assertFalse(frappe.db.get_value("Goal", goal, "delegated_from"))


class TestWhatWasThereBefore(WorkFixtures):
	"""The patch carries the setup of before over."""

	def test_jobs_keep_their_rule_and_their_check(self):
		old = {}
		for proof in ("Form", "Approval Only", "Checkbox"):
			job = self.job(
				task_name=f"ZZ {proof}", company=self.company, assigned_to_designation=self.title
			)
			job.db_set({"done_by": None, "completion_type": proof})
			old[proof] = job.name
		work_by_kra.carry_over_jobs()
		self.assertEqual(
			{
				proof: tuple(
					frappe.db.get_value("HRMS Task", name, ["done_by", "completion_type", "requires_approval"])
				)
				for proof, name in old.items()
			},
			{
				"Form": ("By Rule", "Checkbox", 0),
				"Approval Only": ("By Rule", "Checkbox", 1),
				"Checkbox": ("By Rule", "Checkbox", 0),
			},
		)

	def test_open_tasks_get_the_target_of_their_job(self):
		job = self.job(completion_type="Numeric Entry", target_value=40)
		self.sheet(self.anna, {self.gst: 100})
		self.night("2025-06-10")
		frappe.db.set_value("Goal", {"task_template": job.name}, "target_value", 0)
		work_by_kra.carry_over_jobs()
		self.assertEqual(frappe.db.get_value("Goal", {"task_template": job.name}, "target_value"), 40)

	def test_a_designation_lists_what_its_appraisal_had(self):
		template = frappe.get_doc(
			{
				"doctype": "Appraisal Template",
				"template_title": "ZZ Accounts",
				"goals": [
					{"key_result_area": self.gst, "per_weightage": 70},
					{"key_result_area": self.tds, "per_weightage": 30},
				],
			}
		).insert()
		frappe.db.set_value("Designation", self.title, "appraisal_template", template.name)
		frappe.db.delete("Designation KRA")
		work_by_kra.list_work_of_designations()
		listed = [(r.kra, r.weight) for r in frappe.get_doc("Designation", self.title).kras]
		self.assertEqual(listed, [(self.gst, 70), (self.tds, 30)])
		work_by_kra.list_work_of_designations()  # not twice
		self.assertEqual(len(frappe.get_doc("Designation", self.title).kras), 2)


class TestTargets(WorkFixtures):
	def number(self, **values):
		return self.job(completion_type="Numeric Entry", target_value=100, **values)

	def done(self, job, value, day="2025-06-10"):
		self.night(day)
		goal = frappe.get_doc("Goal", {"task_template": job.name, "start_date": get_first_day(day)})
		goal.db_set(
			{
				"status": "Completed",
				"progress": 100,
				"submitted_at": f"{goal.due_date} 10:00:00",
				"numeric_value": value,
			}
		)
		return goal

	def test_each_person_has_their_own(self):
		job = self.number()
		self.sheet(self.anna, {self.gst: 100}, targets={job.name: 50})
		self.sheet(self.bina, {self.gst: 100})
		self.night("2025-06-10")
		targets = dict(
			frappe.get_all("Goal", {"task_template": job.name}, ["employee", "target_value"], as_list=True)
		)
		self.assertEqual(targets, {self.anna: 50, self.bina: 100})

	def test_a_new_target_leaves_what_was_given_out(self):
		job = self.number()
		self.sheet(self.anna, {self.gst: 100})
		self.done(job, 100)
		job.reload()
		job.target_value = 200
		job.save()
		kpi = compute_kpis([self.anna], *JUNE, job.name)[self.anna][job.name]
		self.assertEqual((kpi["target_value"], kpi["achievement_pct"]), (100, 100))
		self.done(job, 100, "2025-07-10")
		kpi = compute_kpis([self.anna], "2025-06-01", "2025-07-31", job.name)[self.anna][job.name]
		self.assertEqual((kpi["target_value"], kpi["actual_value"]), (300, 200))

	def test_the_last_target_counts_where_nothing_is_added_up(self):
		job = self.number(kpi_rollup_method="Latest")
		self.sheet(self.anna, {self.gst: 100})
		self.done(job, 50)
		frappe.db.set_value("HRMS Task", job.name, "target_value", 200)
		frappe.clear_document_cache("HRMS Task", job.name)
		self.done(job, 100, "2025-07-10")
		kpi = compute_kpis([self.anna], "2025-06-01", "2025-07-31", job.name)[self.anna][job.name]
		self.assertEqual((kpi["target_value"], kpi["achievement_pct"]), (200, 50))


class TestGivingWork(WorkFixtures):
	def list_work(self, *rows):
		doc = frappe.get_doc("Designation", self.title)
		doc.set("kras", [{"kra": kra, "weight": weight} for kra, weight in rows])
		doc.save()

	def test_a_joiner_gets_a_draft_of_what_everybody_does(self):
		self.list_work((self.gst, 0), (self.tds, 100))
		person = self.employee("ZZ Joiner", self.dept, self.title, self.manager)
		draft = frappe.get_doc(SHEET, {"employee": person})
		self.assertEqual((draft.docstatus, getdate(draft.from_date)), (0, date(2024, 1, 1)))
		self.assertEqual([(r.kra, r.weight) for r in draft.kras], [(self.tds, 100)])

	def test_no_draft_where_the_designation_lists_nothing(self):
		person = self.employee("ZZ Joiner", self.dept, self.title, self.manager)
		self.assertFalse(frappe.db.exists(SHEET, {"employee": person}))

	def test_a_draft_for_everybody_who_has_none(self):
		self.list_work((self.gst, 0), (self.tds, 0))
		self.sheet(self.anna, {self.gst: 100})
		made = work.draft_for_designation(self.title, self.company, "2025-06-01")["made"]
		people = frappe.get_all(SHEET, {"name": ("in", made)}, pluck="employee")
		self.assertEqual(set(people), {self.bina, self.carl})
		self.assertEqual(work.draft_for_designation(self.title, self.company, "2025-06-01")["made"], [])

	def test_handing_over_makes_both_drafts(self):
		self.sheet(self.anna, {self.gst: 50, self.tds: 30, self.bills: 20}, backup=self.carl)
		self.sheet(self.bina, {self.bills: 100})
		made = work.hand_over(self.gst, self.bina, today(), 30, self.anna)["made"]
		drafts = {d.employee: d for d in (frappe.get_doc(SHEET, name) for name in made)}
		self.assertEqual(
			{r.kra: r.weight for r in drafts[self.bina].kras}, {self.bills: 70, self.gst: 30}
		)
		self.assertEqual({r.kra: r.weight for r in drafts[self.anna].kras}, {self.tds: 60, self.bills: 40})
		self.assertEqual(drafts[self.anna].kras[0].backup, self.carl)
		self.assertEqual({d.docstatus for d in drafts.values()}, {0})
		self.refused(work.hand_over, self.gst, self.bina, today(), 30, says="has a draft already")

	def test_handing_over_to_somebody_who_does_it(self):
		self.sheet(self.anna, {self.gst: 100})
		self.refused(work.hand_over, self.gst, self.anna, today(), 30, says="does this work already")
		self.refused(work.hand_over, self.gst, self.bina, today(), 130, says="between 1 and 100")
		self.refused(work.hand_over, self.gst, self.bina, today(), 30, self.carl, says="does not do this work")

	def test_an_employee_gives_nobody_work(self):
		frappe.set_user(ANNA)
		self.refused(work.hand_over, self.gst, self.bina, today(), 30, exc=frappe.PermissionError)
		self.refused(work.draft_for_designation, self.title, self.company, today(), exc=frappe.PermissionError)
		self.refused(work.get_usual_work, self.anna, exc=frappe.PermissionError)

	def test_the_app_makes_a_job_for_the_holders(self):
		frappe.set_user(HR_HEAD)
		made = save_hrms_task(
			{
				"task_name": "ZZ App Job",
				"kra": self.gst,
				"company": self.company,
				"done_by": "KRA Holders",
				"frequency": "Monthly",
				"completion_type": "Numeric Entry",
				"target_value": 12,
				"status": "Active",
				"effective_from": "2025-01-01",
			}
		)
		row = frappe.db.get_value("HRMS Task", made["name"], ["done_by", "target_value"])
		self.assertEqual(row, ("KRA Holders", 12))
