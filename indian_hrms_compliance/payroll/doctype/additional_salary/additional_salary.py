# Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _, bold
from frappe.model.document import Document
from frappe.utils import (
	add_months,
	cint,
	comma_and,
	date_diff,
	flt,
	formatdate,
	get_first_day,
	get_last_day,
	get_link_to_form,
	getdate,
	now_datetime,
)

from indian_hrms_compliance.hr import pay_approval
from indian_hrms_compliance.hr.request_approvers import forbid_own_decision
from indian_hrms_compliance.hr.utils import validate_active_employee
from indian_hrms_compliance.payroll.doctype.salary_withholding.salary_withholding import (
	get_payroll_frequency,
)


def month_label(day) -> str:
	return getdate(day).strftime("%B %Y")


class AdditionalSalary(Document):
	def onload(self):
		self.set_onload("may_decide", pay_approval.may_decide(self))

	def before_validate(self):
		if self.payroll_date and self.is_recurring:
			self.payroll_date = None

	def on_submit(self):
		# NOTE: an advance-recovery deduction does NOT touch the Employee Advance
		# here — recovery is only real once the SALARY SLIP that carries it is
		# submitted. The Salary Slip's on_submit/on_cancel updates the advance
		# (see Salary Slip._update_recovered_advances).
		self.update_employee_referral()

	def before_cancel(self):
		forbid_own_decision(self)

	def on_cancel(self):
		self.update_employee_referral(cancel=True)
		self.take_off_draft_salary_slips()

	def take_off_draft_salary_slips(self):
		"""A draft Salary Slip made before this was cancelled still carries its row. A
		slip takes off what a cancelled Additional Salary put there whenever it is saved,
		before anything else (``SalarySlip.drop_rows_of_cancelled_additional_salaries``).
		The drafts are saved here, so they are right at once and not when someone next
		opens one, and their timeline says what went."""
		slips = frappe.get_all(
			"Salary Detail",
			filters={"additional_salary": self.name, "parenttype": "Salary Slip", "docstatus": 0},
			pluck="parent",
		)
		for slip_name in sorted(set(slips)):
			slip = frappe.get_doc("Salary Slip", slip_name)
			if slip.docstatus != 0:
				continue
			slip.flags.ignore_permissions = True
			seen = len(frappe.local.message_log)
			frappe.db.savepoint("additional_salary_off_slip")
			try:
				slip.save()
			except frappe.TimestampMismatchError:
				# Someone is saving or submitting that slip this moment. Nothing is cancelled:
				# done again, the slip is a draft to put right or a submitted one that
				# keeps this from being cancelled.
				raise
			except Exception as e:
				# The slip cannot be worked out for a reason of its own: something to put
				# right on it, or a fault in the working out. It is left as it is, and
				# this is cancelled all the same: the row goes the next time the slip is
				# saved, with whatever else is put right then.
				frappe.db.rollback(save_point="additional_salary_off_slip")
				del frappe.local.message_log[seen:]
				frappe.log_error(
					title=f"Salary Slip {slip_name} not worked out again after {self.name} was cancelled",
					message=frappe.get_traceback(),
				)
				frappe.msgprint(
					_(
						"Salary Slip {0} could not be worked out again ({1}). It still shows what this "
						"Additional Salary gave: that goes when the slip is saved."
					).format(get_link_to_form("Salary Slip", slip_name), frappe.utils.strip_html(str(e)))
				)

	def before_submit(self):
		# Approval gate: a manually-created grant only submits (→ feeds payroll)
		# once Approved. What another document makes by itself (an advance's recovery,
		# an arrear, a gratuity) is controlled by that document and born Approved.
		if self.get("approval_status") != "Approved":
			frappe.throw(
				_("This {0} must be Approved before it can take effect.").format(
					self.get("grant_type") or _("grant")
				),
				title=_("Approval Required"),
			)

	def _is_approval_exempt(self) -> bool:
		"""What another document makes with an amount it worked out, or a controlled
		backfill: that document is the control. A reference on a form proves nothing
		(the amount beside it is typed), so the code that makes it says so."""
		return bool(self.flags.made_by_source or frappe.flags.get("ignore_additional_salary_approval"))

	def guard_approval(self):
		"""An exempt grant is born Approved. Any other starts as a Draft, however it was made (a
		copy of an approved one, an amendment, the API), and is approved by somebody else
		(hr/pay_approval.py)."""
		if self._is_approval_exempt():
			self.approval_status = "Approved"
			return
		if self.is_new() and not pay_approval.set_elsewhere(self):
			self.update(
				{
					"approval_status": "Draft",
					"approver": None,
					"sent_by": None,
					"approved_by": None,
					"approved_on": None,
					"rejection_reason": None,
				}
			)
		pay_approval.guard_saved(self)
		if not self.get("approval_status"):
			self.approval_status = "Draft"

	def validate(self):
		validate_active_employee(self.employee)
		self.guard_approval()
		self.validate_grant_mode()
		self.validate_dates()

		# A days-only grant (Grace Days, no component) adds paid days to the slip
		# rather than a component amount, so the component-based validations below
		# don't apply — the period (payroll_date / from-to) is the only thing that
		# matters, and it's already checked by validate_dates.
		if self.is_grace_days_only():
			return

		self.validate_salary_structure()
		self.validate_recurring_additional_salary_overlap()
		self.validate_employee_referral()
		self.validate_duplicate_additional_salary()
		self.validate_tax_component_overwrite()
		self.validate_accrual_component()
		self.validate_arrear_month()

		if flt(self.amount) < 0:
			frappe.throw(_("Amount should not be less than zero"))

	def validate_arrear_month(self):
		"""Arrears for a month are payable only in the following month's payroll
		(Payroll Settings > Arrear Payout Validity): October arrears not paid in
		November cannot be paid in December. Arrears the Arrear document computes
		over several months keep their own dates."""
		if not self.meta.has_field("arrear_for_month") or self.ref_doctype in ("Arrear", "Payroll Correction"):
			return
		if self.salary_component:
			self.is_arrear_payout = cint(
				frappe.get_cached_value("Salary Component", self.salary_component, "is_arrear_payout")
			)
		if not (self.is_arrear_payout or self.arrear_for_month):
			return
		if not self.arrear_for_month:
			frappe.throw(_("Set Arrear For Month: the month these arrears belong to."), title=_("Arrears"))
		if self.is_recurring:
			frappe.throw(_("Arrears are paid once, so they cannot be recurring."), title=_("Arrears"))

		arrear_month = get_first_day(self.arrear_for_month)
		payroll_month = get_first_day(self.payroll_date)
		if payroll_month <= arrear_month:
			frappe.throw(
				_("Arrears for {0} are paid in a later month's payroll. Set the Payroll Date after {0}.").format(
					month_label(arrear_month)
				),
				title=_("Arrears"),
			)

		if self.is_new():
			frappe.msgprint(
				_(
					"No PF or ESI is worked out on an arrear entered by hand. For unpaid days paid back use Payroll Correction, and for a revised salary use Arrear: both carry the PF and ESI due on the amount."
				),
				title=_("Arrears"),
				indicator="orange",
			)

		validity = frappe.db.get_single_value("Payroll Settings", "arrear_payout_validity") or "Next Month Only"
		if validity != "Next Month Only":
			return
		due_month = add_months(arrear_month, 1)
		if payroll_month != due_month:
			frappe.throw(
				_(
					"Arrears for {0} can be paid only in the {1} payroll; after that they lapse. Set the Payroll Date in {1}."
				).format(month_label(arrear_month), month_label(due_month)),
				title=_("Arrears Lapsed"),
			)
		if self.docstatus == 0 or self.is_new():
			slip = frappe.db.get_value(
				"Salary Slip",
				{
					"employee": self.employee,
					"docstatus": 1,
					"start_date": ("<=", self.payroll_date),
					"end_date": (">=", self.payroll_date),
				},
				"name",
			)
			if slip:
				frappe.throw(
					_(
						"The {0} salary slip {1} is already submitted, so arrears for {2} can no longer be paid; they have lapsed."
					).format(month_label(due_month), slip, month_label(arrear_month)),
					title=_("Arrears Lapsed"),
				)

	def validate_accrual_component(self):
		# A manual payout of an accrual component (e.g. the year-end bonus) settles
		# its accrued balance; the slip records it as a payout in the benefit ledger.
		if self.ref_doctype or not frappe.get_cached_value(
			"Salary Component", self.salary_component, "accrual_component"
		):
			return
		frappe.msgprint(
			_(
				"{0} is an accrual component: this amount will be recorded as a payout in the Employee Benefit Ledger"
			).format(frappe.bold(self.salary_component)),
			title=_("Accrual Payout"),
			indicator="orange",
		)

	def is_grace_days_only(self) -> bool:
		"""A days-only grant: Grace Days with no Salary Component. Adds paid days
		(scaling every payment-days component) instead of a component amount."""
		return flt(self.get("grace_days")) > 0 and not self.salary_component

	def validate_grant_mode(self):
		"""Each Additional Salary is EITHER a Salary Component with an Amount, OR a
		Grace Days (full-day) grant — never both, never neither."""
		has_component = bool(self.salary_component) and flt(self.amount)
		has_grace = flt(self.get("grace_days")) > 0
		if not has_component and not has_grace:
			frappe.throw(
				_("Enter either a Salary Component with an Amount, or a number of Grace Days.")
			)
		if self.salary_component and has_grace:
			frappe.throw(
				_(
					"An Additional Salary grants either a component amount or Grace Days, not both — use a separate record for each."
				)
			)

	def validate_salary_structure(self):
		salary_structure = frappe.db.get_value(
			"Salary Structure Assignment",
			{
				"employee": self.employee,
				"docstatus": 1,
				"from_date": ["<=", self.payroll_date or self.from_date],
			},
			"salary_structure",
			order_by="from_date desc",
		)

		if not salary_structure:
			frappe.throw(
				_("There is no Salary Structure assigned to {0}. First assign a Salary Structure.").format(
					self.employee
				)
			)

		if self.overwrite_salary_structure_amount:
			is_structure_component = frappe.db.get_value(
				"Salary Detail",
				{
					"parenttype": "Salary Structure",
					"parent": salary_structure,
					"salary_component": self.salary_component,
				},
			)
			# A variable tax component (e.g. TDS) is auto-added to the slip and its
			# slab-computed amount can be overwritten with a fixed figure WITHOUT the
			# component being a structure row — the slip applies it via
			# Salary Slip.handle_additional_salary_tax_component (which uses the fixed
			# amount and skips the slab calc). So keep Overwrite enabled for a tax
			# component even when it isn't in the structure; only NON-tax components
			# must belong to the structure to be overwritten.
			is_variable_tax_component = frappe.db.get_value(
				"Salary Component", self.salary_component, "variable_based_on_taxable_salary"
			)

			if not is_structure_component and not is_variable_tax_component:
				self.overwrite_salary_structure_amount = 0
				frappe.msgprint(
					_(
						"Overwrite Salary Structure Amount is disabled as the Salary Component: {0} not part of the Salary Structure: {1}"
					).format(self.salary_component, salary_structure)
				)

	def validate_recurring_additional_salary_overlap(self):
		if self.is_recurring:
			AdditionalSalary = frappe.qb.DocType("Additional Salary")

			additional_salaries = (
				frappe.qb.from_(AdditionalSalary)
				.select(AdditionalSalary.name)
				.where(
					(AdditionalSalary.employee == self.employee)
					& (AdditionalSalary.name != self.name)
					& (AdditionalSalary.docstatus == 1)
					& (AdditionalSalary.is_recurring == 1)
					& (AdditionalSalary.salary_component == self.salary_component)
					& (AdditionalSalary.to_date >= self.from_date)
					& (AdditionalSalary.from_date <= self.to_date)
					& (AdditionalSalary.disabled == 0)
				)
			).run(pluck=True)

			if additional_salaries and len(additional_salaries):
				frappe.throw(
					_(
						"Additional Salary: {0} already exist for Salary Component: {1} for period {2} and {3}"
					).format(
						bold(comma_and(additional_salaries)),
						bold(self.salary_component),
						bold(formatdate(self.from_date)),
						bold(formatdate(self.to_date)),
					)
				)

	def validate_dates(self):
		date_of_joining, relieving_date = frappe.db.get_value(
			"Employee", self.employee, ["date_of_joining", "relieving_date"]
		)

		self.validate_from_to_dates("from_date", "to_date")

		if self.is_recurring and not (self.from_date and self.to_date):
			frappe.throw(_("From and to dates are mandatory for recurring type additional salaries."))
		elif (not self.is_recurring) and (not self.payroll_date):
			frappe.throw(_("Payroll date is mandatory for non-recurring type additional salaries."))

		if date_of_joining:
			if self.payroll_date and getdate(self.payroll_date) < getdate(date_of_joining):
				frappe.throw(_("Payroll date can not be less than employee's joining date."))
			elif self.from_date and getdate(self.from_date) < getdate(date_of_joining):
				frappe.throw(_("From date can not be less than employee's joining date."))

		if relieving_date:
			if self.to_date and getdate(self.to_date) > getdate(relieving_date):
				frappe.throw(_("To date can not be greater than employee's relieving date."))
			if self.payroll_date and getdate(self.payroll_date) > getdate(relieving_date):
				frappe.throw(_("Payroll date can not be greater than employee's relieving date."))

	def validate_employee_referral(self):
		if self.ref_doctype == "Employee Referral":
			referral_details = frappe.db.get_value(
				"Employee Referral",
				self.ref_docname,
				["is_applicable_for_referral_bonus", "status"],
				as_dict=1,
			)

			if not referral_details.is_applicable_for_referral_bonus:
				frappe.throw(
					_("Employee Referral {0} is not applicable for referral bonus.").format(self.ref_docname)
				)

			if self.type == "Deduction":
				frappe.throw(_("Earning Salary Component is required for Employee Referral Bonus."))

			if referral_details.status != "Accepted":
				frappe.throw(
					_(
						"Additional Salary for referral bonus can only be created against Employee Referral with status {0}"
					).format(frappe.bold(_("Accepted")))
				)

	def validate_duplicate_additional_salary(self):
		if not self.overwrite_salary_structure_amount:
			return

		# Two of them on one salary slip stop the whole payroll run, so they are refused
		# here: with monthly pay, any two that fall in the same month.
		first, last = (
			(self.from_date, self.to_date) if self.is_recurring else (self.payroll_date, self.payroll_date)
		)
		if get_payroll_frequency(self.employee, first) == "Monthly":
			first, last = get_first_day(first), get_last_day(last)

		AdditionalSalary = frappe.qb.DocType("Additional Salary")
		existing_additional_salary = (
			(
				frappe.qb.from_(AdditionalSalary)
				.select(AdditionalSalary.name)
				.where(
					(AdditionalSalary.name != self.name)
					& (AdditionalSalary.salary_component == self.salary_component)
					& (AdditionalSalary.employee == self.employee)
					& (AdditionalSalary.overwrite_salary_structure_amount == 1)
					& (AdditionalSalary.docstatus == 1)
					& (AdditionalSalary.disabled == 0)
					& (
						((AdditionalSalary.is_recurring == 0) & AdditionalSalary.payroll_date[first:last])
						| (
							(AdditionalSalary.is_recurring == 1)
							& (AdditionalSalary.from_date <= last)
							& (AdditionalSalary.to_date >= first)
						)
					)
				)
			)
			.limit(1)
			.run(pluck=True)
		)

		if existing_additional_salary:
			msg = _(
				"Additional Salary for this salary component with {0} enabled already exists for this date"
			).format(frappe.bold(_("Overwrite Salary Structure Amount")))
			msg += "<br><br>"
			msg += _("Reference: {0}").format(
				get_link_to_form("Additional Salary", existing_additional_salary[0])
			)
			frappe.throw(msg, title=_("Duplicate Overwritten Salary"))

	def validate_tax_component_overwrite(self):
		if not frappe.db.get_value(
			"Salary Component", self.salary_component, "variable_based_on_taxable_salary"
		):
			return

		if self.overwrite_salary_structure_amount:
			frappe.msgprint(
				_(
					"This will overwrite the tax component {0} in the salary slip and tax won't be calculated based on the Income Tax Slabs"
				).format(frappe.bold(self.salary_component)),
				title=_("Warning"),
				indicator="orange",
			)
		else:
			msg = _("{0} has {1} enabled").format(
				get_link_to_form("Salary Component", self.salary_component),
				frappe.bold(_("Variable Based On Taxable Salary")),
			)
			msg += "<br><br>" + _(
				"To overwrite the salary component amount for a tax component, please enable {0}"
			).format(frappe.bold(_("Overwrite Salary Structure Amount")))
			frappe.throw(msg, title=_("Invalid Additional Salary"))

	def update_employee_referral(self, cancel=False):
		if self.ref_doctype == "Employee Referral":
			status = "Unpaid" if cancel else "Paid"
			frappe.db.set_value("Employee Referral", self.ref_docname, "referral_payment_status", status)

	def get_amount(self, sal_start_date, sal_end_date):
		start_date = getdate(sal_start_date)
		end_date = getdate(sal_end_date)
		total_days = date_diff(getdate(self.to_date), getdate(self.from_date)) + 1
		amount_per_day = self.amount / total_days
		if getdate(sal_start_date) <= getdate(self.from_date):
			start_date = getdate(self.from_date)
		if getdate(sal_end_date) > getdate(self.to_date):
			end_date = getdate(self.to_date)
		no_of_days = date_diff(getdate(end_date), getdate(start_date)) + 1
		return amount_per_day * no_of_days

	def before_update_after_submit(self):
		if self.has_value_changed("disabled"):
			forbid_own_decision(self)
		if not self.disabled:
			self.validate_recurring_additional_salary_overlap()


@frappe.whitelist()
def submit_for_approval(name):
	"""Send a draft grant for approval: to the roles of HR Settings > Approvals, or to the
	reporting manager when the grant is for somebody who holds such a role."""
	doc = frappe.get_doc("Additional Salary", name)
	doc.check_permission("write")
	return send_for_approval(doc)


def send_for_approval(doc) -> dict:
	if doc.docstatus != 0 or doc.approval_status not in ("Draft", "Rejected"):
		frappe.throw(_("Only a draft grant can be sent for approval."))
	pay_approval.send(doc)
	doc.rejection_reason = None
	doc.flags.approval_action = True
	doc.save()
	_notify_grant_approver(doc)
	return {"approval_status": doc.approval_status, "approver": doc.approver}


def _notify_grant_approver(doc):
	"""Tell the named approver (SoD manager) a grant awaits them, or nudge the HR
	pool's inbox to refresh. Best-effort — never blocks the request."""
	try:
		if doc.approver and doc.approver != frappe.session.user:
			from frappe import bold

			frappe.get_doc(
				{
					"doctype": "PWA Notification",
					"from_user": frappe.session.user,
					"to_user": doc.approver,
					"message": _("{0} — a {1} awaits your approval: {2}").format(
						bold(doc.employee_name or doc.employee), doc.grant_type or _("grant"), doc.name
					),
					"reference_document_type": "Additional Salary",
					"reference_document_name": doc.name,
				}
			).insert(ignore_permissions=True)
		elif not doc.approver:
			from indian_hrms_compliance.api import _broadcast_hr_inbox_refresh

			_broadcast_hr_inbox_refresh()
	except Exception:
		frappe.log_error(
			title="Additional Salary approval notification failed", message=frappe.get_traceback()
		)


@frappe.whitelist()
def approve_additional_salary(name, comment=None):
	"""Approve a pending grant — stamps the decider and submits it, so it feeds
	payroll for its period."""
	doc = frappe.get_doc("Additional Salary", name)
	pay_approval.check(doc)
	doc.approval_status = "Approved"
	doc.approved_by = frappe.session.user
	doc.approved_on = now_datetime()
	doc.flags.approval_action = True
	doc.flags.ignore_permissions = True  # the approver may be a manager without an HR role
	doc.submit()
	return {"approval_status": doc.approval_status}


@frappe.whitelist()
def reject_additional_salary(name, reason=None):
	"""Reject a pending grant with a reason — it stays a draft and never feeds
	payroll."""
	doc = frappe.get_doc("Additional Salary", name)
	pay_approval.check(doc)
	doc.approval_status = "Rejected"
	doc.approved_by = frappe.session.user
	doc.approved_on = now_datetime()
	doc.rejection_reason = reason
	doc.flags.approval_action = True
	doc.flags.ignore_permissions = True
	doc.save()
	return {"approval_status": doc.approval_status}


def get_additional_salaries(employee, start_date, end_date, component_type):
	from frappe.query_builder import Criterion

	comp_type = "Earning" if component_type == "earnings" else "Deduction"
	# a recurring row cannot run past the relieving date: for a leaver, the last day of the
	# pay is that day and not the end of the month
	relieving_date = frappe.get_cached_value("Employee", employee, "relieving_date")
	last_day = getdate(end_date)
	if relieving_date and getdate(start_date) <= getdate(relieving_date) < last_day:
		last_day = getdate(relieving_date)

	additional_sal = frappe.qb.DocType("Additional Salary")
	component_field = additional_sal.salary_component.as_("component")
	overwrite_field = additional_sal.overwrite_salary_structure_amount.as_("overwrite")

	additional_salary_list = (
		frappe.qb.from_(additional_sal)
		.select(
			additional_sal.name,
			component_field,
			additional_sal.type,
			additional_sal.amount,
			additional_sal.is_recurring,
			overwrite_field,
			additional_sal.deduct_full_tax_on_selected_payroll_date,
			additional_sal.ref_doctype,
			additional_sal.ref_docname,
		)
		.where(
			(additional_sal.employee == employee)
			& (additional_sal.docstatus == 1)
			& (additional_sal.approval_status == "Approved")
			& (additional_sal.type == comp_type)
			& (additional_sal.disabled == 0)
		)
		.where(
			Criterion.any(
				[
					Criterion.all(
						[  # is recurring and additional salary dates fall within the payroll period
							additional_sal.is_recurring == 1,
							additional_sal.from_date <= last_day,
							additional_sal.to_date >= last_day,
						]
					),
					Criterion.all(
						[  # is not recurring and additional salary's payroll date falls within the payroll period
							additional_sal.is_recurring == 0,
							additional_sal.payroll_date[start_date:end_date],
						]
					),
				]
			)
		)
		.run(as_dict=True)
	)

	additional_salaries = []
	components_to_overwrite = []

	for d in additional_salary_list:
		if d.overwrite:
			if d.component in components_to_overwrite:
				frappe.throw(
					_(
						"Multiple Additional Salaries with overwrite property exist for Salary Component {0} between {1} and {2}."
					).format(frappe.bold(d.component), start_date, end_date),
					title=_("Error"),
				)

			components_to_overwrite.append(d.component)

		additional_salaries.append(d)

	return additional_salaries
