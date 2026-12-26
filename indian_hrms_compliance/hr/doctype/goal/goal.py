# Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from collections import defaultdict

import frappe
from frappe import _
from frappe.query_builder.functions import Avg, Count
from frappe.utils import cint, flt, getdate
from frappe.utils.nestedset import NestedSet

from indian_hrms_compliance.hr.doctype.appraisal_cycle.appraisal_cycle import validate_active_appraisal_cycle
from indian_hrms_compliance.hr.kpi import is_done
from indian_hrms_compliance.hr.utils import validate_active_employee
from indian_hrms_compliance.hr.work import target_for


HR_ROLES = {"HR Manager", "HR User", "System Manager"}
# who does the job and what was asked: changed by giving it to somebody else, or by HR
ASKED = (
	"employee",
	"kra",
	"period_label",
	"start_date",
	"end_date",
	"due_date",
	"target_value",
	"delegated_from",
	"accountable_parent",
)
# what was handed in. After that the job is opened again to change it
HANDED_IN = ("numeric_value", "task_attachment")


class Goal(NestedSet):
	nsm_parent_field = "parent_goal"

	def before_insert(self):
		if cint(self.is_group):
			self.progress = 0
		if self.goal_type == "Task Instance" and self.get("task_template"):
			# as it is that day: a target changed later does not change what was asked
			self.target_value = target_for(
				self.task_template, self.get("delegated_from") or self.employee, self.get("due_date")
			)

	def validate(self):
		if self.appraisal_cycle:
			validate_active_appraisal_cycle(self.appraisal_cycle)

		validate_active_employee(self.employee)
		self.validate_parent_fields()
		self.validate_from_to_dates(self.start_date, self.end_date)
		self.validate_progress()
		self.set_status()
		self._guard_task_instance_governance()

	def _guard_task_instance_governance(self):
		"""Enforce the approval invariant at the DOCUMENT layer, not just the API.

		The whitelisted governance endpoints (complete/approve/reject/reopen) are
		careful — but Goal also exposes its own `update_status` / `update_progress`
		whitelists and the generic `client.set_value`, and the Employee role has a
		blanket write perm. Without this, a doer could mark their own Critical task
		'Completed' straight through those, never touching an approver, and could
		hand-write `approved_by` (Frappe does NOT enforce `read_only` server-side).

		Trusted paths set `flags.ihc_governed_write` before saving; everything else
		is treated as a raw client write and may not:
		  * create or change any approval/submission stamp, or
		  * push an approval-gated instance to 'Completed' without a real sign-off,
		    nor to 'Archived' at 100%, which counts as done just the same.

		Reminder back-fills use `db.set_value`, which bypasses validate entirely,
		so they are unaffected.
		"""
		before = self.get_doc_before_save()
		if "Task Instance" not in (self.goal_type, before and before.goal_type) or self.flags.get(
			"ihc_governed_write"
		):
			return
		by_hr = self.is_hr_about_another()
		if not before and not self.flags.ignore_permissions and not by_hr:
			frappe.throw(
				_("Jobs are given out by the system, or by a manager in the app."),
				frappe.PermissionError,
				title=_("Not Allowed"),
			)

		# 1. Approval/submission stamps are system-owned — never client-editable.
		stamp_fields = (
			"submitted_at",
			"submitted_by",
			"approved_by",
			"approved_at",
			"approval_notes",
			"cannot_do_reason",
		)
		for f in stamp_fields:
			if not self.meta.has_field(f):
				continue
			old = (before.get(f) if before else None) or None
			if (self.get(f) or None) != old:
				frappe.throw(
					_(
						"Approval details on a task are written by the approval workflow, "
						"not editable directly."
					),
					frappe.PermissionError,
					title=_("Not Allowed"),
				)

		# 2. Routing identity is frozen once the instance exists. Otherwise a doer
		#    could clear `task_template` (making the Completed check below think the
		#    task needs no approval) or swap it for a Routine one, or re-point
		#    `approver_user` / `approver_role` at a friendly colleague. The only
		#    legitimate writers of these are the scheduler at INSERT (before is
		#    None → exempt) and leave-cover delegation via `db.set_value` (bypasses
		#    validate entirely → exempt). As a SMART goal it would leave the score.
		if before:
			if self._first_changed(before, ("goal_type", "task_template", "approver_user", "approver_role")):
				frappe.throw(
					_("A task's template and approver routing cannot be changed directly."),
					frappe.PermissionError,
					title=_("Not Allowed"),
				)
			changed = None if by_hr else self._first_changed(before, ASKED)
			if not changed and (before.submitted_at or is_done(before)):
				changed = self._first_changed(before, HANDED_IN)
			if changed:
				frappe.throw(
					_("{0} of a job is not changed here.").format(_(self.meta.get_label(changed))),
					frappe.PermissionError,
					title=_("Not Allowed"),
				)

		# 3. Closed means not needed, and counts for nobody. That is for the manager to say
		#    (hr/task_moves.py), or for HR about somebody else.
		if self.status == "Closed" and (not before or before.status != "Closed") and not by_hr:
			frappe.throw(
				_("Say that you cannot do it. Your manager decides whether it is needed."),
				frappe.PermissionError,
				title=_("Not Allowed"),
			)

		# 4. An approval-gated instance may not reach Completed without a sign-off.
		#    `task_template` is now proven unchanged (frozen above), so reading
		#    requires_approval from it is trustworthy.
		if is_done(self) and not self.get("approved_by"):
			requires_approval = self.task_template and frappe.db.get_value(
				"HRMS Task", self.task_template, "requires_approval"
			)
			if requires_approval:
				frappe.throw(
					_(
						"This task requires approval and cannot be marked complete directly — "
						"submit it for approval instead."
					),
					frappe.PermissionError,
					title=_("Approval Required"),
				)

		# 5. Nor without the number or the file that was asked for.
		if is_done(self) and not (before and is_done(before)):
			self.check_evidence()

	def _first_changed(self, before, fields) -> str | None:
		for field in fields:
			if not self.meta.has_field(field):
				continue
			if (self.get(field) or None) != (before.get(field) or None) and self.has_value_changed(field):
				return field

	def is_hr_about_another(self) -> bool:
		"""HR, about a job that is not their own."""
		user = frappe.session.user
		return bool(HR_ROLES & set(frappe.get_roles(user))) and user != frappe.db.get_value(
			"Employee", self.employee, "user_id"
		)

	def check_evidence(self, number_given: bool = False):
		"""The number or the file the job asks for. The empty number field reads 0, and 0 would be
		scored: only the app can say that 0 was entered (`number_given`)."""
		if self.completion_type == "Numeric Entry" and not (number_given or flt(self.numeric_value)):
			frappe.throw(_("Enter the number for this task. If it is zero, enter 0 in the app."))
		if not self.task_attachment and (
			self.completion_type == "Document Upload"
			or (
				self.task_template
				and frappe.db.get_value("HRMS Task", self.task_template, "requires_attachment")
			)
		):
			frappe.throw(_("Add the file this task asks for."))

	def on_update(self):
		if not self.stands_alone():
			NestedSet.on_update(self)

		doc_before_save = self.get_doc_before_save()

		if doc_before_save:
			self.update_kra_in_child_goals(doc_before_save)

			if doc_before_save.parent_goal != self.parent_goal:
				# parent goal changed, update progress of old parent
				self.update_parent_progress(doc_before_save.parent_goal)

		self.update_parent_progress()
		self.update_goal_progress_in_appraisal()

	def on_trash(self):
		if (
			self.goal_type == "Task Instance"
			and not self.flags.ignore_permissions
			and not self.is_hr_about_another()
		):
			# it would leave the score, and is not made again
			frappe.throw(
				_("Say that you cannot do it. Your manager decides whether it is needed."),
				frappe.PermissionError,
				title=_("Not Allowed"),
			)
		if not self.stands_alone():
			NestedSet.on_trash(self, allow_root_deletion=True)

	def stands_alone(self) -> bool:
		"""A task that is in no tree. Placing one renumbers the whole table and locks it, for
		every task made or finished, and a task instance has neither parent nor children."""
		return (
			self.goal_type == "Task Instance"
			and not cint(self.is_group)
			and not self.parent_goal
			and not self.old_parent
		)

	def after_delete(self):
		self.update_parent_progress()
		self.update_goal_progress_in_appraisal()

	def validate_parent_fields(self):
		if not self.parent_goal:
			return

		parent_details = frappe.db.get_value(
			"Goal", self.parent_goal, ["employee", "kra", "appraisal_cycle"], as_dict=True
		)
		if not parent_details:
			return

		if self.employee != parent_details.employee:
			frappe.throw(
				_("Goal should be owned by the same employee as its parent goal."), title=_("Not Allowed")
			)
		if self.kra != parent_details.kra:
			frappe.throw(
				_("Goal should be aligned with the same KRA as its parent goal."), title=_("Not Allowed")
			)
		if self.appraisal_cycle != parent_details.appraisal_cycle:
			frappe.throw(
				_("Goal should belong to the same Appraisal Cycle as its parent goal."),
				title=_("Not Allowed"),
			)

	def validate_progress(self):
		if flt(self.progress) > 100:
			frappe.throw(_("Goal progress percentage cannot be more than 100."))

	def set_status(self, status=None):
		if self.status in ["Archived", "Closed"]:
			return
		if flt(self.progress) == 0:
			self.status = "Pending"
		elif flt(self.progress) == 100:
			self.status = "Completed"
		elif flt(self.progress) < 100:
			self.status = "In Progress"

	def update_kra_in_child_goals(self, doc_before_save):
		"""Aligns children's KRA to parent goal's KRA if parent goal's KRA is changed"""
		if doc_before_save.kra != self.kra and self.is_group:
			Goal = frappe.qb.DocType("Goal")
			(frappe.qb.update(Goal).set(Goal.kra, self.kra).where(Goal.parent_goal == self.name)).run()

			frappe.msgprint(_("KRA updated for all child goals."), alert=True, indicator="green")

	def update_parent_progress(self, old_parent=None):
		parent_goal = old_parent or self.parent_goal

		if not parent_goal:
			return

		Goal = frappe.qb.DocType("Goal")
		avg_goal_completion = (
			frappe.qb.from_(Goal)
			.select(Avg(Goal.progress).as_("avg_goal_completion"))
			.where(
				(Goal.parent_goal == parent_goal)
				& (Goal.employee == self.employee)
				# archived goals should not contribute to progress
				& (Goal.status != "Archived")
			)
		).run()[0][0]

		parent_goal_doc = frappe.get_doc("Goal", parent_goal)
		parent_goal_doc.progress = flt(avg_goal_completion, parent_goal_doc.precision("progress"))
		parent_goal_doc.ignore_permissions = True
		parent_goal_doc.ignore_mandatory = True
		parent_goal_doc.save()

	def update_goal_progress_in_appraisal(self):
		if not self.appraisal_cycle:
			return

		appraisal = frappe.db.get_value(
			"Appraisal", {"employee": self.employee, "appraisal_cycle": self.appraisal_cycle}
		)
		if appraisal:
			appraisal = frappe.get_doc("Appraisal", appraisal)
			if appraisal.docstatus == 0:  # what was submitted keeps its score
				appraisal.set_goal_score(update=True)


@frappe.whitelist()
def get_children(doctype: str, parent: str, is_root: bool = False, **filters) -> list[dict]:
	"""The goals the user may see. The jobs of every day are in no tree, and are lists."""
	conditions = [["status", "!=", "Archived"], ["goal_type", "!=", "Task Instance"]]
	for field in ("company", "employee", "appraisal_cycle"):
		if filters.get(field):
			conditions.append([field, "=", filters[field]])

	if filters.get("goal"):
		conditions.append(["parent_goal", "=", filters["goal"]])
	elif parent and not cint(is_root):
		# via expand child
		conditions.append(["parent_goal", "=", parent])
	else:
		conditions.append(["parent_goal", "is", "not set"])

	date_range = frappe.parse_json(filters.get("date_range") or "[]")
	if date_range:
		conditions.append(["start_date", "between", date_range])

	goals = frappe.get_list(
		"Goal",
		filters=conditions,
		fields=[
			"name as value",
			"goal_name as title",
			"is_group as expandable",
			"status",
			"employee",
			"employee_name",
			"appraisal_cycle",
			"progress",
			"kra",
			"end_date",
		],
		order_by="employee, kra",
		limit_page_length=0,
	)
	if date_range:
		first, last = map(getdate, date_range)
		goals = [g for g in goals if not g.end_date or first <= getdate(g.end_date) <= last]
	_update_goal_completion_status(goals)

	return goals


def _update_goal_completion_status(goals: list[dict]) -> list[dict]:
	groups = [goal.value for goal in goals if goal.expandable]
	if not groups:
		return goals
	Goal = frappe.qb.DocType("Goal")
	counts = defaultdict(dict)
	for parent, status, count in (
		frappe.qb.from_(Goal)
		.select(Goal.parent_goal, Goal.status, Count(Goal.name))
		.where(Goal.parent_goal.isin(groups))
		.groupby(Goal.parent_goal, Goal.status)
	).run():
		counts[parent][status] = count
	for goal in goals:
		if found := counts.get(goal.value):
			goal["completion_count"] = _("{0} of {1} Completed").format(
				found.get("Completed", 0), sum(found.values())
			)

	return goals


@frappe.whitelist()
def update_progress(progress: float, goal: str) -> None:
	goal = frappe.get_doc("Goal", goal)
	goal.progress = progress
	goal.flags.ignore_mandatory = True
	goal.save()

	return goal


@frappe.whitelist()
def update_status(status: str, goals: str | list) -> None:
	if isinstance(goals, str):
		import json

		goals = json.loads(goals)

	for goal in goals:
		goal = frappe.get_doc("Goal", goal)
		goal.status = status
		if status == "Completed":
			goal.progress = 100
		goal.flags.ignore_mandatory = True
		goal.save()

	return goals


@frappe.whitelist()
def add_tree_node():
	from frappe.desk.treeview import make_tree_args

	args = frappe.form_dict
	args = make_tree_args(**args)

	if args.parent_goal == "All Goals" or not frappe.db.exists("Goal", args.parent_goal):
		args.parent_goal = None

	frappe.get_doc(args).insert()
