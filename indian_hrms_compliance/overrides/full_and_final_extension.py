# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What a Full and Final Statement works out by itself.

On every save of a draft: the notice line, gratuity, leave encashment, the advances
and loans the employee still holds and the expense claims still owed, tax on the
taxable lines, and a note of whatever HR has to look at before paying. Kept out of the
core FullandFinalStatement class so upstream diffs stay clean.

Wired in hooks.py under doc_events["Full and Final Statement"].
"""

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, formatdate, get_first_day, getdate, strip_html

from indian_hrms_compliance.hr.doctype.full_and_final_statement.full_and_final_statement_loan_utils import (
	bring_up_to_date,
	may_settle_loans,
	open_loans,
)
from indian_hrms_compliance.utils.settings import hr_setting as _hr_setting

NOTICE_RECOVERY_COMPONENT = "Notice Period Shortfall"
PAY_IN_LIEU_COMPONENT = "Pay in Lieu of Notice"
TDS_COMPONENT = "TDS on Final Settlement"
# Payable lines that are not income of the year: gratuity and leave encashment at
# exit are exempt within their limits (s.10(10) and s.10(10AA) of the Income-tax
# Act, 1961, carried into the 2025 Act), a claim is a refund.
TAX_FREE_COMPONENTS = ("Gratuity", "Leave Encashment", "Expense Claim")
WORKED = ("Present", "Work From Home", "Half Day")
# The least bonus the Code on Wages, 2019 gives (s.26): "eight and one-third per cent."
# of the wages earned in the accounting year, to anyone on wages up to 21,000 a month
# who worked thirty days of it, a month's wages counted up to 7,000 or the minimum
# wage if that is higher. Both amounts are the 2015 figures of the Payment of Bonus
# Act, notified again for central establishments on 25 August 2026 (S.O. 4711(E),
# S.O. 4710(E)). The chapter applies where twenty persons were employed on some day
# of the year (s.41(2)); the bonus goes into the bank within eight months of the
# year's close (s.39). The other floor of s.26, 100 rupees, is left out: it is the
# higher figure only under 1,200 of wages in a year, and s.27 cuts it for a part year.
BONUS_WAGE_LIMIT = 21000
BONUS_WAGE_CAP = 7000
BONUS_DAYS_NEEDED = 30
BONUS_MONTHS_TO_PAY = 8
BONUS_PERSONS = 20
DISMISSAL = "Misconduct (Termination)"


def link_exit_request(doc, method=None):
	"""If exit_request is not set, link this employee's approved Exit Request.
	Best effort: HR can pick a different one manually."""
	if doc.get("exit_request"):
		if frappe.db.get_value("Exit Request", doc.exit_request, "employee") != doc.employee:
			frappe.throw(_("{0} is the exit of somebody else.").format(doc.exit_request))
		return
	if not (doc.employee and doc.company):
		return
	doc.exit_request = frappe.db.get_value(
		"Exit Request",
		{
			"employee": doc.employee,
			"company": doc.company,
			"status": ("in", ("Approved", "Completed")),
		},
		"name",
		order_by="submission_date desc",
	)


def compute_phase4_lines(doc, method=None):
	"""validate: refresh every line the statement works out by itself and the note of
	what needs attention. Idempotent: a second save changes nothing."""
	notes = []
	link_exit_request(doc)
	if doc.is_new() and doc.exit_request and not doc.description:
		# the reason in words, from the Exit Request; whoever prepares it completes it
		doc.description = frappe.db.get_value("Exit Request", doc.exit_request, "reason_details")
	_drop_blank_lines(doc)
	_compute_notice_math(doc, notes)
	_apply_notice_line(doc)
	_apply_auto_gratuity_line(doc, notes)
	_apply_auto_leave_encashment_lines(doc, notes)
	_apply_outstanding_lines(doc, notes)
	_apply_tds_line(doc, notes)
	_note_salary(doc, notes)
	_note_bonus(doc, notes)
	_sync_line_status(doc)
	_recompute_totals(doc)
	if doc.meta.has_field("settlement_notes"):
		doc.settlement_notes = "\n".join(notes)


def _compute_notice_math(doc, notes):
	"""Populate notice_served / balance / per-day / amount fields."""
	if not doc.exit_request:
		# Nothing to compute — clear stale auto values.
		doc.notice_served_days = 0
		doc.notice_balance_days = 0
		doc.per_day_basic_for_recovery = 0
		doc.notice_balance_amount = 0
		return

	rr = frappe.db.get_value(
		"Exit Request",
		doc.exit_request,
		[
			"request_type",
			"submission_date",
			"notice_required_days",
			"notice_disposition",
			"intended_last_working_date",
		],
		as_dict=True,
	)
	if not rr:
		return

	# Retirement, end of contract and death carry no notice to serve.
	no_notice = rr.request_type in ("Retirement", "End of Contract", "Death")
	doc.notice_required_days = 0 if no_notice else (rr.notice_required_days or 0)

	relieving = doc.relieving_date or rr.intended_last_working_date
	if relieving and rr.submission_date:
		served = (getdate(relieving) - getdate(rr.submission_date)).days
		doc.notice_served_days = max(served, 0)
	else:
		doc.notice_served_days = 0

	doc.notice_balance_days = (doc.notice_required_days or 0) - (doc.notice_served_days or 0)

	doc.per_day_basic_for_recovery = _per_day_rate(doc.employee)

	# Signed amount: positive = recovery, negative = pay-in-lieu owed to employee
	balance_days = doc.notice_balance_days or 0
	per_day = flt(doc.per_day_basic_for_recovery)
	charged = (
		rr.notice_disposition in ("Short Notice (recovery)", "Pay in Lieu of Notice") and balance_days > 0
	)
	if charged and not per_day:
		notes.append(
			_(
				"Notice: {0} day(s) short, but there is no daily rate: no submitted salary slip with a Basic component."
			).format(balance_days)
		)
	if rr.notice_disposition == "Short Notice (recovery)" and balance_days > 0:
		doc.notice_balance_amount = balance_days * per_day
	elif rr.notice_disposition == "Pay in Lieu of Notice" and balance_days > 0:
		# Employer waives served notice and pays equivalent → payable to employee.
		doc.notice_balance_amount = -(balance_days * per_day)
	else:
		doc.notice_balance_amount = 0


def _per_day_rate(employee):
	"""The daily rate for notice recovery, pay in lieu and leave encashment: the
	full-month rate on the last submitted salary slip, on the basis and divisor set
	in HR Settings. 0 when there is no slip."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	last_slip = frappe.db.get_value(
		"Salary Slip",
		{"employee": employee, "docstatus": 1},
		"name",
		order_by="start_date desc",
	)
	if not last_slip:
		return 0

	slip = frappe.get_doc("Salary Slip", last_slip)
	divisor = cint(_hr_setting("notice_recovery_days_in_month", 30)) or 30
	basis = _hr_setting("notice_recovery_basis", "Basic Only")
	return _full_month_rate(slip, basis, get_mapping_for_company(slip.company)) / divisor


def _full_month_rate(slip, basis, mapping=None):
	"""The monthly rate on a slip, not what a short month happened to pay
	(default_amount is the amount before payment-day pro-rating). Basic and Dearness
	Allowance are the company's own components (Statutory Component Mapping), or
	found by name without one."""
	from indian_hrms_compliance.overrides.salary_structure_validator import _is_pf_wage_row

	def counts(row):
		if basis == "Gross":
			return True
		if basis == "Basic + DA":
			return _is_pf_wage_row(row, mapping)
		if mapping and mapping.basic_component:
			return row.salary_component == mapping.basic_component
		return "basic" in (row.salary_component or "").lower()

	return sum(
		flt(row.default_amount) or flt(row.amount)
		for row in slip.earnings or []
		if not row.statistical_component
		and not row.do_not_include_in_total
		and not row.additional_salary
		and counts(row)
	)


def _apply_notice_line(doc):
	"""Add / remove / update the Notice Period Shortfall row in receivables
	or Pay in Lieu in payables based on notice_balance_amount and disposition.

	HR override negotiated_waiver_amount, if set and allowed, replaces the
	auto computation on the line."""
	if not doc.exit_request:
		return

	rr_disp = frappe.db.get_value("Exit Request", doc.exit_request, "notice_disposition")

	# Decide effective amount on the line. Negotiated waiver wins if non-zero
	# and HR Settings allows it.
	allow_override = int(_hr_setting("allow_negotiated_notice_waiver", 0) or 0)
	effective_amount = flt(doc.notice_balance_amount)
	if allow_override and doc.get("negotiated_waiver_amount") not in (None, 0):
		# Override carries the sign convention from notice_balance_amount.
		sign = -1 if effective_amount < 0 else 1
		effective_amount = sign * abs(flt(doc.negotiated_waiver_amount))

	# Short Notice (recovery): line lives in receivables
	if rr_disp == "Short Notice (recovery)" and effective_amount > 0:
		_upsert_component_line(doc, "receivables", NOTICE_RECOVERY_COMPONENT, abs(effective_amount))
		_remove_component_line(doc, "payables", PAY_IN_LIEU_COMPONENT)
	# Pay in Lieu: payable to employee, lives in payables
	elif rr_disp == "Pay in Lieu of Notice" and effective_amount < 0:
		_upsert_component_line(doc, "payables", PAY_IN_LIEU_COMPONENT, abs(effective_amount))
		_remove_component_line(doc, "receivables", NOTICE_RECOVERY_COMPONENT)
	else:
		# Will Serve in Full / Garden Leave — no notice line either side.
		_remove_component_line(doc, "receivables", NOTICE_RECOVERY_COMPONENT)
		_remove_component_line(doc, "payables", PAY_IN_LIEU_COMPONENT)


# ---- lines that point at a document ----


def _attempt(label, step, doc, notes):
	"""Run a step that creates a document. When it cannot, the statement still saves
	and says why: a validation message becomes a note, anything else is logged too."""
	shown = len(frappe.local.message_log)
	try:
		frappe.db.savepoint("fnf_step")
		return step()
	except Exception as e:
		frappe.db.rollback(save_point="fnf_step")
		del frappe.local.message_log[shown:]
		if not isinstance(e, frappe.ValidationError):
			frappe.log_error(
				title=f"{label} failed for Full and Final {doc.name or '(new)'}",
				message=frappe.get_traceback(),
			)
		notes.append(f"{label}: {strip_html(str(e)).strip() or type(e).__name__}")
		return None


def _money(doc, amount):
	return frappe.utils.fmt_money(
		amount, currency=frappe.get_cached_value("Company", doc.company, "default_currency")
	)


def _component_account(component, company):
	if not component:
		return None
	return frappe.db.get_value(
		"Salary Component Account", {"parent": component, "company": company}, "account"
	)


def _apply_auto_gratuity_line(doc, notes):
	"""With HR Settings.auto_create_gratuity_on_fnf on: the employee's Gratuity, drafted
	here when it is due and there is none yet, as one payable line."""
	if not cint(_hr_setting("auto_create_gratuity_on_fnf", 0)):
		return
	if not (doc.employee and doc.relieving_date):
		return

	name = frappe.db.get_value("Gratuity", {"employee": doc.employee, "docstatus": ("!=", 2)}, "name")
	if not name:
		name = _attempt(_("Gratuity"), lambda: _draft_gratuity(doc), doc, notes)
	if name:
		basis = frappe.get_doc("Gratuity", name).service_basis()
		if basis:
			notes.append(f"{_('Gratuity')}: {basis}")
	_sync_reference_lines(doc, "payables", "Gratuity", "Gratuity", [name] if name else [], notes)


def _draft_gratuity(doc):
	"""A draft Gratuity paid by this statement (not through a salary slip), or None
	when the service does not reach the rule's minimum."""
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)
	from indian_hrms_compliance.payroll.doctype.gratuity.gratuity import FIXED_TERM

	# Rules are not per company (the doctype has no company field), so the oldest enabled rule.
	rule = frappe.db.get_value("Gratuity Rule", {"disable": 0}, "name", order_by="creation asc")
	if not rule:
		return None

	mapping = get_mapping_for_company(doc.company)
	company = frappe.get_cached_value(
		"Company", doc.company, ["default_payroll_payable_account", "cost_center"], as_dict=True
	)
	gratuity = frappe.new_doc("Gratuity")
	gratuity.update(
		{
			"employee": doc.employee,
			"company": doc.company,
			"posting_date": doc.relieving_date,
			"gratuity_rule": rule,
			"pay_via_salary_slip": 0,
			"payable_account": company.default_payroll_payable_account,
			"expense_account": _component_account(mapping and mapping.gratuity_component, doc.company),
			"cost_center": company.cost_center,
			"mode_of_payment": _salary_mode(doc.employee),
		}
	)
	years, due = gratuity.service_years()
	if not due and gratuity.exit_details()[0] == FIXED_TERM:
		# said, because the Code's own words (pro rata) could be read to give some
		frappe.throw(
			_(
				"none on a fixed term of less than one year under the contract (Social Security (Central) Rules, 2026, rule 33)."
			)
		)
	if not due or not years:
		return None
	try:
		# what the masters do not give, HR completes when submitting it
		gratuity.flags.ignore_mandatory = True
		gratuity.insert(ignore_permissions=True)
	except frappe.ValidationError as e:
		frappe.throw(
			_("due for {0} year(s) of service, but not worked out. {1}").format(
				f"{flt(years, 2):g}", strip_html(str(e)).strip()
			)
		)
	return gratuity.name


def _salary_mode(employee):
	"""The way the employee's salary is paid, when a Mode of Payment by that name is in
	use: the Gratuity form asks for one, and this is the likely answer."""
	mode = frappe.db.get_value("Employee", employee, "salary_mode")
	if mode and frappe.db.exists("Mode of Payment", {"name": mode, "enabled": 1}):
		return mode
	return None


def _apply_auto_leave_encashment_lines(doc, notes):
	"""With HR Settings.auto_create_leave_encashment_on_fnf on: one payable line for
	each Leave Encashment of the employee that is not settled yet, after drafting one
	for every encashable leave type that still has a balance and none open."""
	if not cint(_hr_setting("auto_create_leave_encashment_on_fnf", 0)):
		return
	if not (doc.employee and doc.relieving_date):
		return

	open_ones = [
		row
		for row in frappe.get_all(
			"Leave Encashment",
			filters={"employee": doc.employee, "docstatus": ("!=", 2)},
			fields=["name", "leave_type"],
		)
		if _reference_state("Leave Encashment", row.name, doc.company)
	]
	covered = {row.leave_type for row in open_ones}
	names = [row.name for row in open_ones]
	for leave_type in frappe.get_all("Leave Type", filters={"allow_encashment": 1}, pluck="name"):
		if leave_type in covered:
			continue
		label = _("Leave encashment ({0})").format(leave_type)
		name = _attempt(
			label, lambda leave_type=leave_type: _draft_leave_encashment(doc, leave_type), doc, notes
		)
		if name:
			names.append(name)
	_sync_reference_lines(doc, "payables", "Leave Encashment", "Leave Encashment", names, notes)


def _slip_carrying(ref_type, name):
	"""The salary slip that carries the Additional Salary a Gratuity or Leave Encashment
	raised: a submitted one if there is one, else a draft, else None."""
	raised = frappe.get_all(
		"Additional Salary",
		filters={"ref_doctype": ref_type, "ref_docname": name, "docstatus": 1},
		pluck="name",
	)
	if not raised:
		return None
	detail = frappe.qb.DocType("Salary Detail")
	slip = frappe.qb.DocType("Salary Slip")
	found = (
		frappe.qb.from_(detail)
		.join(slip)
		.on(slip.name == detail.parent)
		.select(slip.name, slip.docstatus)
		.where(detail.additional_salary.isin(raised) & (slip.docstatus < 2))
		.orderby(slip.docstatus, order=frappe.qb.desc)
		.limit(1)
		.run(as_dict=True)
	)
	return found[0] if found else None


def _draft_leave_encashment(doc, leave_type):
	"""A draft Leave Encashment of the balance at the relieving date, paid by this
	statement: it must not wait for a salary slip that may already be closed. None
	when there is no allocation or nothing to encash."""
	allocation = frappe.db.get_value(
		"Leave Allocation",
		{
			"employee": doc.employee,
			"leave_type": leave_type,
			"docstatus": 1,
			"from_date": ("<=", doc.relieving_date),
			"to_date": (">=", doc.relieving_date),
		},
		["leave_period"],
		as_dict=True,
	)
	if not allocation:
		return None

	company = frappe.get_cached_value(
		"Company", doc.company, ["default_payroll_payable_account", "cost_center"], as_dict=True
	)
	encashment = frappe.new_doc("Leave Encashment")
	encashment.update(
		{
			"employee": doc.employee,
			"company": doc.company,
			"leave_type": leave_type,
			"leave_period": allocation.leave_period,
			"encashment_date": doc.relieving_date,
			"pay_via_payment_entry": 1,
			"payable_account": company.default_payroll_payable_account,
			"expense_account": _component_account(
				frappe.db.get_value("Leave Type", leave_type, "earning_component"), doc.company
			),
			"cost_center": company.cost_center,
		}
	)
	encashment.get_leave_details_for_encashment()
	if flt(encashment.encashment_amount) <= 0:
		return None
	# HR completes the accounts when submitting it
	encashment.flags.ignore_mandatory = True
	encashment.insert(ignore_permissions=True)
	return encashment.name


def _apply_outstanding_lines(doc, notes):
	"""What the employee still holds is recovered and what is still owed to them is
	paid: one receivable line per advance with money outstanding, one payable line
	per approved expense claim not yet reimbursed in full."""
	if not doc.employee:
		return
	advances = frappe.get_all(
		"Employee Advance",
		filters={"employee": doc.employee, "docstatus": 1},
		fields=["name", "paid_amount", "claimed_amount", "return_amount"],
	)
	_sync_reference_lines(
		doc,
		"receivables",
		"Employee Advance",
		"Employee Advance",
		[a.name for a in advances if flt(a.paid_amount) - flt(a.claimed_amount) - flt(a.return_amount) > 0],
		notes,
	)
	claims = frappe.get_all(
		"Expense Claim",
		filters={
			"employee": doc.employee,
			"docstatus": 1,
			"approval_status": "Approved",
			"status": ("in", ("Unpaid", "Partially Paid")),
		},
		pluck="name",
	)
	from indian_hrms_compliance.erp_sync.claims import is_paid_in_erp

	elsewhere = [name for name in claims if is_paid_in_erp(name)]
	if elsewhere:
		notes.append(_("Paid in the ERP of the company, not here: {0}").format(", ".join(elsewhere)))
	claims = [name for name in claims if name not in elsewhere]
	_sync_reference_lines(doc, "payables", "Expense Claim", "Expense Claim", claims, notes)
	_apply_loan_lines(doc, notes)


def _apply_loan_lines(doc, notes):
	"""A loan still open is recovered here: one receivable line per loan, at what closes
	it on the statement's day, repaid when the statement is submitted. It takes someone
	who may post loan repayments; nothing happens without the Lending app."""
	loans = open_loans(doc.employee, doc.company) or []
	if not loans and not any(row.reference_document_type == "Loan" for row in doc.get("receivables") or []):
		return
	if loans and not may_settle_loans():
		message = _(
			"A loan is still open ({0}). Only someone who may post loan repayments (role Loan Manager) "
			"can settle it: ask them to save and submit this statement."
		).format(", ".join(loans))
		if doc.docstatus == 1:
			frappe.throw(message, title=_("Open Loan"))
		notes.append(message)
		return
	bring_up_to_date(loans, doc.transaction_date)
	_sync_reference_lines(doc, "receivables", "Loan", "Loan", loans, notes, doc.transaction_date)
	for row in doc.get("receivables") or []:
		if row.reference_document_type == "Loan" and row.reference_document:
			notes.append(
				_(
					"Loan {0}: {1} closes it on {2}. It is repaid when this statement is submitted; "
					"the journal entry then credits {3}."
				).format(
					row.reference_document,
					_money(doc, row.amount),
					formatdate(doc.transaction_date),
					row.account,
				)
			)


def _on_draft_slips(advance):
	"""What draft salary slips are about to recover of an advance, and the slips: a
	recovery instalment already on a slip is deducted when that slip is submitted."""
	detail = frappe.qb.DocType("Salary Detail")
	slip = frappe.qb.DocType("Salary Slip")
	instalment = frappe.qb.DocType("Additional Salary")
	rows = (
		frappe.qb.from_(detail)
		.join(slip)
		.on(slip.name == detail.parent)
		.join(instalment)
		.on(instalment.name == detail.additional_salary)
		.select(slip.name, detail.amount)
		.where(
			(slip.docstatus == 0)
			& (detail.parentfield == "deductions")
			& (instalment.ref_doctype == "Employee Advance")
			& (instalment.ref_docname == advance)
		)
		.run(as_dict=True)
	)
	return sum(flt(row.amount) for row in rows), sorted({row.name for row in rows})


def refresh_statements(doc, method=None):
	"""on_submit of a Gratuity or Leave Encashment: the draft statements that list it are
	worked out again, so they stop saying it is a draft."""
	listed = frappe.get_all(
		"Full and Final Outstanding Statement",
		filters={
			"parenttype": "Full and Final Statement",
			"reference_document_type": doc.doctype,
			"reference_document": doc.name,
		},
		pluck="parent",
	)
	for name in set(listed):
		if frappe.db.get_value("Full and Final Statement", name, "docstatus") != 0:
			continue
		try:
			frappe.db.savepoint("fnf_refresh")
			statement = frappe.get_doc("Full and Final Statement", name)
			statement.flags.ignore_permissions = True
			statement.save()
		except Exception:
			# the document itself is fine; the statement follows at its own next save
			frappe.db.rollback(save_point="fnf_refresh")
			frappe.log_error(
				title=f"Full and Final {name}: not refreshed after {doc.doctype} {doc.name}",
				message=frappe.get_traceback(),
			)


def refuse_payment_outside_statement(doc, method=None):
	"""validate of a Payment Entry: a Gratuity or Leave Encashment on a submitted, unpaid
	statement is paid by that statement's journal entry. Paid from its own form as well,
	it would be paid twice."""
	for row in doc.get("references") or []:
		if row.reference_doctype not in ("Gratuity", "Leave Encashment"):
			continue
		statement = _statement_paying(row.reference_doctype, row.reference_name)
		if statement:
			frappe.throw(
				_(
					"{0} {1} is on Full and Final Statement {2}: it is paid by the journal entry of that statement."
				).format(_(row.reference_doctype), row.reference_name, statement),
				title=_("Paid by the Statement"),
			)


def _statement_paying(ref_type, name):
	"""The submitted, unpaid statement whose journal entry pays this document."""
	line = frappe.qb.DocType("Full and Final Outstanding Statement")
	statement = frappe.qb.DocType("Full and Final Statement")
	found = (
		frappe.qb.from_(line)
		.join(statement)
		.on(statement.name == line.parent)
		.select(statement.name)
		.where(
			(line.reference_document_type == ref_type)
			& (line.reference_document == name)
			& (line.paid_via_salary_slip == 0)
			& (line.amount > 0)
			& (statement.docstatus == 1)
			& (statement.status != "Paid")
		)
		.limit(1)
		.run()
	)
	return found[0][0] if found else None


def withdraw_pending_recoveries(doc, method=None):
	"""on_submit: the statement now recovers what is outstanding on these advances, so
	the recovery instalments that no salary slip has picked up are cancelled. A later
	payroll run would otherwise deduct them a second time."""
	advances = [
		row.reference_document
		for row in doc.receivables or []
		if row.reference_document_type == "Employee Advance" and row.reference_document and flt(row.amount)
	]
	if not advances:
		return
	detail = frappe.qb.DocType("Salary Detail")
	slip = frappe.qb.DocType("Salary Slip")
	for name in frappe.get_all(
		"Additional Salary",
		filters={"ref_doctype": "Employee Advance", "ref_docname": ("in", advances), "docstatus": 1},
		pluck="name",
	):
		on_a_slip = (
			frappe.qb.from_(detail)
			.join(slip)
			.on(slip.name == detail.parent)
			.select(slip.name)
			.where((detail.additional_salary == name) & (slip.docstatus < 2))
			.limit(1)
			.run()
		)
		if on_a_slip:
			continue
		instalment = frappe.get_doc("Additional Salary", name)
		instalment.flags.ignore_permissions = True
		instalment.cancel()


def _drop_blank_lines(doc):
	"""A line with a document type, no document and no amount says nothing, and the
	form refuses to save it (the document is mandatory once a type is set)."""
	for table in ("payables", "receivables"):
		rows = doc.get(table) or []
		keep = [
			row
			for row in rows
			if not row.reference_document_type or row.reference_document or flt(row.amount)
		]
		if len(keep) != len(rows):
			doc.set(table, keep)


def _sync_reference_lines(doc, table, component, ref_type, names, notes=None, on_date=None):
	"""One line for each document in ``names``, at the amount still open on it. A line
	whose document is gone or has nothing open goes too; a line HR typed in without a
	document is left as it is."""
	rows = [row for row in doc.get(table) or [] if row.component == component]
	wanted = list(dict.fromkeys(names))
	seen, stale = set(), []
	for row in rows:
		if not row.reference_document:
			continue
		state = _reference_state(
			row.reference_document_type or ref_type, row.reference_document, doc.company, on_date
		)
		if not state or row.reference_document in seen:
			stale.append(row)
			continue
		seen.add(row.reference_document)
		_fill_reference_line(doc, row, state, notes)
	if stale:
		doc.set(table, [row for row in doc.get(table) if row not in stale])

	for name in wanted:
		if name in seen:
			continue
		state = _reference_state(ref_type, name, doc.company, on_date)
		if not state:
			continue
		row = doc.append(
			table,
			{
				"component": component,
				"status": "Unsettled",
				"reference_document_type": ref_type,
				"reference_document": name,
			},
		)
		_fill_reference_line(doc, row, state, notes)


def _reference_state(ref_type, name, company, on_date=None):
	"""What is open on a referenced document, or None when it is gone, cancelled or
	has nothing left to settle (already paid, by a payment or on a submitted slip).
	A loan is worth what closes it on ``on_date``."""
	from indian_hrms_compliance.hr.doctype.full_and_final_statement.full_and_final_statement import (
		account_and_amount,
	)

	fields = ["docstatus"]
	if ref_type == "Gratuity":
		fields += ["status", "pay_via_salary_slip"]
	elif ref_type == "Leave Encashment":
		fields += ["status", "pay_via_payment_entry"]
	found = frappe.db.get_value(ref_type, name, fields, as_dict=True)
	if not found or found.docstatus == 2:
		return None

	via_slip, slip = False, None
	if ref_type in ("Gratuity", "Leave Encashment"):
		via_slip = (
			bool(found.pay_via_salary_slip) if ref_type == "Gratuity" else not found.pay_via_payment_entry
		)
		if found.docstatus == 1 and via_slip:
			slip = _slip_carrying(ref_type, name)
			if slip and slip.docstatus == 1:
				return None
		elif found.docstatus == 1 and found.status == "Paid":
			return None

	account, amount = account_and_amount(ref_type, name, company, on_date) or (None, 0)
	on_slips, recovering = _on_draft_slips(name) if ref_type == "Employee Advance" else (0, [])
	amount = flt(amount) - on_slips
	if amount <= 0:
		return None
	return frappe._dict(
		doctype=ref_type,
		name=name,
		account=account,
		amount=amount,
		via_slip=via_slip,
		slip=slip and slip.name,
		draft=found.docstatus == 0,
		on_slips=on_slips,
		recovering=recovering,
	)


def _fill_reference_line(doc, row, state, notes):
	row.amount = state.amount
	row.account = state.account or row.account
	# a line paid through a salary slip stays on the statement, and off its payment entry
	row.paid_via_salary_slip = cint(state.via_slip)
	if notes is None:
		return
	label = f"{_(state.doctype)} {state.name}"
	if state.draft:
		notes.append(_("{0} is a draft: check it and submit it, then submit this statement.").format(label))
	elif state.slip:
		notes.append(
			_(
				"{0} is on draft salary slip {1}: it is paid when that slip is submitted, not by this statement."
			).format(label, state.slip)
		)
	elif state.via_slip:
		notes.append(
			_(
				"{0} is to be paid through a salary slip, but no salary slip carries it: run payroll for it, or pay it by payment entry instead."
			).format(label)
		)
	elif state.on_slips:
		notes.append(
			_(
				"{0}: {1} is being recovered on draft salary slip {2}; this statement recovers the rest."
			).format(label, _money(doc, state.on_slips), ", ".join(state.recovering))
		)


# ---- tax ----


def _apply_tds_line(doc, notes):
	"""With HR Settings.compute_tds_on_fnf on: the tax the taxable lines of this
	statement add to the employee's tax for the year, as a receivable line."""
	if not cint(_hr_setting("compute_tds_on_fnf", 0)):
		return
	if not (doc.employee and doc.relieving_date):
		return

	tds = flt(_attempt(_("Tax on the settlement"), lambda: _compute_tds(doc, notes), doc, notes), 0)
	doc.tds_on_final_settlement = tds
	if tds > 0:
		_upsert_component_line(doc, "receivables", TDS_COMPONENT, tds)
	else:
		_remove_component_line(doc, "receivables", TDS_COMPONENT)


def _taxable_lines(doc):
	"""Payable lines taxed here: not the exempt ones, and not what a salary slip pays
	(the slip taxes that itself)."""
	return sum(
		flt(row.amount)
		for row in doc.payables or []
		if row.component not in TAX_FREE_COMPONENTS
		and not row.paid_via_salary_slip
		and not (
			row.reference_document and row.reference_document_type in ("Salary Slip", "Additional Salary")
		)
	)


def _compute_tds(doc, notes):
	"""Tax on (salary of the tax year + the taxable lines) less tax on the salary
	alone, both worked by the payroll tax engine on the employee's own slab: standard
	deduction, rebate limit, marginal relief, surcharge and cess. The salary's own tax
	is settled by the salary slips; this is only what the settlement adds, less
	whatever the slips have already taken beyond the salary's own tax (slips of a
	mid-year leaver were worked on a full year), so no rupee is charged twice."""
	from indian_hrms_compliance.payroll.doctype.payroll_period.payroll_period import get_payroll_period
	from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import calculate_tax_by_tax_slab

	extra = _taxable_lines(doc)
	if extra <= 0:
		return 0

	period = get_payroll_period(doc.relieving_date, doc.relieving_date, doc.company)
	assignment = frappe.db.get_value(
		"Salary Structure Assignment",
		{
			"employee": doc.employee,
			"company": doc.company,
			"docstatus": 1,
			"from_date": ("<=", doc.relieving_date),
		},
		["name", "from_date", "income_tax_slab", "taxable_earnings_till_date", "tax_deducted_till_date"],
		as_dict=True,
		order_by="from_date desc",
	)
	if not period or not assignment or not assignment.income_tax_slab:
		notes.append(
			_("Tax on the settlement: not worked out on {0} of taxable lines, as there is no {1}.").format(
				_money(doc, extra),
				_("Payroll Period for the relieving date")
				if not period
				else _("Income Tax Slab on the salary structure assignment"),
			)
		)
		return 0

	slab = frappe.get_cached_doc("Income Tax Slab", assignment.income_tax_slab)
	# an unsaved slip at the relieving date lends the engine's own reading of the year
	slip = frappe.new_doc("Salary Slip")
	slip.update(
		{
			"employee": doc.employee,
			"company": doc.company,
			"start_date": doc.relieving_date,
			"end_date": doc.relieving_date,
		}
	)
	slip.tax_slab = slab
	slip._salary_structure_assignment = assignment
	slip.deduct_tax_for_unsubmitted_tax_exemption_proof = 0

	salary, _exempted = slip.get_taxable_earnings_for_prev_period(
		period.start_date, period.end_date, slab.allow_tax_exemption
	)
	salary += _draft_slip_amounts(doc, period, "earnings", "is_tax_applicable")
	salary += flt(slip.get_income_form_other_sources())
	salary -= flt(slip.get_total_exemption_amount())

	context = frappe.get_cached_doc("Employee", doc.employee).as_dict()
	with_lines, _cess = calculate_tax_by_tax_slab(
		salary + extra, slab, slip.whitelisted_globals, dict(context)
	)
	alone, _cess = calculate_tax_by_tax_slab(salary, slab, slip.whitelisted_globals, dict(context))
	deducted = (
		slip.get_salary_slip_details(
			period.start_date, period.end_date, parentfield="deductions", variable_based_on_taxable_salary=1
		)
		+ flt(slip.get_opening_for("tax_deducted_till_date", period.start_date, period.end_date))
		+ _draft_slip_amounts(doc, period, "deductions", "variable_based_on_taxable_salary")
	)
	return _tax_added(with_lines, alone, deducted)


def _tax_added(with_lines, alone, deducted):
	"""What the lines add to the year's tax, less whatever has already been deducted
	beyond the salary's own tax. A shortfall on the salary's own tax is payroll's to
	settle, not the statement's."""
	return max(flt(with_lines - alone - max(deducted - alone, 0), 0), 0)


def _draft_slip_amounts(doc, period, parentfield, flag):
	"""Sum of the flagged rows on the employee's draft slips of the tax year (taxable
	earnings, or tax deducted): the last month is often still open when the statement
	is made, and it counts as soon as it is submitted."""
	detail = frappe.qb.DocType("Salary Detail")
	slip = frappe.qb.DocType("Salary Slip")
	rows = (
		frappe.qb.from_(detail)
		.join(slip)
		.on(slip.name == detail.parent)
		.select(detail.amount)
		.where(
			(slip.employee == doc.employee)
			& (slip.company == doc.company)
			& (slip.docstatus == 0)
			& (slip.start_date >= period.start_date)
			& (slip.end_date <= period.end_date)
			& (detail.parentfield == parentfield)
			& (detail[flag] == 1)
		)
		.run()
	)
	return sum(flt(row[0]) for row in rows)


# ---- what needs attention ----


def accounting_year(date):
	"""The year commencing on the 1st day of April (Code on Wages, 2019, s.2(a))."""
	date = getdate(date)
	first = date.year if date.month >= 4 else date.year - 1
	return frappe._dict(
		label=f"{first}-{first + 1}", start=getdate(f"{first}-04-01"), end=getdate(f"{first + 1}-03-31")
	)


def minimum_bonus(months):
	"""The least bonus for an accounting year: a twelfth of the wages earned, each month's
	counted up to its cap for the days paid; nothing under thirty days of work. ``months``
	holds ``(wages earned, days paid, days of the month, cap)``."""
	if sum(flt(days) for _wages, days, _of, _cap in months) < BONUS_DAYS_NEEDED:
		return 0
	counted = sum(
		min(flt(wages), flt(cap) * flt(days) / flt(of)) for wages, days, of, cap in months if flt(of)
	)
	return flt(counted / 12, 2)


def bonus_cap(minimum_wages, on_date):
	"""7,000 a month, or the minimum wage in force on the date if that is higher.
	``minimum_wages`` holds ``(effective from, monthly wage)``, oldest first."""
	in_force = [wage for start, wage in minimum_wages if start <= getdate(on_date)]
	return max(BONUS_WAGE_CAP, flt(in_force[-1]) if in_force else 0)


def bonus_note(year, minimum, paid, cap, currency, dismissed=False, rounding=0):
	"""What to tell HR when the year's slips show less bonus than the least the law gives.
	A shortfall within ``rounding`` is not worth a note: a bonus worked at 8.33% is a few
	paise a month under a twelfth."""
	short = flt(flt(minimum) - flt(paid), 2)
	if short <= 0 or short < flt(rounding):
		return None

	def money(amount):
		return frappe.utils.fmt_money(amount, currency=currency)

	note = _(
		"Bonus for {0}: at least {1} is due (a twelfth of the wages earned, a month's wages counted up to {2}), "
		"and {3}. Pay the {4} still due into the bank by {5}, or add it here as a payable "
		"(Code on Wages, 2019, s.26 and s.39)."
	).format(
		year.label,
		money(minimum),
		money(cap),
		_("{0} was paid with the salary").format(money(paid))
		if flt(paid)
		else _("nothing was paid with the salary"),
		money(short),
		formatdate(add_months(year.end, BONUS_MONTHS_TO_PAY)),
	)
	if flt(cap) <= BONUS_WAGE_CAP:
		note += " " + _(
			"No minimum wage is recorded for this employee: where it is above {0}, the bonus is worked on it."
		).format(money(BONUS_WAGE_CAP))
	if dismissed:
		note += " " + _(
			"None is due to someone dismissed for fraud, violence on the premises, theft, misappropriation "
			"or sabotage of the establishment's property, or a conviction for sexual harassment (s.29)."
		)
	return note


def _minimum_wages(employee):
	"""The minimum wages recorded for the employee's state and category, oldest first."""
	from indian_hrms_compliance.hr.doctype.minimum_wage_notification.minimum_wage_notification import (
		derive_effective_monthly_floor,
	)
	from indian_hrms_compliance.overrides.salary_structure_validator import (
		_resolve_designation_category,
		_state_for_employee,
	)

	category = _resolve_designation_category(
		frappe.db.get_value("Employee", employee, ["grade", "designation"], as_dict=True) or {}
	)
	state = category and _state_for_employee(employee)
	if not state:
		return []
	return [
		(getdate(row.effective_from), derive_effective_monthly_floor(row))
		for row in frappe.get_all(
			"Minimum Wage Notification",
			filters={"state": state, "designation_category": category},
			fields=["effective_from", "monthly_rate", "daily_rate"],
			order_by="effective_from",
		)
	]


def _bonus_year(doc, mapping, year, minimum_wages):
	"""What the year's salary slips show: a ``minimum_bonus`` row per month, and the bonus
	paid under the head the mapping names. Wages are Basic + DA, as the Code defines them;
	a month on wages above the limit counts for its days alone."""
	slips = frappe.get_all(
		"Salary Slip",
		filters={
			"employee": doc.employee,
			"company": doc.company,
			"docstatus": ("<", 2),
			"start_date": ("between", (year.start, year.end)),
		},
		fields=["name", "start_date", "payment_days", "total_working_days"],
		order_by="start_date",
	)
	if not slips or _persons_paid(doc.company, year) < BONUS_PERSONS:
		return [], 0
	wage_heads = [head for head in (mapping.basic_component, mapping.da_component) if head]
	bonus_head = mapping.get("bonus_component")
	rows = frappe.get_all(
		"Salary Detail",
		filters={
			"parenttype": "Salary Slip",
			"parentfield": "earnings",
			"parent": ("in", [slip.name for slip in slips]),
			"salary_component": ("in", [*wage_heads, bonus_head] if bonus_head else wage_heads),
		},
		fields=["parent", "salary_component", "amount", "default_amount", "additional_salary"],
	)
	months, paid = [], 0
	for slip in slips:
		own = [row for row in rows if row.parent == slip.name]
		paid += sum(flt(row.amount) for row in own if row.salary_component == bonus_head)
		wages = [row for row in own if row.salary_component in wage_heads]
		# the monthly rate: what the same rows pay for a full month
		rate = sum(flt(row.default_amount) or flt(row.amount) for row in wages if not row.additional_salary)
		months.append(
			(
				sum(flt(row.amount) for row in wages) if rate <= BONUS_WAGE_LIMIT else 0,
				flt(slip.payment_days),
				flt(slip.total_working_days),
				bonus_cap(minimum_wages, slip.start_date),
			)
		)
	return months, paid


def _persons_paid(company, year):
	"""How many people the company paid in the year: under twenty, the bonus chapter
	cannot apply (s.41(2) asks for twenty employed on some day of the year)."""
	return frappe.db.sql(
		"""select count(distinct employee) from `tabSalary Slip`
		where company = %s and docstatus < 2 and start_date between %s and %s""",
		(company, year.start, year.end),
	)[0][0]


def _note_bonus(doc, notes):
	"""The year's bonus is the employer's to work out, and may be more than the least the
	law gives: say when the salary slips of the last two years show less than that."""
	if not (doc.employee and doc.company and doc.relieving_date):
		return
	if frappe.get_cached_value("Company", doc.company, "country") != "India":
		return
	from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
		get_mapping_for_company,
	)

	mapping = get_mapping_for_company(doc.company)
	if not (mapping and mapping.basic_component):
		return
	minimum_wages = _minimum_wages(doc.employee)
	dismissed = bool(
		doc.get("exit_request")
		and frappe.db.get_value("Exit Request", doc.exit_request, "reason_category") == DISMISSAL
	)
	this_year = accounting_year(doc.relieving_date)
	for year in (accounting_year(add_days(this_year.start, -1)), this_year):
		months, paid = _bonus_year(doc, mapping, year, minimum_wages)
		note = bonus_note(
			year,
			minimum_bonus(months),
			paid,
			months[-1][3] if months else BONUS_WAGE_CAP,
			frappe.get_cached_value("Company", doc.company, "default_currency"),
			dismissed,
			# a rupee for each month paid
			rounding=len(months),
		)
		if note:
			notes.append(note)


def _note_salary(doc, notes):
	"""The last salary is paid by payroll, not by the statement: say when a slip is
	still a draft, and when days were worked that no slip covers."""
	if not (doc.employee and doc.relieving_date):
		return
	for slip in frappe.get_all(
		"Salary Slip",
		filters={"employee": doc.employee, "docstatus": 0},
		fields=["name", "start_date", "net_pay"],
		order_by="start_date",
	):
		notes.append(
			_(
				"Salary slip {0} for {1} is a draft (net pay {2}): it is paid with the payroll run, not by this statement."
			).format(
				slip.name,
				formatdate(slip.start_date, "MMM yyyy"),
				_money(doc, slip.net_pay),
			)
		)

	last_end = frappe.db.get_value(
		"Salary Slip", {"employee": doc.employee, "docstatus": ("<", 2)}, "end_date", order_by="end_date desc"
	)
	# the month before the last one at most: older attendance predates payroll here
	since = add_months(get_first_day(doc.relieving_date), -1)
	if last_end and getdate(add_days(last_end, 1)) > getdate(since):
		since = add_days(last_end, 1)
	if getdate(since) > getdate(doc.relieving_date):
		return
	if not frappe.db.exists("Salary Structure Assignment", {"employee": doc.employee, "docstatus": 1}):
		return  # not on payroll here
	if frappe.db.get_single_value("Payroll Settings", "payroll_based_on") != "Attendance":
		notes.append(
			_("No salary slip covers {0} to {1}: run payroll for these days.").format(
				formatdate(since), formatdate(doc.relieving_date)
			)
		)
		return
	worked = frappe.get_all(
		"Attendance",
		filters={
			"employee": doc.employee,
			"docstatus": 1,
			"status": ("in", WORKED),
			"attendance_date": ("between", [since, doc.relieving_date]),
		},
		pluck="attendance_date",
		order_by="attendance_date",
	)
	if worked:
		notes.append(
			_("{0} day(s) worked from {1} to {2} are on no salary slip: run payroll for them.").format(
				len(worked), formatdate(worked[0]), formatdate(worked[-1])
			)
		)


# ---- helpers for the single-line components ----


def _upsert_component_line(doc, table, component, amount):
	"""Insert or update the one row of this component in the given table."""
	for row in doc.get(table) or []:
		if row.component == component:
			row.amount = flt(amount)
			return
	doc.append(table, {"component": component, "amount": flt(amount), "status": "Unsettled"})


def _sync_line_status(doc):
	"""A line with no amount has nothing to settle. A line whose amount changed
	since the last save goes back to Unsettled, unless HR set its status in the
	same save. Every other line keeps the status HR gave it: the computed lines
	are refreshed on every save, and resetting them there made a statement with
	a notice, gratuity, encashment or TDS line impossible to submit."""
	before = doc.get_doc_before_save()
	saved = {}
	for table in ("payables", "receivables"):
		for row in (before.get(table) if before else None) or []:
			saved[row.name] = row
	taken_back = False
	for table in ("payables", "receivables"):
		for row in doc.get(table) or []:
			old = saved.get(row.name)
			if not flt(row.amount):
				row.status = "Settled"
			elif not old or (flt(old.amount) != flt(row.amount) and old.status == row.status):
				# a new line may be a copy, from an amended statement, of an amount
				# nobody has checked on this one
				taken_back = taken_back or (not old and row.status == "Settled")
				row.status = "Unsettled"
	if taken_back:
		frappe.msgprint(
			_("A new line starts as Unsettled. Check its amount, then mark it Settled."),
			alert=True,
			indicator="orange",
		)


def _remove_component_line(doc, table, component):
	rows = doc.get(table) or []
	keep = [r for r in rows if r.component != component]
	if len(keep) != len(rows):
		doc.set(table, keep)


def _recompute_totals(doc):
	"""Mirror the core set_totals after we've mutated the tables."""
	total_payable = sum(flt(r.amount) for r in (doc.payables or []))
	total_receivable = sum(flt(r.amount) for r in (doc.receivables or []))
	doc.total_payable_amount = flt(total_payable, doc.precision("total_payable_amount"))
	doc.total_receivable_amount = flt(
		total_receivable + flt(doc.total_asset_recovery_cost or 0),
		doc.precision("total_receivable_amount"),
	)


# ---- Stage 6: Exit Letter generation ----

EXIT_LETTER_TYPES = ("Relieving Letter", "Experience Letter", "Service Certificate")


@frappe.whitelist()
def make_full_and_final(employee, exit_request=None):
	"""Start the employee's settlement from their record or exit request:
	the existing Full and Final Statement if there is one, otherwise a new one with
	the outstanding payables, receivables and allocated assets filled in."""
	frappe.has_permission("Full and Final Statement", "create", throw=True)
	frappe.has_permission("Employee", "read", employee, throw=True)
	existing = frappe.db.get_value(
		"Full and Final Statement", {"employee": employee, "docstatus": ("!=", 2)}, "name"
	)
	if existing:
		return {"name": existing}

	details = frappe.db.get_value("Employee", employee, ["company", "relieving_date"], as_dict=True)
	if not details:
		frappe.throw(_("Employee {0} not found.").format(employee))
	if not details.relieving_date:
		frappe.throw(
			_("Set the Relieving Date on {0} before starting the Full and Final settlement.").format(
				frappe.utils.get_link_to_form("Employee", employee)
			),
			title=_("Relieving Date Missing"),
		)

	doc = frappe.new_doc("Full and Final Statement")
	doc.update(
		{
			"employee": employee,
			"company": details.company,
			"relieving_date": details.relieving_date,
			"transaction_date": frappe.utils.today(),
		}
	)
	if exit_request and doc.meta.has_field("exit_request"):
		doc.exit_request = exit_request
	doc.get_outstanding_statements()
	return {"doc": doc.as_dict()}


def make_exit_letters_on_submit(doc, method=None):
	"""Full and Final Statement on_submit: the letters of the exit are drafted with it. A letter
	that cannot be made does not hold up the settlement; the daily job tries again and says why on
	the Exit Request."""
	types = EXIT_LETTER_TYPES
	if doc.get("exit_request"):
		types = frappe.get_doc("Exit Request", doc.exit_request).letter_types()
	frappe.db.savepoint("exit_letters")
	try:
		make_exit_letters(doc, types)
	except Exception:
		frappe.db.rollback(save_point="exit_letters")
		frappe.clear_messages()
		frappe.log_error(title=f"Exit letters failed: {doc.name}", message=frappe.get_traceback())


def make_exit_letters(fnf, letter_types=EXIT_LETTER_TYPES) -> list:
	"""Draft the letters of a settlement that are not there yet, from their templates. An amended
	statement takes over the letters of the one it replaces."""
	replaced = _statements_replaced_by(fnf)
	employee_name = frappe.db.get_value("Employee", fnf.employee, "employee_name") or fnf.employee
	names = []
	for letter_type in letter_types:
		letter = frappe.db.get_value(
			"Appointment Letter",
			{"full_and_final_statement": ("in", [fnf.name, *replaced]), "letter_type": letter_type},
			["name", "full_and_final_statement"],
			as_dict=True,
		)
		if letter:
			if letter.full_and_final_statement != fnf.name:
				frappe.db.set_value("Appointment Letter", letter.name, "full_and_final_statement", fnf.name)
			names.append(letter.name)
			continue
		template = frappe.db.get_value("Appointment Letter Template", {"letter_type": letter_type}, "name")
		if not template:
			frappe.throw(_("There is no Appointment Letter Template for {0}.").format(_(letter_type)))
		doc = frappe.get_doc(
			{
				"doctype": "Appointment Letter",
				"applicant_name": employee_name,
				"appointment_date": fnf.relieving_date,
				"company": fnf.company,
				"appointment_letter_template": template,
				"letter_type": letter_type,
				"employee": fnf.employee,
				"full_and_final_statement": fnf.name,
			}
		)
		doc.insert(ignore_permissions=True, ignore_mandatory=True)
		names.append(doc.name)
	return names


def _statements_replaced_by(fnf) -> list:
	names, name = [], fnf.get("amended_from")
	while name and name not in names:
		names.append(name)
		name = frappe.db.get_value("Full and Final Statement", name, "amended_from")
	return names
