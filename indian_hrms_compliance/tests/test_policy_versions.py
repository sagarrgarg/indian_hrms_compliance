"""Company policies and their acknowledgements as submitted records.

- A policy is published by submitting it, by the HR Manager, and then does not change.
- A change is a new, higher version. It names the one it replaces, and submitting it fills
  that one's Superseded By; the old version stays in force until the new one's date.
- An acknowledgement is made for a policy in force, is signed by the employee (or recorded
  by HR with the signed paper copy) and then does not change.
"""

import frappe
from frappe.utils import add_days, getdate, today

from indian_hrms_compliance.hr.doctype.employee_policy_acknowledgement import (
	employee_policy_acknowledgement as ack_module,
)
from indian_hrms_compliance.hr.doctype.hrms_policy import hrms_policy as policy_module
from indian_hrms_compliance.patches.v15_0 import submit_published_policies
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MANAGER, PLAIN, HiringFixtures

ACK = "Employee Policy Acknowledgement"


class TestPolicyVersions(HiringFixtures):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("policy")
		self.plain = frappe.db.get_value("Employee", {"user_id": PLAIN})

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="policy")

	# ------------------------------------------------------------------ builders
	def policy(self, submit=True, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "HRMS Policy",
				"policy_name": "ZZ Conduct",
				"policy_category": "Code of Conduct",
				"company": self.company,
				"version": "1.0",
				"effective_date": "2026-01-01",
				"content_html": "<p>Be fair.</p>",
				**fields,
			}
		).insert()
		if submit:
			doc.submit()
		return doc

	def next(self, policy, submit=True, **fields):
		doc = frappe.get_doc("HRMS Policy", policy_module.make_new_version(policy.name))
		doc.update({"effective_date": today(), **fields})
		doc.save()
		if submit:
			doc.submit()
		policy.reload()
		return doc

	def ack(self, policy, employee=None):
		return frappe.get_doc(ACK, {"policy": policy.name, "employee": employee or self.plain})

	def refused(self, call, *args, says="", error=frappe.ValidationError, **kwargs):
		with self.assertRaises(error) as caught:
			call(*args, **kwargs)
		self.assertIn(says, str(caught.exception))

	# ------------------------------------------------------------------ publishing
	def test_a_policy_is_published_by_submitting_it(self):
		draft = self.policy(submit=False, status="Active")
		self.assertEqual((draft.status, draft.docstatus), ("Draft", 0))
		self.assertFalse(frappe.db.exists(ACK, {"policy": draft.name}))
		draft.submit()
		self.assertEqual(draft.status, "Active")
		self.assertEqual(self.ack(draft).status, "Pending")

	def test_only_the_hr_manager_publishes(self):
		draft = self.policy(submit=False)
		frappe.set_user(HR_EXEC)
		mine = frappe.get_doc("HRMS Policy", draft.name)
		mine.policy_category = "Other"
		mine.save()
		self.refused(mine.submit, error=frappe.PermissionError)
		frappe.set_user(HR_HEAD)
		frappe.get_doc("HRMS Policy", draft.name).submit()

	def test_an_empty_or_undated_policy_is_not_published(self):
		empty = self.policy(submit=False, content_html='<div class="ql-editor"><p><br></p></div>')
		self.refused(empty.submit, says="attach the PDF")
		empty.reload()
		empty.update({"content_html": "<p>Text</p>", "effective_date": None})
		self.refused(empty.submit, says="Effective Date")

	def test_a_published_policy_does_not_change(self):
		policy = self.policy()
		for field, value in (
			("content_html", "<p>Other</p>"),
			("effective_date", "2026-02-01"),
			("status", "Retired"),
			("requires_acknowledgement", 0),
			("policy_name", "ZZ Other"),
			("superseded_by", policy.name),
		):
			with self.subTest(field):
				doc = frappe.get_doc("HRMS Policy", policy.name)
				doc.set(field, value)
				self.refused(doc.save)
		self.refused(frappe.get_doc("HRMS Policy", policy.name).cancel, says="new version")
		self.refused(frappe.delete_doc, "HRMS Policy", policy.name)

	def test_the_version_of_a_draft_is_fixed(self):
		draft = self.policy(submit=False)
		draft.version = "3.0"
		self.refused(draft.save, error=frappe.CannotChangeConstantError)

	# ------------------------------------------------------------------ new versions
	def test_a_new_version_fills_superseded_by(self):
		first = self.policy()
		second = self.next(first)
		self.assertEqual((second.version, second.supersedes), ("2.0", first.name))
		self.assertEqual(
			(first.superseded_by, getdate(first.superseded_date), first.status),
			(second.name, getdate(today()), "Superseded"),
		)
		self.assertEqual(second.content_html, first.content_html)

	def test_the_draft_starts_without_the_old_dates_and_pdf(self):
		first = self.policy(attachment="/files/zz.pdf")
		draft = frappe.get_doc("HRMS Policy", policy_module.make_new_version(first.name, "1.1"))
		self.assertEqual(
			(draft.docstatus, draft.version, draft.effective_date, draft.attachment, draft.superseded_by),
			(0, "1.1", None, None, None),
		)
		# nothing happens to the version in force until the new one is submitted
		first.reload()
		self.assertFalse(first.superseded_by)

	def test_the_same_name_typed_by_hand_is_a_new_version_too(self):
		first = self.policy()
		self.refused(self.policy, policy_name=" zz  conduct ", says="higher version")
		self.refused(self.policy, version="0.9", says="higher version")
		second = self.policy(policy_name=" ZZ  Conduct ", version="1.1", superseded_by=first.name)
		self.assertEqual(second.supersedes, first.name)
		self.assertFalse(second.superseded_by)

	def test_a_policy_of_another_name_or_company_replaces_nothing(self):
		self.policy()
		self.assertFalse(self.policy(policy_name="ZZ Leave Rules").supersedes)
		other = frappe.db.get_value("Company", {"name": ("!=", self.company)})
		if other:
			self.assertFalse(self.policy(company=other).supersedes)

	def test_one_version_is_drafted_at_a_time(self):
		first = self.policy()
		self.next(first, submit=False)
		self.refused(policy_module.make_new_version, first.name, "3.0", says="already being drafted")

	def test_a_replaced_or_unpublished_version_gets_no_new_version(self):
		first = self.policy()
		self.next(first)
		self.refused(policy_module.make_new_version, first.name, says="was replaced by")
		draft = self.policy(submit=False, policy_name="ZZ Draft")
		self.refused(policy_module.make_new_version, draft.name, says="not published yet")

	def test_a_version_cannot_take_effect_before_the_one_it_replaces(self):
		self.refused(self.next, self.policy(), effective_date="2025-12-31", says="cannot take effect before")

	def test_the_old_version_stays_in_force_until_the_new_ones_date(self):
		first = self.policy()
		second = self.next(first, effective_date=add_days(today(), 10))
		self.assertEqual((first.superseded_by, first.status), (second.name, "Active"))
		self.assertEqual(self.ack(first).status, "Pending")
		policy_module.supersede_due_versions()
		self.assertEqual(frappe.db.get_value("HRMS Policy", first.name, "status"), "Active")
		# someone joining in between signs only the coming version
		names = [p.name for p in policy_module.policies_to_acknowledge(self.company)]
		self.assertIn(second.name, names)
		self.assertNotIn(first.name, names)

		frappe.db.set_value("HRMS Policy", first.name, "superseded_date", today())
		policy_module.supersede_due_versions()
		self.assertEqual(frappe.db.get_value("HRMS Policy", first.name, "status"), "Superseded")
		self.assertEqual(self.ack(first).status, "Closed")

	def test_version_numbers(self):
		key = policy_module.version_key
		self.assertGreater(key("1.10"), key("1.9"))
		self.assertGreater(key("v2"), key("v1.9"))
		self.assertEqual(key("2"), key("2.0"))
		for version, following in (("1.0", "2.0"), ("1.3", "2.0"), ("v4", "v5"), ("draft", "2.0")):
			self.assertEqual(policy_module.next_version(version), following)

	# ------------------------------------------------------------------ retiring
	def test_retiring_needs_the_hr_manager_and_a_reason(self):
		policy = self.policy()
		frappe.set_user(HR_EXEC)
		self.refused(policy_module.retire_policy, policy.name, "Old", error=frappe.PermissionError)
		frappe.set_user(HR_HEAD)
		self.refused(policy_module.retire_policy, policy.name, " ", says="why")
		policy_module.retire_policy(policy.name, "No longer needed")
		frappe.set_user("Administrator")
		policy.reload()
		self.assertEqual((policy.status, policy.retired_reason), ("Retired", "No longer needed"))
		self.assertEqual(self.ack(policy).status, "Closed")
		self.refused(policy_module.retire_policy, policy.name, "Again", says="in force")
		# it comes back as its next version
		self.assertEqual(self.next(policy).supersedes, policy.name)
		self.assertEqual(policy.status, "Retired")

	# ------------------------------------------------------------------ acknowledging
	def test_the_employee_signs_and_it_is_submitted(self):
		policy = self.policy()
		ack = self.ack(policy)
		frappe.set_user(MANAGER)
		self.refused(ack_module.acknowledge_policy, ack.name, error=frappe.PermissionError)
		frappe.set_user(PLAIN)
		ack_module.acknowledge_policy(ack.name)
		frappe.set_user("Administrator")
		ack.reload()
		self.assertEqual(
			(ack.docstatus, ack.status, ack.acknowledged_by, ack.acknowledged_via),
			(1, "Acknowledged", PLAIN, "Desk"),
		)
		self.assertTrue(ack.acknowledged_at)
		self.refused(ack.cancel, says="not cancelled")
		ack.reload()
		ack.notes = "Changed later"
		self.refused(ack.save)
		self.refused(frappe.delete_doc, ACK, ack.name)

	def test_hr_does_not_sign_for_an_employee(self):
		ack = self.ack(self.policy())
		frappe.set_user(HR_HEAD)
		self.refused(ack_module.acknowledge_policy, ack.name, error=frappe.PermissionError)
		mine = frappe.get_doc(ACK, ack.name)
		mine.status = "Acknowledged"
		self.refused(mine.save, says="by hand")
		self.refused(ack_module.record_signed_copy, ack.name, "", says="Attach the copy")
		self.refused(ack_module.record_signed_copy, ack.name, "/files/zz-none.pdf", says="Attach the copy")
		copy = frappe.get_doc(
			{"doctype": "File", "file_name": "zz-signed.txt", "content": "signed", "is_private": 1}
		).insert()
		ack_module.record_signed_copy(ack.name, copy.file_url)
		frappe.set_user("Administrator")
		ack.reload()
		self.assertEqual(
			(ack.docstatus, ack.acknowledged_via, ack.acknowledged_by, ack.signed_copy),
			(1, "In-Person", HR_HEAD, copy.file_url),
		)

	def test_an_employee_cannot_record_a_signed_copy_or_edit(self):
		ack = self.ack(self.policy())
		frappe.set_user(PLAIN)
		self.refused(ack_module.record_signed_copy, ack.name, "/files/x", error=frappe.PermissionError)
		mine = frappe.get_doc(ACK, ack.name)
		mine.notes = "Mine"
		self.refused(mine.save, error=frappe.PermissionError)

	def test_nothing_on_a_pending_one_is_changed_by_hand_but_the_notes(self):
		ack = self.ack(self.policy())
		for field, value in (
			("due_date", "2030-01-01"),
			("signed_text", "Something else"),
			("acknowledged_at", "2026-01-01 10:00:00"),
			("employee", self.sub),
		):
			with self.subTest(field):
				doc = frappe.get_doc(ACK, ack.name)
				doc.set(field, value)
				self.refused(doc.save)
		doc = frappe.get_doc(ACK, ack.name)
		doc.notes = "On leave until Monday"
		doc.save()
		self.refused(doc.submit, says="Use Acknowledge")

	def test_a_closed_one_cannot_be_signed(self):
		first = self.policy()
		ack = self.ack(first)
		self.next(first)
		frappe.set_user(PLAIN)
		self.refused(ack_module.acknowledge_policy, ack.name, says="no longer in force")

	def test_one_made_by_hand_is_filled_by_the_system(self):
		policy = self.policy()
		frappe.db.delete(ACK, {"policy": policy.name, "employee": self.plain})
		values = {"doctype": ACK, "employee": self.plain, "policy": policy.name}
		made = frappe.get_doc({**values, "status": "Acknowledged", "due_date": "2020-01-01"}).insert()
		self.assertEqual((made.status, made.docstatus), ("Pending", 0))
		# days count from today for a policy already in force
		self.assertEqual(getdate(made.due_date), getdate(add_days(today(), 7)))
		self.assertIn("ZZ Conduct", made.signed_text)
		self.refused(frappe.get_doc(values).insert, says="already has")
		draft = self.policy(submit=False, policy_name="ZZ Draft")
		self.refused(frappe.get_doc({**values, "policy": draft.name}).insert, says="in force")

	def test_a_joiner_signs_the_policies_in_force(self):
		first = self.policy()
		second = self.next(first)
		draft = self.policy(submit=False, policy_name="ZZ Draft")
		joiner = self.employee("ZZ Joiner", self.dept, self.op)
		signed = frappe.get_all(ACK, {"employee": joiner}, pluck="policy")
		self.assertIn(second.name, signed)
		self.assertNotIn(first.name, signed)
		self.assertNotIn(draft.name, signed)
		self.assertEqual(policy_module.create_acknowledgements_for_employee(joiner), 0)

	# ------------------------------------------------------------------ who sees what
	def test_an_employee_sees_published_policies_and_their_own_acknowledgements(self):
		published = self.policy()
		draft = self.policy(submit=False, policy_name="ZZ Draft")
		theirs, other = self.ack(published), self.ack(published, self.sub)
		frappe.set_user(PLAIN)
		listed = frappe.get_list("HRMS Policy", pluck="name")
		self.assertIn(published.name, listed)
		self.assertNotIn(draft.name, listed)
		self.assertTrue(frappe.has_permission("HRMS Policy", doc=published.name))
		self.assertFalse(frappe.has_permission("HRMS Policy", doc=draft.name))
		self.assertEqual(frappe.get_list(ACK, {"policy": published.name}, pluck="name"), [theirs.name])
		self.assertTrue(frappe.has_permission(ACK, doc=theirs.name))
		self.assertFalse(frappe.has_permission(ACK, doc=other.name))
		# also where no user permission ties the login to its employee
		self.assertTrue(ack_module.has_permission(theirs, user=PLAIN))
		self.assertFalse(ack_module.has_permission(other, user=PLAIN))

	# ------------------------------------------------------------------ the migration
	def test_what_was_published_before_is_submitted_as_it_stands(self):
		def old(version, status, name="ZZ Before"):
			doc = self.policy(submit=False, policy_name=f"{name} {version}", version=version)
			frappe.db.set_value("HRMS Policy", doc.name, {"policy_name": name, "status": status})
			return doc.name

		first, second, draft = old("1.9", "Active"), old("1.10", "Active"), old("1.0", "Draft", "ZZ Later")
		signed, pending, live = (
			frappe.get_doc(
				{"doctype": ACK, "employee": employee, "policy": policy, "status": status, "name": name}
			)
			for name, employee, policy, status in (
				("zz-signed", self.plain, first, "Acknowledged"),
				("zz-pending", self.sub, first, "Pending"),
				("zz-live", self.sub, second, "Pending"),
			)
		)
		for doc in (signed, pending, live):
			doc.db_insert()
		for _again in range(2):
			submit_published_policies.execute()

		def seen(name):
			return frappe.db.get_value(
				"HRMS Policy", name, ["docstatus", "status", "supersedes", "superseded_by"]
			)

		self.assertEqual(seen(first), (1, "Superseded", None, second))
		self.assertEqual(seen(second), (1, "Active", first, None))
		self.assertEqual(seen(draft)[:2], (0, "Draft"))
		states = [
			frappe.db.get_value(ACK, name, ["docstatus", "status"])
			for name in ("zz-signed", "zz-pending", "zz-live")
		]
		self.assertEqual(states, [(1, "Acknowledged"), (0, "Closed"), (0, "Pending")])
