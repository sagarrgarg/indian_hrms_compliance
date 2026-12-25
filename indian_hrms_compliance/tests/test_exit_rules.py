# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who decides, changes and clears an exit (hr/doctype/exit_request/exit_request.py)."""

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance import api
from indian_hrms_compliance.hr import approvers
from indian_hrms_compliance.hr.doctype.exit_request import exit_request as exits
from indian_hrms_compliance.hr.doctype.exit_request.exit_request import set_clearance
from indian_hrms_compliance.hr.request_approvers import forbid_own_decision
from indian_hrms_compliance.overrides.employee_master import left_with_login
from indian_hrms_compliance.tests.test_hiring_flow import (
	HR_EXEC,
	HR_HEAD,
	MANAGER,
	MD,
	OTHER_MANAGER,
	HiringFixtures,
)

LEAVER = "exit.rules.leaver@example.com"
SECOND_HEAD = "exit.rules.head2@example.com"
DIRECTOR = "exit.rules.director@example.com"
ROLE = "ZZ Exit Director"


class TestExitRules(HiringFixtures):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.user(LEAVER, ["Employee"])
		cls.user(DIRECTOR, ["Employee"])
		cls.user(SECOND_HEAD, ["HR Manager"])
		cls.leaver = cls.employee("ZZ Exit Leaver", cls.dept, cls.op, cls.manager, LEAVER)
		cls.hr_person = cls.employee("ZZ Exit HR", cls.dept, cls.op, cls.manager, HR_EXEC)
		for employee in (cls.leaver, cls.hr_person):
			frappe.db.set_value("Employee", employee, "notice_number_of_days", 30)
		frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 1}).insert(ignore_if_duplicate=True)
		frappe.get_doc("User", DIRECTOR).add_roles(ROLE)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("exit_rules")
		# HR sees everybody: their own User Permission would limit them to their record
		frappe.db.delete("User Permission", {"user": ("in", (HR_EXEC, HR_HEAD))})

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="exit_rules")
		frappe.clear_document_cache("HR Settings", "HR Settings")
		frappe.local.request_cache.clear()

	def exit_of(self, employee, user=None, **values):
		frappe.set_user(user or "Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Exit Request",
				"request_type": "Resignation",
				"employee": employee,
				"reason_category": "Better Opportunity",
				"submission_date": today(),
				**values,
			}
		).insert()
		return doc

	def resigned(self, employee=None, user=LEAVER):
		doc = self.exit_of(employee or self.leaver, user)
		doc.request_approval()
		frappe.set_user("Administrator")
		return doc.name

	def approve(self, name, user):
		frappe.set_user(user)
		try:
			return frappe.get_doc("Exit Request", name).approve()
		finally:
			frappe.set_user("Administrator")

	def only(self, *roles):
		"""HR Settings: these roles approve exits."""
		settings = frappe.get_doc("HR Settings")
		settings.set(approvers.EXIT, [{"role": role} for role in roles])
		settings.flags.ignore_mandatory = True
		settings.save(ignore_permissions=True)

	# ------------------------------------------------------------------ who decides
	def test_the_setting_says_who_decides_besides_the_manager(self):
		self.only(ROLE)
		name = self.resigned()
		for user in (HR_HEAD, OTHER_MANAGER):
			self.assertRaises(frappe.PermissionError, self.approve, name, user)
		self.assertIn(name, [i["name"] for i in api._pending_resignation_approvals(DIRECTOR)])
		self.assertNotIn(name, [i["name"] for i in api._pending_resignation_approvals(HR_HEAD)])
		self.approve(name, DIRECTOR)
		self.assertEqual(frappe.db.get_value("Exit Request", name, "status"), "Approved")

	def test_the_manager_decides_whatever_the_setting_says(self):
		self.only(ROLE)
		name = self.resigned()
		frappe.set_user(MANAGER)
		api._validate_approver(frappe.get_doc("Exit Request", name))
		self.approve(name, MANAGER)
		self.assertEqual(frappe.db.get_value("Exit Request", name, "status"), "Approved")

	def test_the_form_shows_the_buttons_to_who_may_decide(self):
		name = self.resigned()
		for user, may in ((HR_HEAD, True), (MANAGER, True), (LEAVER, False), (OTHER_MANAGER, False)):
			frappe.set_user(user)
			self.assertEqual(frappe.get_doc("Exit Request", name).may_decide(), may, user)

	def test_hr_limited_to_another_company_does_not_decide(self):
		name = self.resigned()
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Company", "for_value": other}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		doc = frappe.get_doc("Exit Request", name)
		self.assertRaises(frappe.PermissionError, api._validate_approver, doc)
		# nor from the form
		for act in (exits.approve, exits.withdraw, exits.settle):
			self.assertRaises(frappe.PermissionError, act, name)
		self.assertEqual(frappe.db.get_value("Exit Request", name, "status"), "Pending Approval")

	def test_hr_of_another_company_does_not_raise_one_here(self):
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Company", "for_value": other}
		).insert(ignore_permissions=True)
		with self.assertRaises(frappe.PermissionError):
			self.raised_by_hr(HR_HEAD)

	def test_a_system_manager_is_not_hr(self):
		cls = type(self)
		cls.user("exit.rules.system@example.com", ["System Manager"])
		name = self.resigned()
		frappe.set_user("exit.rules.system@example.com")
		for act in (exits.request_approval, exits.approve, exits.withdraw, exits.settle, exits.get_exit_progress):
			self.assertRaises(frappe.PermissionError, act, name)

	def test_hr_of_another_company_does_not_read_how_it_goes(self):
		name = self.resigned()
		frappe.set_user(HR_HEAD)
		exits.get_exit_progress(name)
		frappe.set_user("Administrator")
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)}, "name")
		frappe.get_doc(
			{"doctype": "User Permission", "user": HR_HEAD, "allow": "Company", "for_value": other}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		self.assertRaises(frappe.PermissionError, exits.get_exit_progress, name)

	def test_with_no_manager_the_exit_approvers_are_told(self):
		self.only(ROLE)
		frappe.db.set_value("Employee", self.leaver, "reports_to", None)
		name = self.resigned()
		told = frappe.get_all("PWA Notification", {"reference_document_name": name}, pluck="to_user")
		self.assertEqual(told, [DIRECTOR])

	# ------------------------------------------------------------------ raised by HR
	def raised_by_hr(self, user=HR_EXEC, **values):
		values = {
			"request_type": "Termination",
			"reason_category": "Performance (Termination)",
			"reason_details": "Missed the targets of two review periods",
			"intended_last_working_date": add_days(today(), 5),
			**values,
		}
		return self.exit_of(self.leaver, user, **values)

	def sent_by_hr(self, user=HR_EXEC, **values):
		doc = self.raised_by_hr(user, **values)
		doc.request_approval()
		frappe.set_user("Administrator")
		return doc.name

	def told(self, name):
		return set(frappe.get_all("PWA Notification", {"reference_document_name": name}, pluck="to_user"))

	def status(self, name):
		return frappe.db.get_value("Exit Request", name, "status")

	def test_hr_does_not_confirm_an_exit_they_raise(self):
		for user in (HR_EXEC, HR_HEAD):
			frappe.db.delete("Exit Request", {"employee": self.leaver})
			doc = self.raised_by_hr(user)
			self.assertRaisesRegex(frappe.ValidationError, "is Draft", doc.approve)
			doc.request_approval()
			self.assertEqual(doc.sent_by, user)
			self.assertFalse(doc.may_decide())
			self.assertRaisesRegex(frappe.PermissionError, "somebody else approves", doc.approve)
			self.assertRaises(frappe.PermissionError, api._validate_approver, doc)

	def test_the_hr_head_or_the_md_approves_it_and_not_the_manager(self):
		for user in (HR_HEAD, MD):
			frappe.db.delete("Exit Request", {"employee": self.leaver})
			name = self.sent_by_hr()
			self.assertTrue({HR_HEAD, MD} <= self.told(name))
			self.assertFalse({LEAVER, MANAGER} & self.told(name))
			for other in (MANAGER, HR_EXEC, LEAVER):
				self.assertRaises(frappe.PermissionError, self.approve, name, other)
				self.assertNotIn(name, [i["name"] for i in api._pending_resignation_approvals(other)])
			card = next(i for i in api._pending_resignation_approvals(user) if i["name"] == name)
			self.assertIn("Missed the targets", card["subtitle"])
			self.approve(name, user)
			self.assertEqual(self.status(name), "Approved")

	def test_the_md_opens_what_they_approve(self):
		name = self.sent_by_hr()
		frappe.set_user(MD)
		self.assertTrue(frappe.has_permission("Exit Request", "read", name))
		self.assertFalse(frappe.has_permission("Exit Request", "write", name))
		self.assertIn(name, frappe.get_list("Exit Request", pluck="name"))
		self.assertEqual(exits.get_exit_progress(name)["steps"][0]["state"], "current")

	def test_whoever_sends_it_does_not_approve_it_either(self):
		doc = self.raised_by_hr(SECOND_HEAD)
		frappe.set_user(HR_HEAD)
		frappe.get_doc("Exit Request", doc.name).request_approval()
		for user in (HR_HEAD, SECOND_HEAD):
			self.assertRaises(frappe.PermissionError, self.approve, doc.name, user)
		self.approve(doc.name, MD)

	def test_who_sent_it_is_not_written_by_hand(self):
		doc = self.raised_by_hr(HR_HEAD)
		doc.sent_by = doc.approver = HR_EXEC
		doc.save()
		self.assertEqual((doc.sent_by, doc.approver), (None, None))
		doc.request_approval()
		doc.reload()
		doc.sent_by = None
		doc.save()
		self.assertEqual(doc.sent_by, HR_HEAD)

	def test_a_resignation_hr_writes_waits_for_the_manager_or_the_hr_head(self):
		name = self.sent_by_hr(request_type="Resignation", reason_category="Better Opportunity")
		self.assertEqual(frappe.db.get_value("Exit Request", name, "approver"), MANAGER)
		self.assertRaises(frappe.PermissionError, self.approve, name, HR_EXEC)
		frappe.set_user(MANAGER)
		self.assertIsNone(exits.why_not(frappe.get_doc("Exit Request", name)))
		self.assertIsNone(exits.why_not(frappe.get_doc("Exit Request", name), MD))
		self.approve(name, HR_HEAD)

	def test_with_nobody_to_approve_it_is_not_sent(self):
		settings = frappe.get_doc("HR Settings")
		settings.set(approvers.HR_EXIT, [{"role": ROLE}])
		settings.flags.ignore_mandatory = True
		settings.save(ignore_permissions=True)
		frappe.get_doc("User", DIRECTOR).remove_roles(ROLE)
		doc = self.raised_by_hr()
		self.assertRaisesRegex(frappe.ValidationError, "Nobody can approve", doc.request_approval)
		frappe.set_user("Administrator")
		self.assertEqual(self.status(doc.name), "Draft")

	def test_the_kind_of_exit_stays_as_it_was_sent(self):
		name = self.sent_by_hr()
		self.approve(name, MD)
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Exit Request", name)
		doc.request_type = "Resignation"
		self.assertRaisesRegex(frappe.ValidationError, "was sent for approval as", doc.save)

	def test_the_last_day_moves_without_another_approval(self):
		name = self.sent_by_hr()
		self.approve(name, MD)
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Exit Request", name)
		doc.intended_last_working_date = add_days(today(), 12)
		doc.save()
		self.assertEqual(self.status(name), "Approved")
		self.assertEqual(
			str(frappe.db.get_value("Employee", self.leaver, "relieving_date")), add_days(today(), 12)
		)

	def test_the_person_does_not_see_it_before_it_is_approved(self):
		name = self.sent_by_hr(no_dues_items=[{"clearance_area": "IT", "status": "Pending"}])
		frappe.set_user(MANAGER)
		self.assertRaises(frappe.PermissionError, exits.get_exit_progress, name)
		frappe.set_user(LEAVER)
		self.assertRaises(frappe.PermissionError, exits.get_exit_progress, name)
		self.assertRaises(frappe.PermissionError, exits.withdraw, name)
		self.assertEqual(api.get_my_resignation_status(), {})
		self.assertEqual(api.get_my_exit_clearance(), {})
		# nor does the app name it when they resign themselves
		with self.assertRaises(frappe.ValidationError) as refused:
			self.exit_of(self.leaver, LEAVER)
		self.assertNotIn(name, str(refused.exception))
		self.approve(name, MD)
		frappe.set_user(LEAVER)
		self.assertEqual(api.get_my_resignation_status()["name"], name)
		self.assertEqual(api.get_my_exit_clearance()["name"], name)
		self.assertEqual(exits.get_exit_progress(name)["status"], "Approved")

	def test_somebody_in_hr_does_not_find_their_own_in_the_list(self):
		doc = self.exit_of(
			self.hr_person, HR_HEAD, request_type="Termination", reason_category="Performance (Termination)"
		)
		doc.request_approval()

		def sees(user):
			frappe.set_user(user)
			return (
				frappe.has_permission("Exit Request", "read", doc.name),
				doc.name in frappe.get_list("Exit Request", pluck="name"),
			)

		self.assertEqual(sees(HR_EXEC), (False, False))
		self.assertEqual(sees(SECOND_HEAD), (True, True))
		self.approve(doc.name, MD)
		self.assertEqual(sees(HR_EXEC), (True, True))

	def test_the_person_is_not_told_of_one_that_was_refused_or_withdrawn(self):
		name = self.sent_by_hr()
		frappe.set_user(MD)
		frappe.get_doc("Exit Request", name).reject("Give them another quarter")
		self.assertIn(HR_EXEC, self.told(name))
		second = self.sent_by_hr()
		frappe.set_user(HR_EXEC)
		frappe.get_doc("Exit Request", second).withdraw()
		self.assertNotIn(LEAVER, self.told(name) | self.told(second))

	# ------------------------------------------------------------------ the settlement
	def settlement(self, **values):
		"""The statement the exit starts by itself once the last day has passed."""
		name = self.sent_by_hr(
			submission_date=add_days(today(), -4), intended_last_working_date=add_days(today(), -1), **values
		)
		self.approve(name, MD)
		return frappe.db.get_value("Exit Request", name, "linked_full_and_final")

	def prepared(self, name, user=HR_EXEC, **values):
		frappe.set_user(user)
		doc = frappe.get_doc("Full and Final Statement", name)
		for row in [*doc.payables, *doc.receivables]:
			row.status = "Settled"
		doc.update(values)
		doc.save()
		return doc

	def checked(self, name, user, **values):
		frappe.set_user(user)
		doc = frappe.get_doc("Full and Final Statement", name)
		doc.update(values)
		doc.submit()
		return doc

	def test_who_prepares_the_settlement_does_not_submit_it(self):
		name = self.settlement()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.get_value("Full and Final Statement", name, "prepared_by"))
		self.assertEqual(self.prepared(name, HR_HEAD).prepared_by, HR_HEAD)
		self.assertRaisesRegex(frappe.PermissionError, "prepared this statement", self.checked, name, HR_HEAD)
		self.assertRaises(frappe.PermissionError, self.checked, name, HR_EXEC)  # an HR User prepares only
		self.assertEqual(self.checked(name, SECOND_HEAD).docstatus, 1)

	# ------------------------------------------------------------------ until it is over
	def submitted(self, **values):
		"""An exit whose settlement is submitted, with something to pay."""
		name = self.settlement(**values)
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Full and Final Statement", name)
		doc.append("payables", {"component": "ZZ Bonus", "amount": 900, "status": "Settled"})
		doc.description = doc.description or "Left."
		doc.save()
		self.prepared(name)
		self.checked(name, HR_HEAD)
		frappe.set_user("Administrator")
		return frappe.db.get_value("Full and Final Statement", name, "exit_request"), name

	def paid(self, statement, status="Paid"):
		"""What a payment entry does to the statement (update_full_and_final_statement_status)."""
		frappe.db.set_value("Full and Final Statement", statement, "status", status)
		exits.sync_settlement(frappe.get_doc("Full and Final Statement", statement), "payment")

	def as_hr(self, method, *args, user=HR_EXEC):
		frappe.set_user(user)
		try:
			return method(*args)
		finally:
			frappe.set_user("Administrator")

	def test_an_exit_is_over_when_paid_and_the_letters_are_given(self):
		name, statement = self.submitted()
		letters = frappe.get_all(
			"Appointment Letter", {"full_and_final_statement": statement}, ["letter_type", "given_on"]
		)
		self.assertEqual(
			sorted(letter.letter_type for letter in letters),
			["Experience Letter", "Relieving Letter", "Service Certificate"],
		)
		self.assertEqual(self.status(name), "Approved")
		self.assertIn(name, exits.unfinished()["letters"])

		self.paid(statement)
		self.assertEqual(self.status(name), "Approved")
		self.as_hr(exits.letters_given, name)
		self.assertEqual(self.status(name), "Completed")
		self.assertNotIn(name, exits.unfinished()["letters"])
		given = frappe.get_all("Appointment Letter", {"full_and_final_statement": statement}, ["given_on", "given_by"])
		self.assertEqual({(str(g.given_on), g.given_by) for g in given}, {(today(), HR_EXEC)})

		# the payment entry is cancelled: it is not over after all
		self.paid(statement, "Unpaid")
		self.assertEqual(self.status(name), "Approved")
		self.paid(statement)
		self.assertEqual(self.status(name), "Completed")

	def test_the_payment_entry_itself_moves_the_exit(self):
		from indian_hrms_compliance.hr.doctype.full_and_final_statement.full_and_final_statement import (
			update_full_and_final_statement_status,
		)

		name, statement = self.submitted()
		self.as_hr(exits.letters_given, name)
		self.assertEqual(self.status(name), "Approved")
		entry = frappe.new_doc("Journal Entry")
		entry.update({"docstatus": 1, "full_and_final_statement": statement})
		update_full_and_final_statement_status(entry)
		self.assertEqual(self.status(name), "Completed")
		entry.docstatus = 2
		update_full_and_final_statement_status(entry)
		self.assertEqual(self.status(name), "Approved")

	def test_a_pf_member_waits_for_the_exit_date_on_the_portal(self):
		frappe.db.set_value("Employee", self.leaver, "uan_number", "100200300400")
		name, statement = self.submitted()
		self.paid(statement)
		self.as_hr(exits.letters_given, name)
		self.assertEqual(self.status(name), "Approved")
		self.assertIn(name, exits.unfinished()["pf_exit"])
		steps = {step["key"]: step["state"] for step in exits.get_exit_progress(name)["steps"]}
		self.assertEqual((steps["settlement"], steps["letters"], steps["pf_exit"]), ("done", "done", "current"))

		for day in (add_days(today(), 1), add_days(today(), -2)):  # not yet, or before the last day
			self.assertRaises(frappe.ValidationError, self.as_hr, exits.pf_exit_entered, name, day)
		self.as_hr(exits.pf_exit_entered, name)
		self.assertEqual(self.status(name), "Completed")
		self.assertEqual(frappe.db.get_value("Exit Request", name, "pf_exit_entered_by"), HR_EXEC)

	def test_the_pf_exit_date_is_late_after_the_15th_of_the_next_month(self):
		self.assertEqual(str(exits.pf_exit_due("2026-12-10")), "2027-01-15")
		self.assertEqual(str(exits.pf_exit_due("2027-01-31")), "2027-02-15")
		frappe.db.set_value("Employee", self.leaver, "uan_number", "100200300400")
		name, _ = self.submitted()
		self.assertNotIn(name, exits.unfinished()["pf_exit_late"])
		frappe.db.set_value("Exit Request", name, "intended_last_working_date", add_days(today(), -50))
		self.assertIn(name, exits.unfinished()["pf_exit_late"])

	def test_the_last_steps_are_for_hr_and_not_for_the_leaver(self):
		frappe.db.set_value("Employee", self.leaver, "uan_number", "100200300400")
		name, _ = self.submitted()
		for user in (LEAVER, MANAGER, MD):
			for method in (exits.letters_given, exits.pf_exit_entered):
				self.assertRaises(frappe.PermissionError, self.as_hr, method, name, user=user)
		# nor are the marks written by hand
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Exit Request", name)
		doc.update({"pf_exit_entered_on": today(), "left_on": None, "status": "Completed"})
		doc.save()
		doc.reload()
		self.assertEqual((doc.pf_exit_entered_on, doc.status), (None, "Approved"))
		self.assertTrue(doc.left_on)

	def test_the_letters_come_after_the_settlement(self):
		statement = self.settlement()
		name = frappe.db.get_value("Full and Final Statement", statement, "exit_request")
		self.assertRaisesRegex(frappe.ValidationError, "Full and Final", self.as_hr, exits.letters_given, name)
		self.assertFalse(frappe.db.count("Appointment Letter", {"employee": self.leaver}))

	def test_somebody_who_stopped_coming_gets_the_service_certificate_only(self):
		_, statement = self.submitted(request_type="Absconding")
		kinds = frappe.get_all("Appointment Letter", {"full_and_final_statement": statement}, pluck="letter_type")
		self.assertEqual(kinds, ["Service Certificate"])

	def test_a_letter_that_was_given_stays_as_it_is(self):
		name, statement = self.submitted()
		frappe.set_user(HR_HEAD)
		letter = frappe.get_last_doc("Appointment Letter", {"full_and_final_statement": statement})
		letter.update({"letter_body": "Checked wording.", "given_on": today()})
		letter.save()
		self.assertFalse(letter.given_on)  # marked from the exit only
		self.as_hr(exits.letters_given, name)
		frappe.set_user(HR_HEAD)
		letter.reload()
		letter.letter_body = "Another wording."
		self.assertRaisesRegex(frappe.ValidationError, "wording stays", letter.save)
		self.assertRaisesRegex(frappe.ValidationError, "stays on record", letter.delete)

	def test_an_amended_settlement_takes_over_the_letters(self):
		name, statement = self.submitted()
		self.as_hr(exits.letters_given, name)
		doc = frappe.get_doc("Full and Final Statement", statement)
		doc.cancel()
		new = frappe.copy_doc(doc)
		new.amended_from = statement
		new.insert()
		self.prepared(new.name)
		self.checked(new.name, HR_HEAD)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count("Appointment Letter", {"employee": self.leaver}), 3)
		self.assertEqual(frappe.get_doc("Exit Request", name).letters_to_give(), [])

	def test_a_letter_that_fails_does_not_hold_up_the_settlement(self):
		frappe.db.set_value(
			"Appointment Letter Template", {"letter_type": "Relieving Letter"}, "letter_type", "Other"
		)
		name, statement = self.submitted()
		self.assertFalse(frappe.db.count("Appointment Letter", {"full_and_final_statement": statement}))
		doc = frappe.get_doc("Exit Request", name)
		doc.settle()
		self.assertIn("Relieving Letter", doc.exit_blocker)
		self.assertEqual(doc.status, "Approved")

	def test_who_came_back_is_not_marked_left_again(self):
		name, _ = self.submitted()
		frappe.db.set_value("Employee", self.leaver, {"status": "Active", "relieving_date": None})
		frappe.get_doc("Exit Request", name).settle()
		self.assertEqual(frappe.db.get_value("Employee", self.leaver, "status"), "Active")

	def test_hr_hears_once_a_week_what_is_open(self):
		name, _ = self.submitted()

		def told_after(days):
			frappe.db.delete("PWA Notification", {"reference_document_name": name})
			frappe.db.set_value("Exit Request", name, "intended_last_working_date", add_days(today(), -days))
			frappe.get_doc("Exit Request", name).remind()
			return frappe.get_all("PWA Notification", {"reference_document_name": name}, ["to_user", "message"])

		self.assertFalse(told_after(6))
		told = told_after(7)
		self.assertIn(HR_HEAD, {t.to_user for t in told})
		self.assertIn("payment of the settlement", told[0].message)
		self.assertIn("Relieving Letter", told[0].message)

	def signed_in(self):
		return frappe.db.count("Sessions", {"user": LEAVER})

	def test_whoever_left_cannot_sign_in_and_is_signed_out(self):
		frappe.db.sql(
			"insert into `tabSessions` (user, sid, sessiondata, lastupdate, status) values (%s, %s, '{}', now(), 'Active')",
			(LEAVER, frappe.generate_hash()),
		)
		self.assertTrue(self.signed_in())
		self.assertTrue(frappe.db.get_value("User", LEAVER, "enabled"))
		self.settlement()  # the daily job marks them Left
		self.assertEqual(frappe.db.get_value("Employee", self.leaver, "status"), "Left")
		self.assertFalse(frappe.db.get_value("User", LEAVER, "enabled"))
		self.assertFalse(self.signed_in())
		self.assertNotIn(self.leaver, left_with_login())
		# switched on again: HR hears of it
		frappe.db.set_value("User", LEAVER, "enabled", 1)
		self.assertIn(self.leaver, left_with_login())

	def test_the_login_stays_while_the_person_works_in_another_company(self):
		other = self.employee("ZZ Exit Elsewhere", self.dept, self.op)
		here = frappe.db.get_value("Employee", self.leaver, "company")
		elsewhere = frappe.db.get_value("Company", {"name": ("!=", here)}, "name")
		frappe.db.set_value("Employee", other, {"user_id": LEAVER, "company": elsewhere})
		self.settlement()
		self.assertEqual(frappe.db.get_value("Employee", self.leaver, "status"), "Left")
		self.assertTrue(frappe.db.get_value("User", LEAVER, "enabled"))
		self.assertNotIn(self.leaver, left_with_login())

	def test_what_is_submitted_is_what_was_prepared(self):
		name = self.settlement()
		self.prepared(name)
		for values in ({"description": "Something else"}, {"prepared_by": None}, {"prepared_by": SECOND_HEAD}):
			self.assertRaisesRegex(
				frappe.ValidationError, "Save the statement first", self.checked, name, HR_HEAD, **values
			)
		frappe.set_user(HR_HEAD)
		doc = frappe.get_doc("Full and Final Statement", name)
		doc.append("payables", {"component": "Bonus", "amount": 900, "status": "Settled"})
		self.assertRaisesRegex(frappe.ValidationError, "Save the statement first", doc.submit)
		# whoever corrects it is its maker from then on
		self.prepared(name, HR_HEAD, description="Corrected")
		self.assertRaises(frappe.PermissionError, self.checked, name, HR_HEAD)
		self.checked(name, SECOND_HEAD)

	def test_an_amount_that_changed_since_goes_back_to_the_maker(self):
		name = self.settlement()
		self.prepared(name)
		frappe.db.set_value("Full and Final Statement", name, "total_payable_amount", 12345)
		self.assertRaisesRegex(frappe.ValidationError, "Total Payable", self.checked, name, HR_HEAD)

	def test_a_statement_is_not_made_and_submitted_in_one_go(self):
		frappe.db.set_value("Employee", self.leaver, "relieving_date", today())
		frappe.set_user(HR_HEAD)
		doc = frappe.new_doc("Full and Final Statement")
		doc.update({"employee": self.leaver, "company": self.company, "transaction_date": today(), "docstatus": 1})
		self.assertRaisesRegex(frappe.ValidationError, "Save the statement first", doc.insert)

	def test_a_refresh_by_the_system_does_not_change_the_maker(self):
		name = self.settlement()
		self.prepared(name, HR_HEAD)
		frappe.set_user(SECOND_HEAD)
		doc = frappe.get_doc("Full and Final Statement", name)
		doc.save(ignore_permissions=True)
		self.assertEqual(doc.prepared_by, HR_HEAD)

	def test_a_termination_is_settled_with_its_reason(self):
		for request_type in ("Termination", "Absconding"):
			frappe.db.delete("Exit Request", {"employee": self.leaver})
			frappe.db.delete("Full and Final Statement", {"employee": self.leaver})
			frappe.db.set_value("Employee", self.leaver, {"status": "Active", "relieving_date": None})
			name = self.settlement(request_type=request_type)
			self.assertEqual(
				frappe.db.get_value("Full and Final Statement", name, "description"),
				"Missed the targets of two review periods",
			)
			self.prepared(name, description=" ")
			self.assertRaisesRegex(frappe.ValidationError, "Write in the Description", self.checked, name, HR_HEAD)
			self.prepared(name, description="Did not come since the notice")
			self.checked(name, HR_HEAD)

	def test_a_settlement_is_not_tied_to_somebody_elses_exit(self):
		name = self.settlement()
		other = self.exit_of(self.hr_person, HR_HEAD)
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Full and Final Statement", name)
		doc.exit_request = other.name
		self.assertRaisesRegex(frappe.ValidationError, "somebody else", doc.save)

	# ------------------------------------------------------------------ the only way to leave
	def ask(self, user=HR_EXEC, **changes):
		from indian_hrms_compliance.hr.doctype.employee_profile_change_request import (
			employee_profile_change_request as requests,
		)

		frappe.set_user(user)
		try:
			return requests.raise_changes(
				self.leaver, [{"fieldname": f, "new_value": v} for f, v in changes.items()], reason="Asked"
			)
		finally:
			frappe.set_user("Administrator")

	def test_a_change_request_does_not_mark_anybody_left(self):
		self.assertRaisesRegex(
			frappe.ValidationError, "Exit Request", self.ask, status="Left", relieving_date=today()
		)
		self.assertRaisesRegex(frappe.ValidationError, "Exit Request", self.ask, relieving_date=today())

	def test_one_that_waited_since_before_is_refused_on_approval(self):
		from indian_hrms_compliance.hr.doctype.employee_profile_change_request import (
			employee_profile_change_request as requests,
		)

		emp = frappe.get_doc("Employee", self.leaver)
		rows = [frappe._dict(fieldname="status", new_value="Left"), frappe._dict(fieldname="relieving_date", new_value=today())]
		request = frappe._dict(employee=emp.name, changes=rows)
		still = "_still_a_change"
		original = getattr(requests, still)
		setattr(requests, still, lambda *args: True)
		try:
			self.assertRaisesRegex(frappe.ValidationError, "Exit Request", requests.apply_changes, request)
		finally:
			setattr(requests, still, original)

	def test_a_change_request_corrects_the_day_somebody_left(self):
		frappe.db.set_value("Employee", self.leaver, {"status": "Left", "relieving_date": add_days(today(), -3)})
		self.assertTrue(self.ask(relieving_date=add_days(today(), -2)))

	def test_a_change_request_brings_somebody_back(self):
		frappe.db.set_value("Employee", self.leaver, {"status": "Left", "relieving_date": add_days(today(), -3)})
		self.assertTrue(self.ask(status="Active", relieving_date=None))

	def test_there_are_no_new_separations(self):
		doc = frappe.new_doc("Employee Separation")
		doc.update({"employee": self.leaver, "company": self.company, "boarding_begins_on": today()})
		self.assertRaisesRegex(frappe.ValidationError, "Exit Request", doc.insert)

	# ------------------------------------------------------------------ one's own exit
	def test_hr_resigns_like_anybody_else(self):
		frappe.set_user(HR_EXEC)
		with self.assertRaises(frappe.PermissionError):
			self.exit_of(self.hr_person, HR_EXEC, request_type="Retirement")
		doc = self.exit_of(
			self.hr_person,
			HR_EXEC,
			notice_required_days=2,
			intended_last_working_date=add_days(today(), 5),
			notice_disposition="Waived",
			no_dues_items=[{"clearance_area": "IT", "status": "Cleared", "blocking": 1}],
		)
		self.assertEqual(doc.notice_required_days, 30)
		self.assertEqual(doc.notice_disposition, "Short Notice (recovery)")
		self.assertFalse(doc.no_dues_items)

	def test_hr_does_not_change_or_call_off_their_own_approved_exit(self):
		name = self.resigned(self.hr_person, HR_EXEC)
		self.assertRaises(frappe.PermissionError, self.approve, name, HR_EXEC)
		self.approve(name, HR_HEAD)
		frappe.set_user(HR_EXEC)
		doc = frappe.get_doc("Exit Request", name)
		doc.intended_last_working_date = add_days(today(), 3)
		self.assertRaises(frappe.PermissionError, doc.save)
		doc = frappe.get_doc("Exit Request", name)
		self.assertRaises(frappe.PermissionError, doc.withdraw, "Changed my mind")
		frappe.set_user(HR_HEAD)
		frappe.get_doc("Exit Request", name).withdraw("They stay")
		self.assertEqual(frappe.db.get_value("Exit Request", name, "status"), "Withdrawn")

	def test_an_exit_is_not_turned_into_somebody_elses(self):
		name = self.resigned(self.hr_person, HR_EXEC)
		self.approve(name, HR_HEAD)
		for user in (HR_EXEC, HR_HEAD):
			frappe.set_user(user)
			doc = frappe.get_doc("Exit Request", name)
			doc.employee = self.leaver
			self.assertRaisesRegex(frappe.ValidationError, "is for", doc.save)
		self.assertFalse(frappe.db.get_value("Employee", self.leaver, "relieving_date"))

	def test_an_exit_that_was_sent_is_not_deleted(self):
		name = self.resigned(self.hr_person, HR_EXEC)
		self.approve(name, HR_HEAD)
		frappe.set_user(HR_HEAD)
		self.assertRaisesRegex(frappe.ValidationError, "stays on record", frappe.delete_doc, "Exit Request", name)
		draft = self.exit_of(self.leaver, HR_HEAD)
		frappe.delete_doc("Exit Request", draft.name)
		self.assertFalse(frappe.db.exists("Exit Request", draft.name))

	def test_nobody_clears_themselves(self):
		name = self.resigned(self.hr_person, HR_EXEC)
		self.approve(name, HR_HEAD)
		doc = frappe.get_doc("Exit Request", name)
		doc.set(
			"no_dues_items", [{"clearance_area": "HR", "clearance_owner": HR_EXEC, "status": "Pending", "blocking": 1}]
		)
		doc.save()
		row = doc.no_dues_items[0].name
		frappe.set_user(HR_EXEC)
		self.assertRaises(frappe.PermissionError, set_clearance, name, row, "Cleared")
		frappe.set_user(HR_HEAD)
		self.assertEqual(set_clearance(name, row, "Cleared"), "Cleared")

	def test_a_template_row_of_the_leaver_goes_to_their_manager(self):
		frappe.db.delete("Employee Separation Template")
		frappe.get_doc(
			{
				"doctype": "Employee Separation Template",
				"company": self.company,
				"default_no_dues_items": [
					{"clearance_area": "IT", "clearance_owner": LEAVER, "blocking": 1},
					{"clearance_area": "Finance", "clearance_owner": HR_HEAD, "blocking": 1},
				],
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)
		name = self.resigned()
		self.approve(name, HR_HEAD)
		owners = {r.clearance_area: r.clearance_owner for r in frappe.get_doc("Exit Request", name).no_dues_items}
		self.assertEqual(owners, {"IT": MANAGER, "Finance": HR_HEAD})

	def test_nobody_submits_their_own_settlement(self):
		doc = frappe.new_doc("Full and Final Statement")
		doc.employee = self.hr_person
		frappe.set_user(HR_EXEC)
		self.assertRaises(frappe.PermissionError, forbid_own_decision, doc)
		guards = frappe.get_doc_hooks()["Full and Final Statement"]["before_submit"]
		self.assertIn("indian_hrms_compliance.hr.request_approvers.forbid_own_decision", guards)
