# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""SOPs that are nobody's task: looked up in the SOP Library by whoever may see them."""

import frappe
from frappe.utils import add_days, today

from indian_hrms_compliance.api import sop_library as library
from indian_hrms_compliance.hr.doctype.hrms_policy import hrms_policy as sops
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD, MANAGER
from indian_hrms_compliance.tests.test_sop import ACK, POLICY, SOPFixtures
from indian_hrms_compliance.tests.test_work import ANNA, BINA
from indian_hrms_compliance.tests.utils import HRMSTestSuite

EVERYBODY, CHOSEN = sops.EVERYBODY, sops.CHOSEN
IMPORT = "ZZ Bill of an Import"


class LibraryFixtures(SOPFixtures):
	def guide(self, name=IMPORT, readers=None, submit=True, **values):
		values = {
			"kra": None,
			"requires_acknowledgement": 0,
			"topic": "Imports",
			"keywords": "BL, customs",
			"seen_by": CHOSEN if readers else EVERYBODY,
			"readers": [{"for_type": kind, "reader": reader} for kind, reader in readers or []],
			"steps": [{"step_text": "Enter the bill of lading number", "link": "/app/purchase-invoice/new"}],
			**values,
		}
		return self.sop(name, submit=submit, **values)

	def seen(self, user, search=None):
		"""What the library shows; the list of the desk has to agree with opening one."""
		before = frappe.session.user
		frappe.set_user(user)
		try:
			names = {row.name for row in library.get_sops(search) if row.title.startswith("ZZ")}
			for name in frappe.get_all(POLICY, filters={"kind": "SOP", "docstatus": 1}, pluck="name"):
				self.assertEqual(bool(library.get_sop(name)), name in frappe.get_list(POLICY, pluck="name", limit=0))
			return names
		finally:
			frappe.set_user(before)

	def child_department(self, parent):
		return (
			frappe.get_doc(
				{"doctype": "Department", "department_name": "ZZ Below", "company": self.company, "parent_department": parent}
			)
			.insert(ignore_permissions=True)
			.name
		)


class TestSOPLibrary(LibraryFixtures, HRMSTestSuite):
	def test_everybody_of_the_company(self):
		sop = self.guide()
		self.assertEqual((self.seen(ANNA), self.seen(BINA)), ({sop.name}, {sop.name}))
		frappe.db.set_value("Employee", self.anna, "company", self.other_company())
		self.assertEqual(self.seen(ANNA), set())
		self.assertFalse(frappe.db.exists(ACK, {"policy": sop.name}), "nobody signs it")

	def test_chosen_people_only(self):
		sop = self.guide(readers=[("Employee", self.anna)])
		self.assertEqual((self.seen(ANNA), self.seen(BINA), self.seen(HR_HEAD)), ({sop.name}, set(), {sop.name}))
		frappe.set_user(BINA)
		self.assertIsNone(library.get_sop(sop.name))
		with self.assertRaises(frappe.DoesNotExistError):
			library.tell_what_is_wrong(sop.name, "x")
		with self.assertRaises(frappe.PermissionError):
			sops.get_sop_steps(sop.name)

	def test_a_department_with_those_below_it(self):
		top = frappe.get_doc(
			{"doctype": "Department", "department_name": "ZZ Top", "company": self.company, "is_group": 1}
		).insert(ignore_permissions=True)
		below = self.child_department(top.name)
		frappe.db.set_value("Employee", self.anna, "department", below)
		sop = self.guide(readers=[("Department", top.name)])
		self.assertEqual((self.seen(ANNA), self.seen(BINA)), ({sop.name}, set()))
		self.assertEqual([emp.name for emp in sops.people_of(sop)], [self.anna])

	def test_a_designation_counts_in_its_own_company(self):
		sop = self.guide(readers=[("Designation", self.title)])
		self.assertEqual(self.seen(ANNA), {sop.name})
		frappe.db.set_value("Employee", self.anna, "company", self.other_company())
		self.assertEqual(self.seen(ANNA), set())
		# a person named on it may be of another company of the group
		sop.append("readers", {"for_type": "Employee", "reader": self.anna})
		sop.save()
		self.assertEqual(self.seen(ANNA), {sop.name})

	def test_who_sees_it_can_change_after_publishing(self):
		sop = self.guide(readers=[("Employee", self.anna)])
		sop.set("readers", [{"for_type": "Employee", "reader": self.bina}])
		sop.save()
		self.assertEqual((self.seen(ANNA), self.seen(BINA)), (set(), {sop.name}))
		sop.set("readers", [])
		self.refused(sop.save, says="Add the departments")
		sop.reload()
		sop.seen_by = EVERYBODY
		sop.save()
		self.assertEqual((self.seen(ANNA), sop.readers), ({sop.name}, []))

	def test_the_holder_and_the_keeper_always_see_it(self):
		self.sheet(self.anna, {self.gst: 100})
		sop = self.guide(kra=self.gst, readers=[("Employee", self.carl)], policy_owner=BINA)
		self.assertEqual((self.seen(ANNA), self.seen(BINA)), ({sop.name}, {sop.name}))

	def test_whoever_does_a_job_by_it_sees_the_steps(self):
		sop = self.guide(kra=self.gst, readers=[("Employee", self.carl)])
		job = self.job(self.gst, playbook=sop.name)
		self.assertEqual(self.seen(BINA), set())
		goal = frappe.get_doc(
			{"doctype": "Goal", "goal_name": "ZZ Once", "employee": self.bina, "company": self.company, "start_date": today(), "task_template": job.name}
		)
		goal.flags.ignore_validate = goal.flags.ignore_mandatory = True
		goal.insert(ignore_permissions=True)
		frappe.db.set_value("Goal", goal.name, {"task_template": job.name, "employee": self.bina})
		self.assertEqual(self.seen(BINA), {sop.name})

	def test_a_signature_where_it_is_asked_for(self):
		sop = self.guide(readers=[("Employee", self.anna)], requires_acknowledgement=1)
		self.assertEqual(self.asked(sop), [self.anna])
		sop.set("readers", [{"for_type": "Employee", "reader": self.bina}])
		sop.save()
		sops.follow_one(sop.name)
		self.assertEqual((self.asked(sop), self.asked(sop, "Closed")), ([self.bina], [self.anna]))
		self.assertEqual(self.seen(ANNA), set(), "asked once, and no longer")

	def test_search(self):
		sop = self.guide(content_html="<p>Freight and <strong>clearing</strong> charges</p>")
		other = self.guide("ZZ Lost ID Card", topic="HR", keywords=None, steps=[{"step_text": "Tell HR about lading"}])
		self.assertEqual(self.seen(ANNA, "lading"), {sop.name, other.name})
		for words in ("bill LADING", "customs", "imports", "clearing charges", "import freight"):
			self.assertEqual(self.seen(ANNA, words), {sop.name}, words)
		for words in ("strong", "lading moon", "100%", "?!"):
			self.assertEqual(self.seen(ANNA, words), set(), words)
		# wrongly spelt, a whole question, one word too many
		for words in ("ladding bil", "custms", "clearng chrges", "how to enter the bill of lading?", "bill lading form"):
			self.assertEqual(self.seen(ANNA, words), {sop.name}, words)
		frappe.set_user(ANNA)
		self.assertEqual(library.get_sops("bill")[0].name, sop.name)

	def test_search_keeps_to_what_is_shown(self):
		self.guide("ZZ Secret Merger", readers=[("Employee", self.bina)])
		for words in ("secret", "secrt merger"):
			self.assertEqual((self.seen(ANNA, words), len(self.seen(BINA, words))), (set(), 1), words)

	def test_only_what_is_in_force(self):
		first = self.guide()
		later = frappe.get_doc(POLICY, sops.make_new_version(first.name))
		self.assertEqual((later.topic, later.seen_by, later.steps[0].link), ("Imports", EVERYBODY, "/app/purchase-invoice/new"))
		later.effective_date = add_days(today(), 5)
		later.submit()
		self.assertEqual(self.seen(ANNA), {first.name})
		frappe.db.set_value(POLICY, first.name, "superseded_date", today())
		frappe.db.set_value(POLICY, later.name, "effective_date", today())
		sops.supersede_due_versions()
		self.assertEqual(self.seen(ANNA), {later.name})
		self.assertEqual(library.get_sop(first.name)["newer"], later.name)

	def test_files_go_on_to_the_new_version(self):
		first = self.guide(readers=[("Employee", self.anna)], submit=False)
		file = frappe.get_doc(
			{"doctype": "File", "file_name": "zz-bl.txt", "content": "x", "is_private": 1, "attached_to_doctype": POLICY, "attached_to_name": first.name}
		).insert()
		first.steps[0].file = file.file_url
		first.save()
		first.submit()
		new = frappe.get_doc(POLICY, sops.make_new_version(first.name))
		new.set("readers", [{"for_type": "Employee", "reader": self.bina}])
		new.effective_date = today()
		new.submit()
		on_new = frappe.get_all("File", filters={"attached_to_name": new.name}, fields=["name", "file_url"])
		self.assertEqual([row.file_url for row in on_new], [file.file_url])
		self.assertTrue(frappe.get_doc("File", on_new[0].name).has_permission("read", user=BINA))
		self.assertFalse(frappe.get_doc("File", on_new[0].name).has_permission("read", user=ANNA))

	def test_what_is_wrong_goes_to_the_keeper(self):
		sop = self.guide(policy_owner=BINA)
		frappe.set_user(ANNA)
		self.refused(library.tell_what_is_wrong, sop.name, "  ", says="Write what is wrong")
		library.tell_what_is_wrong(sop.name, "Step 1 <b>moved</b>")
		frappe.set_user("Administrator")
		comment = frappe.get_last_doc("Comment", {"reference_name": sop.name, "comment_type": "Comment"})
		self.assertIn("Step 1 moved", comment.content)
		self.assertEqual(comment.comment_email, ANNA)

	def test_links_and_policies(self):
		self.refused(self.guide, steps=[{"step_text": "x", "link": "javascript:alert(1)"}], says="link has to start")
		self.refused(self.guide, steps=[{"step_text": "x", "link": "//evil.example"}], says="link has to start")
		policy = self.guide("ZZ Safety", kind="Policy", policy_category="Safety", content_html="Helmet", submit=False)
		self.assertEqual((policy.seen_by, policy.topic, policy.steps), (None, None, []))


class TestHeadOfDepartmentWrites(LibraryFixtures, HRMSTestSuite):
	def setUp(self):
		super().setUp()
		frappe.db.set_value("Department", self.dept, "department_head", self.anna)

	def as_head(self, **values):
		frappe.set_user(ANNA)
		try:
			return self.guide("ZZ Of My Department", readers=[("Department", self.dept)], submit=False, **values)
		finally:
			frappe.set_user("Administrator")

	def test_drafts_and_hr_publishes(self):
		draft = self.as_head()
		self.assertEqual((draft.docstatus, draft.policy_owner), (0, ANNA))
		frappe.set_user(ANNA)
		self.assertIn(draft.name, frappe.get_list(POLICY, pluck="name"))
		self.assertEqual(library.get_sop(draft.name)["status"], "Draft")
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(POLICY, draft.name).submit()
		frappe.set_user(BINA)
		self.assertIsNone(library.get_sop(draft.name))
		frappe.set_user(HR_HEAD)
		draft = frappe.get_doc(POLICY, draft.name)
		draft.submit()
		# published: only a new version changes it, and the head may write that
		frappe.set_user(ANNA)
		draft = frappe.get_doc(POLICY, draft.name)
		draft.keywords = "x"
		self.assertRaises(frappe.PermissionError, draft.save)
		self.assertTrue(sops.make_new_version(draft.name))

	def test_not_a_policy_nor_what_others_keep(self):
		of_hr = self.guide(policy_owner=BINA)
		frappe.set_user(ANNA)
		with self.assertRaises(frappe.PermissionError):
			self.guide("ZZ P", kind="Policy", policy_category="Safety", content_html="x", submit=False)
		with self.assertRaises(frappe.PermissionError):
			self.guide("ZZ Elsewhere", company=self.other_company_as_admin(), submit=False)
		with self.assertRaises(frappe.PermissionError):
			sops.make_new_version(of_hr.name)

	def other_company_as_admin(self):
		frappe.set_user("Administrator")
		name = self.other_company()
		frappe.set_user(ANNA)
		return name

	def test_nobody_else_writes(self):
		for user in (BINA, MANAGER):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				self.guide("ZZ Not Mine", submit=False)
