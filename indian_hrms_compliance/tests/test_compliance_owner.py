# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Returns and company documents belong to a KRA, and to whoever holds it (hr/compliance_owner.py)."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate, today

from indian_hrms_compliance.hr import compliance_owner as owner
from indian_hrms_compliance.hr import work
from indian_hrms_compliance.hr.doctype.company_document import company_document as documents
from indian_hrms_compliance.hr.doctype.compliance_filing import compliance_filing as filings
from indian_hrms_compliance.hr.doctype.compliance_type import compliance_type as types
from indian_hrms_compliance.hr.doctype.org_integrity_finding import org_integrity_finding as findings
from indian_hrms_compliance.overrides import compliance_calendar as calendar
from indian_hrms_compliance.patches.v15_0 import compliance_and_documents as carry_over
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD
from indian_hrms_compliance.tests.test_work import ANNA, BINA, CARL, WorkFixtures

FILING, DOCUMENT = owner.FILING, owner.DOCUMENT
RETURN_KIND, LICENCE = "ZZ Monthly Return", "ZZ Licence"


class ComplianceFixtures(WorkFixtures):
	def setUp(self):
		super().setUp()
		for doctype in (FILING, DOCUMENT):
			frappe.db.delete(doctype)
		frappe.db.delete("KRA Compliance Type")
		self.type(RETURN_KIND, frequency="Monthly", due_offset_days=20, due_offset_from="Period End")
		self.type(LICENCE, kind="Document", renew_before_days=60)

	def sheet(self, *args, **kwargs):
		"""An approved assignment, and the job that approving it puts in the queue."""
		doc = super().sheet(*args, **kwargs)
		work.pass_on([self.gst, self.tds])
		return doc

	def type(self, name, **values):
		return frappe.get_doc(
			{"doctype": "Compliance Type", "type_name": name, "kind": "Return", "area": "Other", **values}
		).insert()

	def handles(self, kra, *kinds, company=None):
		doc = frappe.get_doc("KRA", kra)
		doc.set("compliance_types", [{"compliance_type": kind, "for_company": company} for kind in kinds])
		doc.save()
		return doc

	def filing(self, due=None, **values):
		due = getdate(due or add_days(today(), 10))
		# no whole month: the KRA puts those on the calendar by itself
		start = add_days(due, -20)
		return frappe.get_doc(
			{
				"doctype": FILING,
				"company": self.company,
				"return_type": RETURN_KIND,
				"period_label": str(start),
				"period_start": start,
				"period_end": add_days(due, -5),
				"due_date": due,
				"filing_status": "Pending",
				**values,
			}
		).insert()

	def document(self, till=None, **values):
		return frappe.get_doc(
			{
				"doctype": DOCUMENT,
				"company": self.company,
				"document_type": LICENCE,
				"document_number": "ZZ/1",
				"valid_till": till or add_days(today(), 200),
				**values,
			}
		).insert()

	def upload(self, user, private=1):
		frappe.set_user(user)
		doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"zz-{frappe.generate_hash(length=6)}.txt",
				"content": frappe.generate_hash(),
				"is_private": private,
			}
		).insert(ignore_permissions=True)
		return doc.file_url

	def who(self, doc):
		return frappe.db.get_value(doc.doctype, doc.name, "responsible_person")


class TestWhoLooksAfterIt(ComplianceFixtures):
	def test_the_holder_of_the_kra_looks_after_its_kinds(self):
		self.sheet(self.anna, {self.gst: 60, self.tds: 40})
		self.handles(self.gst, RETURN_KIND, LICENCE)
		filing, licence = self.filing(add_days(today(), 12), period_label="own"), self.document()
		for doc in (filing, licence):
			self.assertEqual(
				(doc.kra, doc.employee, doc.responsible_person, doc.named_by_hand), (self.gst, self.anna, ANNA, 0)
			)

	def test_giving_the_kra_away_hands_over_what_is_open(self):
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND, LICENCE)
		filing, licence = self.filing(period_label="own"), self.document()
		done = self.filing(add_days(today(), -40), period_label="old")
		filings.file_it(done, "ACK", filed_on=add_days(today(), -41))
		filing.db_set("last_reminder_sent_on", today())
		calendar._upsert_compliance_todo(filing, ANNA)

		self.sheet(self.anna, {self.tds: 100}, from_date=today())
		self.assertEqual(self.who(filing), frappe.db.get_value("Employee", self.manager, "user_id"))
		self.sheet(self.bina, {self.gst: 100}, from_date=today())

		self.assertEqual([self.who(filing), self.who(licence), self.who(done)], [BINA, BINA, ANNA])
		filing.reload()
		licence.reload()
		name = frappe.db.get_value("Employee", self.bina, "employee_name")
		self.assertEqual((filing.employee_name, licence.employee_name), (name, name))
		self.assertIsNone(filing.last_reminder_sent_on)
		self.assertFalse(
			frappe.db.exists("ToDo", {"reference_name": filing.name, "allocated_to": ANNA, "status": "Open"})
		)

	def test_a_return_is_for_whoever_holds_the_kra_when_it_is_due(self):
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND)
		soon = self.filing(add_days(today(), 3), period_label="soon")
		later = self.filing(add_days(today(), 40), period_label="later")
		self.sheet(self.anna, {self.tds: 100}, from_date=add_days(today(), 20))
		self.sheet(self.bina, {self.gst: 100}, from_date=add_days(today(), 20))
		self.assertEqual([self.who(soon), self.who(later)], [ANNA, BINA])

	def test_a_person_named_by_hr_stays_until_taken_off_or_gone(self):
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND)
		filing = self.filing(period_label="own")
		filing.responsible_person = CARL
		filing.save()
		self.assertEqual((filing.employee, filing.named_by_hand), (self.carl, 1))
		self.sheet(self.anna, {self.tds: 100}, from_date=today())
		self.sheet(self.bina, {self.gst: 100}, from_date=today())
		self.assertEqual(self.who(filing), CARL)

		filing.reload()
		filing.responsible_person = None
		filing.save()
		self.assertEqual((filing.responsible_person, filing.named_by_hand), (BINA, 0))

		filing.responsible_person = CARL
		filing.save()
		frappe.db.set_value("User", CARL, "enabled", 0)
		owner.refresh()
		self.assertEqual(self.who(filing), BINA)

	def test_a_form_open_during_a_handover_does_not_bring_the_old_person_back(self):
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND)
		stale = self.filing(period_label="own")
		self.sheet(self.anna, {self.tds: 100}, from_date=today())
		stale.notes = "typed before the handover"
		self.assertRaises(frappe.TimestampMismatchError, stale.save)

	def test_without_a_kra_it_is_the_person_on_the_definition(self):
		definition = frappe.get_doc(
			{
				"doctype": owner.DEFINITION,
				"company": self.company,
				"return_type": RETURN_KIND,
				"responsible_person": CARL,
			}
		).insert()
		filing = self.filing()
		self.assertEqual((filing.kra, filing.responsible_person, filing.named_by_hand), (None, CARL, 0))
		definition.responsible_person = BINA
		definition.save()
		self.assertEqual(self.who(filing), BINA)
		# the KRA comes before the definition
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND)
		self.assertEqual(self.who(filing), ANNA)

	def test_an_archived_kra_looks_after_nothing(self):
		self.handles(self.gst, RETURN_KIND, LICENCE)
		frappe.db.set_value("KRA", self.gst, "status", "Archived")
		self.assertIsNone(owner.kra_for(self.company, RETURN_KIND))
		self.assertIsNone(self.filing().kra)

	def test_a_virtual_record_is_the_same_person(self):
		self.sheet(self.bina, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND)
		frappe.db.set_value(
			"Employee", self.bina, {"is_virtual_employee": 1, "virtual_of": self.anna, "user_id": None}
		)
		filing = self.filing()
		self.assertEqual((filing.employee, filing.responsible_person), (self.bina, ANNA))
		self.assertTrue(owner.looks_after(frappe._dict(kra=self.gst), ANNA))

	def test_nobody_at_all_leaves_it_to_hr(self):
		filing = self.filing()
		self.assertIsNone(filing.responsible_person)
		with patch.object(calendar, "_safe_pwa_notification", return_value=True) as sent:
			calendar._notify_compliance_filing(filing, "Due Today")
		self.assertIn(HR_HEAD, [call.kwargs["to_user"] for call in sent.call_args_list])

	def test_a_kra_can_handle_the_returns_of_another_company(self):
		other = self.other_company()
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND, company=other)
		self.assertEqual(owner.whose(other, RETURN_KIND)["responsible_person"], ANNA)
		self.assertIsNone(owner.whose(self.company, RETURN_KIND)["kra"])


class TestKindsOfAKRA(ComplianceFixtures):
	def test_a_kind_of_a_company_is_in_one_kra(self):
		self.handles(self.gst, RETURN_KIND)
		self.refused(self.handles, self.tds, RETURN_KIND, says="already")
		self.refused(self.handles, self.tds, LICENCE, LICENCE, says="listed twice")
		self.handles(self.tds, RETURN_KIND, company=self.other_company())

	def test_the_kra_puts_its_returns_on_the_calendar(self):
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND)
		rows = frappe.get_all(FILING, {"return_type": RETURN_KIND}, ["due_date", "responsible_person"])
		self.assertTrue(rows)
		self.assertTrue(all(getdate(row.due_date) >= getdate(today()) for row in rows))
		self.assertEqual({row.responsible_person for row in rows}, {ANNA})
		definition = frappe.get_doc(owner.DEFINITION, {"return_type": RETURN_KIND})
		self.assertEqual((definition.frequency, definition.due_offset_days), ("Monthly", 20))
		# the next night adds nothing that was due before the KRA took it on
		with patch.object(calendar, "BACKFILL_DAYS", 90):
			calendar.ensure_compliance_calendar()
		again = frappe.get_all(FILING, {"return_type": RETURN_KIND, "company": self.company})
		self.assertEqual(len(again), len(rows))

	def test_a_return_without_a_usual_date_waits_for_hr(self):
		self.type("ZZ Undated Return", frequency="Annual")
		kra = self.handles(self.gst, "ZZ Undated Return")
		self.assertFalse(frappe.db.exists(owner.DEFINITION, {"return_type": "ZZ Undated Return"}))
		self.assertTrue(kra.who_and_what()["kinds"][0]["no_dates"])
		found = [
			row for row in findings._check_return_without_due_dates() if row["reference_name"] == self.gst
		]
		self.assertIn("ZZ Undated Return", found[0]["detail"])

	def test_nobody_holding_a_kra_with_returns_is_a_finding(self):
		self.handles(self.gst, LICENCE)

		def named():
			return self.gst in [row["reference_name"] for row in findings._check_kra_without_holder()]

		self.assertTrue(named())
		self.sheet(self.anna, {self.gst: 100})
		self.assertFalse(named())

	def test_the_form_shows_what_is_open(self):
		self.handles(self.gst, RETURN_KIND, LICENCE)
		self.document(add_days(today(), 90), title="Second")
		first = self.document(add_days(today(), 80), title="First")
		row = frappe.get_doc("KRA", self.gst).who_and_what()["kinds"][1]
		self.assertEqual((row["count"], row["next"].name), (2, first.name))

	def test_a_kind_the_program_knows_stays(self):
		pf = frappe.get_doc("Compliance Type", "PF ECR")
		self.refused(pf.delete, says="so it stays")
		self.refused(frappe.rename_doc, "Compliance Type", "PF ECR", "ZZ PF", says="so it stays")
		pf.kind = "Document"
		self.refused(pf.save, says="kind stays")
		self.filing()
		used = frappe.get_doc("Compliance Type", RETURN_KIND)
		used.kind = "Document"
		self.refused(used.save, says="in use")
		# HR does not make one
		self.assertEqual(self.type("ZZ Mine", built_in=1).built_in, 0)

	def test_deleted_kinds_do_not_come_back(self):
		frappe.delete_doc("Compliance Type", "ITC-04", force=True)
		frappe.db.delete("Compliance Type", "LWF")
		types.seed()
		self.assertFalse(frappe.db.exists("Compliance Type", "ITC-04"))
		self.assertEqual(frappe.db.get_value("Compliance Type", "LWF", "state_needed"), 1)

	def test_dates_of_tax_deducted_from_vendors(self):
		def due(kind, frequency):
			row = frappe._dict(return_type=kind, frequency=frequency, due_offset_days=31)
			return {label: str(day) for label, _s, _e, day in calendar._spec_for_definition(row, "2026-04-01")}

		deposit = due("TDS Deposit on Vendors", "Monthly")
		self.assertEqual((deposit["Nov 2026"], deposit["Mar 2027"]), ("2026-12-07", "2027-04-30"))
		self.assertEqual(due("TDS Statement on Vendors", "Quarterly")["Q4 FY 2026-27"], "2027-05-31")


class TestFiling(ComplianceFixtures):
	def setUp(self):
		super().setUp()
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND, LICENCE)
		self.row = self.filing(add_days(today(), 2), period_label="own")

	def test_who_sees_it(self):
		def sees(user):
			frappe.set_user(user)
			listed = frappe.get_list(FILING, {"name": self.row.name}, pluck="name")
			opens = frappe.has_permission(FILING, "read", self.row.name)
			frappe.set_user("Administrator")
			self.assertEqual(bool(listed), bool(opens), user)
			return opens

		self.assertEqual([sees(user) for user in (ANNA, BINA, HR_EXEC)], [True, False, True])
		self.sheet(self.carl, {self.gst: 100}, backup=self.bina)
		self.assertTrue(sees(BINA), "the backup sees it as well")
		# whatever rights a site gives the role Employee
		self.assertEqual(
			[owner.has_permission(self.row, right, CARL) for right in ("read", "write", "delete", "share")],
			[True, False, False, False],
		)

	def test_the_holder_files_with_proof_and_changes_nothing_else(self):
		frappe.set_user(ANNA)
		mark = filings.mark_as_filed
		self.refused(mark, self.row.name, says="acknowledgement")
		self.refused(mark, self.row.name, "ACK-1", add_days(today(), 1), says="future")
		self.refused(mark, self.row.name, "ACK-1", add_days(self.row.period_start, -1), says="before its period")
		self.refused(frappe.get_doc(FILING, self.row.name).save, exc=frappe.PermissionError)
		self.refused(filings.waive, self.row.name, "no", exc=frappe.PermissionError)
		mark(self.row.name, "ACK-1")
		self.row.reload()
		self.assertEqual(
			(self.row.filing_status, self.row.acknowledgement_number, self.row.employee),
			("Filed", "ACK-1", self.anna),
		)
		self.refused(mark, self.row.name, "ACK-2", says="already")

	def test_a_colleague_does_not_file(self):
		frappe.set_user(BINA)
		self.refused(filings.mark_as_filed, self.row.name, "ACK-1", exc=frappe.PermissionError)

	def test_the_copy_is_the_users_own_and_private(self):
		theirs, public = self.upload(BINA), self.upload(ANNA, private=0)
		frappe.set_user(ANNA)
		self.refused(filings.mark_as_filed, self.row.name, proof=theirs, exc=frappe.PermissionError)
		self.refused(filings.mark_as_filed, self.row.name, proof=public, says="private")
		mine = self.upload(ANNA)
		filings.mark_as_filed(self.row.name, proof=mine)
		self.assertEqual(frappe.db.get_value("File", {"file_url": mine}, "attached_to_name"), self.row.name)

	def test_hr_waives_and_reopens_with_a_reason(self):
		frappe.set_user(HR_HEAD)
		self.refused(filings.waive, self.row.name, " ", says="Write why")
		filings.waive(self.row.name, "nothing sold")
		self.refused(filings.reopen, self.row.name, "", says="Write why")
		filings.reopen(self.row.name, "sold after all")
		self.row.reload()
		self.assertEqual((self.row.filing_status, self.row.responsible_person), ("Pending", ANNA))
		self.refused(filings.reopen, self.row.name, "again", says="is open")

	def test_a_reopened_return_needs_its_proof_again(self):
		filings.mark_as_filed(self.row.name, acknowledgement_number="ACK-7")
		filings.reopen(self.row.name, "wrong month")
		self.refused(filings.mark_as_filed, self.row.name, says="acknowledgement")
		kept = frappe.get_all("Comment", {"reference_name": self.row.name, "comment_type": "Info"}, pluck="content")
		self.assertTrue(any("ACK-7" in text and "wrong month" in text for text in kept), kept)

	def test_a_supplementary_row_goes_to_whoever_does_the_work_now(self):
		calendar._raise_supplementary(self.row, 100, 0)
		extra = frappe.get_doc(FILING, {"supplementary": 1})
		self.assertEqual((extra.responsible_person, extra.named_by_hand), (ANNA, 0))

	def test_delay_costs_what_the_definition_says(self):
		row = frappe._dict(return_type=RETURN_KIND, due_date="2026-01-01", filed_on="2026-01-11", amount_filed=36500)
		definition = frappe._dict(penalty_rate_pct=18, penalty_per_day=50)
		self.assertEqual(calendar._compute_penalty(row, definition)[0], 180 + 500)


class TestCompanyDocument(ComplianceFixtures):
	def setUp(self):
		super().setUp()
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, LICENCE)

	def rows_of(self, doc):
		return frappe.get_all(
			FILING, {"linked_filing_name": doc.name}, ["name", "due_date", "filing_status"], order_by="due_date"
		)

	def test_what_a_document_needs(self):
		self.refused(self.document, document_type=RETURN_KIND, says="not a kind of document")
		self.refused(self.document, valid_from=add_days(today(), 300), says="before it starts")
		self.refused(self.document, file="/files/zz.pdf", says="private")
		bare = frappe.get_doc({"doctype": DOCUMENT, "company": self.company, "document_type": LICENCE})
		self.refused(bare.insert, says="tick No Expiry")
		doc = self.document()
		self.assertEqual((doc.title, doc.renew_before_days, doc.status), (LICENCE, 60, "Valid"))
		forever = self.document(no_expiry=1)
		self.assertEqual((forever.valid_till, forever.status), (None, "Valid"))

	def test_status_and_renewal_follow_the_expiry(self):
		far, near, gone = (self.document(add_days(today(), days)) for days in (61, 60, -1))
		self.assertEqual([doc.status for doc in (far, near, gone)], ["Valid", "Renewal Due", "Expired"])
		self.assertEqual(documents.follow_expiry(), 2)
		with patch.object(frappe, "log_error") as failed:
			self.assertEqual(documents.follow_expiry(), 0)
		failed.assert_not_called()
		self.assertEqual([len(self.rows_of(doc)) for doc in (far, near, gone)], [0, 1, 1])
		row = frappe.get_doc(FILING, self.rows_of(near)[0].name)
		self.assertEqual(
			(getdate(row.due_date), row.responsible_person), (getdate(near.valid_till), ANNA)
		)
		far.db_set("valid_till", add_days(today(), 5))
		documents.follow_expiry()
		self.assertEqual(frappe.db.get_value(DOCUMENT, far.name, "status"), "Renewal Due")

	def test_two_licences_may_expire_on_the_same_day(self):
		till = add_days(today(), 20)
		self.document(till, title="One"), self.document(till, title="Two")
		self.assertEqual(documents.follow_expiry(), 2)

	def test_the_holder_renews(self):
		doc = self.document(add_days(today(), 20), file="/private/files/zz-old.pdf")
		documents.follow_expiry()
		copy = self.upload(ANNA)
		till = add_days(today(), 385)
		frappe.set_user(ANNA)
		self.refused(documents.renew, doc.name, "", valid_till=till, says="Attach")
		self.refused(documents.renew, doc.name, copy, says="until when")
		self.refused(documents.renew, doc.name, copy, valid_till=doc.valid_till, says="valid beyond")
		self.refused(filings.mark_as_filed, self.rows_of(doc)[0].name, "ACK", says="Renewed button")
		documents.renew(doc.name, copy, "ZZ/2", valid_till=till)

		frappe.set_user("Administrator")
		old = doc.as_dict()
		doc.reload()
		self.assertEqual((doc.document_number, doc.status, doc.file), ("ZZ/2", "Valid", copy))
		kept = doc.renewals[0]
		self.assertEqual(
			(kept.document_number, getdate(kept.valid_till), kept.file, kept.renewed_by),
			("ZZ/1", getdate(old.valid_till), old.file, ANNA),
		)
		self.assertEqual([row.filing_status for row in self.rows_of(doc)], ["Filed"])
		# the next expiry opens a renewal of its own
		doc.db_set("valid_till", add_days(today(), 30))
		self.assertEqual(documents.follow_expiry(), 1)

	def test_a_late_renewal_is_late(self):
		doc = self.document(add_days(today(), -4))
		documents.follow_expiry()
		documents.renew(doc.name, self.upload("Administrator"), valid_till=add_days(today(), 300))
		row = frappe.get_doc(FILING, self.rows_of(doc)[0].name)
		self.assertEqual(
			(row.filing_status, row.days_late, row.penalty_amount, row.penalty_basis), ("Late Filed", 4, 0, "")
		)

	def test_others_neither_see_nor_renew(self):
		doc = self.document(add_days(today(), 20))
		copy = self.upload(BINA)
		self.assertFalse(frappe.has_permission(DOCUMENT, "read", doc.name))
		self.assertEqual(frappe.get_list(DOCUMENT, pluck="name"), [])
		self.refused(
			documents.renew, doc.name, copy, valid_till=add_days(today(), 400), exc=frappe.PermissionError
		)
		frappe.set_user(ANNA)
		self.assertEqual(frappe.get_list(DOCUMENT, pluck="name"), [doc.name])
		self.assertFalse(frappe.has_permission(DOCUMENT, "write", doc.name))

	def test_versions_and_expiry_are_not_rewritten(self):
		doc = self.document(add_days(today(), 20))
		documents.follow_expiry()
		doc.reload()
		doc.valid_till = add_days(today(), 300)
		self.refused(doc.save, says="Renewed button")
		documents.renew(doc.name, self.upload("Administrator"), valid_till=add_days(today(), 300))
		doc.reload()
		doc.renewals[0].document_number = "other"
		self.refused(doc.save, says="kept as they were")
		doc.reload()
		doc.set("renewals", [])
		self.refused(doc.save, says="kept as they were")
		self.refused(doc.delete, says="Close it")

	def test_closing_takes_the_approvers_role_and_a_reason(self):
		doc = self.document(add_days(today(), 20))
		documents.follow_expiry()
		frappe.set_user(HR_EXEC)
		self.refused(documents.close, doc.name, "sold", exc=frappe.PermissionError)
		frappe.set_user(HR_HEAD)
		self.refused(documents.close, doc.name, " ", says="Write why")
		documents.close(doc.name, "The vehicle is sold")
		self.assertEqual([row.filing_status for row in self.rows_of(doc)], ["Waived"])
		doc.reload()
		self.assertEqual((doc.status, doc.closed_reason), ("Closed", "The vehicle is sold"))
		doc.notes = "x"
		self.refused(doc.save, says="closed")
		self.refused(documents.renew, doc.name, "/private/files/x", says="closed")
		self.assertEqual(documents.follow_expiry(), 0)


class TestReminders(ComplianceFixtures):
	def night(self, day=None):
		"""The nightly job; returns who was told, by filing."""
		told = []
		with (
			patch.object(calendar, "_safe_pwa_notification", side_effect=lambda **kw: told.append(kw) or True),
			patch.object(calendar.frappe, "sendmail"),
			patch.object(calendar, "today", return_value=str(day or today())),
			patch.object(documents, "today", return_value=str(day or today())),
			patch.object(owner, "today", return_value=str(day or today())),
		):
			calendar.send_compliance_calendar_reminders()
		return told

	def test_a_renewal_is_announced_when_it_starts_and_at_each_stage(self):
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, LICENCE)
		doc = self.document(add_days(today(), 60))
		expected = {0: 1, 1: 0, 29: 0, 30: 1, 31: 0, 45: 1, 46: 0}
		for days, times in expected.items():
			told = [
				row for row in self.night(add_days(today(), days)) if row["to_user"] == ANNA
			]
			self.assertEqual(len(told), times, f"day {days}")
			if told:
				self.assertIn(doc.name, told[0]["message"])
		# HR hears of it in the last week
		last = self.night(add_days(today(), 53))
		self.assertIn(HR_HEAD, [row["to_user"] for row in last if "Escalation" in row["message"]])

	def test_a_company_without_payroll_has_its_returns(self):
		other = self.other_company()
		frappe.get_doc(
			{"doctype": owner.DEFINITION, "company": other, "return_type": RETURN_KIND, "frequency": "Monthly", "due_offset_days": 20}
		).insert()
		frappe.get_doc(
			{"doctype": owner.DEFINITION, "company": other, "return_type": "PF ECR", "frequency": "Monthly", "due_offset_days": 15}
		).insert()
		# a renewal far ahead does not put the calendar off
		self.document(add_days(today(), 55), company=other)
		documents.follow_expiry()
		calendar.ensure_compliance_calendar()
		kinds = set(frappe.get_all(FILING, {"company": other}, pluck="return_type"))
		self.assertEqual(kinds, {RETURN_KIND, LICENCE})

	def test_a_document_named_after_a_kind_of_return_is_refused(self):
		doc = frappe.new_doc(owner.DEFINITION)
		doc.update({"company": self.company, "return_type": LICENCE, "frequency": "Annual"})
		self.refused(doc.insert, says="Company Document")


class TestCarryOver(ComplianceFixtures):
	def test_open_returns_keep_their_person(self):
		frappe.get_doc(
			{
				"doctype": owner.DEFINITION,
				"company": self.company,
				"return_type": RETURN_KIND,
				"responsible_person": CARL,
			}
		).insert()
		usual, by_hand = self.filing(period_label="one"), self.filing(add_days(today(), 45), period_label="two")
		by_hand.db_set("responsible_person", BINA)
		frappe.db.set_value(FILING, {"name": ("in", (usual.name, by_hand.name))}, "named_by_hand", 0)
		carry_over.execute()
		carry_over.execute()
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND)
		self.assertEqual([self.who(usual), self.who(by_hand)], [ANNA, BINA])

	def test_kinds_have_the_names_they_had(self):
		stored = set(frappe.get_all(owner.DEFINITION, pluck="return_type", distinct=True))
		self.assertFalse(stored - set(frappe.get_all("Compliance Type", pluck="name")))
