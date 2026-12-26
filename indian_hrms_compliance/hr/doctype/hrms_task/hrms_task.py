# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from calendar import monthrange
from collections import defaultdict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, add_months, create_batch, flt, formatdate, getdate, today

from indian_hrms_compliance.hr import approvers, work
from indian_hrms_compliance.hr.day_counts import get_employee_holidays
from indian_hrms_compliance.hr.kpi import LOWER_IS_BETTER, MISSED_SQL, employee_companies

# who does a job (done_by): whoever holds its KRA, or everybody a rule matches
KRA_HOLDERS = "KRA Holders"
BY_RULE = "By Rule"

SCOPE_FIELDS = (
	"assigned_to_department",
	"assigned_to_designation",
	"assigned_to_branch",
	"assigned_to_grade",
	"assigned_to_employment_type",
	"assigned_to_employee_group",
)

# Maximum reminder lead (days before due) allowed per frequency. Daily / On-demand
# tasks have no meaningful lead (0). A monthly task shouldn't nag more than a
# fortnight out; a quarterly one no more than ~6 weeks.
FREQ_MAX_LEAD_DAYS = {
	"Daily": 0,
	"Weekly": 6,
	"Monthly": 15,
	"Quarterly": 45,
	"Yearly": 180,
	"On-demand": 0,
}

# Risk tiers — how much assurance a task carries. Ceremony is proportional to
# risk: most work is Routine (one tap), and only genuinely risky work pays for
# evidence + segregation of duties.
TIER_ROUTINE = "Routine"
TIER_STANDARD = "Standard"
TIER_CRITICAL = "Critical"
RISK_TIERS = (TIER_ROUTINE, TIER_STANDARD, TIER_CRITICAL)
# Ordered weakest -> strongest, so a stated tier can be compared with the tier
# the task's own settings imply.
TIER_RANK = {TIER_ROUTINE: 0, TIER_STANDARD: 1, TIER_CRITICAL: 2}

# Completion types that inherently capture evidence (an artefact of doing the
# work), as opposed to a bare "I did it" tick.
EVIDENCE_COMPLETION_TYPES = ("Document Upload", "Numeric Entry")


def derive_risk_tier(source) -> str:
	"""Infer a risk tier from a task's existing completion/approval settings.

	Used to fill a BLANK tier only — never to override a tier a human chose.
	The mapping mirrors what the settings already imply:
	    requires_approval            -> Critical (someone else must sign off)
	    evidence captured on doing   -> Standard
	    otherwise                    -> Routine
	`source` may be a Document or any dict-like row.
	"""
	get = source.get if hasattr(source, "get") else lambda k: getattr(source, k, None)
	if get("requires_approval"):
		return TIER_CRITICAL
	if get("requires_attachment") or get("completion_type") in EVIDENCE_COMPLETION_TYPES:
		return TIER_STANDARD
	return TIER_ROUTINE


class HRMSTask(Document):
	def validate(self):
		self._guard_active()
		self._follow_kra()
		self._apply_risk_tier()
		self._validate_dri()
		self._validate_dates()
		self._validate_scope()
		self._validate_sop()
		self._validate_approval_routing()
		self._validate_kpi_fields()
		self._validate_reminder_lead()
		self._sync_cadence_schedule()

	def _guard_active(self):
		"""An active job is work and score of other people, so the HR Head decides on it."""
		before = self.get_doc_before_save()
		if "Active" not in (self.status, before and before.status):
			return
		if self.flags.ignore_permissions or approvers.holds(approvers.WORK):
			return
		frappe.throw(
			_("Only the role {0} makes a job active or changes an active one. Save it as a Draft.").format(
				approvers.named(approvers.WORK)
			),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)

	def _follow_kra(self):
		"""Who does it: whoever holds the KRA, unless a rule was given. The first belongs to
		the company of its KRA and has no rule beside it."""
		if self.done_by not in (KRA_HOLDERS, BY_RULE):
			ruled = any(self.get(f) for f in ("applicable_to_all_active", "assign_to_head", *SCOPE_FIELDS))
			self.done_by = BY_RULE if ruled else KRA_HOLDERS
		kra = frappe.db.get_value("KRA", self.kra, ["company", "status"], as_dict=True) if self.kra else None
		if not kra:
			return
		if self.status == "Active" and kra.status != "Active":
			frappe.throw(_("The KRA {0} is archived.").format(frappe.bold(self.kra)))
		if self.done_by == KRA_HOLDERS:
			self.company = kra.company
			for field in ("applicable_to_all_active", "assign_to_head"):
				self.set(field, 0)
			for field in SCOPE_FIELDS:
				self.set(field, None)
		elif not self.company:
			self.company = kra.company

	def _validate_sop(self):
		"""The SOP shown inside the job: one in force, of the job's own KRA and company. Looked
		at when it is chosen; a new version takes the old one's place by itself."""
		if not self.playbook or not (
			self.is_new() or self.has_value_changed("playbook") or self.has_value_changed("kra")
		):
			return
		sop = frappe.db.get_value(
			"HRMS Policy", self.playbook, ["policy_name", "kind", "status", "company", "kra"], as_dict=True
		)
		if not sop or sop.kind != "SOP" or sop.status != "Active":
			frappe.throw(_("Choose an SOP that is in force."))
		if self.company and sop.company != self.company:
			frappe.throw(
				_("The SOP {0} is of {1}, not of the company of this job.").format(
					frappe.bold(sop.policy_name), frappe.bold(sop.company)
				),
				title=_("Company Mismatch"),
			)
		if self.kra and sop.kra and sop.kra != self.kra:
			frappe.throw(
				_("The SOP {0} is of the KRA {1}.").format(frappe.bold(sop.policy_name), frappe.bold(sop.kra))
			)

	def _apply_risk_tier(self):
		"""Keep the tier and the actual controls in agreement, resolving upward.

		The tier is a LABEL; requires_approval / evidence are the real controls.
		When they disagree we move to whichever is stricter, in both directions:

		* Controls stricter than the label -> raise the LABEL. Otherwise a task
		  that demands approval could sit there labelled "Routine" and quietly
		  under-state its own assurance in every report and register. This also
		  handles a Frappe detail: `new_doc` auto-selects the first option of a
		  Select with no default, so every new task arrives claiming "Routine"
		  whether or not the author touched the field.
		* Label stricter than the controls -> raise the CONTROLS. Critical MUST
		  require approval; that segregation of duties (the doer cannot approve)
		  is the entire reason the tier exists. Enabled rather than thrown so
		  nobody is blocked mid-edit.

		Controls are never weakened to match a weaker label.
		Standard-without-evidence only warns — "prove it" is a judgement call and
		hard-blocking there would be the bureaucracy we are trying to avoid.

		THE INVARIANT THAT NEVER DIALS DOWN: a statutory task (is_statutory) is
		born Critical and locked there, in every Governance Profile. Attempting a
		lower tier is silently corrected to Critical — this is the asymmetry the
		whole product rests on (lean everywhere, rigorous where the law lives).
		"""
		if self.is_statutory and self.risk_tier != TIER_CRITICAL:
			if self.risk_tier in RISK_TIERS:  # a real lower tier was chosen → say why
				frappe.msgprint(
					_(
						"This is a statutory task — its risk tier is locked at Critical and "
						"cannot be lowered."
					),
					indicator="orange",
					alert=True,
				)
			self.risk_tier = TIER_CRITICAL

		implied = derive_risk_tier(self)
		if self.risk_tier not in RISK_TIERS:
			self.risk_tier = implied
		elif TIER_RANK[implied] > TIER_RANK[self.risk_tier]:
			stated = self.risk_tier
			self.risk_tier = implied
			frappe.msgprint(
				_("Risk tier raised from {0} to {1} to match this task's approval/evidence settings.").format(
					stated, implied
				),
				indicator="blue",
				alert=True,
			)

		if self.risk_tier == TIER_CRITICAL:
			if not self.requires_approval:
				self.requires_approval = 1
				frappe.msgprint(
					_("Critical tier requires approval by someone other than the doer — enabled automatically."),
					indicator="orange",
					alert=True,
				)
			if not self.approver_resolution:
				self.approver_resolution = "Reports To"
		elif self.risk_tier == TIER_STANDARD:
			has_evidence = (
				self.requires_attachment or self.completion_type in EVIDENCE_COMPLETION_TYPES
			)
			if not has_evidence:
				frappe.msgprint(
					_(
						"Standard tier is meant to capture evidence. Consider a Document Upload / "
						"Numeric Entry completion type, or tick 'Requires Attachment'."
					),
					indicator="blue",
					alert=True,
				)

		# An approval-gated task with no resolution strategy can never route.
		if self.requires_approval and not self.approver_resolution:
			self.approver_resolution = "Reports To"

	def _validate_dri(self):
		"""Every Active task needs exactly one accountable owner (its DRI).

		Hard-enforced on NEW tasks, which costs nobody anything: `task_owner`
		defaults to `__user` and Frappe re-applies field defaults during insert,
		so a new task always arrives with an owner. Reaching the throw means
		someone deliberately cleared it — an Active obligation nobody is
		answerable for.

		Existing tasks only warn, mirroring `KRA._validate_dri`. Prod is not in
		this bench, so "no existing task has an empty owner" can be verified on
		dev only; a legacy Active task with a blank owner must stay editable
		rather than become unsaveable the moment this ships.
		"""
		if self.status != "Active" or self.task_owner:
			return
		msg = _(
			"An Active task needs a DRI (Accountable Owner) — the one person answerable "
			"for it. Set one, or move the task to Paused/Draft."
		)
		if self.is_new():
			frappe.throw(msg, title=_("DRI Required"))
		frappe.msgprint(msg, indicator="orange", alert=True)

	def _validate_reminder_lead(self):
		lead = int(self.reminder_lead_days or 0)
		if lead < 0:
			frappe.throw(_("Reminder Lead (days before due) cannot be negative."))
		if lead == 0:
			return
		cap = FREQ_MAX_LEAD_DAYS.get(self.frequency)
		if cap is None:
			return
		if cap == 0:
			frappe.throw(
				_("A reminder lead does not apply to {0} tasks — set it to 0.").format(self.frequency)
			)
		if lead > cap:
			frappe.throw(
				_("Reminder Lead for {0} tasks cannot exceed {1} days (got {2}).").format(
					self.frequency, cap, lead
				)
			)

	def _sync_cadence_schedule(self):
		"""Adding schedule rows auto-enables the explicit schedule; occurrence
		labels must be unique because they seed each Task Instance's period label
		(the idempotency key). Mirrors Compliance Return Definition."""
		rows = self.get("cadence_schedule") or []
		if rows and not self.use_cadence_schedule:
			self.use_cadence_schedule = 1

		seen = set()
		for row in rows:
			label = (row.occurrence_label or "").strip()
			if not label:
				continue
			key = label.lower()
			if key in seen:
				frappe.throw(
					_("Duplicate occurrence '{0}' in the Cadence Schedule — labels must be unique.").format(label)
				)
			seen.add(key)

	def _validate_dates(self):
		if self.effective_from and self.effective_to:
			if getdate(self.effective_to) < getdate(self.effective_from):
				frappe.throw(_("'Effective To' cannot be earlier than 'Effective From'."))
		if self.status == "Active" and not self.effective_from:
			frappe.throw(_("'Effective From' is required when status is Active."))

	def _validate_scope(self):
		"""A job given out by rule needs one, unless 'Applicable to All Active' is ticked."""
		if self.done_by == KRA_HOLDERS or self.applicable_to_all_active:
			return
		if self.get("assign_to_head"):
			# The head is resolved from the assigned Department or the KRA's DRI —
			# one of those must exist to have someone to assign to.
			if not (self.get("assigned_to_department") or self.get("kra")):
				frappe.throw(
					_("'Assign to Head' needs an assigned Department or a KRA to resolve the head from.")
				)
			return
		if not any(self.get(f) for f in SCOPE_FIELDS):
			frappe.throw(
				_(
					"Choose the rule: a department, designation, branch, grade, employment type or "
					"employee group, or tick 'Applicable to All Active Employees'. Or give the job "
					"to the KRA Holders."
				)
			)

	def _validate_approval_routing(self):
		if not self.requires_approval:
			return
		if self.approver_resolution == "Specific User" and not self.approver_user:
			frappe.throw(_("Approver User is required when approver resolution is 'Specific User'."))
		if self.approver_resolution == "Specific Role" and not self.approver_role:
			frappe.throw(_("Approver Role is required when approver resolution is 'Specific Role'."))

	@frappe.whitelist()
	def create_test_instance(self, employee=None):
		"""Materialise ONE Task Instance now, for a single assigned employee, so
		you can verify the whole flow (scope resolution, period, due date,
		notification) without waiting for the scheduler. Idempotent — returns the
		existing instance if it's already there."""
		if self.is_new():
			frappe.throw(_("Save the task first."))
		# employees can read a task; only those who manage it may create instances
		self.check_permission("write")
		if self.status != "Active":
			frappe.throw(_("Set the task to Active before creating a test instance."))

		period_info = _pick_test_period(self)
		if not period_info:
			frappe.throw(
				_("This task has no computable period (On-demand tasks are triggered manually).")
			)
		assigned = resolve_assigned_employees(self, period_info["due_date"])
		if not assigned:
			frappe.throw(
				_("Nobody holds the KRA {0}. Give it to somebody on a KRA Assignment.").format(self.kra)
				if self.done_by == KRA_HOLDERS
				else _("No active employees match this task's assignment scope, so no instance can be created.")
			)
		employee = employee if employee in assigned else assigned[0]

		emp_name = frappe.db.get_value("Employee", employee, "employee_name")
		existing = frappe.db.exists(
			"Goal",
			{"task_template": self.name, "employee": employee, "period_label": period_info["label"]},
		)
		result = {
			"employee": employee,
			"employee_name": emp_name,
			"period": period_info["label"],
			"due_date": str(period_info["due_date"]),
			"candidate_count": len(assigned),
		}
		if existing:
			result.update(goal=existing, created=False)
			return result

		goal = _create_task_instance(self, employee, period_info)
		frappe.db.commit()
		result.update(goal=goal.name if goal else None, created=True)
		return result

	def _validate_kpi_fields(self):
		if self.completion_type != "Numeric Entry":
			return
		if flt(self.target_value) < 0:
			frappe.throw(_("Target Value cannot be negative."))
		if not flt(self.target_value) and self.kpi_direction != LOWER_IS_BETTER:
			frappe.msgprint(
				_("Target Value is empty for this KPI Metric — KPI achievement % won't compute until set."),
				indicator="orange",
				alert=True,
			)


# ---- module-level: assignment resolution + scheduler ----


@frappe.whitelist()
def get_my_employees():
	"""Whitelisted helper: returns the list of Active Employee names linked
	to the current session user. Used by the Goal list 'My Tasks Today'
	quick-filter."""
	return frappe.get_all(
		"Employee",
		filters={"user_id": frappe.session.user, "status": "Active"},
		pluck="name",
	)


def resolve_assigned_employees(task, day=None, known: dict | None = None):
	"""Who does the task: the holders of its KRA on the day, or the active employees matching
	any one of its rules.

	Task.company is required — final result is always intersected with that
	Company's Active Employees. Tasks never cross Company boundaries.

	``known``: a dict to keep the answers in, for a caller with many tasks and one day."""
	known = {} if known is None else known
	if task.get("done_by") == KRA_HOLDERS:
		if ("doers", task.kra) not in known:
			known["doers", task.kra] = work.doers(task.kra, day)
		return list(known["doers", task.kra])
	if not task.company:
		return []

	if ("active", task.company) not in known:
		known["active", task.company] = set(
			frappe.get_all("Employee", filters={"company": task.company, "status": "Active"}, pluck="name")
		)
	company_active = known["active", task.company]
	if not company_active:
		return []

	# "Assign to Head": materialise ONE Accountable instance for the head, not a
	# fan-out. The head then distributes to their reports (or does it solo).
	if task.get("assign_to_head"):
		holder = _assign_to_head_target(task)
		return [holder] if holder and holder in company_active else []

	if task.applicable_to_all_active:
		return list(company_active)

	employees = set()
	for fieldname, emp_field in (
		("assigned_to_department", "department"),
		("assigned_to_designation", "designation"),
		("assigned_to_branch", "branch"),
		("assigned_to_grade", "grade"),
		("assigned_to_employment_type", "employment_type"),
	):
		val = task.get(fieldname)
		if val:
			employees |= set(
				frappe.get_all(
					"Employee",
					filters={"status": "Active", emp_field: val},
					pluck="name",
				)
			)

	if task.assigned_to_employee_group:
		group_members = frappe.get_all(
			"Employee Group Table",
			filters={"parent": task.assigned_to_employee_group},
			pluck="employee",
		)
		if group_members:
			employees |= set(
				frappe.get_all(
					"Employee",
					filters={"name": ("in", list(group_members)), "status": "Active"},
					pluck="name",
				)
			)

	# Always intersect with the Task's Company — Tasks never cross Co boundaries.
	return list(employees & company_active)


def _assign_to_head_target(task) -> str | None:
	"""The single Accountable owner for an 'Assign to Head' task: the effective
	head of the assigned Department (acting → head → ancestor → most senior),
	falling back to the KRA's effective DRI. Bounded to the task's company via the
	caller's company_active intersection."""
	from indian_hrms_compliance.overrides.org_tree import resolve_effective_head

	if task.get("assigned_to_department"):
		head = resolve_effective_head(task.assigned_to_department)
		if head:
			return head
	if task.get("kra"):
		from indian_hrms_compliance.hr.doctype.kra.kra import effective_dri

		krow = frappe.db.get_value(
			"KRA", task.kra, ["dri", "acting_dri", "acting_until"], as_dict=True
		)
		if krow:
			return effective_dri(krow)
	return None


def compute_period_for_today(frequency, today_d=None):
	"""Return dict(label, start, end, due_date) for the period that CONTAINS the
	given date, so running the scheduler on any day fills in the current period's
	instance (idempotent by period_label) — not only on the period's first day.

	Daily = that day; Weekly = the Mon-Sun week containing it; Monthly = its
	calendar month; Quarterly = its quarter; Yearly = its year. On-demand returns
	None (HR triggers it). One-time is handled by the caller from the task's
	effective dates."""
	today_d = getdate(today_d or today())

	if frequency == "Daily":
		return {"label": str(today_d), "start": today_d, "end": today_d, "due_date": today_d}

	if frequency == "Weekly":
		start = add_days(today_d, -today_d.weekday())  # Monday of this week
		end = add_days(start, 6)
		return {
			"label": "Week {1} {0}".format(*start.isocalendar()),  # 31 Dec 2029 is in week 1 of 2030
			"start": start, "end": end, "due_date": end,
		}

	if frequency == "Monthly":
		start = today_d.replace(day=1)
		end = today_d.replace(day=monthrange(today_d.year, today_d.month)[1])
		return {"label": today_d.strftime("%B %Y"), "start": start, "end": end, "due_date": end}

	if frequency == "Quarterly":
		q_start_month = ((today_d.month - 1) // 3) * 3 + 1  # 1, 4, 7, 10
		end_month = q_start_month + 2
		start = today_d.replace(month=q_start_month, day=1)
		end = today_d.replace(month=end_month, day=monthrange(today_d.year, end_month)[1])
		q = (today_d.month - 1) // 3 + 1
		return {"label": f"Q{q} {today_d.year}", "start": start, "end": end, "due_date": end}

	if frequency == "Yearly":
		start = today_d.replace(month=1, day=1)
		end = today_d.replace(month=12, day=31)
		return {"label": str(today_d.year), "start": start, "end": end, "due_date": end}

	return None  # On-demand (and One-time, handled by the caller)


def _occurrence_months(occ):
	"""Length of an occurrence's period in whole months (Monthly=1, Quarterly=3,
	Half-Yearly=6, Annual=12). Used as the lead time so a future instance is
	created ONE PERIOD ahead — a month before for monthly, a quarter before for
	quarterly, etc."""
	ps, pe = occ["period_start"], occ["period_end"]
	return (pe.year - ps.year) * 12 + (pe.month - ps.month) + 1


def _cadence_periods_active_on(rows, target_d):
	"""For a Task carrying an explicit Cadence Schedule, return the period_info
	dict(s) that should have a live Task Instance on target_d, each with its
	exact due date.

	The activation window is [period_start − one period .. due_date]: opening it
	one whole period early means the NEXT occurrence is surfaced ahead of time —
	a monthly goal appears ~1 month before its period, a quarterly goal ~1
	quarter before — giving the assignee lead time to prepare. The due date is
	unchanged (real statutory date); only when the goal first appears moves
	earlier. Past-due occurrences still drop off once due_date passes.

	We resolve against both the FY containing target_d and the previous one, so
	an occurrence whose period opened last April but is still due (e.g. an annual
	item due in December of the following year) is still caught in Jan–Mar."""
	if not rows:
		return []
	from indian_hrms_compliance.utils import cadence as _cadence

	target_d = getdate(target_d)
	base_fy = _cadence.fy_start_year_for(target_d)
	out, seen = [], set()
	# Look back two FYs as well as the current one: with a lead of up to a full
	# year (annual cadence), an occurrence in the next FY can already be active.
	for fy_start_year in (base_fy + 1, base_fy, base_fy - 1):
		suffix = _cadence.fy_label(fy_start_year)
		for occ in _cadence.resolve_schedule(rows, fy_start_year):
			window_open = getdate(add_months(occ["period_start"], -_occurrence_months(occ)))
			if window_open <= target_d <= occ["due_date"]:
				label = f"{occ['label']} {suffix}"
				if label in seen:
					continue
				seen.add(label)
				out.append(
					{
						"label": label,
						"start": occ["period_start"],
						"end": occ["period_end"],
						"due_date": occ["due_date"],
					}
				)
	return out


def _pick_test_period(task):
	"""Choose one period_info for the 'Create Test Instance' button: the
	occurrence active today (label identical to what the scheduler produces, so
	the test instance is the real one — not a stray duplicate), else the soonest
	upcoming occurrence. Falls back to the frequency-derived current period."""
	today_d = getdate(today())
	if task.get("use_cadence_schedule"):
		rows = task.get("cadence_schedule") or []
		active = _cadence_periods_active_on(rows, today_d)
		if active:
			return sorted(active, key=lambda p: p["due_date"])[0]
		# Nothing active in the lead window — offer the soonest future occurrence.
		from indian_hrms_compliance.utils import cadence as _cadence

		best = None
		for fy in (_cadence.fy_start_year_for(today_d), _cadence.fy_start_year_for(today_d) + 1):
			suffix = _cadence.fy_label(fy)
			for occ in _cadence.resolve_schedule(rows, fy):
				if occ["due_date"] >= today_d and (best is None or occ["due_date"] < best["due_date"]):
					best = {
						"label": f"{occ['label']} {suffix}",
						"start": occ["period_start"],
						"end": occ["period_end"],
						"due_date": occ["due_date"],
					}
		return best
	return compute_period_for_today(task.frequency, today_d)


def instantiate_due_tasks(target_date=None, kras=None):
	"""Scheduler (daily): for each Active leaf HRMS Task whose frequency ticks
	in the lookahead window, create a Goal record (goal_type='Task Instance')
	per assigned Employee. Idempotent — skips (task, employee, period_label)
	combinations that already exist.

	Lookahead is read from HR Settings.task_scheduler_lookahead_days (default 1):
	the scheduler runs `today` through `today + lookahead` so HR can pre-publish
	tomorrow's checklist tonight, etc.

	target_date is for testing — defaults to today. ``kras``: only the jobs of these, after
	a KRA Assignment changed who does them (hr/work.py).
	"""
	base_date = getdate(target_date or today())
	lookahead = int(frappe.db.get_single_value("HR Settings", "task_scheduler_lookahead_days") or 1)
	# Clamp — pathological values shouldn't run away
	if lookahead < 0:
		lookahead = 0
	if lookahead > 14:
		lookahead = 14

	removed = take_back_untouched(base_date, kras)
	if not kras:
		removed += remove_tasks_of_days_off(since=add_days(base_date, -SWEPT_DAYS))
	if removed:
		frappe.db.commit()

	created_total = 0
	given, doing = defaultdict(list), {}
	for offset in range(lookahead + 1):
		created_total += _instantiate_for_date(add_days(base_date, offset), kras, given, doing)
	for user, tasks in given.items():
		_tell_of_tasks(
			user,
			tasks,
			lambda task: _("Task assigned: {0}, due {1}.").format(task.goal_name, formatdate(task.due_date)),
			_("{0} new tasks for you: {1}."),
		)

	if created_total:
		frappe.db.commit()
	return created_total


def _instantiate_for_date(target_d, kras=None, given=None, doing=None):
	"""``given``: {login: [tasks]}, filled with what was made, to be told in one message each.
	``doing``: {(kra, day): [employees]}, kept over the days of a run."""
	doing = {} if doing is None else doing
	tasks = frappe.get_all(
		"HRMS Task",
		filters={
			"status": "Active",
			"effective_from": ("<=", target_d),
			**({"kra": ("in", list(kras))} if kras else {}),
		},
		fields=[
			"name",
			"task_name",
			"kra",
			"done_by",
			"assign_to_head",
			"task_owner",
			"frequency",
			"requires_approval",
			"approver_resolution",
			"approver_user",
			"approver_role",
			"applicable_to_all_active",
			"assigned_to_department",
			"assigned_to_designation",
			"assigned_to_branch",
			"assigned_to_grade",
			"assigned_to_employment_type",
			"assigned_to_employee_group",
			"company",
			"effective_from",
			"effective_to",
			"use_cadence_schedule",
		],
	)

	created = 0
	days_off, known = {}, {}
	for task in tasks:
		if task.effective_to and getdate(task.effective_to) < target_d:
			continue

		# An explicit Cadence Schedule pins exact due dates; otherwise fall back
		# to the frequency-derived single period (due = period end). One-off work
		# is created directly as a Goal, so the scheduler only handles recurring
		# frequencies / scheduled cadences here.
		if task.get("use_cadence_schedule"):
			rows = frappe.get_all(
				"Cadence Schedule",
				filters={"parent": task.name, "parenttype": "HRMS Task"},
				fields=[
					"occurrence_label",
					"active",
					"period_start_month",
					"period_start_year_index",
					"period_end_month",
					"period_end_year_index",
					"due_month",
					"due_day",
					"due_year_index",
				],
				order_by="idx asc",
			)
			period_infos = _cadence_periods_active_on(rows, target_d)
		else:
			pi = compute_period_for_today(task.frequency, target_d)
			period_infos = [pi] if pi else []

		if not period_infos:
			continue

		of_the_day = task.frequency == "Daily" and not task.get("use_cadence_schedule")
		by_rule = None if task.done_by == KRA_HOLDERS else resolve_assigned_employees(task, known=known)

		for period_info in period_infos:
			made = _employees_with_instance(task.name, period_info["label"])
			assigned = _holders_to_give(task, period_info, made, doing) if by_rule is None else by_rule
			if of_the_day:
				_find_days_off(assigned, target_d, days_off)
				assigned = [e for e in assigned if not days_off[e]]
			covers = _leave_covers(assigned, period_info["start"], period_info["end"], task.kra)
			for emp_name in assigned:
				if emp_name in made:
					continue
				cover = covers.get(emp_name)
				if of_the_day and emp_name in covers and not cover:
					continue  # away that day, and nobody to do it instead
				try:
					_create_task_instance(task, emp_name, period_info, cover=cover, given=given)
					created += 1
				except Exception:
					frappe.log_error(
						title=f"Task Instance creation failed for {task.name}/{emp_name}",
						message=frappe.get_traceback(),
					)
	return created


def _holders_to_give(task, period_info, made: set, known: dict) -> list:
	"""Whoever holds the KRA on the day the work is due. What somebody started before they
	handed the KRA over stays with them, so whoever took it over does not get it as well."""

	def doers(day):
		key = (task.kra, getdate(day))
		if key not in known:
			known[key] = work.doers(*key)
		return known[key]

	doing = doers(period_info["due_date"])
	kept = made - set(doing)
	if not kept:
		return list(doing)
	before = doers(period_info["start"])
	new = [e for e in doing if e not in made and e not in before]
	return [e for e in doing if e not in new[: len(kept)]]


def _find_days_off(employees, day, known: dict) -> None:
	"""Add {employee: is the day a holiday or weekly off for them} for the employees not
	in `known` yet. Without a holiday list every day is a working day."""
	new = [e for e in employees if e not in known]
	if not new:
		return
	holidays = get_employee_holidays(employee_companies(new), day, day)
	for employee in new:
		known[employee] = getdate(day) in holidays.get(employee, {})


def _employees_with_instance(task: str, period_label: str) -> set:
	"""Whose instance of the period exists already, also when somebody else holds it now
	(leave cover, delegation)."""
	rows = frappe.get_all(
		"Goal",
		filters={"task_template": task, "period_label": period_label},
		fields=["employee", "delegated_from"],
	)
	return {r.delegated_from or r.employee for r in rows}


def _away(employees, start, end) -> set:
	"""Those on approved leave through the whole period: they cannot do its work at all."""
	if not employees:
		return set()
	leaves = frappe.get_all(
		"Leave Application",
		filters={
			"employee": ("in", list(employees)),
			"docstatus": 1,
			"status": "Approved",
			"from_date": ("<=", start),
			"to_date": (">=", end),
		},
		fields=["employee", "half_day", "half_day_date"],
	)
	return {
		r.employee
		for r in leaves
		if not (r.half_day and r.half_day_date and getdate(start) <= getdate(r.half_day_date) <= getdate(end))
	}


def _leave_covers(employees, start, end, kra=None) -> dict:
	"""{employee: who does their work, or None} for those away through the whole period."""
	return {e: cover_of(e, kra, start, end) for e in _away(employees, start, end)}


def cover_of(employee: str, kra: str | None, start, end) -> str | None:
	"""Who does the work of somebody away: the backup on their KRA Assignment unless they are
	away as well, or the reporting manager. None when neither is there."""
	backup = work.backup(employee, kra, start)
	if backup and not _away([backup], start, end):
		return backup
	manager = frappe.db.get_value("Employee", employee, "reports_to")
	if manager and frappe.db.get_value("Employee", manager, "status") == "Active":
		return manager
	return None


# a task of a job that nobody has done anything about; `g` is the Goal
UNTOUCHED = """g.goal_type = 'Task Instance'
		  AND g.status = 'Pending' AND g.progress = 0 AND g.numeric_value = 0
		  AND g.due_date IS NOT NULL AND g.submitted_at IS NULL
		  AND IFNULL(g.task_notes, '') = '' AND IFNULL(g.task_attachment, '') = ''
		  AND IFNULL(g.approval_notes, '') = '' AND IFNULL(g.accountable_parent, '') = ''"""


def take_back_untouched(day=None, kras=None) -> int:
	"""Work belongs to whoever holds its KRA on the day it is due. A task still to come that
	nobody has touched goes when that is somebody else by now; they get it when the work is
	given out next. With nobody to give it to it stays. Returns how many went."""
	rows = frappe.db.sql(
		f"""
		SELECT g.name, t.kra, g.due_date, IFNULL(NULLIF(g.delegated_from, ''), g.employee) AS holder
		FROM `tabGoal` g
		JOIN `tabHRMS Task` t ON t.name = g.task_template
		WHERE {UNTOUCHED}
		  AND t.done_by = %(holders)s AND g.due_date >= %(day)s
		  {"AND t.kra IN %(kras)s" if kras else ""}
		""",
		{"holders": KRA_HOLDERS, "day": getdate(day or today()), "kras": tuple(kras or ())},
		as_dict=True,
	)
	doing = {}
	for row in rows:
		key = (row.kra, getdate(row.due_date))
		if key not in doing:
			doing[key] = work.doers(*key)
	return _remove_untouched(
		[
			row.name
			for row in rows
			if doing[(row.kra, getdate(row.due_date))]
			and row.holder not in doing[(row.kra, getdate(row.due_date))]
		]
	)


SWEPT_DAYS = 90


def remove_tasks_of_days_off(limit: int = 2000, since=None) -> int:
	"""Take away daily tasks nobody has touched whose day is a holiday or weekly off of
	the person they were made for: made before the scheduler looked at the holiday list,
	or before the day was added to it. One handed on stays if either of the two works
	that day. The nightly run looks SWEPT_DAYS back: what is older was looked at before.
	Returns how many went."""
	rows = frappe.db.sql(
		f"""
		SELECT g.name, g.due_date, g.employee, g.delegated_from
		FROM `tabGoal` g
		JOIN `tabHRMS Task` t ON t.name = g.task_template
		WHERE {UNTOUCHED}
		  AND t.frequency = 'Daily' AND t.use_cadence_schedule = 0
		  AND g.due_date >= %s
		ORDER BY g.due_date DESC
		""",
		getdate(since or "2000-01-01"),
		as_dict=True,
	)
	if not rows:
		return 0
	due_dates = [getdate(r.due_date) for r in rows]
	people = {e for r in rows for e in (r.employee, r.delegated_from) if e}
	holidays = get_employee_holidays(employee_companies(people), min(due_dates), max(due_dates))
	wrong = [
		r.name
		for r in rows
		if all(
			getdate(r.due_date) in holidays.get(e, {}) for e in (r.employee, r.delegated_from) if e
		)
	][:limit]
	return _remove_untouched(wrong)


def _remove_untouched(names) -> int:
	gone = 0
	for name in names:
		# one that cannot go must not keep the night's tasks from being made
		frappe.db.savepoint("untouched_task")
		try:
			# a finding that the task is overdue goes with it
			frappe.db.delete("Org Integrity Finding", {"reference_doctype": "Goal", "reference_name": name})
			frappe.delete_doc("Goal", name, ignore_permissions=True)
			gone += 1
		except Exception:
			frappe.db.rollback(save_point="untouched_task")
			frappe.log_error(title=f"Task not removed: {name}")
	return gone


def resolve_instance_approver(task, emp):
	"""Who approves this instance? Returns (approver_user, approver_role).

	Role-based approval is carried on the instance as a ROLE so any holder can
	act — picking one arbitrary holder at creation time would be wrong (and
	would break the moment that person left).

	Two failure modes this deliberately guards, both of which previously left a
	task permanently stranded — submitted, 99% done, and in nobody's inbox:

	  1. 'Specific Role' was never resolved at all, so approver_user stayed NULL.
	  2. 'Reports To' for an employee with no manager resolves to nothing.

	Both now fall back to the task's DRI. If even that resolves to the doer
	themselves we return nothing rather than route a self-approval — the
	instance then surfaces in HR's queue as unrouted (see
	`_pending_task_approvals`), which is visible and fixable instead of silent.
	"""
	if not task.requires_approval:
		return None, None

	resolution = task.approver_resolution or "Reports To"
	user = None
	role = None

	if resolution == "Specific User":
		user = task.approver_user
	elif resolution == "Specific Role":
		role = task.approver_role
	elif emp.reports_to:  # "Reports To"
		user = frappe.db.get_value("Employee", emp.reports_to, "user_id")

	if not user and not role:
		user = task.task_owner  # last resort: the accountable owner

	# Never route a task to its own doer — that is the segregation of duties
	# the Critical tier exists to enforce.
	if user and user == emp.user_id:
		user = None

	return user, role


def reconcile_risk_tiers() -> int:
	"""Fill a BLANK risk_tier by deriving it from each task's own settings.

	Blank-only by design, which makes this idempotent AND safe to run on every
	migrate: it can never overwrite a tier a human chose. (Contrast the
	Attendance Request status trap — a field `default` back-fills every existing
	row, so a "blank or default" guard would have silently re-tiered real data.
	`risk_tier` therefore ships with NO default; the controller and this
	function are the only things that fill it.)

	Returns the number of rows repaired.
	"""
	if not frappe.db.table_exists("HRMS Task"):
		return 0
	if not frappe.get_meta("HRMS Task").has_field("risk_tier"):
		return 0

	rows = frappe.db.sql(
		"""
		SELECT name, requires_approval, requires_attachment, completion_type
		FROM `tabHRMS Task`
		WHERE risk_tier IS NULL OR risk_tier = ''
		""",
		as_dict=True,
	)
	for row in rows:
		frappe.db.set_value(
			"HRMS Task", row.name, "risk_tier", derive_risk_tier(row), update_modified=False
		)
	return len(rows)


def cover_values(employee: str, cover: str, approver_user: str | None) -> dict:
	"""What changes on a task when somebody covers for an employee on leave."""
	values = {"delegated_from": employee, "employee": cover}
	# A manager who covers is very often ALSO the task's approver (approval
	# resolves via "Reports To"). Handing them the work without clearing
	# that would make them their own approver — which the approval gate
	# refuses — stranding the task in the one inbox that cannot act on it.
	# Clearing the route sends it to HR as the backstop instead.
	if approver_user and approver_user == frappe.db.get_value("Employee", cover, "user_id"):
		values["approver_user"] = None
	return values


def _create_task_instance(task, employee, period_info, cover=None, given=None):
	"""Helper: create one Goal (goal_type=Task Instance) for the (task, employee, period).
	`cover`: who holds it instead, the employee being on leave. `given`: {login: [tasks]} to
	add it to, for a caller that tells everybody at the end."""
	emp = frappe.db.get_value(
		"Employee",
		employee,
		["employee_name", "company", "reports_to", "user_id"],
		as_dict=True,
	)
	if not emp:
		return

	approver_user, approver_role = resolve_instance_approver(task, emp)

	values = {
		"doctype": "Goal",
		"goal_name": f"{task.task_name} — {period_info['label']}",
		"employee": employee,
		"employee_name": emp.employee_name,
		"company": emp.company,
		"kra": task.kra,
		"start_date": period_info["start"],
		"end_date": period_info["end"],
		"status": "Pending",
		"goal_type": "Task Instance",
		"task_template": task.name,
		"period_label": period_info["label"],
		"due_date": period_info["due_date"],
		"approver_user": approver_user,
	}
	# approver_role is a newer Custom Field — only set it where it exists so a
	# not-yet-synced site keeps instantiating tasks instead of erroring nightly.
	if approver_role and frappe.get_meta("Goal").has_field("approver_role"):
		values["approver_role"] = approver_role
	to_user = emp.user_id
	if cover:
		values.update(cover_values(employee, cover, approver_user))
		values["employee_name"], to_user = frappe.db.get_value(
			"Employee", cover, ["employee_name", "user_id"]
		)

	goal = frappe.get_doc(values)
	goal.insert(ignore_permissions=True)

	if to_user and given is not None:
		given[to_user].append(goal)
	elif to_user:
		_safe_pwa_notification(
			to_user=to_user,
			message=_("Task assigned: {0} for {1}, due {2}.").format(
				task.task_name, period_info["label"], period_info["due_date"]
			),
			ref_type="Goal",
			ref_name=goal.name,
		)

	return goal


def _tell_of_tasks(user, tasks, about_one, about_many, shown: int = 3):
	"""One message to a person about all their tasks of a run: the text of the one task, which
	opens it, or their number and the first few names."""
	if len(tasks) == 1:
		_safe_pwa_notification(user, about_one(tasks[0]), "Goal", tasks[0].name)
		return
	names = ", ".join(t.goal_name for t in tasks[:shown])
	if len(tasks) > shown:
		names = _("{0} and {1} more").format(names, len(tasks) - shown)
	_safe_pwa_notification(user, about_many.format(len(tasks), names), "Goal", None)


def _safe_pwa_notification(to_user, message, ref_type, ref_name):
	"""Insert a PWA Notification, swallowing sibling chain errors."""
	msg_count_before = len(getattr(frappe.local, "message_log", []) or [])
	try:
		frappe.get_doc(
			{
				"doctype": "PWA Notification",
				"to_user": to_user,
				"from_user": frappe.session.user or "Administrator",
				"message": message,
				"reference_document_type": ref_type,
				"reference_document_name": ref_name,
			}
		).insert(ignore_permissions=True)
	except Exception:
		try:
			if hasattr(frappe.local, "message_log") and frappe.local.message_log:
				frappe.local.message_log = frappe.local.message_log[:msg_count_before]
		except Exception:
			pass
		frappe.log_error(title="Task Instance notification failed", message=frappe.get_traceback())


def _logins(employees) -> dict:
	return dict(
		frappe.get_all(
			"Employee",
			filters={"name": ("in", list(employees)), "user_id": ("is", "set")},
			fields=["name", "user_id"],
			as_list=True,
		)
	)


def send_upcoming_task_reminders():
	"""Scheduler (daily): a one-time 'due soon' heads-up to the employee once
	today reaches (due_date - reminder_lead_days) for their open Task Instances.

	This is for work that needs a running start — a monthly filing you can't
	leave to the 20th, a quarterly return that takes a week to compile. It fires
	exactly once per instance (idempotent via lead_reminder_sent_on); the
	separate overdue pass takes over after the due date. Ad-hoc tasks have no
	template, hence no lead, so they're naturally skipped."""
	today_d = getdate(today())

	templates = frappe.get_all(
		"HRMS Task",
		filters={"reminder_lead_days": (">", 0)},
		fields=["name", "reminder_lead_days"],
	)
	if not templates:
		return
	lead_by_template = {t.name: int(t.reminder_lead_days or 0) for t in templates}

	goals = frappe.get_all(
		"Goal",
		filters={
			"goal_type": "Task Instance",
			"status": ("in", ["Pending", "In Progress"]),
			"due_date": (">=", today_d),
			"task_template": ("in", list(lead_by_template)),
			"lead_reminder_sent_on": ("is", "not set"),
		},
		fields=["name", "employee", "goal_name", "due_date", "task_template"],
	)

	logins = _logins({g.employee for g in goals})
	for g in goals:
		lead = lead_by_template.get(g.task_template, 0)
		if not lead:
			continue
		if add_days(getdate(g.due_date), -lead) > today_d:
			continue  # lead window not open yet

		emp_user = logins.get(g.employee)
		if emp_user:
			days_left = (getdate(g.due_date) - today_d).days
			when = _("due today") if days_left <= 0 else _("due {0} (in {1} day(s))").format(
				g.due_date, days_left
			)
			_safe_pwa_notification(
				to_user=emp_user,
				message=_("Upcoming task: {0} — {1}. Best to start now.").format(g.goal_name, when),
				ref_type="Goal",
				ref_name=g.name,
			)
		frappe.db.set_value("Goal", g.name, "lead_reminder_sent_on", today_d, update_modified=False)


def send_overdue_task_reminders():
	"""Scheduler (daily): for each Task Instance (Goal where goal_type='Task
	Instance') whose status is Pending and due_date is past and that hasn't
	been reminded today: PWA Notification to the Employee + HR Manager digest
	email grouped by Company.

	Mirrors the HRMS Policy overdue pattern. Idempotent via last_reminder_sent_on.
	"""
	today_d = getdate(today())

	# NULL-safe overdue filter: rows where last_reminder_sent_on is NULL OR != today.
	# get_all's filters dict ANDs items; equality vs NULL needs explicit OR via raw SQL.
	overdue_names = frappe.db.sql(
		f"""
		SELECT name FROM `tabGoal`
		WHERE goal_type = 'Task Instance'
		  AND status IN ('Pending', 'In Progress')
		  AND {MISSED_SQL}
		  AND (last_reminder_sent_on IS NULL OR last_reminder_sent_on != %(today_d)s)
		""",
		{"today_d": today_d},
		as_dict=False,
	)
	if not overdue_names:
		return
	overdue = frappe.get_all(
		"Goal",
		filters={"name": ("in", [r[0] for r in overdue_names])},
		order_by="due_date asc, name asc",
		fields=[
			"name",
			"employee",
			"employee_name",
			"company",
			"task_template",
			"goal_name",
			"period_label",
			"due_date",
			"kra",
			# `owner` = the User who created the Goal row (Frappe built-in).
			# For ad-hoc tasks, this is the assigning manager — we ping them
			# separately so they know their team-mate's task slipped.
			"owner",
		],
	)
	if not overdue:
		return

	# (a) one message a person, and the stamp
	logins = _logins({g.employee for g in overdue})
	late, late_for_creator = defaultdict(list), defaultdict(list)
	for g in overdue:
		emp_user = logins.get(g.employee)
		if emp_user:
			late[emp_user].append(g)

		# Ad-hoc tasks (no template) also notify the creator. Skip if the
		# creator IS the assignee (self-assigned tasks shouldn't double-ping).
		is_adhoc = not g.get("task_template")
		creator = g.get("owner")
		if (
			is_adhoc
			and creator
			and creator not in ("Administrator", "Guest")
			and creator != emp_user
		):
			late_for_creator[creator].append(g)

	for user, tasks in late.items():
		_tell_of_tasks(
			user,
			tasks,
			lambda g: _("Overdue task: {0} — was due on {1}.").format(g.goal_name, formatdate(g.due_date)),
			_("{0} of your tasks are overdue: {1}."),
		)
	for user, tasks in late_for_creator.items():
		_tell_of_tasks(
			user,
			tasks,
			lambda g: _("A task you gave out is overdue: {0}, {1} (was due {2}).").format(
				g.goal_name, g.employee_name or g.employee, formatdate(g.due_date)
			),
			_("{0} tasks you gave out are overdue: {1}."),
		)
	for names in create_batch([g.name for g in overdue], 500):
		frappe.db.set_value(
			"Goal", {"name": ("in", names)}, "last_reminder_sent_on", today_d, update_modified=False
		)

	# (b) HR digest email grouped by Company + KRA — gated by HR Settings
	if not int(frappe.db.get_single_value("HR Settings", "send_overdue_task_hr_digest") or 0):
		return
	from indian_hrms_compliance.hr.utils import rows_for_hr
	from indian_hrms_compliance.utils.settings import hr_alerts_role

	for users, rows in rows_for_hr(overdue, hr_alerts_role()):
		_mail_overdue_digest(users, rows, today_d)


def _mail_overdue_digest(hr_users, overdue, today_d):
	by_company = defaultdict(list)
	for g in overdue:
		by_company[g.company].append(g)

	rows_html = []
	for company, items in by_company.items():
		rows_html.append(
			f"<h4 style='margin-top:16px'>{frappe.utils.escape_html(company or '(no company)')}</h4>"
		)
		rows_html.append(
			"<table border='1' cellpadding='6' cellspacing='0' "
			"style='border-collapse:collapse;font-size:13px'>"
			"<tr><th>Employee</th><th>Task</th><th>KRA</th><th>Period</th>"
			"<th>Due</th><th>Days Overdue</th></tr>"
		)
		for g in sorted(items, key=lambda a: a.due_date):
			days_late = (today_d - getdate(g.due_date)).days
			rows_html.append(
				f"<tr>"
				f"<td>{frappe.utils.escape_html(g.employee_name or g.employee)}</td>"
				f"<td>{frappe.utils.escape_html(g.goal_name or '')}</td>"
				f"<td>{frappe.utils.escape_html(g.kra or '')}</td>"
				f"<td>{frappe.utils.escape_html(g.period_label or '')}</td>"
				f"<td>{g.due_date}</td>"
				f"<td style='color:#c0392b'><strong>{days_late}</strong></td>"
				f"</tr>"
			)
		rows_html.append("</table>")

	body = (
		f"<p>{len(overdue)} task instance(s) are overdue across "
		f"{len(by_company)} company(ies) as of {today_d}.</p>"
		+ "".join(rows_html)
		+ "<p style='margin-top:16px;font-size:12px;color:#777'>"
		"Automated daily digest from indian_hrms_compliance.</p>"
	)

	try:
		frappe.sendmail(
			recipients=hr_users,
			subject=f"[HRMS] Overdue Task Instances — {len(overdue)} pending",
			message=body,
			now=False,
		)
	except Exception:
		frappe.log_error(title="Task Instance overdue digest email failed", message=frappe.get_traceback())


def archive_old_completed_task_instances():
	"""Scheduler (daily): flip Task Instances (Goals with goal_type='Task Instance')
	that have been in status='Completed' longer than
	HR Settings.auto_archive_completed_task_instances_after_days to 'Archived'.

	Keeps the active working set small without losing audit history: an archived task
	still counts as done (hr/kpi.py), on the day it was done, so `modified` stays.
	Setting the threshold to 0 disables archival. Returns how many were archived.
	"""
	days = int(
		frappe.db.get_single_value("HR Settings", "auto_archive_completed_task_instances_after_days") or 0
	)
	if days <= 0:
		return 0
	cutoff = add_days(getdate(today()), -days)
	old = {
		"goal_type": "Task Instance",
		"status": "Completed",
		"modified": ("<", cutoff),
	}
	count = frappe.db.count("Goal", old)
	if count:
		# One UPDATE — much cheaper than loading docs; we don't need on_update hooks.
		frappe.db.set_value("Goal", old, {"status": "Archived", "progress": 100}, update_modified=False)
		frappe.db.commit()
	return count
