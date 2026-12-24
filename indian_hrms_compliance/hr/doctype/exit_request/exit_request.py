# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Exit Request: one record for a leaver, from notice to settlement.

Draft -> Pending Approval -> Approved -> Completed, or Rejected / Withdrawn.
Every exit takes one approval, never by the person who raised it. An employee's own
resignation: the reporting manager, or a role of HR Settings > Approvals > Resignations.
What HR raises (termination, retirement, end of contract, absconding, death): the HR Head or
the MD (Exits Raised by HR); a resignation HR writes for somebody, those or the manager.
Nobody decides, changes or clears their own exit, HR included, and the person sees an exit
HR raised only once it is approved.

After the approval HR may change the last working day and the notice without another one.
Whose exit it is and of what kind stay as approved.

Approval sets the relieving date on the Employee and opens the no-dues
clearance. Once the last working day has passed, the daily job marks the
employee Left, starts the Full and Final Statement and, when that is submitted,
closes the request. A step that cannot run records why in `exit_blocker`
instead of failing the rest.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.naming import make_autoname
from frappe.utils import add_days, cint, date_diff, formatdate, getdate, strip_html, today

from indian_hrms_compliance.hr import approvers, employee_access
from indian_hrms_compliance.hr.employee_lock import approved_change
from indian_hrms_compliance.hr.kept_fields import keep

OPEN_STATUSES = ("Draft", "Pending Approval", "Approved")
CLOSED_STATUSES = ("Completed", "Rejected", "Withdrawn")
DECIDED_STATUSES = ("Approved", "Completed")
# written by the buttons and the daily job, never by a save
WRITTEN_BY_FLOW = (
	"approver",
	"sent_by",
	"decided_by",
	"decided_on",
	"decision_comment",
	"linked_full_and_final",
	"exit_blocker",
)
HR_ROLES = ("HR Manager", "HR User")
# The date of these exits is fixed by the event itself: no notice arithmetic.
NO_NOTICE_TYPES = ("Retirement", "End of Contract", "Death")
# The employee has already stopped coming: the last working day may precede the record.
BACKDATED_TYPES = ("Absconding", "Death")
IMPLIED_REASON = {
	"Retirement": "Retirement",
	"End of Contract": "End of Contract",
	"Absconding": "Absconding",
	"Death": "Death",
}


class ExitRequest(Document):
	def on_trash(self):
		if self.status != "Draft" and frappe.session.user != "Administrator":
			frappe.throw(
				_("This exit request was sent for approval, so it stays on record. Withdraw it to call it off.")
			)

	def onload(self):
		self.set_onload("may_decide", self.may_decide())

	def autoname(self):
		self.name = make_autoname(f"EXIT-{self.employee}-.##")

	# ------------------------------------------------------------------ validation
	def validate(self):
		if not self.employee:
			return  # the mandatory check reports it
		before = self.get_doc_before_save()
		if before and before.status in CLOSED_STATUSES and not self.flags.status_transition:
			frappe.throw(_("A {0} exit request cannot be changed.").format(_(before.status)))
		if before and before.status != "Draft":
			if before.employee != self.employee:
				frappe.throw(
					_("This exit is for {0}. For somebody else, raise another one.").format(before.employee)
				)
			if before.request_type != self.request_type:
				frappe.throw(
					_("This exit was sent for approval as {0}. Call it off and raise another one.").format(
						frappe.bold(_(before.request_type))
					)
				)

		if (
			self.is_new()
			and frappe.get_meta("Employee").has_field("is_virtual_employee")
			and frappe.db.get_value("Employee", self.employee, "is_virtual_employee")
		):
			frappe.throw(
				_(
					"{0} is a virtual record. It closes with its real employee, or an HR Manager closes it "
					"with 'Close Virtual Record'."
				).format(self.employee)
			)
		self.validate_editor(before)
		self.guard_status(before)
		if self.status in CLOSED_STATUSES:
			return  # being rejected or withdrawn: nothing left to work out
		emp = self.employee_details()
		self.set_defaults(emp)
		self.validate_dates(before, emp)
		self.validate_single_open_request()
		self.validate_reassignment()
		self.set_notice(before)
		self.stamp_clearance()

	def validate_editor(self, before):
		"""Outside HR, a person raises only their own resignation and changes it
		only while it is a draft; so does somebody in HR who leaves. Approvers and
		clearance owners act through the transition methods, never by editing the record."""
		if self.flags.ignore_permissions or self.flags.status_transition:
			return
		own = self.is_own()
		if is_hr_user() and not own:
			return
		if not own or self.request_type != "Resignation":
			frappe.throw(_("You can raise only your own resignation."), frappe.PermissionError)
		if before and before.status != "Draft":
			frappe.throw(
				_("Only HR can change an exit request once it is submitted.")
				if not is_hr_user()
				else _("This is your own exit: somebody else in HR changes it."),
				frappe.PermissionError,
			)
		# the clearance comes from the template on approval, the notice from the Employee
		self.set("no_dues_items", [])
		self.notice_required_days = cint(self.employee_details().notice_number_of_days)

	def is_own(self) -> bool:
		return bool(self.employee) and frappe.session.user == frappe.db.get_value(
			"Employee", self.employee, "user_id"
		)

	def guard_status(self, before):
		"""Status moves only through request_approval / approve / reject / withdraw."""
		if self.flags.status_transition:
			return
		self.status = before.status if before else "Draft"
		keep(self, WRITTEN_BY_FLOW)

	def set_defaults(self, emp):
		if self.request_type in IMPLIED_REASON:
			self.reason_category = IMPLIED_REASON[self.request_type]
		if self.is_new() and not self.notice_required_days:
			self.notice_required_days = cint(emp.notice_number_of_days)
		if not self.submission_date:
			self.submission_date = today()
		if not self.intended_last_working_date:
			if self.request_type == "Retirement" and emp.date_of_retirement:
				self.intended_last_working_date = emp.date_of_retirement
			elif self.request_type == "End of Contract" and emp.contract_end_date:
				self.intended_last_working_date = emp.contract_end_date
			elif self.request_type in BACKDATED_TYPES:
				self.intended_last_working_date = self.submission_date
			else:
				self.intended_last_working_date = add_days(
					self.submission_date, cint(self.notice_required_days)
				)

	def validate_dates(self, before, emp):
		last_day = getdate(self.intended_last_working_date)
		if emp.date_of_joining and last_day < getdate(emp.date_of_joining):
			frappe.throw(_("Last Working Day cannot be before the Date of Joining."))
		if self.request_type not in BACKDATED_TYPES and last_day < getdate(self.submission_date):
			frappe.throw(_("Last Working Day cannot be before the Notice Date."))
		if (
			before
			and self.status == "Approved"
			and emp.status == "Left"
			and getdate(before.intended_last_working_date) != last_day
		):
			frappe.throw(
				_(
					"{0} is already marked Left. Change the Relieving Date on the Employee form: it is sent "
					"for approval."
				).format(
					self.employee_name or self.employee
				)
			)

	def validate_single_open_request(self):
		if self.status not in OPEN_STATUSES:
			return
		other = frappe.db.get_value(
			"Exit Request",
			{"employee": self.employee, "status": ("in", OPEN_STATUSES), "name": ("!=", self.name or "")},
			["name", "request_type", "status"],
			as_dict=True,
		)
		if other and self.is_own() and kept_from_leaver(other):
			frappe.throw(_("You cannot resign here at the moment. Please speak to HR."))
		if other:
			frappe.throw(
				_("{0} already has an open Exit Request: {1}").format(
					self.employee_name or self.employee, frappe.get_desk_link("Exit Request", other.name)
				)
			)

	def validate_reassignment(self):
		if not self.reassign_reportees_to:
			return
		if self.reassign_reportees_to == self.employee:
			frappe.throw(_("Reportees cannot be reassigned to the employee who is leaving."))
		new_manager = frappe.db.get_value(
			"Employee", self.reassign_reportees_to, ["status", "company"], as_dict=True
		)
		if not new_manager or new_manager.status != "Active" or new_manager.company != self.company:
			frappe.throw(_("Reassign Reportees To must be an active employee of {0}.").format(self.company))

	def set_notice(self, before):
		"""Shortfall days and how the Full and Final treats them. The treatment is
		derived; only HR may pick another one that fits the shortfall."""
		served = max(date_diff(self.intended_last_working_date, self.submission_date), 0)
		shortfall = 0
		if self.request_type not in NO_NOTICE_TYPES:
			shortfall = max(cint(self.notice_required_days) - served, 0)
		self.notice_shortfall_days = shortfall

		if not shortfall:
			valid, default = ("Will Serve in Full", "Garden Leave"), "Will Serve in Full"
		elif self.request_type == "Termination":
			# The employer cut the notice short: it pays for the balance, unless
			# the dismissal is for misconduct.
			valid = ("Pay in Lieu of Notice", "Waived")
			default = "Waived" if "Misconduct" in (self.reason_category or "") else "Pay in Lieu of Notice"
		else:
			valid, default = ("Short Notice (recovery)", "Waived"), "Short Notice (recovery)"

		changed = not before or before.notice_disposition != self.notice_disposition
		if self.notice_disposition not in valid or (changed and (self.is_own() or not is_hr_user())):
			self.notice_disposition = default

	def stamp_clearance(self):
		for row in self.get("no_dues_items") or []:
			if row.status == "Cleared":
				row.cleared_on = row.cleared_on or today()
				row.cleared_by = row.cleared_by or frappe.session.user
			else:
				row.cleared_on = row.cleared_by = None

	def employee_details(self):
		return frappe.db.get_value(
			"Employee",
			self.employee,
			[
				"status",
				"user_id",
				"reports_to",
				"date_of_joining",
				"date_of_retirement",
				"contract_end_date",
				"notice_number_of_days",
				"relieving_date",
				"resignation_letter_date",
			],
			as_dict=True,
		) or frappe.throw(_("Employee {0} not found.").format(self.employee))

	# ------------------------------------------------------------------ transitions
	def request_approval(self):
		"""Draft -> Pending Approval: a resignation goes to the reporting manager. Without one
		who may decide it, and for every other exit, to the roles of the setting."""
		self.require_status("Draft")
		if self.is_own() and self.request_type != "Resignation":
			frappe.throw(_("This is your own exit: somebody else in HR sends it."), frappe.PermissionError)
		self.sent_by = frappe.session.user
		manager = manager_user(self.employee) if self.request_type == "Resignation" else None
		self.approver = manager if manager and not why_not(self, manager) else None
		deciders = [self.approver] if self.approver else self.deciders()
		if not deciders and raised_by_leaver(self):
			deciders = hr_managers()  # a resignation is taken all the same: HR finds who decides it
		elif not deciders:
			frappe.throw(
				_("Nobody can approve this exit: it takes somebody other than you with the role {0}.").format(
					approvers.named(approval_of(self))
				),
				title=_("No approver"),
			)
		self.transition("Pending Approval")
		self.notify(
			deciders,
			_("{0} has resigned. Last working day: {1}. Approve or reject the request.").format(
				self.employee_name, short_date(self.intended_last_working_date)
			)
			if raised_by_leaver(self)
			else _("{0} of {1}, raised by {2}. Last working day: {3}. Approve or reject the request.").format(
				_(self.request_type),
				self.employee_name,
				full_name(self.sent_by),
				short_date(self.intended_last_working_date),
			),
		)

	def deciders(self) -> list:
		"""The users with a role of the setting who may decide this exit."""
		return [user for user in approvers.holders(approval_of(self)) if not why_not(self, user)]

	def approve(self, comment=None):
		"""Pending Approval -> Approved."""
		self.require_status("Pending Approval")
		self.check_may_decide()
		self.fill_clearance()
		self.transition("Approved", comment)
		self.notify(
			[self.employee_details().user_id, manager_user(self.employee), *hr_managers()],
			_("{0} of {1} is approved. Last working day: {2}.").format(
				_(self.request_type), self.employee_name, short_date(self.intended_last_working_date)
			),
		)
		if getdate(self.intended_last_working_date) < getdate(today()):
			self.settle()

	def reject(self, comment=None):
		self.require_status("Pending Approval")
		self.check_may_decide()
		if not strip_html(comment or "").strip():
			frappe.throw(_("A comment is required to reject an exit request."))
		self.transition("Rejected", comment)
		if raised_by_leaver(self):
			self.notify(
				[self.employee_details().user_id],
				_("Your {0} request was rejected: {1}").format(_(self.request_type), self.decision_comment),
			)
		else:
			self.notify(
				[self.sent_by],
				_("{0} of {1} was rejected: {2}").format(
					_(self.request_type), self.employee_name, self.decision_comment
				),
			)

	def withdraw(self, comment=None):
		"""The leaver may withdraw before a decision. HR may call off an approved
		exit, which undoes the relieving date, the clearance tasks and a draft
		Full and Final."""
		self.require_status(*OPEN_STATUSES)
		leaver = self.employee_details().user_id
		own = leaver == frappe.session.user
		if own and (self.status == "Approved" or self.request_type != "Resignation"):
			frappe.throw(_("This is your own exit: somebody else calls it off."), frappe.PermissionError)
		unseen = kept_from_leaver(self)
		if self.status == "Approved":
			if not self.is_for_hr():
				frappe.throw(_("Only HR can call off an approved exit."), frappe.PermissionError)
			if not strip_html(comment or "").strip():
				frappe.throw(_("A comment is required to call off an approved exit."))
			self.undo_approval()
		elif not (own or self.is_for_hr()):
			frappe.throw(_("You cannot withdraw this exit request."), frappe.PermissionError)
		self.transition("Withdrawn", comment)
		self.notify(
			{leaver, self.approver, *hr_managers()} - ({leaver} if unseen else set()),
			_("The {0} request of {1} was withdrawn.").format(_(self.request_type), self.employee_name),
		)

	def require_status(self, *allowed):
		if self.status not in allowed:
			frappe.throw(_("This exit request is {0}; the action is not available.").format(_(self.status)))

	def check_may_decide(self):
		reason = why_not(self)
		if reason:
			frappe.throw(reason, frappe.PermissionError)

	def is_for_hr(self) -> bool:
		"""Whether this user is the HR of the leaver's company."""
		return is_hr_user() and in_companies_of_user(self.company)

	def may_decide(self) -> bool:
		"""onload: the Approve and Reject buttons on the form."""
		return self.status == "Pending Approval" and not why_not(self)

	def transition(self, status, comment=None):
		self.flags.status_transition = True
		self.status = status
		if status in ("Approved", "Rejected", "Withdrawn"):
			self.decided_by = frappe.session.user
			self.decided_on = today()
			self.decision_comment = strip_html(comment or "").strip() or None
		self.save(ignore_permissions=True)
		self.flags.status_transition = self.flags.ignore_permissions = False

	# ------------------------------------------------------------------ approval effects
	def on_update(self):
		if self.status == "Approved":
			self.sync_employee_dates()
		self.route_clearance_todos()

	def sync_employee_dates(self):
		"""The relieving date on the Employee follows the request, so the last
		salary slip is prorated without anyone touching the Employee form."""
		emp = self.employee_details()
		if emp.status == "Left":
			return
		values = {"relieving_date": self.intended_last_working_date}
		if self.request_type == "Resignation":
			values["resignation_letter_date"] = self.submission_date
		frappe.db.set_value("Employee", self.employee, values)

	def undo_approval(self):
		emp = self.employee_details()
		if emp.status == "Left":
			frappe.throw(
				_(
					"{0} is already marked Left. Make the employee Active again before calling off the exit."
				).format(self.employee_name)
			)
		fnf = self.full_and_final()
		if fnf and fnf.docstatus == 1:
			frappe.throw(
				_("Cancel {0} before calling off the exit.").format(
					frappe.get_desk_link("Full and Final Statement", fnf.name)
				)
			)
		if fnf:
			# The draft settlement goes, with the draft Gratuity / Leave Encashment it created.
			drafts = frappe.get_all(
				"Full and Final Outstanding Statement",
				filters={
					"parent": fnf.name,
					"reference_document_type": ("in", ("Gratuity", "Leave Encashment")),
					"reference_document": ("is", "set"),
				},
				fields=["reference_document_type as doctype", "reference_document as name"],
			)
			self.db_set("linked_full_and_final", None)
			frappe.delete_doc("Full and Final Statement", fnf.name, ignore_permissions=True)
			for d in drafts:
				if frappe.db.get_value(d.doctype, d.name, "docstatus") == 0:
					frappe.delete_doc(d.doctype, d.name, ignore_permissions=True)
		values = {}
		if emp.relieving_date and getdate(emp.relieving_date) == getdate(self.intended_last_working_date):
			values["relieving_date"] = None
		if emp.resignation_letter_date and getdate(emp.resignation_letter_date) == getdate(
			self.submission_date
		):
			values["resignation_letter_date"] = None
		if values:
			frappe.db.set_value("Employee", self.employee, values)
		self.exit_blocker = None

	def fill_clearance(self):
		"""Copy the default no-dues items of the best matching Employee Separation
		Template. A Reporting Manager row with no owner goes to the manager."""
		if self.get("no_dues_items"):
			return
		template = separation_template_for(self)
		if not template:
			return
		manager = manager_user(self.employee)
		for row in (
			frappe.get_doc("Employee Separation Template", template).get("default_no_dues_items") or []
		):
			owner = row.clearance_owner
			if (not owner and row.clearance_area == "Reporting Manager") or (
				owner and owner == self.employee_details().user_id
			):
				owner = manager  # nobody clears themselves
			self.append(
				"no_dues_items",
				{
					"clearance_area": row.clearance_area,
					"clearance_owner": owner,
					"description": row.description,
					"blocking": row.blocking,
					"status": "Pending",
				},
			)

	def route_clearance_todos(self):
		"""One open ToDo per pending clearance row with an owner, while the exit
		is approved. Cleared rows and closed requests close theirs."""
		live = self.status == "Approved"
		wanted = {}
		for row in self.get("no_dues_items") or []:
			if live and row.clearance_owner and row.status != "Cleared":
				wanted[(row.clearance_owner, f"[{row.clearance_area}]")] = row

		for todo in frappe.get_all(
			"ToDo",
			filters={"reference_type": "Exit Request", "reference_name": self.name, "status": "Open"},
			fields=["name", "allocated_to", "description"],
		):
			key = next(
				(k for k in wanted if k[0] == todo.allocated_to and k[1] in (todo.description or "")), None
			)
			if key:
				wanted.pop(key)
			else:
				frappe.db.set_value("ToDo", todo.name, "status", "Closed")

		for (owner, area), row in wanted.items():
			frappe.get_doc(
				{
					"doctype": "ToDo",
					"allocated_to": owner,
					"reference_type": "Exit Request",
					"reference_name": self.name,
					"priority": "Medium",
					"description": _("Clear {0} for {1} ({2}): {3}").format(
						area, self.employee_name or self.employee, self.company, row.description or "-"
					),
				}
			).insert(ignore_permissions=True)

	def pending_blocking_clearance(self):
		return [r for r in self.get("no_dues_items") or [] if r.blocking and r.status != "Cleared"]

	# ------------------------------------------------------------------ settlement
	def settle(self):
		"""Mark the employee Left, start the Full and Final and close the request.
		A step that cannot run is recorded in exit_blocker; the others still run."""
		blockers = []
		for label, step in (
			(_("Mark Left"), self.mark_left),
			(_("Full and Final"), self.start_full_and_final),
		):
			try:
				frappe.db.savepoint("exit_step")
				step()
			except Exception as e:
				frappe.db.rollback(save_point="exit_step")
				frappe.clear_messages()
				blockers.append(f"{label}: {strip_html(str(e)).strip() or type(e).__name__}")
		values = {"exit_blocker": "\n".join(blockers) or None}
		if blockers and values["exit_blocker"] != self.exit_blocker:
			self.notify(
				hr_managers(),
				_("The exit of {0} needs attention: {1}").format(self.employee_name, blockers[0]),
			)
		self.db_set(values)
		self.close_if_settled()

	def mark_left(self):
		emp = frappe.get_doc("Employee", self.employee)
		if emp.status == "Left":
			return
		self.reassign_reportees(emp)
		emp.status = "Left"
		emp.relieving_date = self.intended_last_working_date
		if emp.meta.has_field("reason_for_leaving") and not emp.reason_for_leaving:
			emp.reason_for_leaving = ": ".join(filter(None, [self.request_type, self.reason_category]))
		with approved_change():
			emp.save(ignore_permissions=True)

	def reassign_reportees(self, emp):
		"""ERPNext refuses to relieve a manager who still has active reportees."""
		reportees = frappe.get_all(
			"Employee", filters={"reports_to": emp.name, "status": "Active"}, pluck="name"
		)
		if not reportees:
			return
		new_manager = self.reassign_reportees_to or emp.reports_to
		if not new_manager or new_manager == emp.name:
			frappe.throw(
				_("{0} employees still report to {1}. Set 'Reassign Reportees To'.").format(
					len(reportees), emp.employee_name
				)
			)
		for name in reportees:
			reportee = frappe.get_doc("Employee", name)
			reportee.reports_to = new_manager
			# Only the reporting line moves: stale data elsewhere on a reportee's
			# record must not hold up someone else's exit.
			reportee.flags.ignore_validate = True
			reportee.flags.ignore_mandatory = True
			reportee.flags.ignore_links = True
			with approved_change():
				reportee.save(ignore_permissions=True)

	def start_full_and_final(self):
		if self.full_and_final():
			return
		name = frappe.db.get_value(
			"Full and Final Statement", {"employee": self.employee, "docstatus": ("!=", 2)}, "name"
		)
		if not name and frappe.db.exists(
			"Full and Final Statement", {"employee": self.employee, "docstatus": 2}
		):
			frappe.throw(_("The Full and Final Statement was cancelled. Amend it to settle again."))
		if not name:
			fnf = frappe.new_doc("Full and Final Statement")
			fnf.update(
				{
					"employee": self.employee,
					"company": self.company,
					"relieving_date": self.intended_last_working_date,
					"transaction_date": today(),
					"exit_request": self.name,
				}
			)
			fnf.insert(ignore_permissions=True)
			name = fnf.name
		self.db_set("linked_full_and_final", name)

	def full_and_final(self):
		if not self.linked_full_and_final:
			return None
		return frappe.db.get_value(
			"Full and Final Statement",
			{"name": self.linked_full_and_final, "docstatus": ("!=", 2)},
			["name", "docstatus", "status", "total_payable_amount", "total_receivable_amount"],
			as_dict=True,
		)

	def close_if_settled(self):
		fnf = self.full_and_final()
		if (
			self.status == "Approved"
			and fnf
			and fnf.docstatus == 1
			and frappe.db.get_value("Employee", self.employee, "status") == "Left"
		):
			self.db_set("status", "Completed")
			self.route_clearance_todos()

	# ------------------------------------------------------------------ progress
	def get_progress(self):
		"""The exit as five steps for the form strip and the employee app. Each is
		{key, label, state, detail}; state is done, current, pending or blocked."""
		approved = self.status in ("Approved", "Completed")
		called_off = self.status in ("Rejected", "Withdrawn")

		if approved:
			approval = (
				"done",
				_("{0} on {1}").format(full_name(self.decided_by), short_date(self.decided_on)),
			)
		elif called_off:
			approval = ("blocked", " - ".join(filter(None, [_(self.status), self.decision_comment])))
		elif self.status == "Pending Approval":
			waits_for = full_name(self.approver) or approvers.named(approval_of(self))
			approval = ("current", _("Waiting for {0}").format(waits_for))
		else:
			approval = ("current", _("Not submitted yet"))

		items = self.get("no_dues_items") or []
		cleared = sum(1 for r in items if r.status == "Cleared")
		if not items:
			clearance = ("done" if approved else "pending", _("No clearance items"))
		else:
			state = "done" if cleared == len(items) else ("current" if approved else "pending")
			clearance = (state, _("{0} of {1} cleared").format(cleared, len(items)))

		last_day = short_date(self.intended_last_working_date)
		left = frappe.db.get_value("Employee", self.employee, "status") == "Left"
		if approved and left:
			leaving = ("done", _("Left on {0}").format(last_day))
		elif approved and self.exit_blocker:
			leaving = ("blocked", self.exit_blocker)
		else:
			leaving = ("current" if approved else "pending", last_day)

		fnf = self.full_and_final() if approved else None
		if not fnf:
			settlement = ("pending", _("Starts after the last working day"))
		elif fnf.docstatus == 1:
			settlement = ("done", _("Submitted - {0}").format(_(fnf.status)))
		else:
			net = (fnf.total_payable_amount or 0) - (fnf.total_receivable_amount or 0)
			amount = frappe.format_value(abs(net), {"fieldtype": "Currency"})
			settlement = (
				"current",
				_("Draft - {0} payable to the employee").format(amount)
				if net >= 0
				else _("Draft - {0} recoverable from the employee").format(amount),
			)

		letters = frappe.db.count("Appointment Letter", {"full_and_final_statement": fnf.name}) if fnf else 0
		letter_step = (
			("done", _("{0} letters").format(letters))
			if letters
			else ("pending", _("After the Full and Final"))
		)

		steps = [
			("approval", _("Approval"), approval),
			("clearance", _("Clearance"), clearance),
			("last_day", _("Last Working Day"), leaving),
			("settlement", _("Full and Final"), settlement),
			("letters", _("Letters"), letter_step),
		]
		return {
			"name": self.name,
			"status": self.status,
			"full_and_final": fnf.name if fnf else None,
			"steps": [{"key": k, "label": label, "state": s[0], "detail": s[1]} for k, label, s in steps],
		}

	def notify(self, users, message):
		for user in {u for u in users if u} - {frappe.session.user}:
			try:
				frappe.get_doc(
					{
						"doctype": "PWA Notification",
						"from_user": frappe.session.user,
						"to_user": user,
						"message": message,
						"reference_document_type": "Exit Request",
						"reference_document_name": self.name,
					}
				).insert(ignore_permissions=True)
			except Exception:
				# The request is the source of truth; a failed notification must not undo it.
				frappe.clear_messages()
				frappe.log_error(f"Exit Request notification failed: {self.name}")


# ---------------------------------------------------------------------- helpers
def short_date(date):
	"""16 Dec 2026: read the same way whatever the site's date format."""
	return formatdate(date, "d MMM yyyy") if date else ""


def is_hr_user(user=None):
	return bool(set(HR_ROLES) & set(frappe.get_roles(user)))


def in_companies_of_user(company, user=None) -> bool:
	"""HR may be limited to some companies by User Permissions."""
	from indian_hrms_compliance.api import _hr_company_scope

	scope = _hr_company_scope(user or frappe.session.user)
	return scope is None or company in scope


# ---------------------------------------------------------------------- who decides, who sees
# `exit` is the document, or a row with DECISION_FIELDS: the app's inbox lists many at once
DECISION_FIELDS = ("name", "employee", "company", "request_type", "status", "owner", "sent_by")


def raised_by_leaver(exit) -> bool:
	"""The employee resigned in their own login. Anything else was raised by HR."""
	return (
		exit.request_type == "Resignation"
		and exit.owner == frappe.db.get_value("Employee", exit.employee, "user_id")
	)


def approval_of(exit) -> str:
	"""The setting that names who approves it."""
	return approvers.EXIT if raised_by_leaver(exit) else approvers.HR_EXIT


def why_not(exit, user=None) -> str | None:
	"""Why this user may not decide the exit; None when they may."""
	user = user or frappe.session.user
	if user == frappe.db.get_value("Employee", exit.employee, "user_id"):
		return _("You cannot decide your own exit request.")
	if user in (exit.owner, exit.sent_by):
		return _("You raised this exit, so somebody else approves it.")
	resignation = exit.request_type == "Resignation"
	if resignation and user == manager_user(exit.employee):
		return None
	approval = approval_of(exit)
	if not approvers.holds(approval, user):
		who = approvers.named(approval)
		if resignation:
			return _("Only the reporting manager, or somebody with the role {0}, can decide this.").format(who)
		return _("Only somebody with the role {0} can decide this.").format(who)
	if not in_companies_of_user(exit.company, user):
		return _("You do not look after {0}.").format(exit.company)
	return None


def kept_from_leaver(exit) -> bool:
	"""An exit HR raised is not the person's to read before it is approved, nor when it is not."""
	return exit.request_type != "Resignation" and exit.status not in DECIDED_STATUSES


def query_conditions(user=None, doctype=None) -> str:
	"""permission_query_conditions: somebody in HR does not find in the list what is kept from
	them as the leaver. Outside HR people read only the requests they raised."""
	user = user or frappe.session.user
	own = ", ".join(frappe.db.escape(name) for name in sorted(employee_access.own(user)))
	if user == "Administrator" or not own:
		return ""
	decided = ", ".join(frappe.db.escape(status) for status in DECIDED_STATUSES)
	return (
		f"(`tabExit Request`.employee not in ({own}) or `tabExit Request`.request_type = 'Resignation'"
		f" or `tabExit Request`.status in ({decided}))"
	)


def has_permission(doc, ptype=None, user=None, debug=False) -> bool:
	user = user or frappe.session.user
	return user == "Administrator" or not (
		doc.employee and kept_from_leaver(doc) and doc.employee in employee_access.own(user)
	)


def hr_managers():
	from indian_hrms_compliance.hr.utils import get_users_with_roles

	return get_users_with_roles("HR Manager")


def manager_user(employee):
	"""The enabled login of the employee's reporting manager, if any."""
	reports_to = frappe.db.get_value("Employee", employee, "reports_to")
	user = frappe.db.get_value("Employee", reports_to, "user_id") if reports_to else None
	return user if user and frappe.db.get_value("User", user, "enabled") else None


def full_name(user):
	return (frappe.db.get_value("User", user, "full_name", cache=True) or user) if user else ""


def separation_template_for(doc):
	"""The Employee Separation Template whose company / department / designation
	all match the leaver, the most specific first."""
	if not frappe.get_meta("Employee Separation Template").has_field("default_no_dues_items"):
		return None
	best, best_score = None, -1
	for t in frappe.get_all(
		"Employee Separation Template",
		fields=["name", "company", "department", "designation"],
		order_by="creation asc",
	):
		keys = [k for k in ("company", "department", "designation") if t.get(k)]
		if all(t.get(k) == doc.get(k) for k in keys) and len(keys) > best_score:
			best, best_score = t.name, len(keys)
	return best


def open_exit_request(employee):
	return frappe.db.get_value(
		"Exit Request", {"employee": employee, "status": ("in", OPEN_STATUSES)}, "name"
	)


# ---------------------------------------------------------------------- desk + app actions
@frappe.whitelist()
def request_approval(name: str):
	doc = frappe.get_doc("Exit Request", name)
	if not (doc.is_for_hr() or doc.is_own()):
		frappe.throw(_("You cannot submit this exit request."), frappe.PermissionError)
	doc.request_approval()
	return doc.status


@frappe.whitelist()
def approve(name: str, comment: str | None = None):
	doc = frappe.get_doc("Exit Request", name)
	doc.approve(comment)
	return doc.status


@frappe.whitelist()
def reject(name: str, comment: str | None = None):
	doc = frappe.get_doc("Exit Request", name)
	doc.reject(comment)
	return doc.status


@frappe.whitelist()
def withdraw(name: str, comment: str | None = None):
	doc = frappe.get_doc("Exit Request", name)
	doc.withdraw(comment)
	return doc.status


@frappe.whitelist()
def settle(name: str):
	"""HR: retry the automatic steps now, after fixing what blocked them."""
	frappe.only_for(HR_ROLES)
	doc = frappe.get_doc("Exit Request", name)
	if not doc.is_for_hr():
		frappe.throw(_("You do not look after {0}.").format(doc.company), frappe.PermissionError)
	doc.require_status("Approved")
	if getdate(doc.intended_last_working_date) >= getdate(today()):
		frappe.throw(_("The last working day has not passed yet."))
	doc.settle()
	return doc.get_progress()


@frappe.whitelist()
def get_exit_progress(name: str):
	doc = frappe.get_doc("Exit Request", name)
	own = doc.is_own()
	hr_side = not own and (
		doc.is_for_hr()
		or not why_not(doc)
		or (approvers.holds(approval_of(doc)) and in_companies_of_user(doc.company))
	)
	# the leaver and their manager, once it is theirs to know
	theirs = own or frappe.session.user == manager_user(doc.employee)
	if not (hr_side or (theirs and not kept_from_leaver(doc))):
		frappe.throw(_("Not permitted."), frappe.PermissionError)
	return doc.get_progress()


@frappe.whitelist()
def set_clearance(name: str, row: str, status: str, remarks: str | None = None):
	"""A clearance owner (or HR) clears or holds their own no-dues row."""
	doc = frappe.get_doc("Exit Request", name)
	item = next((r for r in doc.get("no_dues_items") or [] if r.name == row), None)
	if not item:
		frappe.throw(_("Clearance row not found."))
	if doc.is_own():
		frappe.throw(_("This is your own exit: somebody else clears it."), frappe.PermissionError)
	if not (doc.is_for_hr() or item.clearance_owner == frappe.session.user):
		frappe.throw(_("This clearance is not assigned to you."), frappe.PermissionError)
	if status not in ("Pending", "Cleared", "Held"):
		frappe.throw(_("Unknown clearance status: {0}").format(status))
	doc.require_status("Approved")
	item.status = status
	if remarks is not None:
		item.remarks = strip_html(remarks).strip() or None
	doc.save(ignore_permissions=True)
	return item.status


def sync_settlement(fnf, method=None):
	"""Full and Final Statement events keep its Exit Request in step."""
	name = fnf.get("exit_request")
	if not name or not frappe.db.exists("Exit Request", name):
		return
	doc = frappe.get_doc("Exit Request", name)
	if method == "before_submit":
		pending = doc.pending_blocking_clearance()
		if pending:
			frappe.throw(
				_("Clearance is still pending for {0}: {1}. Clear it on {2} first.").format(
					doc.employee_name,
					", ".join(sorted({_(r.clearance_area) for r in pending})),
					frappe.get_desk_link("Exit Request", doc.name),
				),
				title=_("Clearance Pending"),
			)
	elif method in ("after_insert", "on_submit"):
		if doc.linked_full_and_final != fnf.name:
			doc.db_set("linked_full_and_final", fnf.name)
		doc.close_if_settled()
	elif method == "on_cancel" and doc.status == "Completed":
		doc.db_set("status", "Approved")
	elif method == "on_trash" and doc.linked_full_and_final == fnf.name:
		# Runs before Frappe's link check, so a draft settlement can be deleted.
		doc.db_set("linked_full_and_final", None)


def process_exits():
	"""Daily: settle every approved exit whose last working day has passed."""
	for name in frappe.get_all(
		"Exit Request",
		filters={"status": "Approved", "intended_last_working_date": ("<", today())},
		pluck="name",
	):
		try:
			frappe.get_doc("Exit Request", name).settle()
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(f"Exit Request settlement failed: {name}")
