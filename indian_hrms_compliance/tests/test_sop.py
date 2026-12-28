# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""SOPs: versions of how a KRA is done, signed by whoever holds it (hrms_policy.py)."""

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance.api.accountability import get_accountability
from indian_hrms_compliance.hr import work
from indian_hrms_compliance.hr.doctype.hrms_policy import hrms_policy as sops
from indian_hrms_compliance.patches.v15_0 import playbook_becomes_sop
from indian_hrms_compliance.tests.test_work import ANNA, BINA, MANAGER, WorkFixtures
from indian_hrms_compliance.tests.utils import HRMSTestSuite

POLICY, ACK, JOB = "HRMS Policy", "Employee Policy Acknowledgement", "HRMS Task"


class SOPFixtures(WorkFixtures):
	def sheet(self, *args, **kwargs):
		"""An approved assignment, and the job that approving it puts in the queue."""
		doc = super().sheet(*args, **kwargs)
		work.pass_on([self.gst, self.tds])
		return doc

	def sop(self, name="ZZ How GST Is Done", submit=True, **values):
		doc = frappe.get_doc(
			{
				"doctype": POLICY,
				"kind": "SOP",
				"policy_name": name,
				"kra": self.gst,
				"company": self.company,
				"effective_date": today(),
				"steps": [
					{"step_text": "Download GSTR-2B"},
					{"step_text": "Match it with the purchases", "is_control_point": 1},
				],
				**values,
			}
		).insert()
		if submit:
			doc.submit()
		return doc

	def asked(self, sop, status="Pending"):
		return sorted(
			frappe.get_all(ACK, filters={"policy": sop.name, "status": status}, pluck="employee")
		)


class TestSOP(SOPFixtures, HRMSTestSuite):
	def test_it_is_for_the_holders_only(self):
		self.sheet(self.anna, {self.gst: 100})
		self.sheet(self.bina, {self.tds: 100})
		sop = self.sop()
		self.assertEqual(self.asked(sop), [self.anna])
		ack = frappe.get_doc(ACK, {"policy": sop.name})
		self.assertIn("the SOP 'ZZ How GST Is Done' version 1.0", ack.signed_text)
		self.assertIn("work by it", ack.signed_text)

	def test_it_follows_the_kra(self):
		self.sheet(self.anna, {self.gst: 100})
		sop = self.sop()
		self.sheet(self.anna, {self.tds: 100}, from_date=add_days(today(), -1))
		self.assertEqual((self.asked(sop), self.asked(sop, "Closed")), ([], [self.anna]))
		self.sheet(self.bina, {self.gst: 100}, from_date=today())
		self.assertEqual(self.asked(sop), [self.bina])

		# whoever gets it back is asked again, once, with days of their own
		frappe.db.set_value(ACK, {"employee": self.anna}, "due_date", add_days(today(), -30))
		self.sheet(self.anna, {self.gst: 100}, from_date=today())
		self.assertEqual(self.asked(sop), sorted([self.anna, self.bina]))
		self.assertEqual(frappe.db.count(ACK, {"policy": sop.name, "employee": self.anna}), 1)
		due = frappe.db.get_value(ACK, {"policy": sop.name, "employee": self.anna}, "due_date")
		self.assertEqual(str(due), add_days(today(), 7))

	def test_what_is_signed_stays(self):
		self.sheet(self.anna, {self.gst: 100})
		sop = self.sop()
		frappe.set_user(ANNA)
		frappe.get_doc(ACK, {"policy": sop.name}).acknowledge()
		frappe.set_user("Administrator")
		self.sheet(self.anna, {self.tds: 100}, from_date=add_days(today(), -1))
		self.sheet(self.anna, {self.gst: 100}, from_date=today())
		self.assertEqual(self.asked(sop, "Acknowledged"), [self.anna])

	def test_nobody_is_asked_where_it_needs_no_signature(self):
		self.sheet(self.anna, {self.gst: 100})
		sop = self.sop(requires_acknowledgement=0)
		sops.follow_holders()
		self.assertEqual(self.asked(sop), [])

	def test_a_version_that_starts_later_is_the_one_to_sign(self):
		first = self.sop()
		later = frappe.get_doc(POLICY, sops.make_new_version(first.name))
		later.effective_date = add_days(today(), 10)
		later.submit()
		self.sheet(self.anna, {self.gst: 100})
		self.assertEqual((self.asked(first), self.asked(later)), ([], [self.anna]))

	def test_a_joiner_does_not_get_sops_with_the_policies(self):
		sop = self.sop()
		self.assertNotIn(sop.name, [row.name for row in sops.policies_to_acknowledge(self.company)])

	def test_what_an_sop_needs(self):
		self.refused(self.sop, kra=None, says="Choose who can see this SOP")
		draft = self.sop("ZZ Draft", submit=False)
		draft.company = self.other_company()
		self.refused(draft.save, says="same company as its KRA")
		frappe.db.set_value("KRA", self.tds, "status", "Archived")
		self.refused(self.sop, kra=self.tds, says="is not active")
		self.refused(self.sop, steps=[], says="Enter the steps")

	def test_the_company_is_that_of_the_kra(self):
		# the form fills in the default company of whoever writes it
		sop = self.sop(company=self.other_company(), submit=False)
		self.assertEqual(sop.company, self.company)
		self.assertTrue(sop.name.startswith(self.company))

	def test_policy_and_sop_keep_to_their_fields(self):
		sop = self.sop(policy_category="Safety", submit=False)
		self.assertFalse(sop.policy_category)
		policy = {"kind": "Policy", "policy_category": "Safety", "content_html": "Wear a helmet"}
		policy = self.sop("ZZ Safety", submit=False, **policy)
		self.assertEqual((policy.kra, policy.steps), (None, []))
		self.refused(self.sop, "ZZ None", kind="Policy", says="Choose the Category")

	def test_a_name_stays_of_its_kind(self):
		self.sop()
		self.refused(
			self.sop, kind="Policy", policy_category="Safety", version="2.0", says="name of a SOP already"
		)


class TestSOPInAJob(SOPFixtures, HRMSTestSuite):
	def test_only_one_in_force_of_the_same_kra(self):
		sop, draft = self.sop(), self.sop("ZZ Draft", submit=False)
		job = self.job(self.gst, playbook=sop.name)
		self.assertEqual(job.playbook, sop.name)
		self.refused(self.job, self.gst, task_name="ZZ B", playbook=draft.name, says="in force")
		self.refused(self.job, self.tds, task_name="ZZ C", playbook=sop.name, says="is of the KRA")
		policy = self.sop("ZZ P", kind="Policy", policy_category="Safety", content_html="x y")
		self.refused(self.job, self.gst, task_name="ZZ D", playbook=policy.name, says="in force")

	def test_a_new_version_takes_its_place_when_it_starts(self):
		first = self.sop()
		job = self.job(self.gst, playbook=first.name)
		later = frappe.get_doc(POLICY, sops.make_new_version(first.name))
		later.effective_date = add_days(today(), 5)
		later.submit()
		self.assertEqual(frappe.db.get_value(JOB, job.name, "playbook"), first.name)
		frappe.db.set_value(POLICY, first.name, "superseded_date", today())
		sops.supersede_due_versions()
		self.assertEqual(frappe.db.get_value(JOB, job.name, "playbook"), later.name)
		job.reload()
		job.save()  # the job itself still saves

	def test_two_versions_due_together(self):
		first = self.sop()
		job = self.job(self.gst, playbook=first.name)
		second = frappe.get_doc(POLICY, sops.make_new_version(first.name))
		second.effective_date = add_days(today(), 5)
		second.submit()
		third = frappe.get_doc(POLICY, sops.make_new_version(second.name))
		third.effective_date = add_days(today(), 5)
		third.submit()
		for name in (first.name, second.name):
			frappe.db.set_value(POLICY, name, "superseded_date", today())
		sops.supersede_due_versions()
		self.assertEqual(frappe.db.get_value(JOB, job.name, "playbook"), third.name)

	def test_a_retired_one_leaves_the_job(self):
		sop = self.sop()
		job = self.job(self.gst, playbook=sop.name)
		sops.retire_policy(sop.name, "Done by the consultant now")
		self.assertIsNone(frappe.db.get_value(JOB, job.name, "playbook"))

	def test_the_steps_are_for_the_company_only(self):
		sop = self.sop()
		frappe.set_user(ANNA)
		found = sops.get_sop_steps(sop.name)
		self.assertEqual(found["steps"][0].step_text, "Download GSTR-2B")
		self.assertEqual(found["title"], "ZZ How GST Is Done")
		self.assertEqual(sops.get_sop_steps("ZZ no such SOP")["steps"], [])
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.anna, "company", self.other_company())
		frappe.set_user(ANNA)
		with self.assertRaises(frappe.PermissionError):
			sops.get_sop_steps(sop.name)
		self.assertNotIn(sop.name, frappe.get_list(POLICY, pluck="name"))

	def test_the_kra_shows_who_has_to_sign(self):
		self.sheet(self.anna, {self.gst: 100})
		sop = self.sop()
		row = next(r for r in frappe.get_doc("KRA", self.gst).who_and_what()["sops"] if r["name"] == sop.name)
		self.assertEqual((row["status"], row["waiting"]), ("Active", 1))

	def test_whoever_keeps_it_is_named_when_they_leave(self):
		self.sop(policy_owner=BINA)
		self.assertEqual(
			[row["title"] for row in get_accountability(self.bina)["owned_policies"]], ["ZZ How GST Is Done"]
		)

	def test_the_keeper_can_change_after_publishing(self):
		sop = self.sop(policy_owner=BINA)
		sop.policy_owner = MANAGER
		sop.save()
		sop.kra = self.tds
		self.refused(sop.save, says="Not allowed to change")


class TestCarryOver(SOPFixtures, HRMSTestSuite):
	"""The patch reads the old tables; they are on every site that had playbooks."""

	def setUp(self):
		super().setUp()
		if not frappe.db.table_exists("Playbook"):
			self.skipTest("this site never had the Playbook")

	def playbook(self, title, **values):
		row = {
			"name": title, "title": title, "status": "Active", "version": 3, "docstatus": 0,
			"creation": "2026-08-01 10:00:00", "modified": "2026-09-01 10:00:00", "owner": "Administrator",
			"modified_by": "Administrator", "company": self.company, **values,
		}  # fmt: skip
		self.raw("Playbook", row)
		for idx, text in enumerate(("One", "Two"), 1):
			self.raw(
				"Playbook Step",
				{
					"name": f"{title}-{idx}"[-140:], "parent": title, "parenttype": "Playbook", "parentfield": "steps",
					"idx": idx, "step_text": text, "is_control_point": idx - 1,
				},
			)  # fmt: skip
		return title

	def raw(self, doctype, row):
		columns = ", ".join(f"`{key}`" for key in row)
		frappe.db.sql(
			f"INSERT INTO `tab{doctype}` ({columns}) VALUES ({', '.join(['%s'] * len(row))})", tuple(row.values())
		)

	def carried(self, title):
		playbook = frappe.db.sql("SELECT * FROM `tabPlaybook` WHERE name = %s", title, as_dict=True)[0]
		playbook_becomes_sop.carry_over(playbook)
		return frappe.get_all(
			POLICY, filters={"policy_name": ("like", f"{title}%"), "kind": "SOP"}, fields=["*"], order_by="company"
		)

	def test_an_active_one_with_its_jobs(self):
		title = self.playbook("ZZ Old GST", kra=self.gst, dri=self.anna, reference_attachment="/private/files/zz.pdf")
		job = self.job(self.gst)
		job.db_set("playbook", title)
		(sop,) = self.carried(title)
		self.assertEqual(
			(sop.status, sop.docstatus, sop.version, sop.kra, sop.policy_owner, sop.requires_acknowledgement),
			("Active", 1, "3.0", self.gst, ANNA, 0),
		)
		self.assertEqual([row.step_text for row in sops.steps_of(sop.name)], ["One", "Two"])
		self.assertEqual((sop.attachment, str(sop.effective_date)), ("/private/files/zz.pdf", "2026-08-01"))
		self.assertEqual(frappe.db.get_value(JOB, job.name, "playbook"), sop.name)
		# a second run changes nothing, and a new version works
		self.assertEqual(len(self.carried(title)), 1)
		new = frappe.get_doc(POLICY, sops.make_new_version(sop.name))
		self.assertEqual((new.version, len(new.steps), new.kra), ("4.0", 2, self.gst))

	def test_the_kra_comes_from_the_jobs(self):
		title = self.playbook("ZZ Old No KRA", company=None)
		job = self.job(self.tds)
		job.db_set("playbook", title)
		(sop,) = self.carried(title)
		self.assertEqual((sop.kra, sop.company), (self.tds, self.company))

	def test_draft_and_retired(self):
		(draft,) = self.carried(self.playbook("ZZ Old Draft", status="Draft", kra=self.gst))
		(gone,) = self.carried(self.playbook("ZZ Old Gone", status="Retired", kra=self.gst))
		self.assertEqual((draft.status, draft.docstatus, draft.effective_date), ("Draft", 0, None))
		self.assertEqual((gone.status, gone.docstatus, str(gone.retired_on)), ("Retired", 1, "2026-09-01"))
		doc = frappe.get_doc(POLICY, draft.name)
		doc.effective_date = today()
		doc.submit()

	def test_a_name_too_long_or_taken(self):
		self.sop("ZZ Old Safety", kind="Policy", policy_category="Safety", content_html="x y")
		(sop,) = self.carried(self.playbook("ZZ Old Safety", kra=self.gst))
		self.assertEqual(sop.policy_name, "ZZ Old Safety (SOP)")
		long = self.playbook("ZZ Old " + "x" * 130, kra=self.gst)
		playbook = frappe.db.sql("SELECT * FROM `tabPlaybook` WHERE name = %s", long, as_dict=True)[0]
		self.assertLessEqual(len(playbook_becomes_sop.make_sop(playbook, self.company, self.gst)), 140)
