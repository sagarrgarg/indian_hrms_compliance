# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The month works itself out from the jobs and the returns (hr/scores.py), a job somebody cannot
do goes to their manager (hr/task_moves.py), and the year is the average of its months."""

from datetime import date
from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate, today

from indian_hrms_compliance import api
from indian_hrms_compliance.api import command_centre, my_work
from indian_hrms_compliance.hr import kpi, scores, task_moves, work
from indian_hrms_compliance.hr.doctype.appraisal_cycle import appraisal_cycle as cycle_module
from indian_hrms_compliance.hr.doctype.company_document import company_document as documents
from indian_hrms_compliance.hr.doctype.hrms_task import hrms_task
from indian_hrms_compliance.hr.doctype.monthly_score import monthly_score
from indian_hrms_compliance.hr.doctype.monthly_score.monthly_score import work_out_again, write_note
from indian_hrms_compliance.hr.kpi import LOWER_IS_BETTER
from indian_hrms_compliance.hr.report.task_compliance.task_compliance import execute as task_compliance
from indian_hrms_compliance.overrides.appraisal import kra_compliance
from indian_hrms_compliance.tests.test_compliance_owner import (
	LICENCE,
	RETURN_KIND,
	ComplianceFixtures,
)
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, MANAGER, MD
from indian_hrms_compliance.tests.test_work import ANNA, BINA, CARL, SHEET

JUNE = date(2025, 6, 1)
SCORE = scores.RECORD


class ScoreFixtures(ComplianceFixtures):
	def setUp(self):
		super().setUp()
		frappe.db.delete(SCORE)
		frappe.db.delete(SCORE + " KRA")

	def since(self, employee, kras, day):
		"""An assignment of a time whose scores are fixed long since."""
		with patch.object(work, "first_open_day", return_value=date(2024, 1, 1)):
			return self.sheet(employee, kras, day)

	def number(self, kra=None, **values):
		return self.job(kra, completion_type="Numeric Entry", **{"target_value": 100, **values})

	def goal(self, job, day, value=None, status="Completed", employee=None, **values):
		"""One job of that day; done and handed in, unless told otherwise."""
		day = getdate(day)
		goal = hrms_task._create_task_instance(
			job, employee or self.anna, {"label": str(day), "start": day, "end": day, "due_date": day}
		)
		done = status == "Completed"
		goal.db_set(
			{
				"status": status,
				"progress": 100 if done else 0,
				"submitted_at": f"{day} 18:00:00" if done else None,
				"numeric_value": value or 0,
				**values,
			}
		)
		return goal

	def days(self, job, done, missed=0, **values):
		for n in range(done + missed):
			self.goal(job, date(2025, 6, n + 2), status="Completed" if n < done else "Pending", **values)

	def month(self, employee=None, day=JUNE):
		return scores.month_scores([employee or self.anna], day).get(employee or self.anna)

	def by_kra(self, **kw):
		return {row["kra"]: row["score"] for row in self.month(**kw)["kras"]}

	def fixed(self, employee=None, month=JUNE, score=80, kras=None):
		"""A month fixed before, without the jobs behind it. ``kras``: {kra: (weight, score)}."""
		doc = frappe.new_doc(SCORE)
		doc.update({"employee": employee or self.anna, "month": month, "score": score})
		for kra, (weight, one) in (kras or {self.gst: (100, score)}).items():
			doc.append("kras", {"kra": kra, "weight": weight, "score": one or 0, "measured": one is not None})
		return doc.insert(ignore_permissions=True)


class TestMonth(ScoreFixtures):
	def test_jobs_and_numbers_and_returns_count_alike(self):
		self.sheet(self.anna, {self.gst: 60, self.tds: 40})
		self.handles(self.gst, RETURN_KIND)
		self.days(self.job(), done=3, missed=1)  # 75
		self.goal(self.number(), "2025-06-20", 50)  # 50
		self.goal(self.number(task_name="ZZ More Than Asked"), "2025-06-20", 300)  # 100, not 300
		for n, status in enumerate(("Filed", "Late Filed")):  # 50
			self.filing(date(2025, 6, 10 + n), period_label=f"June {n}").db_set("filing_status", status)
		self.days(self.job(self.tds, task_name="ZZ Challan"), done=1, missed=1)  # 50
		month = self.month()
		self.assertEqual(self.by_kra(), {self.gst: 68.8, self.tds: 50})
		self.assertEqual(month["score"], round((60 * 68.8 + 40 * 50) / 100, 1))
		shown = {m["label"]: m["detail"] for m in month["kras"][0]["measures"]}
		self.assertEqual(shown["Jobs"], "3 of 4 done")
		self.assertEqual(shown["Returns and renewals"], "1 of 2 in time")
		self.assertEqual(shown["ZZ Reconcile"], "50, target 100")

	def test_work_with_nothing_due_does_not_pull_the_month_down(self):
		self.sheet(self.anna, {self.gst: 30, self.tds: 70})
		self.days(self.job(), done=2)
		self.assertEqual(self.by_kra(), {self.gst: 100, self.tds: None})
		self.assertEqual(self.month()["score"], 100)
		self.assertIsNone(self.month(day="2025-04-10")["score"])
		self.assertIsNone(self.month(self.bina), "who has no work has no score")

	def test_a_number_left_out_costs(self):
		self.sheet(self.anna, {self.gst: 100})
		limit = self.number(target_value=2, kpi_direction=LOWER_IS_BETTER)
		self.goal(limit, "2025-06-05", 1)
		self.assertEqual(self.month()["score"], 100)
		self.goal(limit, "2025-06-06", status="Pending")
		self.assertEqual(self.month()["score"], 50)
		self.goal(limit, "2025-06-07", 9)  # 10 against 4
		self.assertEqual(self.month()["score"], round(4 / 10 * 100 * 2 / 3, 1))

	def test_a_number_without_a_target_counts_as_given_or_not(self):
		self.sheet(self.anna, {self.gst: 100})
		job = self.number(target_value=0)
		self.goal(job, "2025-06-05", 7)
		self.goal(job, "2025-06-06", status="Pending")
		self.assertEqual(self.month()["score"], 50)

	def test_nothing_is_missed_before_its_day_is_over(self):
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND)
		job, number = self.job(), self.number(task_name="ZZ Number")
		with (
			patch.object(scores, "today", return_value="2025-06-10"),
			patch.object(kpi, "today", return_value="2025-06-10"),
		):
			for day in ("2025-06-10", "2025-06-25"):
				self.goal(job, day, status="Pending")
				self.goal(number, day, status="Pending")
				self.filing(day, period_label=day)
			self.assertIsNone(self.month()["score"])
			self.goal(job, "2025-06-09", status="Pending")
			self.assertEqual(self.month()["score"], 0)

	def test_what_is_not_needed_or_waits_for_the_manager_costs_nothing(self):
		self.sheet(self.anna, {self.gst: 100})
		job = self.job()
		self.goal(job, "2025-06-02")
		self.goal(job, "2025-06-03", status="Closed")
		self.goal(job, "2025-06-04", status="In Progress", submitted_at="2025-06-04 17:00:00")
		self.assertEqual(self.month()["kras"][0]["measures"][0]["detail"], "1 of 1 done")
		self.goal(self.number(task_name="ZZ Number"), "2025-06-03", status="Closed")
		self.assertEqual(self.month()["score"], 100)
		row = task_compliance({"from_date": "2025-06-01", "to_date": "2025-06-30", "employee": self.anna})[1][
			0
		]
		self.assertEqual((row["total"], row["overdue"]), (2, 0))
		found = kra_compliance(self.anna, "2025-06-01", "2025-06-30")
		self.assertEqual((found[self.gst]["done"], found[self.gst]["missed"]), (1, 0))

	def test_weights_that_changed_count_by_days(self):
		self.sheet(self.anna, {self.gst: 100}, "2025-01-01")
		self.since(self.anna, {self.gst: 50, self.tds: 50}, "2025-06-11")
		self.days(self.job(), done=1)
		self.assertEqual(
			{r["kra"]: r["weight"] for r in self.month()["kras"]}, {self.gst: 66.67, self.tds: 33.33}
		)
		self.assertEqual([r["weight"] for r in self.month(day="2025-05-01")["kras"]], [100])
		self.assertEqual([r["weight"] for r in self.month(day="2025-07-01")["kras"]], [50, 50])

	def test_days_without_work_do_not_thin_the_weights(self):
		self.sheet(self.anna, {self.gst: 100}, "2025-01-01")
		self.since(self.anna, {self.tds: 100}, "2025-06-11").cancel()
		self.assertEqual([r["weight"] for r in self.month()["kras"]], [100])
		self.assertIsNone(self.month(day="2024-12-01"))
		self.since(self.anna, {}, "2025-06-21")  # all work taken away
		self.assertEqual([r["weight"] for r in self.month()["kras"]], [100])

	def test_work_for_somebody_else_is_not_in_ones_own_score(self):
		self.sheet(self.anna, {self.gst: 100})
		self.sheet(self.bina, {self.tds: 100})
		self.goal(self.job(), "2025-06-05", status="Pending", employee=self.bina, delegated_from=self.anna)
		self.assertIsNone(self.month(self.bina)["score"])

	def test_a_late_return_stays_with_whoever_had_it_due(self):
		self.sheet(self.anna, {self.gst: 100}, "2025-01-01")
		self.sheet(self.bina, {self.tds: 100}, "2025-01-01")
		self.handles(self.gst, RETURN_KIND)
		row = self.filing("2025-06-10", period_label="late")
		self.since(self.anna, {self.tds: 100}, "2025-06-20")
		self.since(self.bina, {self.gst: 100}, "2025-06-20")
		row.db_set("employee", self.bina)  # it is Bina's to file now
		self.assertEqual(self.by_kra(), {self.gst: 0, self.tds: None})
		self.assertEqual(self.by_kra(employee=self.bina), {self.tds: None, self.gst: None})
		for status in ("Waived", "Not Applicable"):
			row.db_set("filing_status", status)
			self.assertIsNone(self.month()["score"])


class TestFixing(ScoreFixtures):
	def setUp(self):
		super().setUp()
		self.sheet(self.anna, {self.gst: 100})
		self.task = self.job()
		self.days(self.task, done=3, missed=1)

	def fix(self, day="2025-07-05"):
		return scores.fix_scores(day)

	def test_the_month_before_is_fixed_once_from_the_5th(self):
		self.assertEqual(self.fix("2025-07-04"), [])
		with patch("indian_hrms_compliance.hr.salary_approval.tell") as tell:
			made = self.fix()
			self.assertEqual({call.args[0] for call in tell.call_args_list}, {ANNA, MANAGER})
		self.assertEqual(made, [f"{self.anna}-2025-06"])
		doc = frappe.get_doc(SCORE, made[0])
		self.assertEqual(
			(doc.score, doc.month, doc.manager, doc.company), (75, JUNE, self.manager, self.company)
		)
		self.assertEqual([(r.kra, r.weight, r.score, r.measured) for r in doc.kras], [(self.gst, 100, 75, 1)])
		self.assertIn("3 of 4 done", doc.kras[0].detail)
		self.assertEqual(self.fix("2025-07-06"), [])
		# what changes later does not rewrite it
		frappe.db.set_value("Goal", {"task_template": self.task.name}, "status", "Completed")
		self.assertEqual(frappe.db.get_value(SCORE, made[0], "score"), 75)

	def test_a_month_with_nothing_due_is_not_fixed(self):
		self.assertEqual(self.fix("2025-06-05"), [])
		self.assertFalse(frappe.db.exists(SCORE, {"employee": self.anna}))

	def test_one_that_fails_does_not_stop_the_others(self):
		self.sheet(self.bina, {self.gst: 100})
		self.goal(self.task, "2025-06-05", employee=self.bina)
		plain = monthly_score.MonthlyScore.take

		def take(doc, found):
			if doc.employee == self.anna:
				raise frappe.ValidationError
			plain(doc, found)

		with patch.object(monthly_score.MonthlyScore, "take", take):
			self.assertEqual(self.fix(), [f"{self.bina}-2025-06"])
		self.assertEqual(self.fix(), [f"{self.anna}-2025-06"], "the next night")

	def test_who_sees_it(self):
		name = self.fix()[0]

		def sees(user):
			frappe.set_user(user)
			listed = frappe.get_list(SCORE, {"name": name}, pluck="name")
			opens = frappe.has_permission(SCORE, "read", name)
			changes = frappe.has_permission(SCORE, "write", name)
			frappe.set_user("Administrator")
			self.assertEqual(bool(listed), bool(opens), user)
			self.assertFalse(changes, user)
			return bool(opens)

		self.assertEqual([sees(u) for u in (ANNA, MANAGER, HR_EXEC, BINA)], [True, True, True, False])
		# on a site that gives its employees no User Permission as well
		frappe.db.delete("User Permission", {"user": ("in", (ANNA, BINA))})
		frappe.clear_cache()
		self.assertEqual([sees(u) for u in (ANNA, BINA)], [True, False])

	def test_the_manager_writes_the_note(self):
		name = self.fix()[0]
		for user in (ANNA, BINA, HR_EXEC):
			frappe.set_user(user)
			self.refused(write_note, name, "Good", exc=frappe.PermissionError)
		frappe.set_user(MANAGER)
		self.refused(write_note, name, "  ", says="Write the note first")
		self.assertEqual([r["name"] for r in my_work._notes_to_write(self.manager)], [])  # too long ago
		with patch.object(monthly_score, "tell") as tell:
			write_note(name, "Good, file earlier")
		self.assertEqual(tell.call_args.args[:2], (ANNA, "On your work in June 2025: Good, file earlier"))
		doc = frappe.get_doc(SCORE, name)
		self.assertEqual((doc.manager_note, doc.noted_by, doc.score), ("Good, file earlier", MANAGER, 75))
		frappe.set_user(HR_HEAD)
		write_note(name, "Seen")

	def test_only_the_approver_has_it_worked_out_again(self):
		name = self.fix()[0]
		frappe.db.set_value(
			"Goal", {"task_template": self.task.name, "status": "Pending"}, {"status": "Closed"}
		)
		frappe.set_user(MANAGER)
		self.refused(work_out_again, name, "wrong", exc=frappe.PermissionError)
		frappe.set_user(HR_HEAD)
		self.refused(work_out_again, name, "", says="what was wrong")
		self.assertEqual(work_out_again(name, "One was not needed")["score"], 100)
		frappe.set_user("Administrator")
		note = frappe.get_all("Comment", {"reference_name": name, "comment_type": "Info"}, pluck="content")
		self.assertTrue(any("75% before and 100% now: One was not needed" in text for text in note))

	def test_nobody_has_their_own_worked_out(self):
		own = self.employee("ZZ HR Head", self.dept, self.title, self.manager, HR_HEAD)
		name = self.fixed(own).name
		frappe.set_user(HR_HEAD)
		self.refused(work_out_again, name, "wrong", exc=frappe.PermissionError)
		self.refused(write_note, name, "I am good", exc=frappe.PermissionError)

	def test_a_fixed_score_is_not_deleted(self):
		doc = frappe.get_doc(SCORE, self.fix()[0])
		frappe.set_user(HR_HEAD)
		self.refused(doc.delete, ignore_permissions=True, says="not deleted")


class TestMyWork(ScoreFixtures):
	def page(self, user):
		frappe.set_user(user)
		try:
			return my_work.get_my_work()
		finally:
			frappe.set_user("Administrator")

	def test_the_work_to_accept_is_all_there(self):
		number = self.number(target_value=100)
		self.job(task_name="ZZ Tick", requires_approval=1)
		self.handles(self.gst, RETURN_KIND)
		sheet = self.sheet(self.anna, {self.gst: 100}, targets={number.name: 40}, backup=self.bina)
		(shown,) = self.page(ANNA)["to_accept"]
		(row,) = shown["kras"]
		self.assertEqual((shown["name"], row["kra"], row["weight"]), (sheet.name, self.gst, 100))
		self.assertEqual(row["handles"], [{"kind": RETURN_KIND, "company": self.company}])
		self.assertEqual(
			[(j["job"], j["target"], j["checked"]) for j in row["jobs"]],
			[("ZZ Reconcile", 40, 0), ("ZZ Tick", None, 1)],
		)
		self.assertTrue(row["backup"])
		self.assertEqual(self.page(BINA)["to_accept"], [])

	def test_returns_and_documents_are_filed_from_the_app(self):
		self.sheet(self.anna, {self.gst: 100})
		self.handles(self.gst, RETURN_KIND, LICENCE)
		late = self.filing(add_days(today(), -2), period_label="late")
		far = self.filing(add_days(today(), 45), period_label="far")
		document = self.document(add_days(today(), 20))
		documents.follow_expiry()
		due = self.page(ANNA)["due"]
		self.assertNotIn(far.name, [r["name"] for r in due])
		due = due[:2]
		self.assertEqual([(r["days_left"], bool(r["document"])) for r in due], [(-2, False), (20, True)])
		self.assertEqual(due[1]["document"], document.name)
		self.assertEqual(self.page(BINA)["due"], [])
		frappe.set_user(ANNA)
		self.assertTrue(my_work.get_due_item(late.name)["may_act"])
		self.assertEqual(my_work.get_due_item(due[1]["name"])["now"]["number"], "ZZ/1")
		frappe.set_user(BINA)
		self.refused(my_work.get_due_item, late.name, exc=frappe.PermissionError)

	def test_the_month_so_far_and_the_months_before(self):
		self.sheet(self.anna, {self.gst: 100})
		self.goal(self.job(), today())
		self.fixed(score=81)
		page = self.page(ANNA)
		self.assertEqual((page["scores"][0]["month"]["score"], page["scores"][0]["month"]["kras"][0]["title"]), (100, "ZZ GST"))
		self.assertEqual([(r["label"], r["score"]) for r in page["scores"][0]["fixed"]], [("Jun 2025", 81)])
		self.assertEqual(self.page(BINA)["scores"], [])

	def test_the_manager_is_asked_for_a_note(self):
		month = frappe.utils.add_months(frappe.utils.get_first_day(today()), -1)
		name = self.fixed(month=month).name
		self.assertEqual([r["name"] for r in self.page(MANAGER)["notes"]], [name])
		self.assertEqual(self.page(ANNA)["notes"], [])
		frappe.set_user(MANAGER)
		write_note(name, "Good")
		self.assertEqual(self.page(MANAGER)["notes"], [])


class TestCannotDo(ScoreFixtures):
	def setUp(self):
		super().setUp()
		self.sheet(self.anna, {self.gst: 100})
		self.row = self.goal(self.job(), today(), status="Pending")

	def cannot(self, user=ANNA, reason="The portal is down"):
		frappe.set_user(user)
		return task_moves.cannot_do(self.row.name, reason)

	def state(self, *fields):
		return frappe.db.get_value("Goal", self.row.name, fields or ["status", "cannot_do_reason"])

	def inbox(self, user):
		frappe.set_user(user)
		return [r for r in api.get_pending_approvals() if r["name"] == self.row.name]

	def test_the_reason_goes_to_the_manager(self):
		self.refused(self.cannot, BINA, exc=frappe.PermissionError)
		self.refused(self.cannot, ANNA, " ", says="Write why")
		self.cannot()
		self.assertEqual(self.state(), ("Pending", "The portal is down"))
		(row,) = self.inbox(MANAGER)
		self.assertEqual((row["subtitle"], row["give"], row["category"]), ("The portal is down", 1, "Task"))
		for user in (ANNA, BINA, HR_EXEC, MD):
			self.assertEqual(self.inbox(user), [], user)

	def test_not_needed_counts_for_nobody_and_is_not_made_again(self):
		self.cannot()
		for user in (ANNA, HR_EXEC, HR_HEAD):
			frappe.set_user(user)
			self.refused(api.approve_request, "Goal", self.row.name, exc=frappe.PermissionError)
		frappe.set_user(MANAGER)
		api.approve_request("Goal", self.row.name, "Next month")
		self.assertEqual(self.state(), ("Closed", None))
		self.assertEqual(self.inbox(MANAGER), [])
		self.refused(api.approve_request, "Goal", self.row.name, exc=frappe.PermissionError)
		frappe.set_user("Administrator")
		self.assertTrue(kpi.is_missed({"status": "Pending", "due_date": "2025-06-01", "progress": 0}))
		self.assertFalse(kpi.is_missed({"status": "Closed", "due_date": "2025-06-01", "progress": 0}))

	def test_has_to_be_done_goes_back_with_the_reason(self):
		self.cannot()
		frappe.set_user(MANAGER)
		api.reject_request("Goal", self.row.name, "Try the other browser")
		self.assertEqual(
			self.state("status", "cannot_do_reason", "approval_notes"),
			("Pending", None, "Try the other browser"),
		)
		frappe.set_user(ANNA)
		api.complete_task_instance(self.row.name)
		self.assertEqual(self.state()[0], "Completed")
		self.refused(self.cannot, says="already")

	def test_doing_it_after_all_ends_the_question(self):
		self.cannot()
		api.complete_task_instance(self.row.name)
		self.assertEqual(self.state(), ("Completed", None))
		self.assertEqual(self.inbox(MANAGER), [])

	def test_a_job_that_waits_for_approval_is_past_that(self):
		self.row.db_set({"status": "In Progress", "submitted_at": frappe.utils.now()})
		self.refused(self.cannot, says="waits for approval")

	def test_without_a_manager_the_hr_head_decides(self):
		frappe.db.set_value("Employee", self.anna, "reports_to", None)
		self.cannot()
		self.assertEqual(len(self.inbox(HR_HEAD)), 1)
		self.assertEqual(task_moves.deciders(self.anna), [HR_HEAD])

	def test_nobody_closes_their_own_job(self):
		frappe.set_user(ANNA)
		doc = frappe.get_doc("Goal", self.row.name)
		doc.status = "Closed"
		self.refused(doc.save, ignore_permissions=True, exc=frappe.PermissionError)
		doc.reload()
		doc.cannot_do_reason = "Not mine"
		self.refused(doc.save, ignore_permissions=True, exc=frappe.PermissionError)
		frappe.set_user(HR_EXEC)
		doc.reload()
		doc.status = "Closed"
		doc.save(ignore_permissions=True)


class TestGiving(ScoreFixtures):
	def setUp(self):
		super().setUp()
		self.sheet(self.anna, {self.gst: 100})
		self.row = self.goal(self.job(), today(), status="Pending")

	def may(self, user):
		frappe.set_user(user)
		return {row["value"] for row in task_moves.people_to_give(self.row.name)}

	def test_who_gives_to_whom(self):
		self.assertEqual(self.may(ANNA), set())
		self.assertEqual(self.may(BINA), set())
		self.assertLessEqual({self.bina, self.carl, self.manager}, self.may(MANAGER))
		self.assertNotIn(self.anna, self.may(MANAGER))
		self.assertLessEqual({self.bina, self.manager}, self.may(HR_EXEC))
		with patch.object(task_moves, "exclude_virtual", side_effect=lambda f: f) as real:
			self.may(MANAGER)
			real.assert_called_once()

	def test_the_manager_gives_it_away_with_the_reason(self):
		frappe.set_user(ANNA)
		task_moves.cannot_do(self.row.name, "I am at the bank")
		self.refused(api.reassign_task_instance, self.row.name, self.bina, exc=frappe.PermissionError)
		frappe.set_user(MANAGER)
		api.reassign_task_instance(self.row.name, self.bina)
		row = frappe.db.get_value(
			"Goal", self.row.name, ["employee", "delegated_from", "cannot_do_reason"], as_dict=True
		)
		self.assertEqual(
			(row.employee, row.delegated_from, row.cannot_do_reason), (self.bina, self.anna, None)
		)
		frappe.set_user("Administrator")
		texts = frappe.get_all("Comment", {"reference_name": self.row.name}, pluck="content")
		self.assertTrue(any("given to" in text and "I am at the bank" in text for text in texts))

	def test_hr_does_not_give_away_their_own(self):
		own = frappe.db.get_value("Employee", {"user_id": HR_EXEC, "status": "Active"})
		self.row.db_set("employee", own)
		self.assertEqual(self.may(HR_EXEC), set())
		self.assertIn(self.bina, self.may(MANAGER))

	def test_two_levels_up_as_well(self):
		frappe.db.set_value("Employee", self.anna, "reports_to", self.carl)
		self.assertIn(self.bina, self.may(MANAGER))
		self.assertEqual(self.may(CARL), {self.carl})

	def test_nothing_is_given_once_it_is_done_or_waits(self):
		frappe.set_user(MANAGER)
		self.row.db_set({"status": "In Progress", "submitted_at": frappe.utils.now()})
		self.refused(api.reassign_task_instance, self.row.name, self.bina, says="waits for approval")
		self.row.db_set({"status": "Completed", "submitted_at": None})
		self.refused(api.reassign_task_instance, self.row.name, self.bina, says="already")
		self.assertEqual(self.may(MANAGER), set())


class TestYear(ScoreFixtures):
	def cycle(self, **values):
		return frappe.get_doc(
			{
				"doctype": "Appraisal Cycle",
				"cycle_name": "ZZ Year",
				"company": self.company,
				"start_date": "2025-01-01",
				"end_date": "2025-12-31",
				**values,
			}
		).insert()

	def appraisal(self, cycle, employee=None):
		doc = frappe.get_doc(
			{
				"doctype": "Appraisal",
				"employee": employee or self.anna,
				"appraisal_cycle": cycle.name,
				"company": self.company,
			}
		)
		doc.set_appraisal_template()
		return doc.insert()

	def test_the_year_is_the_average_of_its_months(self):
		self.fixed(month="2025-05-01", score=80, kras={self.gst: (100, 80)})
		self.fixed(month="2025-06-01", score=70, kras={self.gst: (50, 90), self.tds: (50, 50)})
		self.fixed(month="2024-12-01", score=1)  # before the year
		doc = self.appraisal(self.cycle())
		self.assertEqual(
			[(r.kra, r.per_weightage, r.goal_score) for r in doc.appraisal_kra],
			[(self.gst, 75, 62.5), (self.tds, 25, 12.5)],
		)
		self.assertTrue(doc.from_monthly_scores)
		self.assertEqual((doc.goal_score_percentage, doc.total_score, doc.final_score), (75, 3.75, 3.75))
		# a month fixed later is taken as well, while it is a draft
		self.fixed(month="2025-07-01", score=30, kras={self.gst: (100, 30)})
		doc.save()
		self.assertEqual(doc.goal_score_percentage, 60)
		# what is submitted is what was on the screen
		self.fixed(month="2025-08-01", score=0)
		doc.submit()
		self.assertEqual(doc.goal_score_percentage, 60)
		doc.reload()
		doc.set_goal_score(update=True)
		self.assertEqual(doc.goal_score_percentage, 60)

	def test_what_was_not_measured_has_no_part_in_it(self):
		self.fixed(kras={self.gst: (40, 90), self.tds: (60, None)}, score=90)
		doc = self.appraisal(self.cycle())
		self.assertEqual([(r.kra, r.per_weightage) for r in doc.appraisal_kra], [(self.gst, 100)])

	def test_nobody_types_a_score_over_it(self):
		self.fixed(score=80)
		doc = self.appraisal(self.cycle())
		doc.appraisal_kra[0].goal_score = 100
		frappe.get_doc({"doctype": "Employee Feedback Criteria", "criteria": "ZZ Care"}).insert()
		doc.append("self_ratings", {"criteria": "ZZ Care", "per_weightage": 100, "rating": 1})
		doc.save()
		self.assertEqual((doc.appraisal_kra[0].goal_score, doc.self_ratings, doc.final_score), (80, [], 4))

	def test_an_appraisal_is_done_again_with_its_feedback(self):
		self.fixed(score=80)
		doc = self.appraisal(self.cycle())
		feedback = frappe.new_doc("Employee Performance Feedback")
		feedback.update(
			{
				"employee": self.anna,
				"reviewer": self.manager,
				"appraisal": doc.name,
				"appraisal_cycle": doc.appraisal_cycle,
				"company": self.company,
				"total_score": 2,
				"docstatus": 1,
			}
		)
		feedback.name = "ZZ Feedback"
		feedback.db_insert()
		doc.save()
		doc.submit()
		self.refused(feedback.before_cancel, says="is submitted")
		doc.cancel()
		again = frappe.copy_doc(doc)
		again.amended_from = doc.name
		again.insert()
		self.assertEqual(frappe.db.get_value(feedback.doctype, feedback.name, "appraisal"), again.name)
		self.assertEqual((again.avg_feedback_score, again.final_score), (2, 3))

	def test_feedback_counts_where_there_is_some(self):
		self.fixed(score=80)
		doc = self.appraisal(self.cycle())
		doc.avg_feedback_score = 2
		doc.calculate_final_score()
		self.assertEqual(doc.final_score, 3)

	def test_a_cycle_needs_no_template_for_them(self):
		self.sheet(self.anna, {self.gst: 100})
		cycle = self.cycle()
		cycle.append("appraisees", {"employee": self.anna})
		with patch.object(cycle_module, "create_appraisals_for_cycle"):
			cycle.create_appraisals()
			cycle.append("appraisees", {"employee": self.bina})
			self.refused(cycle.create_appraisals, says="Appraisal Template not found")
		self.assertEqual(cycle.with_monthly_scores([self.anna, self.bina]), {self.anna})
		cycle.kra_evaluation_method = "Manual Rating"
		self.assertEqual(cycle.with_monthly_scores([self.anna]), set())


class TestCommandCentre(ScoreFixtures):
	ALONE = "Employees whose work is not written down"
	UNREAD = "Work not accepted after a week"

	def rows(self):
		actions = command_centre._actions(command_centre.get_scope(self.company))
		return {row["label"]: row for row in actions}

	def test_who_has_no_work_written_down(self):
		frappe.db.delete(SHEET)
		self.assertNotIn(self.ALONE, self.rows(), "nobody uses it")
		sheet = self.sheet(self.anna, {self.gst: 100})
		sheet.db_set("company", self.other_company())
		self.assertNotIn(self.ALONE, self.rows(), "only another company uses it")
		sheet.db_set("company", self.company)
		before = self.rows()[self.ALONE]["count"]
		self.assertIn(self.bina, str(self.rows()[self.ALONE]["route"]))
		self.sheet(self.bina, {self.tds: 100})
		self.assertEqual(self.rows()[self.ALONE]["count"], before - 1)

	def test_what_waits_and_what_nobody_read(self):
		doc = self.sheet(self.anna, {self.gst: 100}, submit=False)
		doc.db_set("approval_status", "Pending Approval")
		self.assertEqual(self.rows()["KRA Assignments to approve"]["count"], 1)
		doc.submit()
		self.assertNotIn("KRA Assignments to approve", self.rows())
		self.assertNotIn(self.UNREAD, self.rows())
		doc.db_set("approved_on", add_days(frappe.utils.now(), -9))
		self.assertEqual(self.rows()[self.UNREAD]["count"], 1)
		doc.db_set("accepted_on", frappe.utils.now())
		self.assertNotIn(self.UNREAD, self.rows())
