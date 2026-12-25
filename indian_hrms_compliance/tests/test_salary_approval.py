# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Salary structures and the salary of an employee are prepared by one person and approved by
another (hr/salary_approval.py), whichever way they are submitted."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, now_datetime

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import approvers, salary_approval
from indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure import (
	create_salary_structure_assignment,
)
from indian_hrms_compliance.tests.pay_fixture import active_structure
from indian_hrms_compliance.tests.test_approvers import ApproverFixtures
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MD, PLAIN

STRUCTURE = "Salary Structure"
ASSIGNMENT = "Salary Structure Assignment"
HR_HEAD_TWO = "approve.head2@example.com"
MD_TWO = "approve.md2@example.com"
WAITING = "Pending Approval"


class SalaryFixtures(ApproverFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.structure = active_structure(cls.company)
		cls.user(HR_HEAD_TWO, ["HR Manager"])
		# others on the site who hold the roles would be asked as well
		for role, keep in (("Hiring Approver", (MD,)), ("HR Manager", (HR_HEAD, HR_HEAD_TWO))):
			frappe.db.delete(
				"Has Role",
				{"role": role, "parenttype": "User", "parent": ("not in", (*keep, "Administrator"))},
			)
		frappe.clear_cache()

	def setUp(self):
		super().setUp()
		self.person = self.employee("ZZ Paid", self.dept, self.op, self.manager)
		frappe.flags.check_salary_approval = True
		# the app's inbox commits: that would leave these people and roles on the site
		commit = patch.object(frappe.db, "commit")
		commit.start()
		self.addCleanup(commit.stop)

	def tearDown(self):
		frappe.flags.check_salary_approval = False
		frappe.flags.pop(salary_approval.FLAG, None)
		super().tearDown()

	# ----------------------------------------------------------------- helpers
	def assignment(self, by=HR_EXEC, employee=None, **extra):
		frappe.set_user(by)
		return frappe.get_doc(
			{
				"doctype": ASSIGNMENT,
				"employee": employee or self.person,
				"salary_structure": self.structure,
				"company": self.company,
				"currency": frappe.get_cached_value("Company", self.company, "default_currency"),
				"from_date": "2024-02-01",
				"base": 20000,
				**extra,
			}
		).insert()

	def new_structure(self, by=HR_EXEC, name="ZZ Approval Structure"):
		frappe.set_user(by)
		doc = frappe.copy_doc(frappe.get_doc(STRUCTURE, self.structure))
		doc.name = name
		doc.earnings[0].formula = "base\n* 1"  # typed on two lines
		return doc.insert()

	def sent(self, doc, by=None):
		frappe.set_user(by or doc.owner)
		salary_approval.send_for_approval(doc.doctype, doc.name)
		return doc.reload()

	def approve(self, doc, by):
		frappe.set_user(by)
		salary_approval.approve(doc.doctype, doc.name)
		return doc.reload()

	def refused(self, fn, *args, says=None, exc=frappe.ValidationError, **kw):
		with self.assertRaises(exc) as caught:
			fn(*args, **kw)
		if says:
			self.assertIn(says, str(caught.exception))

	def submit_as(self, doc, user):
		frappe.set_user(user)
		frappe.get_doc(doc.doctype, doc.name).submit()

	def status(self, doc):
		return tuple(frappe.db.get_value(doc.doctype, doc.name, ["docstatus", "approval_status"]))


class TestWhoApproves(SalaryFixtures):
	def test_the_settings_come_filled_in(self):
		self.assertEqual(set(approvers.roles(approvers.SALARY_STRUCTURE)), {"HR Manager"})
		self.assertEqual(set(approvers.roles(approvers.SALARY_ASSIGNMENT)), {"Hiring Approver"})

	def test_the_md_approves_a_salary(self):
		doc = self.sent(self.assignment())
		self.assertEqual((doc.approval_status, doc.sent_by), (WAITING, HR_EXEC))
		for user in (HR_EXEC, HR_HEAD, PLAIN):
			frappe.set_user(user)
			self.refused(salary_approval.approve, ASSIGNMENT, doc.name, exc=frappe.PermissionError)
		self.approve(doc, MD)
		self.assertEqual((doc.docstatus, doc.approval_status, doc.approved_by), (1, "Approved", MD))
		self.assertTrue(doc.approved_on)

	def test_the_hr_head_approves_a_structure(self):
		doc = self.sent(self.new_structure())
		frappe.set_user(MD)
		self.refused(
			salary_approval.approve, STRUCTURE, doc.name, says="HR Manager", exc=frappe.PermissionError
		)
		self.approve(doc, HR_HEAD)
		self.assertEqual((doc.docstatus, doc.approved_by), (1, HR_HEAD))

	def test_the_hr_head_does_not_approve_what_they_prepared_or_sent(self):
		own = self.sent(self.new_structure(by=HR_HEAD))
		self.refused(self.approve, own, HR_HEAD, says="You prepared this", exc=frappe.PermissionError)
		self.approve(own, HR_HEAD_TWO)
		passed_on = self.sent(self.new_structure(name="ZZ Approval Structure 2"), by=HR_HEAD)
		self.refused(self.approve, passed_on, HR_HEAD, says="You prepared this", exc=frappe.PermissionError)

	def test_the_md_stands_in_for_a_single_hr_head(self):
		frappe.get_doc("User", HR_HEAD_TWO).remove_roles("HR Manager")
		doc = self.sent(self.new_structure(by=HR_HEAD))
		self.assertEqual(salary_approval.deciders(doc), [MD])
		self.approve(doc, MD)
		self.assertEqual(doc.docstatus, 1)

	def test_the_md_approves_what_the_md_prepared(self):
		frappe.get_doc("User", MD).add_roles("HR User")
		doc = self.assignment(by=MD)
		self.submit_as(doc, MD)  # without sending it to themselves first
		self.assertEqual(self.status(doc), (1, "Approved"))

	def test_nobody_approves_their_own_salary(self):
		own = self.employee("ZZ MD", self.dept, self.lead, user_id=MD)
		doc = self.sent(self.assignment(employee=own))
		self.refused(self.approve, doc, MD, says="someone else", exc=frappe.PermissionError)
		self.assertIn("own salary", salary_approval.why_not(doc, MD))
		self.assertNotIn(MD, salary_approval.deciders(doc))
		self.approve(doc, HR_HEAD)  # stands in
		# a second MD comes before the HR Head
		frappe.set_user("Administrator")
		self.user(MD_TWO, ["Hiring Approver"])
		later = self.sent(self.assignment(employee=own, from_date="2024-03-01"))
		self.refused(self.approve, later, HR_HEAD, exc=frappe.PermissionError)
		self.approve(later, MD_TWO)

	def test_a_missing_role_is_named_and_nobody_takes_its_place(self):
		doc = self.assignment()
		frappe.set_user("Administrator")
		frappe.get_doc("User", MD).remove_roles("Hiring Approver")
		frappe.set_user(HR_EXEC)
		self.refused(salary_approval.send_for_approval, ASSIGNMENT, doc.name, says="Hiring Approver")
		self.assertEqual(self.status(doc), (0, "Draft"))

	def test_another_role_chosen_in_the_settings_approves(self):
		self.choose(approvers.SALARY_ASSIGNMENT, "HR Manager")
		doc = self.sent(self.assignment())
		self.refused(self.approve, doc, MD, exc=frappe.PermissionError)
		self.approve(doc, HR_HEAD)
		self.assertEqual(doc.approved_by, HR_HEAD)

	def test_an_impersonated_login_does_not_approve(self):
		doc = self.sent(self.assignment())
		frappe.set_user(MD)
		with patch.dict(frappe.session.data, {"impersonated_by": "Administrator"}):
			self.refused(
				salary_approval.approve, ASSIGNMENT, doc.name, says="own login", exc=frappe.PermissionError
			)

	def test_administrator_is_no_approver(self):
		doc, structure = self.sent(self.assignment()), self.sent(self.new_structure())
		frappe.set_user("Administrator")
		# as on a site where ERPNext gave Administrator every role
		admin = frappe.get_doc("User", "Administrator")
		admin.add_roles("HR Manager", "Hiring Approver")
		for waiting in (doc, structure):
			self.refused(self.submit_as, waiting, "Administrator", exc=frappe.PermissionError)
		self.assertEqual(salary_approval.waiting_for("Administrator"), [])


class TestEveryWayIn(SalaryFixtures):
	def test_the_submit_button_and_the_api_need_the_approval(self):
		doc = self.assignment()
		for user in (HR_EXEC, HR_HEAD):
			self.refused(self.submit_as, doc, user, exc=frappe.PermissionError)
		frappe.set_user(HR_HEAD)
		typed = {**frappe.copy_doc(doc).as_dict(), "from_date": "2024-05-01", "docstatus": 1}
		self.refused(frappe.client.insert, typed, exc=frappe.PermissionError)
		frappe.flags.in_import = True
		try:
			self.refused(self.submit_as, doc, HR_HEAD, exc=frappe.PermissionError)
		finally:
			frappe.flags.in_import = False
		self.assertEqual(self.status(doc), (0, "Draft"))

	def test_an_approver_submits_only_what_was_sent(self):
		doc = self.new_structure()
		self.refused(self.submit_as, doc, HR_HEAD, says="Send for Approval first")
		self.sent(doc)
		self.submit_as(doc, HR_HEAD)
		self.assertEqual(self.status(doc), (1, "Approved"))

	def test_a_change_in_the_same_save_is_not_approved(self):
		doc = self.sent(self.new_structure())
		frappe.set_user(HR_HEAD)
		doc = frappe.get_doc(STRUCTURE, doc.name)
		doc.earnings[0].formula = "base * 2"
		self.refused(doc.submit, says="not what was sent")

	def test_the_approval_is_not_typed_in(self):
		doc = self.assignment(approval_status="Approved", approved_by=MD)
		self.assertEqual((doc.approval_status, doc.approved_by), ("Draft", None))
		doc.approval_status, doc.sent_by = WAITING, HR_HEAD
		doc.save()
		self.assertEqual((doc.approval_status, doc.sent_by), ("Draft", None))
		frappe.client.set_value(ASSIGNMENT, doc.name, "approval_status", WAITING)
		self.assertEqual(self.status(doc), (0, "Draft"))

	def test_a_change_after_sending_takes_it_back(self):
		doc = self.sent(self.assignment())
		doc.save()
		self.assertEqual(self.status(doc), (0, WAITING))
		doc.base = 90000
		doc.save()
		self.assertEqual(self.status(doc), (0, "Draft"))
		structure = self.sent(self.new_structure())
		structure.save()
		self.assertEqual(self.status(structure), (0, WAITING))
		structure.earnings[0].formula = "base * 2"
		structure.save()
		self.assertEqual(self.status(structure), (0, "Draft"))

	def test_a_row_is_not_changed_past_its_document(self):
		doc = self.sent(self.new_structure())
		row = doc.earnings[0]
		says = "on the Salary Structure itself"
		frappe.set_user(HR_HEAD)
		self.refused(frappe.copy_doc(row).insert, says=says)
		self.refused(frappe.get_doc(row.doctype, row.name).save, says=says)
		self.refused(frappe.delete_doc, row.doctype, row.name, says=says)
		self.assertEqual(self.status(doc), (0, WAITING))
		# this one saves the structure with it
		frappe.client.set_value(row.doctype, row.name, "formula", "base * 2")
		self.assertEqual(self.status(doc), (0, "Draft"))

	def test_a_component_does_not_change_approved_pay_past_the_approver(self):
		approved = self.approve(self.sent(self.new_structure()), HR_HEAD)
		waiting = self.sent(self.new_structure(name="ZZ Approval Structure 2"))

		def push(user, *structures):
			frappe.set_user(user)
			component = frappe.get_doc("Salary Component", "Basic")
			component.amount_based_on_formula = 1
			component.update_salary_structures("formula", "base * 3", [doc.name for doc in structures])

		self.refused(push, HR_EXEC, approved, says="is approved", exc=frappe.PermissionError)
		self.assertNotEqual(approved.reload().earnings[0].formula, "base * 3")
		push(HR_EXEC, waiting)
		self.assertEqual(self.status(waiting), (0, "Draft"))
		push(HR_HEAD, approved)
		self.assertEqual(approved.reload().earnings[0].formula, "base * 3")

	def test_a_structure_is_not_merged_into_another(self):
		doc = self.new_structure()
		frappe.set_user("Administrator")
		self.refused(frappe.rename_doc, STRUCTURE, doc.name, self.structure, merge=True, says="not merged")

	def test_the_form_the_approver_saw_is_what_is_approved(self):
		doc = self.sent(self.assignment())
		frappe.set_user(MD)
		self.refused(
			salary_approval.approve,
			ASSIGNMENT,
			doc.name,
			modified=str(add_days(now_datetime(), -1)),
			says="Reload",
		)
		salary_approval.approve(ASSIGNMENT, doc.name, modified=str(doc.modified))
		self.assertEqual(self.status(doc), (1, "Approved"))

	def test_an_amendment_starts_again(self):
		doc = self.approve(self.sent(self.assignment()), MD)
		frappe.set_user(MD)
		doc.flags.ignore_permissions = True
		doc.cancel()
		frappe.set_user(HR_HEAD)
		again = frappe.copy_doc(doc, ignore_no_copy=False)  # as a client may post it
		again.docstatus = 0
		again.amended_from = doc.name
		again.insert()
		self.assertEqual(self.status(again), (0, "Draft"))
		self.assertFalse(again.approved_by or again.sent_by)

	def test_a_repair_from_the_bench_is_let_through(self):
		doc = self.assignment()
		frappe.set_user("Administrator")
		with salary_approval.approved_elsewhere():
			frappe.get_doc(ASSIGNMENT, doc.name).submit()
		self.assertEqual(doc.reload().docstatus, 1)
		self.assertFalse(frappe.flags.get(salary_approval.FLAG))


class TestAfterTheApproval(SalaryFixtures):
	def setUp(self):
		super().setUp()
		self.doc = self.approve(self.sent(self.assignment()), MD)

	def change(self, user, **values):
		frappe.set_user(user)
		doc = frappe.get_doc(self.doc.doctype, self.doc.name)
		doc.update(values)
		doc.save()

	def test_hr_neither_cancels_nor_changes_the_pay(self):
		for user in (HR_HEAD, "Administrator"):
			frappe.set_user(user)
			self.refused(frappe.get_doc(ASSIGNMENT, self.doc.name).cancel, exc=frappe.PermissionError)
		self.refused(self.change, HR_HEAD, ctc=999999, exc=frappe.PermissionError)
		self.assertEqual(self.status(self.doc), (1, "Approved"))

	def test_the_md_cancels_it(self):
		frappe.set_user(HR_HEAD)
		self.refused(salary_approval.cancel, ASSIGNMENT, self.doc.name, "No", exc=frappe.PermissionError)
		frappe.set_user(MD)
		self.refused(salary_approval.cancel, ASSIGNMENT, self.doc.name, " ", says="why")
		salary_approval.cancel(ASSIGNMENT, self.doc.name, "Wrong base")
		self.assertEqual(self.doc.reload().docstatus, 2)

	def test_the_hr_head_corrects_the_opening_figures(self):
		self.refused(self.change, HR_EXEC, tax_deducted_till_date=500, exc=frappe.PermissionError)
		self.change(HR_HEAD, tax_deducted_till_date=500, taxable_earnings_till_date=9000)
		self.assertEqual(flt(frappe.db.get_value(ASSIGNMENT, self.doc.name, "tax_deducted_till_date")), 500)

	def test_cost_centres_are_no_pay(self):
		centre = frappe.db.get_value("Cost Center", {"company": self.company, "is_group": 0})
		self.change(HR_HEAD, payroll_cost_centers=[{"cost_center": centre, "percentage": 100}])
		self.assertEqual(self.status(self.doc), (1, "Approved"))

	def test_an_approved_structure_is_closed_by_the_hr_head(self):
		self.doc = self.approve(self.sent(self.new_structure()), HR_HEAD)
		self.refused(self.change, HR_EXEC, is_active="No", exc=frappe.PermissionError)
		head = frappe.get_doc({"doctype": "Letter Head", "letter_head_name": "ZZ Head", "content": "ZZ"})
		self.change(HR_EXEC, letter_head=head.insert(ignore_permissions=True).name)
		self.change(HR_HEAD, is_active="No")
		self.assertEqual(frappe.db.get_value(STRUCTURE, self.doc.name, "is_active"), "No")


class TestTheActions(SalaryFixtures):
	def test_a_rejection_needs_a_reason_and_goes_back_to_hr(self):
		doc = self.sent(self.assignment())
		frappe.set_user(MD)
		self.refused(salary_approval.reject, ASSIGNMENT, doc.name, " ", says="reason")
		told = []
		with patch.object(
			salary_approval, "_tell", side_effect=lambda user, text, d: told.append((user, text))
		):
			salary_approval.reject(ASSIGNMENT, doc.name, "Above the band")
		self.assertEqual([user for user, text in told], [HR_EXEC])
		self.assertIn("Above the band", told[0][1])
		doc.reload()
		self.assertEqual((doc.approval_status, doc.approval_note), ("Rejected", "Above the band"))
		self.sent(doc)
		self.assertEqual((doc.approval_status, doc.approval_note), (WAITING, None))
		self.assertTrue(
			frappe.db.exists("Comment", {"reference_name": doc.name, "content": ("like", "%Above the band%")})
		)

	def test_hr_does_not_reject(self):
		doc = self.sent(self.assignment())
		frappe.set_user(HR_HEAD)
		self.refused(salary_approval.reject, ASSIGNMENT, doc.name, "No", exc=frappe.PermissionError)

	def test_sending_needs_the_right_to_write(self):
		doc = self.assignment()
		for user in (MD, PLAIN):
			frappe.set_user(user)
			self.refused(salary_approval.send_for_approval, ASSIGNMENT, doc.name, exc=frappe.PermissionError)

	def test_several_at_once_say_which_did_not_work(self):
		other = self.employee("ZZ Paid Two", self.dept, self.op, self.manager)
		good, draft = self.sent(self.assignment()), self.assignment(employee=other)
		frappe.set_user(MD)
		out = salary_approval.approve(ASSIGNMENT, [good.name, "ZZ-NONE", good.name])
		self.assertEqual(out["done"], [good.name])
		self.assertEqual([row["name"] for row in out["failed"]], ["ZZ-NONE"])
		self.refused(salary_approval.reject, ASSIGNMENT, draft.name, "No", says="not waiting")
		self.refused(salary_approval.approve, ASSIGNMENT, [f"ZZ-{i}" for i in range(51)], says="Choose 1 to")
		self.refused(salary_approval.approve, "Salary Slip", good.name, says="Unsupported")

	def test_one_message_for_many_documents(self):
		other = self.employee("ZZ Paid Two", self.dept, self.op, self.manager)
		names = [self.assignment().name, self.assignment(employee=other).name]
		told = []
		frappe.set_user(HR_EXEC)
		with patch.object(
			salary_approval, "_tell", side_effect=lambda user, text, d: told.append((user, text))
		):
			salary_approval.send_for_approval(ASSIGNMENT, frappe.as_json(names))
		self.assertEqual([user for user, text in told], [MD])
		self.assertIn("2 documents", told[0][1])

	def test_what_the_form_shows(self):
		doc = self.assignment()

		def shown(user):
			frappe.set_user(user)
			fresh = frappe.get_doc(ASSIGNMENT, doc.name)
			fresh.run_method("onload")
			return fresh.get_onload("salary_approval")

		state = shown(HR_EXEC)
		self.assertEqual((state["may_send"], state["may_approve"], state["may_decide"]), (True, False, False))
		self.assertEqual(state["approvers"], [frappe.utils.get_fullname(MD)])
		self.assertIn("No earlier salary", state["change"])
		self.sent(doc)
		self.assertFalse(shown(HR_EXEC)["may_send"])
		state = shown(MD)
		self.assertTrue(state["may_approve"] and state["may_decide"])

	def test_a_raise_shows_its_step(self):
		self.approve(self.sent(self.assignment()), MD)
		later = self.assignment(from_date="2024-06-01", base=22000)
		self.assertIn("+10.0%", salary_approval.pay_change(later))

	def test_the_app_shows_it_to_the_approver_only(self):
		doc = self.sent(self.assignment())
		structure = self.sent(self.new_structure())

		def inbox(user):
			frappe.set_user(user)
			return {row["name"] for row in api._pending_salary_approvals(user)} & {doc.name, structure.name}

		self.assertIn("Earnings: Basic. Deductions: Provident Fund", salary_approval._what_is_in(structure))
		self.assertEqual(inbox(MD), {doc.name})
		self.assertEqual(inbox(HR_HEAD), {structure.name})
		self.assertEqual(inbox(HR_EXEC), set())
		self.assertEqual(inbox(PLAIN), set())

	def test_the_app_approves_and_rejects(self):
		doc = self.sent(self.assignment())
		frappe.set_user(HR_HEAD)
		self.refused(api.approve_request, ASSIGNMENT, doc.name, exc=frappe.PermissionError)
		frappe.set_user(MD)
		api.approve_request(ASSIGNMENT, doc.name)
		self.assertEqual(self.status(doc), (1, "Approved"))
		structure = self.sent(self.new_structure())
		frappe.set_user(HR_HEAD)
		api.reject_request(STRUCTURE, structure.name, "Wrong PF row")
		self.assertEqual(self.status(structure), (0, "Rejected"))


class TestAssignmentsMadeByCode(SalaryFixtures):
	def make(self, user):
		currency = frappe.get_cached_value("Company", self.company, "default_currency")
		payable = frappe.db.get_value(
			"Account",
			{
				"company": self.company,
				"root_type": "Liability",
				"is_group": 0,
				"account_currency": currency,
				"account_type": ("!=", "Payable"),
			},
		)
		frappe.set_user(user)
		return create_salary_structure_assignment(
			employee=self.person,
			salary_structure=self.structure,
			company=self.company,
			currency=currency,
			payroll_payable_account=payable,
			from_date="2024-02-01",
			base=20000,
		)

	def test_a_bulk_assignment_waits_for_the_md(self):
		doc = self.make(HR_EXEC)
		self.assertEqual(self.status(doc), (0, WAITING))
		told = []
		with patch.object(salary_approval, "_tell", side_effect=lambda user, text, d: told.append(user)):
			salary_approval.tell_made([doc])
		self.assertEqual(told, [MD])

	def test_the_md_assigns_at_once(self):
		frappe.get_doc("User", MD).add_roles("HR User")
		self.assertEqual(self.status(self.make(MD)), (1, "Approved"))

	# ----------------------------------------------------------------- joiners
	def offer(self, **extra):
		"""The parts of an accepted offer that matter here."""
		doc = frappe.new_doc("Job Offer")
		doc.update(
			{
				"applicant_name": "ZZ Joiner",
				"docstatus": 1,
				"status": "Accepted",
				"company": self.company,
				"salary_structure": self.structure,
				"base": 20000,
				"date_of_joining": "2024-02-01",
				"band_ceiling": 25000,
				"above_band": 0,
				"job_requisition": self.approved().name,
				**extra,
			}
		)
		doc.name = "ZZ-OFFER-" + frappe.generate_hash(length=6)
		doc.db_insert()
		return doc.name

	def joined(self, job_offer, **extra):
		doc = self.assignment(**extra)
		return doc, salary_approval.assign_joiner(doc, job_offer)

	def test_the_pay_of_the_accepted_offer_is_approved_already(self):
		offer = self.offer()
		doc, submitted = self.joined(offer)
		self.assertTrue(submitted)
		doc.reload()
		self.assertEqual((doc.docstatus, doc.approval_status, doc.approved_by), (1, "Approved", MD))
		self.assertEqual(doc.sent_by, HR_EXEC)
		self.assertIn(offer, doc.approval_note)

	def test_any_other_pay_of_a_joiner_waits(self):
		offer = self.offer()
		for change in ({"base": 20001}, {"variable": 500}, {"from_date": "2024-02-02"}):
			with self.subTest(change):
				frappe.db.savepoint("joiner")
				doc, submitted = self.joined(offer, **change)
				self.assertFalse(submitted)
				self.assertEqual(self.status(doc), (0, WAITING))
				frappe.db.rollback(save_point="joiner")

	def test_an_offer_without_the_mds_approval_carries_none(self):
		for case in (
			None,
			{"status": "Awaiting Response"},
			{"docstatus": 2},
			{"band_ceiling": 0},
			{"above_band": 1},  # above the band, and the MD did not approve that
		):
			with self.subTest(case):
				frappe.db.savepoint("joiner")
				offer = self.offer(**case) if case else None
				self.assertFalse(self.joined(offer)[1])
				frappe.db.rollback(save_point="joiner")

	def test_an_offer_above_the_band_carries_the_mds_approval(self):
		offer = self.offer(above_band=1, band_md_approved_by=MD, band_md_approved_on=now_datetime())
		doc, submitted = self.joined(offer)
		self.assertTrue(submitted)
		self.assertEqual(doc.reload().approved_by, MD)


class TestCommandCentre(SalaryFixtures):
	def rows(self):
		from indian_hrms_compliance.api.command_centre import build, get_scope

		frappe.set_user("Administrator")
		return {row["label"]: row for row in build(get_scope())["actions"]}

	def test_it_shows_what_waits_and_a_missing_approver(self):
		before = self.rows().get("Salaries of employees to approve", {}).get("count", 0)
		self.sent(self.assignment())
		self.assertEqual(self.rows()["Salaries of employees to approve"]["count"], before + 1)
		self.assertNotIn(f"Nobody can approve: {ASSIGNMENT}", self.rows())
		frappe.get_doc("User", MD).remove_roles("Hiring Approver")
		self.assertIn(f"Nobody can approve: {ASSIGNMENT}", self.rows())
