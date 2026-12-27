# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import re
import unicodedata
from contextlib import contextmanager

import frappe
from frappe import _, msgprint
from frappe.model.naming import make_autoname
from frappe.query_builder import Order
from frappe.query_builder.functions import Count, Sum
from frappe.utils import (
	add_days,
	ceil,
	cint,
	cstr,
	date_diff,
	flt,
	fmt_money,
	formatdate,
	get_first_day,
	get_link_to_form,
	getdate,
	rounded,
)
from frappe.utils.background_jobs import enqueue

import erpnext
from erpnext.accounts.general_ledger import make_gl_entries, make_reverse_gl_entries
from erpnext.accounts.utils import get_fiscal_year
from erpnext.controllers.accounts_controller import AccountsController
from erpnext.utilities.transaction_base import TransactionBase  # noqa: F401 (kept for back-compat)

from indian_hrms_compliance import compat
from indian_hrms_compliance.compat import agg
from indian_hrms_compliance.hr.untracked import is_untracked
from indian_hrms_compliance.hr.utils import validate_active_employee
from indian_hrms_compliance.payroll.doctype.additional_salary.additional_salary import get_additional_salaries
from indian_hrms_compliance.payroll.doctype.employee_benefit_ledger.employee_benefit_ledger import (
	create_employee_benefit_ledger_entry,
	delete_employee_benefit_ledger_entry,
)
from indian_hrms_compliance.payroll.doctype.payroll_entry.payroll_entry import (
	get_salary_withholdings,
	get_start_end_dates,
	same_pay_period,
)
from indian_hrms_compliance.payroll.doctype.payroll_period.payroll_period import (
	get_payroll_period,
	get_period_factor,
)
from indian_hrms_compliance.payroll.doctype.payroll_settings.payroll_settings import parse_weekdays
from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip_loan_utils import (
	cancel_loan_repayment_entry,
	make_loan_repayment_entry,
	process_loan_interest_accrual_and_demand,
	set_loan_repayment,
)
from indian_hrms_compliance.payroll.utils import (
	formula_functions,
	sanitize_expression,
	take_from_component,
)
from indian_hrms_compliance.utils.holiday_list import (
	get_holiday_list_ranges_for_employee,
	get_holiday_weekly_off_map,
	get_holidays_in_ranges_map,
)

# cache keys
HOLIDAYS_BETWEEN_DATES = "holidays_between_dates"
LEAVE_TYPE_MAP = "leave_type_map"
SALARY_COMPONENT_VALUES = "salary_component_values"
TAX_COMPONENTS_BY_COMPANY = "tax_components_by_company"

# Days to look outside the payroll period when hunting for the absence that flanks a
# sandwiched holiday block: the block itself can straddle a month boundary, so the
# flanking working day may sit in the previous/next period.
SANDWICH_LOOKAROUND_DAYS = 10


# The slip's own totals a row of the Salary Structure may read, by when they are
# worked out: the gross figures once the earnings are gone over, the rest once the
# deductions are. A condition or a formula that reads one is given the figure as it
# stands when its row is reached, and a row that is part of the figure changes it:
# see ``SalarySlip.calculate_net_pay``, ``settle``, ``without_own_amount`` and
# ``carry_into_totals``.
GROSS_TOTALS = ("gross_pay", "gross_wages", "bonus_advance", "gross_year_to_date")
NET_TOTALS = ("net_pay", "rounded_total", "total_deduction", "year_to_date", "month_to_date")


def _reads(names):
	return re.compile(r"\b(?:base_)?(?:" + "|".join(names) + r")\b")


# The totals a row of a table is part of: all of them for an earning; for a deduction
# the ones worked out after the deductions (gross pay stands by then).
OWN_TOTALS = {"earnings": _reads(GROSS_TOTALS + NET_TOTALS), "deductions": _reads(NET_TOTALS)}
READS_NET_TOTALS = _reads(NET_TOTALS)
READS_PAID_TO_DATE = _reads(("gross_year_to_date", "year_to_date", "month_to_date"))
# The totals that are worked out again before a table is gone over once more.
SETTLED_TOTALS = {
	"earnings": ("gross_pay", "gross_wages", "bonus_advance"),
	"deductions": ("total_deduction", "net_pay", "rounded_total"),
}
# How a row's amount sits in the totals: an earning is in gross and net pay, a
# deduction is in the deductions and out of the net pay.
OWN_SHARE = {
	"earnings": dict.fromkeys(GROSS_TOTALS + NET_TOTALS, 1) | {"total_deduction": 0},
	"deductions": dict.fromkeys(NET_TOTALS, -1) | {"total_deduction": 1},
}


# What a slip row takes over from the Salary Structure's row, or from the Salary
# Component where the structure has none.
COMPONENT_ROW_ATTRIBUTES = (
	"depends_on_payment_days",
	"salary_component",
	"abbr",
	"do_not_include_in_total",
	"do_not_include_in_accounts",
	"is_tax_applicable",
	"is_flexible_benefit",
	"accrual_component",
	"variable_based_on_taxable_salary",
	"exempted_from_income_tax",
)

# The slip's tables whose rows may link the Additional Salary that gave them: what it
# pays or deducts, and an employer's share (the hidden provisions).
TABLES_AN_ADDITIONAL_SALARY_WRITES = ("earnings", "deductions", "employer_provisions")

class SalarySlip(AccountsController):
	def before_submit(self):
		# Submission is locked to the Payroll Entry: a slip that belongs to a run
		# can only be submitted through it (the batch sets frappe.flags.via_payroll_entry).
		# A truly standalone/ad-hoc slip (no payroll_entry) may still self-submit.
		if (
			self.get("payroll_entry")
			and not frappe.flags.get("via_payroll_entry")
			and not frappe.flags.get("in_patch")
		):
			frappe.throw(
				_("Submit this run from its Payroll Entry — individual slips can't be submitted directly."),
				title=_("Submit via Payroll Entry"),
			)
	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.default_series = f"Sal Slip/{self.employee}/.#####"
		self.whitelisted_globals = formula_functions()

	def autoname(self):
		if self.has_custom_naming_series:
			return
		# Name as {FY2}/{employee}/{MM}/#### based on the pay period (start_date),
		# not the creation date. Any failure keeps the __init__ default series so a
		# slip can always be named.
		try:
			from indian_hrms_compliance.utils.naming import fy_short

			d = getdate(self.start_date)
			self.default_series = f"{fy_short(d)}/{self.employee}/{d.strftime('%m')}/.#."
		except Exception:
			frappe.log_error(title="Salary Slip autoname fallback", message=frappe.get_traceback())
		self.name = make_autoname(self.default_series)

	@property
	def has_custom_naming_series(self):
		if not hasattr(self, "__has_custom_naming_series"):
			self.__has_custom_naming_series = frappe.db.exists(
				"Property Setter",
				{
					"doc_type": "Salary Slip",
					"property": "autoname",
				},
			)

		return self.__has_custom_naming_series

	@property
	def joining_date(self):
		if not hasattr(self, "__joining_date"):
			self.__joining_date = frappe.get_cached_value(
				"Employee",
				self.employee,
				"date_of_joining",
			)

		return self.__joining_date

	@property
	def relieving_date(self):
		if not hasattr(self, "__relieving_date"):
			self.__relieving_date = frappe.get_cached_value(
				"Employee",
				self.employee,
				"relieving_date",
			)

		return self.__relieving_date

	@property
	def payroll_period(self):
		asked = (self.start_date, self.end_date, self.company)
		if getattr(self, "_payroll_period_of", None) != asked:
			self._payroll_period = get_payroll_period(*asked)
			self._payroll_period_of = asked

		return self._payroll_period

	@property
	def actual_start_date(self):
		if not hasattr(self, "__actual_start_date"):
			self.__actual_start_date = self.start_date

			if self.joining_date and getdate(self.start_date) < self.joining_date <= getdate(self.end_date):
				self.__actual_start_date = self.joining_date

		return self.__actual_start_date

	@property
	def actual_end_date(self):
		if not hasattr(self, "__actual_end_date"):
			self.__actual_end_date = self.end_date

			if self.relieving_date and getdate(self.start_date) <= self.relieving_date < getdate(
				self.end_date
			):
				self.__actual_end_date = self.relieving_date

		return self.__actual_end_date

	def validate(self):
		self.check_salary_withholding()
		self.status = self.get_status()
		validate_active_employee(self.employee)
		self.set_bank_account()
		self.validate_dates()
		self.check_existing()

		if self.payroll_frequency:
			self.get_date_details()

		if self.is_to_be_loaded():
			# get details from salary structure, with the unpaid days typed on the slip
			self.load_from_structure(lwp=self.leave_without_pay)
		else:
			self.get_working_days_details(lwp=self.leave_without_pay)

		self.set_salary_structure_assignment()
		self.calculate_net_pay()
		if self.payroll_period and not self.current_payroll_period:
			self.current_payroll_period = self.payroll_period.name
		self.validate_payroll_period_for_benefits()
		self.compute_year_to_date()
		self.compute_month_to_date()
		self.compute_component_wise_year_to_date()

		self.add_leave_balances()

		max_working_hours = frappe.db.get_single_value(
			"Payroll Settings", "max_working_hours_against_timesheet"
		)
		if max_working_hours:
			if self.salary_slip_based_on_timesheet and (self.total_working_hours > int(max_working_hours)):
				frappe.msgprint(
					_("Total working hours should not be greater than max working hours {0}").format(
						max_working_hours
					),
					alert=True,
				)

	def _set_defaults(self):
		"""Rows normally carry depends_on_payment_days from their structure row; a row
		added without one (API, import) falls back to the component's default."""
		take_from_component(self, "depends_on_payment_days")
		super()._set_defaults()

	def check_salary_withholding(self):
		withholding = get_salary_withholdings(self.start_date, self.end_date, self.employee)
		if withholding:
			self.salary_withholding = withholding[0].salary_withholding
			self.salary_withholding_cycle = withholding[0].salary_withholding_cycle
		else:
			self.salary_withholding = None

	def set_net_total_in_words(self):
		doc_currency = self.currency
		company_currency = erpnext.get_company_currency(self.company)
		total = self.net_pay if self.is_rounding_total_disabled() else self.rounded_total
		base_total = self.base_net_pay if self.is_rounding_total_disabled() else self.base_rounded_total
		self.total_in_words = compat.money_in_words(total, doc_currency)
		self.base_total_in_words = compat.money_in_words(base_total, company_currency)

	def on_update(self):
		self.publish_update()
		self.note_what_went()

	def _validate_links(self):
		"""A cancelled document cannot be linked, and the links are checked before the
		slip works itself out. What an Additional Salary cancelled since put on the slip
		goes first, or the slip could never be saved or submitted again: a draft made
		before the cancelling, a slip amended or copied after it."""
		if getattr(self, "_action", None) in ("save", "submit"):
			# the rows this save came with, before any of them goes: see ``note_what_went``
			self._as_it_came = frappe._dict(
				{
					table: [frappe._dict(d.as_dict()) for d in self.get(table)]
					for table in ("earnings", "deductions")
				}
			)
			self.drop_rows_of_cancelled_additional_salaries()
		super()._validate_links()

	def on_submit(self):
		if self.net_pay < 0:
			frappe.throw(_("Net Pay cannot be less than 0"))
		else:
			self.set_status()
			self.update_status(self.name)

			make_loan_repayment_entry(self)

			# Post this slip's own GL directly on submit — Dr salary expense,
			# Cr statutory payables / Employee Advances, Cr Payroll Payable (net),
			# plus employer provisions. No separate accrual Journal Entry.
			self.create_gl_entries()

			# Recovery of an Employee Advance is only real now — when the slip
			# carrying the deduction is submitted — not when the Additional
			# Salary was created. Runs after the GL, which writes the recovery's
			# Advance Payment Ledger row the advance is rebuilt from.
			self._update_recovered_advances()
			self.create_benefits_ledger_entry()

			if not frappe.flags.via_payroll_entry and not frappe.flags.in_patch:
				# Ad-hoc slips (not submitted through the Payroll Entry batch) email
				# themselves; the batch path emails via payroll_entry.email_salary_slip.
				email_salary_slip = cint(
					frappe.db.get_single_value("Payroll Settings", "email_salary_slip_to_employee")
				)
				if email_salary_slip:
					# Emailing the slip is optional — a PDF/mail-infra failure
					# (e.g. wkhtmltopdf can't resolve the site host to fetch print
					# assets) must never roll back the payroll submission.
					try:
						self.email_salary_slip()
					except Exception:
						frappe.log_error(
							title="Salary Slip email failed on submit", message=frappe.get_traceback()
						)
						frappe.msgprint(
							_("Salary Slip submitted, but emailing it to the employee failed (PDF/email issue). See Error Log."),
							indicator="orange",
							alert=True,
						)

		self.update_payment_status_for_gratuity_and_leave_encashment()

	def create_gl_entries(self, cancel: bool = False):
		"""Post this slip's GL directly (or reverse on cancel) — replaces the
		run-level accrual Journal Entry. Each slip is its own accounting voucher,
		so submit = ledger posted, cancel = ledger reversed atomically."""
		if cancel:
			# Reverse the rows ACTUALLY posted for this voucher — never a freshly
			# recomputed map. The split/cost-centre is derived from live external
			# data (Salary Structure Assignment) that could drift between submit and
			# cancel; reversing the stored rows keeps the ledger exactly net-zero.
			make_reverse_gl_entries(
				gl_entries=self._posted_gl_entries() or None,
				voucher_type=self.doctype,
				voucher_no=self.name,
			)
			return
		gl = self.get_gl_entries()
		if gl:
			make_gl_entries(gl, merge_entries=False)

	def _posted_gl_entries(self):
		"""The GL rows this slip posted, locked, exactly as make_reverse_gl_entries would
		load them — with advance-recovery rows re-tagged with advance_voucher_type/no.
		GL Entry does not store those two fields, and ERPNext needs them on the reversal
		to unlink the recovery's Advance Payment Ledger row."""
		gle = frappe.qb.DocType("GL Entry")
		rows = (
			frappe.qb.from_(gle)
			.select("*")
			.where(gle.voucher_type == self.doctype)
			.where(gle.voucher_no == self.name)
			.where(gle.is_cancelled == 0)
			.for_update()
		).run(as_dict=True)
		for row in rows:
			if row.against_voucher_type == "Employee Advance" and row.against_voucher:
				row.advance_voucher_type = row.against_voucher_type
				row.advance_voucher_no = row.against_voucher
		return rows

	def make_gl_entries(self, cancel: bool = False):
		"""Entry point for ERPNext's Repost Accounting Ledger (Salary Slip is listed
		in repost_allowed_doctypes): cancel=1 reverses the posted rows, then a plain
		call re-posts from the slip's current rows."""
		self.create_gl_entries(cancel=cancel)

	def get_gl_entries(self):
		"""Reproduce, per slip, what the accrual JE did in aggregate:
		Dr each earning's expense account; Cr each deduction's payable account;
		Cr Employee Advances for advance-recovery rows; Cr Payroll Payable (net),
		party = employee, linked to this slip; and a self-balancing Dr expense /
		Cr payable pair for employer statistical components (Employer PF/ESI/
		Gratuity) at the default cost center. Amounts are company currency
		(× exchange_rate)."""
		# Post the net to the SAME payable account the bank entry will later debit.
		# For a run, that is the Payroll Entry's own payable account (a user-editable
		# field that only defaults from the Company); fall back to the Company default
		# for truly ad-hoc slips. If they diverge the two sides never net — so source
		# it from the run when the slip belongs to one.
		payable_account = None
		if self.payroll_entry:
			payable_account = frappe.db.get_value(
				"Payroll Entry", self.payroll_entry, "payroll_payable_account"
			)
		if not payable_account:
			payable_account = frappe.db.get_value(
				"Company", self.company, "default_payroll_payable_account"
			)
		if not payable_account:
			frappe.throw(_("Set the Default Payroll Payable Account in Company {0}.").format(self.company))

		ex = flt(self.exchange_rate) or 1.0
		# get_gl_dict reads self.conversion_rate to fill the *_in_transaction_currency
		# columns; the slip only has exchange_rate. Expose it so those columns are
		# correct (base = txn × ex ⇒ txn = base / ex) and can never be None-blocked
		# on a foreign-currency slip.
		self.conversion_rate = ex
		default_cc = self._gl_default_cost_center()
		cost_centers = self._gl_cost_centers()
		gl = []
		payable = 0.0  # running net → credited to Payroll Payable

		# Earnings → Dr expense (skip statistical + only-tax-impact flexi benefits).
		for e in self.earnings:
			if self._gl_is_statistical(e.salary_component) or self._gl_only_tax_impact(e.salary_component):
				continue
			if not self._gl_hits_accounts(e):
				continue
			amt = flt(flt(e.amount) * ex, 2)
			if not amt:
				continue
			acct = self.get_salary_component_account(e.salary_component)
			for cc, a in self._gl_split(amt, cost_centers):
				if a:
					gl.append(self._gl_row(acct, debit=a, cost_center=cc, against=payable_account))
			# The split lines sum EXACTLY to amt (last line absorbs the rounding
			# residual), so the payable stays the unsplit component total — total Dr
			# == total Cr, AND the net equals what the bank entry later debits.
			payable += amt

		# Deductions → Cr payable, or Cr Employee Advances for recovery rows.
		for d in self.deductions:
			if self._gl_is_statistical(d.salary_component) or not self._gl_hits_accounts(d):
				continue
			amt = flt(flt(d.amount) * ex, 2)
			if not amt:
				continue
			advance = self._gl_advance_ref(d)
			acct = self._gl_advance_account(advance) or self.get_salary_component_account(d.salary_component)
			for cc, a in self._gl_split(amt, cost_centers):
				if not a:
					continue
				if advance:
					# advance_voucher_* makes ERPNext write the Advance Payment Ledger
					# row that Employee Advance rebuilds its returned amount from.
					gl.append(self._gl_row(acct, credit=a, cost_center=cc, against=payable_account,
						party_type="Employee", party=self.employee,
						against_voucher_type="Employee Advance", against_voucher=advance, is_advance="Yes",
						advance_voucher_type="Employee Advance", advance_voucher_no=advance))
				else:
					gl.append(self._gl_row(acct, credit=a, cost_center=cc, against=payable_account))
			payable -= amt

		# Net → Cr Payroll Payable. Mirror the bank entry exactly so the two net:
		# same account (resolved above), and a party ONLY in employee-wise mode
		# (the bank debit is party-less otherwise). No against_voucher — this is a
		# plain Current Liability (account_type is forbidden on it), so netting is by
		# account balance, and the bank side keys to the Payroll Entry, not the slip.
		payable = flt(payable, 2)
		if payable:
			party_args = {}
			if cint(frappe.db.get_single_value(
				"Payroll Settings", "process_payroll_accounting_entry_based_on_employee"
			)):
				party_args = {"party_type": "Employee", "party": self.employee}
			gl.append(self._gl_row(payable_account, credit=payable, cost_center=default_cc, **party_args))

		# Employer provisions (statistical): self-balancing Dr/Cr, single cost center.
		# Shown ones sit in earnings as info rows; hidden ones in employer_provisions.
		# The employer's welfare fund share is one of them whatever its Salary Component
		# says: the state's rules write it as a row that is neither pay nor in the totals.
		welfare = self._gl_employer_welfare_component()
		for e in list(self.earnings) + list(self.get("employer_provisions") or []):
			if not self._gl_is_employer_provision(e, welfare):
				continue
			amt = flt(flt(e.amount) * ex, 2)
			if not amt:
				continue
			mapping = frappe.db.get_value(
				"Salary Component Account",
				{"parent": e.salary_component, "company": self.company},
				["account", "payable_account"], as_dict=True,
			)
			if not (mapping and mapping.account and mapping.payable_account):
				continue
			gl.append(self._gl_row(mapping.account, debit=amt, cost_center=default_cc, against=mapping.payable_account))
			gl.append(self._gl_row(mapping.payable_account, credit=amt, cost_center=default_cc, against=mapping.account))

		return gl

	def _gl_row(self, account, debit=0.0, credit=0.0, cost_center=None, against=None,
		party_type=None, party=None, against_voucher_type=None, against_voucher=None, is_advance=None,
		advance_voucher_type=None, advance_voucher_no=None):
		args = {
			"account": account,
			"debit": flt(debit),
			"credit": flt(credit),
			"debit_in_account_currency": flt(debit),
			"credit_in_account_currency": flt(credit),
			"cost_center": cost_center,
			"against": against,
		}
		if party_type:
			args.update({"party_type": party_type, "party": party})
		if against_voucher:
			args.update({"against_voucher_type": against_voucher_type, "against_voucher": against_voucher})
		if is_advance:
			args["is_advance"] = is_advance
		if advance_voucher_no:
			args.update({"advance_voucher_type": advance_voucher_type, "advance_voucher_no": advance_voucher_no})
		return self.get_gl_dict(args, item=self)

	def _gl_split(self, amt, cost_centers):
		"""Split amt across cost centers by percentage, rounding each line to 2 dp
		and plugging the LAST line with the residual so the lines sum EXACTLY to amt.
		Keeps the slip's GL balanced AND the net payable equal to the un-split total
		the bank entry debits (so Payroll Payable clears to zero). Returns [(cc, a)]."""
		items = list(cost_centers.items())
		out = []
		running = 0.0
		for i, (cc, pct) in enumerate(items):
			if i == len(items) - 1:
				a = flt(amt - running, 2)  # last line absorbs the rounding residual
			else:
				a = flt(amt * pct / 100.0, 2)
				running += a
			out.append((cc, a))
		return out

	def get_salary_component_account(self, salary_component):
		account = frappe.db.get_value(
			"Salary Component Account", {"parent": salary_component, "company": self.company}, "account", cache=True
		)
		if not account:
			from frappe.utils import get_link_to_form

			frappe.throw(
				_("Please set account in Salary Component {0}").format(
					get_link_to_form("Salary Component", salary_component)
				)
			)
		return account

	def _gl_is_statistical(self, component):
		return bool(frappe.get_cached_value("Salary Component", component, "statistical_component"))

	def _gl_is_employer_provision(self, row, welfare=None):
		"""An employer's contribution: booked as its cost against what it owes, never
		as pay. ``welfare``: the mapped employer's welfare fund component, whose row is
		neither pay nor in the totals whether or not the component is statistical."""
		return self._gl_is_statistical(row.salary_component) or (
			row.salary_component == welfare and not self._gl_hits_accounts(row)
		)

	def _gl_employer_welfare_component(self):
		from indian_hrms_compliance.hr.doctype.statutory_component_mapping.statutory_component_mapping import (
			get_mapping_for_company,
		)

		return (get_mapping_for_company(self.company) or {}).get("lwf_employer_component")

	def _gl_only_tax_impact(self, component):
		fb, oti = frappe.get_cached_value(
			"Salary Component", component, ["is_flexible_benefit", "only_tax_impact"]
		)
		return bool(cint(fb) and cint(oti))

	def _gl_hits_accounts(self, row):
		# Same filter the accrual used: rows counted in the total always post; a
		# do-not-include-in-total row posts only if still flagged to hit accounts.
		# Read the flag from the slip ROW (as the accrual/bank entry do), not the
		# component template — the row may have been edited independently.
		if not cint(row.get("do_not_include_in_total")):
			return True
		return not cint(row.get("do_not_include_in_accounts"))

	def _gl_advance_ref(self, deduction_row):
		if not deduction_row.get("additional_salary"):
			return None
		ref = frappe.db.get_value(
			"Additional Salary", deduction_row.additional_salary, ["ref_doctype", "ref_docname"], as_dict=True
		)
		if ref and ref.ref_doctype == "Employee Advance" and ref.ref_docname:
			return ref.ref_docname
		return None

	def _gl_advance_account(self, advance: str | None) -> str | None:
		"""Where the advance was booked when it was paid: only there does its recovery settle it,
		whatever account the Salary Component names. None in another currency than the company's."""
		account = advance and frappe.db.get_value("Employee Advance", advance, "advance_account")
		if account and frappe.get_cached_value("Account", account, "account_currency") == (
			frappe.get_cached_value("Company", self.company, "default_currency")
		):
			return account
		return None

	def _gl_default_cost_center(self):
		# Match the accrual's fallback chain: Employee → Department → Company.
		cc = frappe.get_cached_value("Employee", self.employee, "payroll_cost_center")
		if not cc:
			department = frappe.get_cached_value("Employee", self.employee, "department")
			if department:
				cc = frappe.get_cached_value("Department", department, "payroll_cost_center")
		return cc or frappe.get_cached_value("Company", self.company, "cost_center")

	def _gl_cost_centers(self):
		"""Employee cost-center split (Salary Structure Assignment → Employee Cost
		Center rows), else the default. Returns {cost_center: percentage}. Picks the
		LATEST assignment effective on or before the slip's end date — matching the
		accrual — so a salary revision doesn't grab an arbitrary older split."""
		assignment = (
			frappe.db.get_value(
				"Salary Structure Assignment",
				{
					"employee": self.employee,
					"salary_structure": self.salary_structure,
					"docstatus": 1,
					"from_date": ("<=", self.end_date),
				},
				"name",
				order_by="from_date desc",
			)
			if self.salary_structure
			else None
		)
		rows = (
			frappe.get_all("Employee Cost Center", filters={"parent": assignment}, fields=["cost_center", "percentage"])
			if assignment
			else []
		)
		cc = {r.cost_center: r.percentage for r in rows}
		return cc or {self._gl_default_cost_center(): 100}

	def update_payment_status_for_gratuity_and_leave_encashment(self):
		additional_salary_docs = frappe.db.get_all(
			"Additional Salary",
			filters={
				"payroll_date": ("between", [self.start_date, self.end_date]),
				"employee": self.employee,
				"ref_doctype": ["in", ["Gratuity", "Leave Encashment"]],
				"docstatus": 1,
			},
			fields=["ref_doctype", "ref_docname", "name"],
		)

		if not additional_salary_docs:
			return

		status = "Paid" if self.docstatus == 1 else "Unpaid"
		earnings = {entry.additional_salary for entry in self.earnings}

		for additional_salary in additional_salary_docs:
			if additional_salary.name in earnings:
				frappe.db.set_value(
					additional_salary.ref_doctype, additional_salary.ref_docname, "status", status
				)

	def on_cancel(self):
		# Let the framework's link-check ignore the ledger rows this slip owns, so
		# cancel can reverse them instead of being blocked.
		self.ignore_linked_doctypes = ("GL Entry", "Payment Ledger Entry", "Advance Payment Ledger Entry")
		self.set_status()
		self.update_status()
		self.update_payment_status_for_gratuity_and_leave_encashment()
		# Reverse this slip's own GL, then its advance recovery — atomically.
		self.create_gl_entries(cancel=True)
		self._update_recovered_advances(cancel=True)
		delete_employee_benefit_ledger_entry("salary_slip", self.name)

		cancel_loan_repayment_entry(self)
		self.publish_update()

	def validate_payroll_period_for_benefits(self):
		"""Accruals and their payouts are tracked per Payroll Period in the Employee
		Benefit Ledger. Without a period they would be held back from pay and recorded
		nowhere, so stop here instead."""
		components = getattr(self, "benefit_ledger_components", None)
		if not components or self.payroll_period:
			return
		frappe.throw(
			_(
				"No Payroll Period covers {0} to {1} for company {2}. Create one: {3} are accrued or paid out through the Employee Benefit Ledger, which is kept per payroll period."
			).format(
				formatdate(self.start_date),
				formatdate(self.end_date),
				frappe.bold(self.company),
				", ".join(sorted({frappe.bold(c["salary_component"]) for c in components})),
			),
			title=_("Payroll Period Missing"),
		)

	def create_benefits_ledger_entry(self):
		"""Record this slip's benefit accruals and payouts (flexible benefits, accrual
		components, benefit-claim payouts) in the Employee Benefit Ledger."""
		if getattr(self, "benefit_ledger_components", None) and self.payroll_period:
			create_employee_benefit_ledger_entry(
				self,
				{
					"payroll_period": self.payroll_period.name,
					"benefit_ledger_components": self.benefit_ledger_components,
					"benefit_details_parent": getattr(self, "benefit_details_parent", None),
					"benefit_details_doctype": getattr(self, "benefit_details_doctype", None),
				},
			)

	def _update_recovered_advances(self, cancel: bool = False):
		"""Reflect advance-recovery deductions on this slip against the linked
		Employee Advance — on slip submit (add to return_amount) or cancel
		(reverse). A recovery deduction is a Salary Detail row whose source
		Additional Salary points at an Employee Advance. Uses the ACTUAL amount
		deducted on the slip, so partial/prorated recoveries are exact.

		Where ERPNext keeps an Advance Payment Ledger row for the slip's recovery GL
		row (see compat.ledger_tracks_gl_advances), the advance is rebuilt from that
		ledger, as every other advance event rebuilds it. Adding to return_amount by
		hand there would be thrown away by the next rebuild (a cash return, a new
		payment), and the employee would look as if they still owed the amount."""
		from_ledger = compat.ledger_tracks_gl_advances()
		rebuild = set()
		for d in self.get("deductions") or []:
			if not d.get("additional_salary"):
				continue
			ref = frappe.db.get_value(
				"Additional Salary", d.additional_salary, ["ref_doctype", "ref_docname"], as_dict=True
			)
			if not ref or ref.ref_doctype != "Employee Advance" or not ref.ref_docname:
				continue
			if not frappe.db.exists("Employee Advance", ref.ref_docname):
				continue
			if from_ledger:
				rebuild.add(ref.ref_docname)
				continue
			advance = frappe.get_doc("Employee Advance", ref.ref_docname)
			delta = -flt(d.amount) if cancel else flt(d.amount)
			advance.db_set("return_amount", flt(advance.return_amount) + delta, update_modified=False)
			advance.set_status(update=True)

		for name in rebuild:
			frappe.get_doc("Employee Advance", name).set_total_advance_paid()

	def publish_update(self):
		employee_user = frappe.db.get_value("Employee", self.employee, "user_id", cache=True)
		frappe.publish_realtime(
			event="indian_hrms_compliance:update_salary_slips",
			message={"employee": self.employee},
			user=employee_user,
			after_commit=True,
		)

	def on_trash(self):
		from frappe.model.naming import revert_series_if_last

		if not self.has_custom_naming_series:
			revert_series_if_last(self.default_series, self.name)

		# The slip now owns its GL / ledger rows (posted directly on submit). On
		# cancel they were reversed (net zero) but the rows persist with docstatus 1,
		# which the dynamic-link check would treat as a live link and block deletion.
		# A Payroll Entry cancel cancels then DELETES each slip, so purge this slip's
		# own ledger rows here (it is Draft — no rows — or Cancelled — reversed rows).
		for dt in ("GL Entry", "Payment Ledger Entry", "Advance Payment Ledger Entry"):
			frappe.db.delete(dt, {"voucher_type": "Salary Slip", "voucher_no": self.name})
		delete_employee_benefit_ledger_entry("salary_slip", self.name)

	def get_status(self):
		if self.docstatus == 2:
			return "Cancelled"
		else:
			if self.salary_withholding:
				return "Withheld"
			elif self.docstatus == 0:
				return "Draft"
			elif self.docstatus == 1:
				# Preserve "Paid" (set by the payment Journal Entry) across any
				# re-validation of a submitted slip; a bank/cash payment marks it
				# Paid and its cancellation reverts it to Submitted.
				return "Paid" if self.status == "Paid" else "Submitted"

	def validate_dates(self):
		self.validate_from_to_dates("start_date", "end_date")

		if not self.joining_date:
			frappe.throw(
				_("Please set the Date Of Joining for employee {0}").format(frappe.bold(self.employee_name))
			)

		if date_diff(self.end_date, self.joining_date) < 0:
			frappe.throw(_("Cannot create Salary Slip for Employee joining after Payroll Period"))

		if self.relieving_date and date_diff(self.relieving_date, self.start_date) < 0:
			frappe.throw(_("Cannot create Salary Slip for Employee who has left before Payroll Period"))

	def is_rounding_total_disabled(self):
		return cint(frappe.db.get_single_value("Payroll Settings", "disable_rounded_total"))

	def check_existing(self):
		if not self.salary_slip_based_on_timesheet:
			ss = frappe.qb.DocType("Salary Slip")
			ret_exist = (
				frappe.qb.from_(ss)
				.select(ss.name)
				.where(
					same_pay_period(ss, self.start_date, self.end_date, self.payroll_frequency)
					& (ss.docstatus != 2)
					& (ss.employee == self.employee)
					& (ss.name != (self.name or ""))
				)
				.limit(1)
			).run()

			if ret_exist:
				frappe.throw(
					_("Salary Slip of employee {0} already created for this period").format(self.employee)
					+ ": "
					+ get_link_to_form("Salary Slip", ret_exist[0][0])
				)
		else:
			for data in self.timesheets:
				if frappe.db.get_value("Timesheet", data.time_sheet, "status") == "Payrolled":
					frappe.throw(
						_("Salary Slip of employee {0} already created for time sheet {1}").format(
							self.employee, data.time_sheet
						)
					)

	def get_date_details(self):
		if not self.end_date:
			date_details = get_start_end_dates(self.payroll_frequency, self.start_date or self.posting_date)
			self.start_date = date_details.start_date
			self.end_date = date_details.end_date

	def is_to_be_loaded(self):
		"""A slip without a row, never worked out: its days and rows are loaded from
		the leave records and the Salary Structure.

		A stored slip may be without a row because nothing is payable (unpaid leave
		typed for every day). Loaded anew, it would lose the days typed on it and pay
		in full at its next save, or as it is submitted: it is worked out as it is,
		and its rows are written again by whatever gives them."""
		if len(self.get("earnings")) or len(self.get("deductions")):
			return False
		return self.is_new() or not self.salary_structure

	@frappe.whitelist()
	def get_emp_and_working_day_details(self):
		"""First time, load all the components from salary structure"""
		# asked for by the form when the employee or the dates change: the unpaid days
		# are those of the leave records, whatever was typed for the slip before
		self.load_from_structure()

	def load_from_structure(self, lwp=None):
		"""``lwp``: unpaid days typed on a slip that is saved for the first time. They
		stand as on any later save: without them, a new slip with unpaid leave typed
		for every day (no row left on the form) would be saved paying in full."""
		if self.employee:
			self.set("earnings", [])
			self.set("deductions", [])
			if hasattr(self, "loans"):
				self.set("loans", [])

			if self.payroll_frequency:
				self.get_date_details()

			self.validate_dates()

			# getin leave details; the structure works the days out again as it is pulled
			# (``process_salary_structure``), with the same typed days
			self._lwp_typed = lwp
			self.get_working_days_details(lwp=lwp)
			struct = self.check_sal_struct()

			if struct:
				self.set_salary_structure_doc()
				self.salary_slip_based_on_timesheet = (
					self._salary_structure_doc.salary_slip_based_on_timesheet or 0
				)
				self.set_time_sheet()
				self.pull_sal_struct()

			process_loan_interest_accrual_and_demand(self)

	def set_time_sheet(self):
		if self.salary_slip_based_on_timesheet:
			self.set("timesheets", [])

			Timesheet = frappe.qb.DocType("Timesheet")
			timesheets = (
				frappe.qb.from_(Timesheet)
				.select(Timesheet.star)
				.where(
					(Timesheet.employee == self.employee)
					& (Timesheet.start_date.between(self.start_date, self.end_date))
					& (
						(Timesheet.status == "Submitted")
						| (Timesheet.status == "Billed")
						| (Timesheet.status == "Partially Billed")
					)
				)
			).run(as_dict=1)

			for data in timesheets:
				self.append("timesheets", {"time_sheet": data.name, "working_hours": data.total_hours})

	def check_sal_struct(self):
		ss = frappe.qb.DocType("Salary Structure")
		ssa = frappe.qb.DocType("Salary Structure Assignment")

		query = (
			frappe.qb.from_(ssa)
			.join(ss)
			.on(ssa.salary_structure == ss.name)
			.select(ssa.salary_structure)
			.where(
				(ssa.docstatus == 1)
				& (ss.docstatus == 1)
				& (ss.is_active == "Yes")
				& (ssa.employee == self.employee)
				# the one the slip is worked out with (``set_salary_structure_assignment``): a
				# raise that begins inside the period counts from the next slip
				& (ssa.from_date <= self.actual_start_date)
			)
			.orderby(ssa.from_date, order=Order.desc)
			.limit(1)
		)

		if not self.salary_slip_based_on_timesheet and self.payroll_frequency:
			query = query.where(ss.payroll_frequency == self.payroll_frequency)

		st_name = query.run()

		if st_name:
			self.salary_structure = st_name[0][0]
			return self.salary_structure

		else:
			self.salary_structure = None
			frappe.msgprint(
				_("No active or default Salary Structure found for employee {0} for the given dates").format(
					self.employee
				),
				title=_("Salary Structure Missing"),
			)

	def pull_sal_struct(self):
		from indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure import build_salary_slip

		if self.salary_slip_based_on_timesheet:
			self.salary_structure = self._salary_structure_doc.name
			self.hour_rate = self._salary_structure_doc.hour_rate
			self.base_hour_rate = flt(self.hour_rate) * flt(self.exchange_rate)
			self.total_working_hours = sum([d.working_hours or 0.0 for d in self.timesheets]) or 0.0
			wages_amount = self.hour_rate * self.total_working_hours

			self.add_earning_for_hourly_wages(self, self._salary_structure_doc.salary_component, wages_amount)

		build_salary_slip(self._salary_structure_doc.name, self)

	def get_working_days_details(self, lwp=None, for_preview=0, lwp_days_corrected=None):
		payroll_settings = frappe.get_cached_value(
			"Payroll Settings",
			None,
			(
				"payroll_based_on",
				"include_holidays_in_total_working_days",
				"consider_marked_attendance_on_holidays",
				"daily_wages_fraction_for_half_day",
				"consider_unmarked_attendance_as",
				"apply_sandwich_rule",
				"sandwich_rule_trigger",
				"sandwich_rule_flanks",
				"sandwich_rule_applies_to",
				"max_sandwiched_days",
				"sandwich_exempt_weekdays",
			),
			as_dict=1,
		)

		consider_marked_attendance_on_holidays = (
			payroll_settings.include_holidays_in_total_working_days
			and payroll_settings.consider_marked_attendance_on_holidays
		)

		daily_wages_fraction_for_half_day = flt(payroll_settings.daily_wages_fraction_for_half_day) or 0.5

		working_days = date_diff(self.end_date, self.start_date) + 1
		self.sandwich_days = 0.0
		if for_preview:
			self.total_working_days = working_days
			self.payment_days = working_days
			return

		holidays = self.get_holidays_for_employee(self.start_date, self.end_date)
		working_days_list = [add_days(getdate(self.start_date), days=day) for day in range(0, working_days)]

		if not cint(payroll_settings.include_holidays_in_total_working_days):
			working_days_list = [i for i in working_days_list if i not in holidays]

			working_days -= len(holidays)
			if working_days < 0:
				frappe.throw(_("There are more holidays than working days this month."))

		if not payroll_settings.payroll_based_on:
			frappe.throw(_("Please set Payroll based on in Payroll settings"))

		if payroll_settings.payroll_based_on == "Attendance":
			actual_lwp, absent = self.calculate_lwp_ppl_and_absent_days_based_on_attendance(
				holidays, daily_wages_fraction_for_half_day, consider_marked_attendance_on_holidays
			)
			self.absent_days = absent
		else:
			actual_lwp = self.calculate_lwp_or_ppl_based_on_leave_application(
				holidays, working_days_list, daily_wages_fraction_for_half_day
			)

		if not lwp:
			lwp = actual_lwp
		elif lwp != actual_lwp:
			frappe.msgprint(
				_("Leave Without Pay does not match with approved {} records").format(
					payroll_settings.payroll_based_on
				)
			)

		self.leave_without_pay = lwp
		self.total_working_days = working_days
		self.set_day_summary(holidays)

		payment_days = self.get_payment_days(payroll_settings.include_holidays_in_total_working_days)

		# Day-equivalents of UNNOTIFIED absence (marked Absent / unmarked-as-Absent /
		# half-day Absent) — i.e. an absence with NO leave application. These carry
		# the per-company unauthorised-absence penalty; LWP (a filed unpaid leave)
		# is deliberately excluded and stays 1:1.
		self.absence_penalty_days = 0.0
		unnotified_absent = 0.0
		if flt(payment_days) > flt(lwp):
			self.payment_days = flt(payment_days) - flt(lwp)

			if payroll_settings.payroll_based_on == "Attendance":
				self.payment_days -= flt(absent)
				unnotified_absent += flt(absent)

			consider_unmarked_attendance_as = payroll_settings.consider_unmarked_attendance_as or "Present"

			if payroll_settings.payroll_based_on == "Attendance":
				# a person whose attendance is not tracked has every unmarked day paid (SOP HR-03)
				if consider_unmarked_attendance_as == "Absent" and not is_untracked(self.employee):
					unmarked_days = self.get_unmarked_days(
						payroll_settings.include_holidays_in_total_working_days, holidays
					)
					self.absent_days += unmarked_days  # will be treated as absent
					self.payment_days -= unmarked_days
					unnotified_absent += flt(unmarked_days)
				half_absent_days = self.get_half_absent_days(
					consider_marked_attendance_on_holidays,
					holidays,
				)
				self.absent_days += half_absent_days * daily_wages_fraction_for_half_day
				self.payment_days -= half_absent_days * daily_wages_fraction_for_half_day
				unnotified_absent += flt(half_absent_days) * daily_wages_fraction_for_half_day

			# Unauthorised-absence penalty: dock unnotified absence at the company's
			# factor (>1) instead of 1:1. The extra beyond the day itself is
			# (factor - 1) per unnotified day, shown separately as absence_penalty_days
			# so the slip still reconciles (Working - LWP - Absent - Penalty = Payment).
			penalty_factor = self._get_unauthorised_absence_factor()
			if penalty_factor > 1 and unnotified_absent:
				self.absence_penalty_days = flt(unnotified_absent) * (penalty_factor - 1.0)
				self.payment_days = max(flt(self.payment_days) - flt(self.absence_penalty_days), 0.0)
		else:
			self.payment_days = 0

		# Sandwich rule: a holiday (or weekly off) block flanked by unpaid absence is
		# itself unpaid. Docked separately from LWP/Absent so the slip still explains
		# itself, and floored at 0 like every other deduction above.
		if flt(self.payment_days) > 0:
			self.sandwich_days = self._get_sandwiched_holiday_days(holidays, payroll_settings)
			if self.sandwich_days:
				self.payment_days = max(flt(self.payment_days) - flt(self.sandwich_days), 0.0)

		# Company grace / full-day increment: extra paid days granted via Additional
		# Salary (Grace Days) for this employee this period, added on top of the
		# computed payment days. total_working_days is left untouched, so each grace
		# day pays exactly one extra day across every payment-days-dependent
		# component (e.g. 28/27 of the monthly amount) — a full day's salary, all
		# components included, without editing attendance. Sourced from Additional
		# Salary so day-grants and component-amount grants share one pre-payroll
		# workflow; the slip field just displays the total that was applied.
		self.grace_days = self._get_granted_grace_days()
		if flt(self.grace_days) > 0:
			self.payment_days = flt(self.payment_days) + flt(self.grace_days)

		# Arrear previews of a past month add back the LWP days a submitted Payroll
		# Correction already reversed, so the difference is not paid twice.
		if lwp_days_corrected and flt(lwp_days_corrected) > 0:
			if verify_lwp_days_corrected(self.employee, self.start_date, self.end_date, lwp_days_corrected):
				self.payment_days = min(
					flt(self.payment_days) + flt(lwp_days_corrected), flt(self.total_working_days)
				)

	def _get_unauthorised_absence_factor(self) -> float:
		"""Per-company multiplier for UNNOTIFIED absence (marked/unmarked Absent with
		no leave application). 1.0 (default / unset) = no penalty, docked 1:1; e.g.
		1.5 docks 1.5 days per unnotified absent day. Defensive: 1.0 if the company
		or the field is missing."""
		if not self.company or not frappe.get_meta("Company").has_field(
			"unauthorised_absence_penalty_factor"
		):
			return 1.0
		return (
			flt(frappe.db.get_value("Company", self.company, "unauthorised_absence_penalty_factor"))
			or 1.0
		)

	def _get_granted_grace_days(self) -> float:
		"""Total Grace Days granted to this employee for the period via Additional
		Salary (the days-only 'full-day increment' grant). Mirrors the period logic
		of get_additional_salaries (recurring window OR payroll_date in period).
		Defensive: 0 if the field isn't installed yet."""
		if not frappe.get_meta("Additional Salary").has_field("grace_days"):
			return 0.0
		from frappe.query_builder import Criterion

		add_sal = frappe.qb.DocType("Additional Salary")
		rows = (
			frappe.qb.from_(add_sal)
			.select(add_sal.grace_days)
			.where(
				(add_sal.employee == self.employee)
				& (add_sal.docstatus == 1)
				& (add_sal.approval_status == "Approved")
				& (add_sal.disabled == 0)
				& (add_sal.grace_days > 0)
			)
			.where(
				Criterion.any(
					[
						Criterion.all(
							[
								add_sal.is_recurring == 1,
								add_sal.from_date <= self.end_date,
								add_sal.to_date >= self.end_date,
							]
						),
						Criterion.all(
							[
								add_sal.is_recurring == 0,
								add_sal.payroll_date[self.start_date : self.end_date],
							]
						),
					]
				)
			)
			.run(as_dict=True)
		)
		return sum(flt(r.grace_days) for r in rows)

	def set_day_summary(self, holidays: list):
		"""Weekly offs, other holidays and paid leave in the pay period, shown next to
		Working Days and Payment Days so the slip explains every day of the month."""
		from indian_hrms_compliance.hr.day_counts import count_holidays, get_employee_holidays

		holiday_map = get_employee_holidays({self.employee: self.company}, self.start_date, self.end_date)
		self.weekly_off_days, self.holiday_days = count_holidays(
			holiday_map.get(self.employee), self.start_date, self.end_date
		)
		self.paid_leave_days = self._get_paid_leave_days(holidays)

	def _get_paid_leave_days(self, holidays: list) -> float:
		"""Approved paid leave inside the period and the employee's service; a half
		day counts 0.5. Holidays inside a leave count only if the leave type
		includes holidays, as in the leave balance."""
		LeaveApplication = frappe.qb.DocType("Leave Application")
		LeaveType = frappe.qb.DocType("Leave Type")
		leaves = (
			frappe.qb.from_(LeaveApplication)
			.inner_join(LeaveType)
			.on(LeaveType.name == LeaveApplication.leave_type)
			.select(
				LeaveApplication.from_date,
				LeaveApplication.to_date,
				LeaveApplication.half_day,
				LeaveApplication.half_day_date,
				LeaveType.include_holiday,
			)
			.where(
				(LeaveApplication.employee == self.employee)
				& (LeaveApplication.docstatus == 1)
				& (LeaveApplication.status == "Approved")
				& (LeaveType.is_lwp == 0)
				& (LeaveType.is_ppl == 0)
				& (LeaveApplication.from_date <= self.end_date)
				& (LeaveApplication.to_date >= self.start_date)
			)
			.run(as_dict=True)
		)
		holiday_dates = {getdate(day) for day in holidays or []}
		first = max(getdate(self.start_date), getdate(self.joining_date or self.start_date))
		last = min(getdate(self.end_date), getdate(self.relieving_date or self.end_date))
		days = 0.0
		for leave in leaves:
			day = max(getdate(leave.from_date), first)
			while day <= min(getdate(leave.to_date), last):
				if leave.include_holiday or day not in holiday_dates:
					half = cint(leave.half_day) and (
						getdate(leave.half_day_date or leave.from_date) == day or leave.from_date == leave.to_date
					)
					days += 0.5 if half else 1
				day = add_days(day, 1)
		return flt(days)

	def get_holiday_weekly_offs(self, holiday_list, start_date, end_date) -> dict:
		"""{holiday_date: is_weekly_off} — shares the holiday cache bucket (and so its
		invalidation) with get_holidays_for_employee, under its own key prefix."""
		key = f"weekly_off_map:{holiday_list}:{start_date}:{end_date}"
		holiday_map = frappe.cache().hget(HOLIDAYS_BETWEEN_DATES, key)

		if holiday_map is None:
			holiday_map = get_holiday_weekly_off_map(holiday_list, start_date, end_date)
			frappe.cache().hset(HOLIDAYS_BETWEEN_DATES, key, holiday_map)

		return holiday_map

	def _get_sandwiched_holiday_days(self, holidays: list | None, payroll_settings) -> float:
		"""Sandwich rule — a holiday flanked by unpaid absence is itself unpaid.

		Classic Indian shop-floor policy: take Friday and Monday off and you lose the
		Saturday/Sunday in between too. It is company policy, not statute, so every
		knob lives in Payroll Settings and the whole thing is off by default.

		Contiguous holidays are treated as one block, so the flanks are the working
		days immediately before and after the *run* (Fri/Mon around a Sat+Sun weekend),
		and the flank hunt reaches outside the payroll period — a block can straddle a
		month boundary. Only holidays that fall inside this slip's period are docked,
		and only if the existing LWP/absent calculation has not already docked them.

		Returns the day-equivalents to subtract from payment days.
		"""
		if not cint(payroll_settings.get("apply_sandwich_rule")):
			return 0.0

		period_start, period_end = getdate(self.actual_start_date), getdate(self.actual_end_date)
		if period_end < period_start:
			return 0.0

		window_start = add_days(period_start, -SANDWICH_LOOKAROUND_DAYS)
		window_end = add_days(period_end, SANDWICH_LOOKAROUND_DAYS)
		# the list in effect on each date: an assignment can change it inside the window
		holiday_map = {}
		for holiday_list_range in get_holiday_list_ranges_for_employee(
			self.employee, window_start, window_end, raise_exception=False
		):
			holiday_map.update(
				self.get_holiday_weekly_offs(
					holiday_list_range.holiday_list, holiday_list_range.from_date, holiday_list_range.to_date
				)
			)
		if not holiday_map:
			return 0.0

		weekly_offs_only = (
			payroll_settings.get("sandwich_rule_applies_to") or "Weekly Offs Only"
		) == "Weekly Offs Only"
		both_sides = (payroll_settings.get("sandwich_rule_flanks") or "Both Sides") == "Both Sides"
		max_per_block = cint(payroll_settings.get("max_sandwiched_days"))
		exempt_weekdays = set(parse_weekdays(payroll_settings.get("sandwich_exempt_weekdays")))

		unpaid_dates = self._get_unpaid_absence_dates(window_start, window_end, holiday_map, payroll_settings)
		if not unpaid_dates:
			return 0.0

		already_docked = self._get_holiday_dates_already_docked(holidays, payroll_settings)

		sandwiched = 0
		for block in _group_consecutive_dates(sorted(holiday_map)):
			flank_before = add_days(block[0], -1) in unpaid_dates
			flank_after = add_days(block[-1], 1) in unpaid_dates

			if both_sides:
				if not (flank_before and flank_after):
					continue
			elif not (flank_before or flank_after):
				continue

			eligible = [
				day
				for day in block
				if period_start <= day <= period_end
				and day not in already_docked
				and (not weekly_offs_only or holiday_map[day])
				and day.strftime("%A") not in exempt_weekdays
			]
			if not eligible:
				continue

			# The cap is per contiguous holiday block, applied to the days this slip
			# can actually dock — a block split across two months is capped in each.
			sandwiched += min(len(eligible), max_per_block) if max_per_block > 0 else len(eligible)

		return flt(sandwiched)

	def _get_unpaid_absence_dates(self, window_start, window_end, holiday_map: dict, payroll_settings) -> set:
		"""Dates in the window on which the employee counts as absent for the sandwich
		rule. Half days are a part-presence and never flank a sandwich. Days outside
		employment (before joining / after relieving) are non-employment, not absence.
		"""
		any_leave = (
			payroll_settings.get("sandwich_rule_trigger") or "Unpaid Absence Only"
		) == "Any Leave or Absence"

		employed_from = getdate(self.joining_date) if self.joining_date else getdate(window_start)
		employed_till = getdate(self.relieving_date) if self.relieving_date else getdate(window_end)

		def in_employment(day) -> bool:
			return employed_from <= day <= employed_till

		absent_dates = set()

		# 1. Leave applications — unpaid (LWP/PPL) only, unless the policy triggers on any leave
		LeaveApplication = frappe.qb.DocType("Leave Application")
		LeaveType = frappe.qb.DocType("Leave Type")
		leave_query = (
			frappe.qb.from_(LeaveApplication)
			.inner_join(LeaveType)
			.on(LeaveType.name == LeaveApplication.leave_type)
			.select(
				LeaveApplication.from_date,
				LeaveApplication.to_date,
				LeaveApplication.half_day,
				LeaveApplication.half_day_date,
			)
			.where(
				(LeaveApplication.docstatus == 1)
				& (LeaveApplication.status == "Approved")
				& (LeaveApplication.employee == self.employee)
				& (LeaveApplication.from_date <= window_end)
				& (LeaveApplication.to_date >= window_start)
			)
		)
		if not any_leave:
			leave_query = leave_query.where((LeaveType.is_lwp == 1) | (LeaveType.is_ppl == 1))

		for leave in leave_query.run(as_dict=True):
			from_date, to_date = getdate(leave.from_date), getdate(leave.to_date)
			half_day_date = getdate(leave.half_day_date) if leave.half_day_date else None
			for i in range(date_diff(to_date, from_date) + 1):
				day = add_days(from_date, i)
				if cint(leave.half_day) and (half_day_date == day or from_date == to_date):
					continue
				if in_employment(day):
					absent_dates.add(day)

		# 2. Marked attendance
		leave_type_map = self.get_leave_type_map()
		Attendance = frappe.qb.DocType("Attendance")
		attendance = (
			frappe.qb.from_(Attendance)
			.select(Attendance.attendance_date, Attendance.status, Attendance.leave_type)
			.where(
				(Attendance.employee == self.employee)
				& (Attendance.docstatus == 1)
				& (Attendance.status.isin(["Absent", "On Leave"]))
				& (Attendance.attendance_date.between(window_start, window_end))
			)
			.run(as_dict=True)
		)
		for row in attendance:
			if (
				row.status == "On Leave"
				and not any_leave
				and (not row.leave_type or row.leave_type not in leave_type_map)
			):
				continue
			day = getdate(row.attendance_date)
			if in_employment(day):
				absent_dates.add(day)

		# 3. Unmarked days, when the company reads silence as absence. Capped at today:
		# a day that has not happened yet is not an absence, it is just unrecorded.
		if (
			payroll_settings.get("payroll_based_on") == "Attendance"
			and (payroll_settings.get("consider_unmarked_attendance_as") or "Present") == "Absent"
			and not is_untracked(self.employee)
		):
			marked = set(
				frappe.qb.from_(Attendance)
				.select(Attendance.attendance_date)
				.where(
					(Attendance.employee == self.employee)
					& (Attendance.docstatus == 1)
					& (Attendance.attendance_date.between(window_start, window_end))
				)
				.run(pluck=True)
			)
			marked = {getdate(day) for day in marked}

			today = getdate()
			window_start_date = getdate(window_start)
			for i in range(date_diff(window_end, window_start) + 1):
				day = add_days(window_start_date, i)
				if day > today or day in holiday_map or day in marked or not in_employment(day):
					continue
				absent_dates.add(day)

		return absent_dates

	def _get_holiday_dates_already_docked(self, holidays: list | None, payroll_settings) -> set:
		"""Holidays this slip already docks through the normal LWP/absent path, so the
		sandwich rule does not charge for them a second time."""
		if not holidays:
			return set()

		holiday_dates = {getdate(day) for day in holidays}

		if payroll_settings.get("payroll_based_on") == "Attendance":
			if not (
				cint(payroll_settings.get("include_holidays_in_total_working_days"))
				and cint(payroll_settings.get("consider_marked_attendance_on_holidays"))
			):
				return set()

			Attendance = frappe.qb.DocType("Attendance")
			marked = (
				frappe.qb.from_(Attendance)
				.select(Attendance.attendance_date)
				.where(
					(Attendance.employee == self.employee)
					& (Attendance.docstatus == 1)
					& (Attendance.status.isin(["Absent", "Half Day", "On Leave"]))
					& (Attendance.attendance_date.between(self.actual_start_date, self.actual_end_date))
				)
				.run(pluck=True)
			)
			return {getdate(day) for day in marked} & holiday_dates

		# Leave-based payroll: only a leave type that includes holidays reaches them
		leaves = get_lwp_or_ppl_for_date_range(self.employee, self.start_date, self.end_date)
		return {
			getdate(day)
			for day, leave in leaves.items()
			if cint(leave.include_holiday) and getdate(day) in holiday_dates
		}

	def get_unmarked_days(
		self, include_holidays_in_total_working_days: bool, holidays: list | None = None
	) -> float:
		"""Calculates the number of unmarked days for an employee within a date range"""
		unmarked_days = (
			self.total_working_days
			- self._get_days_outside_period(include_holidays_in_total_working_days, holidays)
			- self._get_marked_attendance_days(holidays)
		)

		if include_holidays_in_total_working_days and holidays:
			unmarked_days -= self._get_number_of_holidays(holidays)

		return unmarked_days

	def get_half_absent_days(self, consider_marked_attendance_on_holidays, holidays):
		"""Calculates the number of half absent days for an employee within a date range"""
		Attendance = frappe.qb.DocType("Attendance")
		query = (
			frappe.qb.from_(Attendance)
			.select(Count("*"))
			.where(
				(Attendance.attendance_date.between(self.actual_start_date, self.actual_end_date))
				& (Attendance.employee == self.employee)
				& (Attendance.docstatus == 1)
				& (Attendance.status == "Half Day")
				& (Attendance.half_day_status == "Absent")
			)
		)
		if (not consider_marked_attendance_on_holidays) and holidays:
			query = query.where(Attendance.attendance_date.notin(holidays))
		return query.run()[0][0]

	def _get_days_outside_period(
		self, include_holidays_in_total_working_days: bool, holidays: list | None = None
	):
		"""Returns days before DOJ or after relieving date"""

		def _get_days(start_date, end_date):
			no_of_days = date_diff(end_date, start_date) + 1

			if include_holidays_in_total_working_days:
				return no_of_days
			else:
				days = 0
				end_date = getdate(end_date)
				for day in range(no_of_days):
					date = add_days(end_date, -day)
					if date not in holidays:
						days += 1
				return days

		days = 0
		if self.actual_start_date != self.start_date:
			days += _get_days(self.start_date, add_days(self.joining_date, -1))

		if self.actual_end_date != self.end_date:
			days += _get_days(add_days(self.relieving_date, 1), self.end_date)

		return days

	def _get_number_of_holidays(self, holidays: list | None = None) -> float:
		no_of_holidays = 0
		actual_end_date = getdate(self.actual_end_date)

		for days in range(date_diff(self.actual_end_date, self.actual_start_date) + 1):
			date = add_days(actual_end_date, -days)
			if date in holidays:
				no_of_holidays += 1

		return no_of_holidays

	def _get_marked_attendance_days(self, holidays: list | None = None) -> float:
		Attendance = frappe.qb.DocType("Attendance")
		query = (
			frappe.qb.from_(Attendance)
			.select(Count("*"))
			.where(
				(Attendance.attendance_date.between(self.actual_start_date, self.actual_end_date))
				& (Attendance.employee == self.employee)
				& (Attendance.docstatus == 1)
			)
		)
		if holidays:
			query = query.where(Attendance.attendance_date.notin(holidays))

		return query.run()[0][0]

	def get_payment_days(self, include_holidays_in_total_working_days):
		if self.joining_date and self.joining_date > getdate(self.end_date):
			# employee joined after payroll date
			return 0

		if self.relieving_date:
			employee_status = frappe.db.get_value("Employee", self.employee, "status")
			if self.relieving_date < getdate(self.start_date) and employee_status != "Left":
				frappe.throw(
					_("Employee {0} relieved on {1} must be set as 'Left'").format(
						get_link_to_form("Employee", self.employee), formatdate(self.relieving_date)
					)
				)

		payment_days = date_diff(self.actual_end_date, self.actual_start_date) + 1

		if not cint(include_holidays_in_total_working_days):
			holidays = self.get_holidays_for_employee(self.actual_start_date, self.actual_end_date)
			payment_days -= len(holidays)

		return payment_days

	def get_holidays_for_employee(self, start_date, end_date):
		"""Holidays in the period, from the holiday list in effect on each date (a
		Holiday List Assignment can change the list mid-period)."""
		holidays_by_range = {}
		uncached_ranges = {}
		for holiday_list_range in get_holiday_list_ranges_for_employee(self.employee, start_date, end_date):
			key = "{holiday_list}:{from_date}:{to_date}".format(**holiday_list_range)
			holidays_by_range[key] = frappe.cache().hget(HOLIDAYS_BETWEEN_DATES, key)
			if holidays_by_range[key] is None:  # an empty list is an answer too
				uncached_ranges[key] = [holiday_list_range]

		if uncached_ranges:
			fetched = get_holidays_in_ranges_map(uncached_ranges)
			for key in uncached_ranges:
				holidays_by_range[key] = [holiday.holiday_date for holiday in fetched.get(key, [])]
				frappe.cache().hset(HOLIDAYS_BETWEEN_DATES, key, holidays_by_range[key])

		return [holiday_date for holidays in holidays_by_range.values() for holiday_date in holidays]

	def calculate_lwp_or_ppl_based_on_leave_application(
		self, holidays, working_days_list, daily_wages_fraction_for_half_day
	):
		lwp = 0
		leaves = get_lwp_or_ppl_for_date_range(
			self.employee,
			self.start_date,
			self.end_date,
		)

		for d in working_days_list:
			if self.relieving_date and d > self.relieving_date:
				break

			leave = leaves.get(d)

			if not leave:
				continue

			if not leave.include_holiday and getdate(d) in holidays:
				continue

			equivalent_lwp_count = 0
			fraction_of_daily_salary_per_leave = flt(leave.fraction_of_daily_salary_per_leave)

			is_half_day_leave = False
			if cint(leave.half_day) and (leave.half_day_date == d or leave.from_date == leave.to_date):
				is_half_day_leave = True

			equivalent_lwp_count = (1 - daily_wages_fraction_for_half_day) if is_half_day_leave else 1

			if cint(leave.is_ppl):
				equivalent_lwp_count *= (
					(1 - fraction_of_daily_salary_per_leave) if fraction_of_daily_salary_per_leave else 1
				)

			lwp += equivalent_lwp_count

		return lwp

	def get_leave_type_map(self) -> dict:
		"""Returns (partially paid leaves/leave without pay) leave types by name"""

		def _get_leave_type_map():
			leave_types = frappe.get_all(
				"Leave Type",
				or_filters={"is_ppl": 1, "is_lwp": 1},
				fields=["name", "is_lwp", "is_ppl", "fraction_of_daily_salary_per_leave", "include_holiday"],
			)
			return {leave_type.name: leave_type for leave_type in leave_types}

		return frappe.cache().get_value(LEAVE_TYPE_MAP, _get_leave_type_map)

	def get_employee_attendance(self, start_date, end_date):
		attendance = frappe.qb.DocType("Attendance")

		attendance_details = (
			frappe.qb.from_(attendance)
			.select(
				attendance.attendance_date,
				attendance.status,
				attendance.leave_type,
				attendance.half_day_status,
			)
			.where(
				(attendance.status.isin(["Absent", "Half Day", "On Leave"]))
				& (attendance.employee == self.employee)
				& (attendance.docstatus == 1)
				& (attendance.attendance_date.between(start_date, end_date))
			)
		).run(as_dict=1)

		return attendance_details

	def calculate_lwp_ppl_and_absent_days_based_on_attendance(
		self, holidays, daily_wages_fraction_for_half_day, consider_marked_attendance_on_holidays
	):
		lwp = 0
		absent = 0

		leave_type_map = self.get_leave_type_map()
		attendance_details = self.get_employee_attendance(
			start_date=self.start_date, end_date=self.actual_end_date
		)

		for d in attendance_details:
			if (
				d.status in ("Half Day", "On Leave")
				and d.leave_type
				and d.leave_type not in leave_type_map.keys()
			):
				continue

			# skip counting absent on holidays
			if not consider_marked_attendance_on_holidays and getdate(d.attendance_date) in holidays:
				if d.status in ["Absent", "Half Day"] or (
					d.leave_type
					and d.leave_type in leave_type_map.keys()
					and not leave_type_map[d.leave_type]["include_holiday"]
				):
					continue

			if d.leave_type:
				fraction_of_daily_salary_per_leave = leave_type_map[d.leave_type][
					"fraction_of_daily_salary_per_leave"
				]

			if d.status == "Half Day" and d.leave_type and d.leave_type in leave_type_map.keys():
				equivalent_lwp = 1 - daily_wages_fraction_for_half_day

				if leave_type_map[d.leave_type]["is_ppl"]:
					# the fraction is what is paid; the rest is not
					equivalent_lwp *= 1 - flt(fraction_of_daily_salary_per_leave)
				lwp += equivalent_lwp

			elif d.status == "On Leave" and d.leave_type and d.leave_type in leave_type_map.keys():
				equivalent_lwp = 1
				if leave_type_map[d.leave_type]["is_ppl"]:
					equivalent_lwp *= 1 - flt(fraction_of_daily_salary_per_leave)
				lwp += equivalent_lwp

			elif d.status == "Absent":
				absent += 1

		return lwp, absent

	def add_earning_for_hourly_wages(self, doc, salary_component, amount):
		row_exists = False
		for row in doc.earnings:
			if row.salary_component == salary_component:
				row.amount = amount
				self.given(row)
				row_exists = True
				break

		if not row_exists:
			wages_row = get_salary_component_data(salary_component)
			wages_amount = self.hour_rate * self.total_working_hours

			self.update_component_row(
				wages_row,
				wages_amount,
				"earnings",
				default_amount=wages_amount,
			)

	def set_salary_structure_assignment(self):
		self._salary_structure_assignment = frappe.db.get_value(
			"Salary Structure Assignment",
			{
				"employee": self.employee,
				"salary_structure": self.salary_structure,
				"from_date": ("<=", self.actual_start_date),
				"docstatus": 1,
			},
			"*",
			order_by="from_date desc",
			as_dict=True,
		)

		if not self._salary_structure_assignment:
			frappe.throw(
				_(
					"Please assign a Salary Structure for Employee {0} applicable from or before {1} first"
				).format(
					frappe.bold(self.employee_name),
					frappe.bold(formatdate(self.actual_start_date)),
				)
			)

	def calculate_net_pay(self, skip_tax_breakup_computation: bool = False):
		def gross():
			self.gross_pay = self.get_component_totals("earnings", depends_on_payment_days=1)
			self.base_gross_pay = flt(
				flt(self.gross_pay) * flt(self.exchange_rate), self.precision("base_gross_pay")
			)
			self._set_gross_wages()
			# what the gross figures hold of each row: see ``without_own_amount``
			self._in_gross = self.own_amounts()
			self.set_paid_to_date()

		def earnings():
			self.calculate_component_amounts("earnings")
			gross()

		def deductions():
			self.calculate_component_amounts("deductions")

			set_loan_repayment(self)

			self.set_precision_for_component_amounts()
			self.set_net_pay()

		from indian_hrms_compliance.overrides.state_statutory import welfare_row_is_not_income

		# The totals as they stand hold the rows as they stand.
		self._in_gross = self._in_net = self.own_amounts()
		self.note_paid_before()

		# An earning that reads the net pay (a top-up to a least net pay) is worked
		# out before the deductions the net pay depends on. Earnings and deductions
		# are gone over again until the net pay is the one the earnings were given;
		# as in ``settle``, that is cut off after three more times. They are gone
		# over again too where a row went that nothing gives: a formula, or the tax,
		# may have read it.
		for _round in range(4):
			self._swept = False
			given = self.totals_read_by("deductions")
			before = self.totals_read_by("earnings")
			self.calculate_component_amounts("earnings")

			# get remaining numbers of sub-period (period for which one salary is processed)
			if not _round and self.payroll_period:
				self.remaining_sub_periods = get_period_factor(
					self.employee,
					self.start_date,
					self.end_date,
					self.payroll_frequency,
					self.payroll_period,
					joining_date=self.joining_date,
					relieving_date=self.relieving_date,
				)[1]

			gross()
			self.settle("earnings", before, earnings)

			# The employer's welfare fund row kept from an earlier save is not income:
			# its tax flag has just been fetched from the Salary Component again.
			welfare_row_is_not_income(self)

			if self.structure_reads(OWN_TOTALS["deductions"], "deductions"):
				# a deduction for net pay above an amount is judged on the net pay
				# that has the earnings as they are now
				self.set_net_pay()
			before = self.totals_read_by("deductions")
			deductions()
			self.settle("deductions", before, deductions)
			if not self._swept and (
				self.totals_read_by("deductions") == given
				or not self.structure_reads(READS_NET_TOTALS, "earnings")
			):
				break

		if not skip_tax_breakup_computation:
			self.compute_income_tax_breakup()

	def totals_read_by(self, component_type):
		"""The slip's totals a row of this table may read, as they stand: the gross
		figures for the earnings, deductions and net pay for the deductions."""
		return [flt(self.get(total)) for total in SETTLED_TOTALS[component_type]]

	def settle(self, component_type, before, calculate):
		"""Go over a table again where the Salary Structure reads the slip's own totals
		in it (an employer's share for gross pay up to a ceiling, a deduction for net
		pay above an amount) and the totals are not what the rows were given.

		Such a row gets the figure of the calculation before. On a draft saved again
		after its pay changed, and on one submitted without being opened again, that is
		the old pay: the employer's share of a gross pay that is no more would be on the
		slip, booked, and on the return. Once the totals are worked out the table is
		gone over again with them, until they stay as they are; a chain of rows that
		lean on one another is cut off after three more times, and the next save goes
		on from there."""
		if not self.structure_reads(OWN_TOTALS[component_type], component_type):
			return
		for _round in range(3):
			now = self.totals_read_by(component_type)
			if now == before:
				return
			before = now
			calculate()

	def reads_own_totals(self, struct_row, component_type):
		return bool(
			OWN_TOTALS[component_type].search(f"{struct_row.condition or ''} {struct_row.formula or ''}")
		)

	def structure_reads(self, totals, *tables):
		"""Whether a row of the Salary Structure, in one of these tables, reads one of
		these totals of the slip in its condition or its formula."""
		if not self.salary_structure:
			return False
		if not getattr(self, "_salary_structure_doc", None):
			self.set_salary_structure_doc()
		return any(
			totals.search(f"{row.condition or ''} {row.formula or ''}")
			for table in tables
			for row in self._salary_structure_doc.get(table) or []
		)

	def own_amounts(self):
		"""What each component's own rows add to the slip's totals, as the rows stand.
		What an Additional Salary gave is not the structure's, and an employer's share
		shown on the slip is in no total."""
		own = {}
		for table in ("earnings", "deductions"):
			for d in self.get(table):
				if not d.additional_salary and not d.do_not_include_in_total:
					key = (table, d.salary_component)
					own[key] = own.get(key, 0) + flt(d.amount)
		return own

	def shift_totals(self, component_type, component, in_gross, in_net):
		"""Add what a row of this table adds to the slip's totals, in the figures the
		formulas are given: ``in_gross`` to the gross figures, ``in_net`` to the ones
		worked out after the deductions. Returns the figures as they were."""
		kept = []
		if not in_gross and not in_net:
			return kept
		share = dict(OWN_SHARE[component_type])
		if component_type == "earnings":
			# an earning is in gross wages or in the bonus paid in advance, not in both
			excluded = component in self._get_gross_wages_excluded_components()
			share["gross_wages" if excluded else "bonus_advance"] = 0
		rate = flt(self.exchange_rate) or 1
		for data in (self.data, self.default_data):
			for total, sign in share.items():
				amount = sign * (in_gross if total in GROSS_TOTALS else in_net)
				for key, factor in ((total, 1), (f"base_{total}", rate)):
					if amount and key in data:
						kept.append((data, key, data[key]))
						data[key] = flt(data[key]) + amount * factor
		return kept

	@contextmanager
	def without_own_amount(self, struct_row, component_type):
		"""A row that is part of a total it reads itself (an allowance for gross pay
		under a limit, a tenth of gross pay, a deduction for net pay above an amount)
		gets the total without its own amount. With it, the row would be judged on what
		it gives: paid to everybody on a new slip, where the total starts at nothing,
		then coming and going, or growing, with every save.

		The amount taken out of a total is the one that total holds. The gross figures
		and the ones worked out after the deductions are not worked out at the same
		time, so a row may be in the one with one amount and in the other with the
		amount of the calculation before: see ``structure_pass``."""
		kept = []
		if self.reads_own_totals(struct_row, component_type):
			key = (component_type, struct_row.salary_component)
			kept = self.shift_totals(
				component_type,
				struct_row.salary_component,
				-flt(self._now_in_gross.get(key)),
				-flt(self._now_in_net.get(key)),
			)
		try:
			yield
		finally:
			# back to front: a figure shifted twice gets its first value back
			for data, key, value in reversed(kept):
				data[key] = value

	def carry_into_totals(self, component_type, component):
		"""Rows further down the table read the slip's totals with what this row has
		just been given. Two allowances for gross pay under a limit are not both paid
		where the first takes the pay over it, and a second recovery is not taken from
		a net pay the first has brought under its line."""
		key = (component_type, component)
		now = sum(
			flt(d.amount)
			for d in self.get(component_type)
			if d.salary_component == component and not d.additional_salary and not d.do_not_include_in_total
		)
		self.shift_totals(
			component_type,
			component,
			now - flt(self._now_in_gross.get(key)),
			now - flt(self._now_in_net.get(key)),
		)
		self._now_in_gross[key] = self._now_in_net[key] = now

	def note_paid_before(self):
		"""What the employee was paid earlier in the year and in the month, where the
		Salary Structure reads the year or the month to date. Those are totals of the
		slip like its net pay: kept as the pay is worked out (``set_paid_to_date``),
		and not left at the figure of the save before, which on a new slip is nothing.
		A deduction due once an amount is paid in the year would come onto a slip
		only when the draft is submitted, unseen."""
		self._paid_before = None
		if self.structure_reads(READS_PAID_TO_DATE, "earnings", "deductions"):
			net, gross = self.paid_earlier_in_the_year()
			self._paid_before = frappe._dict(
				year=net, gross_year=gross, month=self.paid_earlier_in_the_month()
			)
			self.set_paid_to_date()

	def set_paid_to_date(self):
		paid = getattr(self, "_paid_before", None)
		if paid:
			self.gross_year_to_date = paid.gross_year + flt(self.gross_pay)
			self.year_to_date = paid.year + flt(self.net_pay)
			self.month_to_date = paid.month + flt(self.net_pay)

	def set_net_pay(self):
		self.total_deduction = self.get_component_totals("deductions")
		self.base_total_deduction = flt(
			flt(self.total_deduction) * flt(self.exchange_rate), self.precision("base_total_deduction")
		)
		self.net_pay = flt(self.gross_pay) - (
			flt(self.total_deduction) + flt(self.get("total_loan_repayment"))
		)
		self.rounded_total = rounded(self.net_pay)
		self._set_gross_wages_split()
		# what these totals hold of each row: see ``without_own_amount``
		self._in_net = self.own_amounts()
		self.set_paid_to_date()

	def _get_gross_wages_excluded_components(self) -> set:
		"""Earning components that are PAID but must be kept out of 'gross wages' —
		e.g. the monthly Statutory Bonus, which is paid in take-home yet, under the
		Payment of Bonus Act, is an advance against annual bonus, not wages. Marked
		by the 'exclude_from_gross_wages' flag on Salary Component. Cached per slip.
		Defensive: returns an empty set if the flag field isn't installed yet, so it
		is a no-op on a site that hasn't migrated the custom field."""
		if getattr(self, "_excl_gross_cache", None) is not None:
			return self._excl_gross_cache
		components = set()
		if frappe.get_meta("Salary Component").has_field("exclude_from_gross_wages"):
			components = set(
				frappe.get_all(
					"Salary Component", filters={"exclude_from_gross_wages": 1}, pluck="name"
				)
			)
		self._excl_gross_cache = components
		return components

	def _set_gross_wages_split(self):
		"""Derive the compliant presentation split WITHOUT touching the tax engine:
		- ``bonus_advance`` = paid earnings flagged out of gross wages (Statutory
		  Bonus advance),
		- ``gross_wages``   = ``gross_pay`` minus that, i.e. statutory wages only.

		``gross_pay`` / ``net_pay`` / the taxable base / the accrual stay intact —
		the bonus IS paid and IS taxable — so only the *displayed* gross changes on
		payslips and statutory registers, reconciling as
		Gross Wages + Bonus (Advance) - Deductions = Net.
		"""
		self._set_gross_wages()
		self.base_net_pay = flt(flt(self.net_pay) * flt(self.exchange_rate), self.precision("base_net_pay"))
		self.base_rounded_total = flt(rounded(self.base_net_pay), self.precision("base_net_pay"))
		if self.hour_rate:
			self.base_hour_rate = flt(
				flt(self.hour_rate) * flt(self.exchange_rate), self.precision("base_hour_rate")
			)
		self.set_net_total_in_words()

	def _set_gross_wages(self):
		"""The two gross figures of the split, from the earnings as they stand."""
		excluded = self._get_gross_wages_excluded_components()
		bonus = 0.0
		if excluded:
			for d in self.get("earnings"):
				if not d.do_not_include_in_total and d.salary_component in excluded:
					bonus += flt(d.amount, d.precision("amount"))
		self.bonus_advance = flt(bonus)
		self.gross_wages = flt(self.gross_pay) - flt(bonus)

	def compute_taxable_earnings_for_year(self):
		# get taxable_earnings, opening_taxable_earning, paid_taxes for previous period
		self.previous_taxable_earnings, exempted_amount = self.get_taxable_earnings_for_prev_period(
			self.payroll_period.start_date, self.start_date, self.tax_slab.allow_tax_exemption
		)

		self.previous_taxable_earnings_before_exemption = self.previous_taxable_earnings + exempted_amount

		self.compute_current_and_future_taxable_earnings()

		# Deduct taxes forcefully for unsubmitted tax exemption proof in the last period
		if self.payroll_period.end_date <= getdate(self.end_date):
			self.deduct_tax_for_unsubmitted_tax_exemption_proof = 1

		# Flexible benefits are taxed when paid (a claim on a taxable component, or the
		# year-end payout of an unclaimed balance); nothing is held back for year end.
		self.unclaimed_taxable_benefits = 0

		# Total exemption amount based on tax exemption declaration
		self.total_exemption_amount = self.get_total_exemption_amount()

		# Employee Other Incomes
		self.other_incomes = self.get_income_form_other_sources() or 0.0

		# Total taxable earnings including additional and other incomes
		self.total_taxable_earnings = (
			self.previous_taxable_earnings
			+ self.current_structured_taxable_earnings
			+ self.future_structured_taxable_earnings
			+ self.current_additional_earnings
			+ self.other_incomes
			+ self.unclaimed_taxable_benefits
			- self.total_exemption_amount
		)

		# Total taxable earnings without additional earnings with full tax
		self.total_taxable_earnings_without_full_tax_addl_components = (
			self.total_taxable_earnings - self.current_additional_earnings_with_full_tax
		)

	def compute_current_and_future_taxable_earnings(self):
		# get taxable_earnings for current period (all days)
		self.current_taxable_earnings = self.get_taxable_earnings(self.tax_slab.allow_tax_exemption)
		self.future_structured_taxable_earnings = self.current_taxable_earnings.taxable_earnings * (
			round(self.remaining_sub_periods) - 1
		)

		current_taxable_earnings_before_exemption = (
			self.current_taxable_earnings.taxable_earnings
			+ self.current_taxable_earnings.amount_exempted_from_income_tax
		)
		self.future_structured_taxable_earnings_before_exemption = (
			current_taxable_earnings_before_exemption * (round(self.remaining_sub_periods) - 1)
		)

		# get taxable_earnings, addition_earnings for current actual payment days
		self.current_taxable_earnings_for_payment_days = self.get_taxable_earnings(
			self.tax_slab.allow_tax_exemption, based_on_payment_days=1
		)

		self.current_structured_taxable_earnings = (
			self.current_taxable_earnings_for_payment_days.taxable_earnings
		)
		self.current_structured_taxable_earnings_before_exemption = (
			self.current_structured_taxable_earnings
			+ self.current_taxable_earnings_for_payment_days.amount_exempted_from_income_tax
		)

		self.current_additional_earnings = self.current_taxable_earnings_for_payment_days.additional_income

		self.current_additional_earnings_with_full_tax = (
			self.current_taxable_earnings_for_payment_days.additional_income_with_full_tax
		)

	def compute_income_tax_breakup(self):
		if not self.payroll_period:
			return

		self.standard_tax_exemption_amount = 0
		self.tax_exemption_declaration = 0
		self.deductions_before_tax_calculation = 0

		self.non_taxable_earnings = self.compute_non_taxable_earnings()

		self.ctc = self.compute_ctc()

		self.income_from_other_sources = self.get_income_form_other_sources()

		self.total_earnings = self.ctc + self.income_from_other_sources

		if hasattr(self, "tax_slab"):
			if self.tax_slab.allow_tax_exemption:
				self.standard_tax_exemption_amount = self.tax_slab.standard_tax_exemption_amount
				self.deductions_before_tax_calculation = (
					self.compute_annual_deductions_before_tax_calculation()
				)

			self.tax_exemption_declaration = (
				self.get_total_exemption_amount() - self.standard_tax_exemption_amount
			)

		self.annual_taxable_amount = self.total_earnings - (
			self.non_taxable_earnings
			+ self.deductions_before_tax_calculation
			+ self.tax_exemption_declaration
			+ self.standard_tax_exemption_amount
		)

		self.income_tax_deducted_till_date = self.get_income_tax_deducted_till_date()

		if hasattr(self, "total_structured_tax_amount") and hasattr(self, "current_structured_tax_amount"):
			self.future_income_tax_deductions = (
				self.total_structured_tax_amount
				+ self.get("full_tax_on_additional_earnings", 0)
				- self.income_tax_deducted_till_date
			)

			self.current_month_income_tax = self.get("current_tax_amount", 0)

			# non included current_month_income_tax separately as its already considered
			# while calculating income_tax_deducted_till_date

			self.total_income_tax = self.income_tax_deducted_till_date + self.future_income_tax_deductions

	def compute_ctc(self):
		if hasattr(self, "previous_taxable_earnings"):
			return (
				self.previous_taxable_earnings_before_exemption
				+ self.current_structured_taxable_earnings_before_exemption
				+ self.future_structured_taxable_earnings_before_exemption
				+ self.current_additional_earnings
				+ self.unclaimed_taxable_benefits
				+ self.non_taxable_earnings
			)

		return 0.0

	def compute_non_taxable_earnings(self):
		# Previous period non taxable earnings
		prev_period_non_taxable_earnings = self.get_salary_slip_details(
			self.payroll_period.start_date, self.start_date, parentfield="earnings", is_tax_applicable=0
		)

		(
			current_period_non_taxable_earnings,
			non_taxable_additional_salary,
		) = self.get_non_taxable_earnings_for_current_period()

		future_period_non_taxable_earnings = self.get_future_period_non_taxable_earnings()

		non_taxable_earnings = (
			prev_period_non_taxable_earnings
			+ current_period_non_taxable_earnings
			+ future_period_non_taxable_earnings
			+ non_taxable_additional_salary
		)

		return non_taxable_earnings

	def get_future_period_non_taxable_earnings(self):
		salary_slip = frappe.copy_doc(self)
		# a working copy, thrown away: what goes from it or cannot be worked out on it
		# is nobody's to be told (``is_working_copy``)
		salary_slip._working_copy = True
		# consider full payment days for future period
		salary_slip.payment_days = salary_slip.total_working_days
		salary_slip.calculate_net_pay(skip_tax_breakup_computation=True)

		future_period_non_taxable_earnings = 0
		for earning in salary_slip.earnings:
			if not earning.is_tax_applicable and not earning.additional_salary:
				future_period_non_taxable_earnings += earning.amount

		return future_period_non_taxable_earnings * (ceil(self.remaining_sub_periods) - 1)

	def get_non_taxable_earnings_for_current_period(self):
		current_period_non_taxable_earnings = 0.0

		non_taxable_additional_salary = self.get_salary_slip_details(
			self.payroll_period.start_date,
			self.start_date,
			parentfield="earnings",
			is_tax_applicable=0,
			field_to_select="additional_amount",
		)

		# Current period non taxable earnings
		for earning in self.earnings:
			if earning.is_tax_applicable:
				continue

			if earning.additional_amount:
				non_taxable_additional_salary += earning.additional_amount

				# Future recurring additional salary
				if earning.additional_salary and earning.is_recurring_additional_salary:
					non_taxable_additional_salary += self.get_future_recurring_additional_amount(
						earning.additional_salary, earning.additional_amount
					)
			else:
				current_period_non_taxable_earnings += earning.amount

		return current_period_non_taxable_earnings, non_taxable_additional_salary

	def compute_annual_deductions_before_tax_calculation(self):
		prev_period_exempted_amount = 0
		current_period_exempted_amount = 0
		future_period_exempted_amount = 0

		# Previous period exempted amount
		prev_period_exempted_amount = self.get_salary_slip_details(
			self.payroll_period.start_date,
			self.start_date,
			parentfield="deductions",
			exempted_from_income_tax=1,
		)

		# Current period exempted amount
		for d in self.get("deductions"):
			if d.exempted_from_income_tax:
				current_period_exempted_amount += d.amount

		# Future period exempted amount
		for deduction in self._salary_structure_doc.get("deductions"):
			if deduction.exempted_from_income_tax:
				if deduction.amount_based_on_formula:
					for sub_period in range(1, ceil(self.remaining_sub_periods)):
						future_period_exempted_amount += self.get_amount_from_formula(deduction, sub_period)
				else:
					future_period_exempted_amount += deduction.amount * (ceil(self.remaining_sub_periods) - 1)

		return (
			prev_period_exempted_amount + current_period_exempted_amount + future_period_exempted_amount
		) or 0

	def get_amount_from_formula(self, struct_row, sub_period=1):
		if self.payroll_frequency == "Monthly":
			start_date = frappe.utils.add_months(self.start_date, sub_period)
			end_date = frappe.utils.add_months(self.end_date, sub_period)
			posting_date = frappe.utils.add_months(self.posting_date, sub_period)

		else:
			days_to_add = 0
			if self.payroll_frequency == "Weekly":
				days_to_add = sub_period * 7

			if self.payroll_frequency == "Fortnightly":
				days_to_add = sub_period * 14

			if self.payroll_frequency == "Daily":
				days_to_add = sub_period

			start_date = frappe.utils.add_days(self.start_date, days_to_add)
			end_date = frappe.utils.add_days(self.end_date, days_to_add)
			posting_date = start_date

		local_data = self.data.copy()
		local_data.update({"start_date": start_date, "end_date": end_date, "posting_date": posting_date})

		return flt(self.eval_condition_and_formula(struct_row, local_data))

	def get_income_tax_deducted_till_date(self):
		tax_deducted = 0.0
		for tax_component in self.get("_component_based_variable_tax") or {}:
			tax_deducted += (
				self._component_based_variable_tax[tax_component]["previous_total_paid_taxes"]
				+ self._component_based_variable_tax[tax_component]["current_tax_amount"]
			)
		return tax_deducted

	def calculate_component_amounts(self, component_type):
		"""One table of the slip, worked out anew: every row of it is written again by
		what gives it, or goes (``drop_rows_nothing_gives``)."""
		for d in self.get(component_type):
			d._given = False

		if self.salary_structure:
			if not getattr(self, "_salary_structure_doc", None):
				self.set_salary_structure_doc()

			if component_type == "earnings" and self.salary_slip_based_on_timesheet:
				self.set_timesheet_wages()
			self.drop_rows_of_additional_salaries_gone(component_type)
			self.add_structure_components(component_type)
			self.add_additional_salary_components(component_type)

			if component_type == "earnings":
				self.add_employee_benefits()

		if component_type == "deductions":
			# Professional tax is set off against the salary (section 16(iii)): it is
			# on the slip, at what the state's slab says, before the tax is worked out.
			self.apply_state_rules()
			if self.salary_structure:
				self.add_tax_components()

		self.drop_rows_nothing_gives(component_type)

	def drop_rows_nothing_gives(self, component_type):
		"""A row is on a slip because something gives it: the Salary Structure, an
		Additional Salary (or the document that made one), the state's rules, the tax,
		a benefit, the timesheets. Each writes its row again whenever the slip is
		worked out (``given``). What none of them wrote this time has no base: an
		amount typed on the slip, the row of a structure the employee has no more,
		professional tax of a state that levies none. It goes, as it would not be on
		a new slip. What is to be paid or deducted by hand is given by an Additional
		Salary.

		The employer's welfare fund share is an earnings row for information that the
		state's rules write with the deductions: it is looked at with them."""
		from indian_hrms_compliance.overrides.state_statutory import mapped_components

		by_state = mapped_components(self.company)

		def employers_share(d):
			return d.salary_component in by_state and cint(d.do_not_include_in_total)

		rows = [d for d in self.get(component_type) if not employers_share(d)]
		if component_type == "deductions":
			rows += [d for d in self.get("earnings") if employers_share(d)]
		gone = [d for d in rows if not getattr(d, "_given", False)]
		if not gone:
			return
		for table in ("earnings", "deductions"):
			self.set(table, [d for d in self.get(table) if not any(d is row for row in gone)])
		# a formula, or the tax, may have read what went: see ``calculate_net_pay``
		self._swept = True
		self.say_taken_off(
			[d for d in gone if d.salary_component in by_state],
			_("Taken off the slip, as the state's rules give nothing for it now: {0}"),
		)
		self.say_taken_off(
			[d for d in gone if d.salary_component not in by_state],
			_("Taken off the slip, as neither the Salary Structure nor an Additional Salary gives it now: {0}"),
		)

	def set_timesheet_wages(self):
		"""The wages of a slip made from timesheets: their hours at the hour rate,
		written again like any other row."""
		component = self._salary_structure_doc.salary_component
		if not component:
			return
		if self.get("timesheets"):
			self.total_working_hours = sum(flt(d.working_hours) for d in self.timesheets)
		self.add_earning_for_hourly_wages(
			self, component, flt(self.hour_rate) * flt(self.total_working_hours)
		)

	def apply_state_rules(self):
		"""State-aware PT/LWF: overwrite mapped deductions with the employee's
		state-mandated amounts so one structure works across states."""
		try:
			from indian_hrms_compliance.overrides.state_statutory import apply_state_statutory_overrides

			apply_state_statutory_overrides(self)
		except Exception:
			# the slip is made all the same, without what the rules would have given
			if self.is_working_copy():
				return
			frappe.log_error(title="State PT/LWF override failed", message=frappe.get_traceback())
			frappe.msgprint(
				_(
					"Professional tax and the welfare fund could not be worked out for {0}: see the Error Log."
				).format(self.employee),
				alert=True,
				indicator="orange",
			)

	def set_salary_structure_doc(self) -> None:
		self._salary_structure_doc = frappe.get_cached_doc("Salary Structure", self.salary_structure)
		# sanitize condition and formula fields
		for table in ("earnings", "deductions"):
			for row in self._salary_structure_doc.get(table):
				row.condition = sanitize_expression(row.condition)
				row.formula = sanitize_expression(row.formula)

	def add_structure_components(self, component_type):
		# A row that goes may have been counted by a formula further down the table,
		# and that one by the next: the pass is repeated until nothing more goes.
		# A chain is never longer than the table.
		for _pass in range(len(self._salary_structure_doc.get(component_type)) + 1):
			if not self.structure_pass(component_type):
				break

	def structure_pass(self, component_type):
		"""Once over the structure's rows of one table. Returns True when a row the
		structure no longer gives was taken off the slip."""
		self.data, self.default_data = self.get_data_for_eval()
		# What the totals in those figures hold of each component's own rows: as last
		# worked out to begin with, then with what each row is given as the pass goes
		# down the table (``carry_into_totals``).
		if getattr(self, "_in_gross", None) is None:
			self._in_gross = self._in_net = self.own_amounts()
		self._now_in_gross, self._now_in_net = dict(self._in_gross), dict(self._in_net)
		carries = self.structure_reads(OWN_TOTALS[component_type], component_type)
		if component_type == "earnings":
			# Rebuilt on every earnings pass, like the rows they mirror.
			self.set("employer_provisions", [])
			self.set("accrued_benefits", [])
			self.benefit_ledger_components = []

		given, withheld = set(), set()
		for struct_row in self._salary_structure_doc.get(component_type):
			if component_type == "earnings" and frappe.get_cached_value(
				"Salary Component", struct_row.salary_component, "is_flexible_benefit"
			):
				# a flexible benefit left as an earning row by a v15 structure: it is paid
				# from the benefits table (add_employee_benefits), never from this row
				continue
			with self.without_own_amount(struct_row, component_type):
				gave = self.add_structure_component(struct_row, component_type)
			if carries:
				self.carry_into_totals(component_type, struct_row.salary_component)
			if gave is not None:
				(given if gave else withheld).add(struct_row.salary_component)

		# A component may have two rows whose conditions exclude each other: it is
		# withheld only when no row of it gave anything.
		gone = withheld - given
		if gone:
			# Professional tax and the welfare fund are set by the state's rules after
			# this pass, whatever the structure gives: those rows are not its to take off.
			from indian_hrms_compliance.overrides.state_statutory import written_by_state_rules

			try:
				gone -= written_by_state_rules(self, gone)
			except Exception:
				# as where those rules are applied: the slip is made all the same
				frappe.log_error(title="State PT/LWF override failed", message=frappe.get_traceback())
		return self.drop_rows_no_longer_given(component_type, gone)

	def add_structure_component(self, struct_row, component_type):
		"""Put one row of the Salary Structure on the slip. Returns True when it wrote
		the component's row, False when the structure has the component but gives
		nothing this time (see ``drop_rows_no_longer_given``), None for a component
		that has no row of its own among these (timesheet wages, an accrual)."""
		if (
			self.salary_slip_based_on_timesheet
			and struct_row.salary_component == self._salary_structure_doc.salary_component
		):
			return

		amount = self.eval_condition_and_formula(struct_row, self.data, condition_data=self.default_data)
		if component_type == "earnings" and frappe.get_cached_value(
			"Salary Component", struct_row.salary_component, "accrual_component"
		):
			self.add_accrual_component(struct_row, amount)
		elif struct_row.statistical_component:
			# update statitical component amount in reference data based on payment days
			# since row for statistical component is not added to salary slip

			self.default_data[struct_row.abbr] = flt(amount)
			display_amount = flt(amount)
			if struct_row.depends_on_payment_days:
				display_amount = (
					flt(amount) * flt(self.payment_days) / cint(self.total_working_days)
					if self.total_working_days
					else 0
				)
				self.data[struct_row.abbr] = flt(display_amount, struct_row.precision("amount"))

			# Optionally surface an employer-side statistical component (e.g.
			# Employer PF / ESI) on the slip as an information row: visible to the
			# employee so they see the full cost-to-company, but excluded from
			# gross, net and the accrual JE (do_not_include_in_total /
			# do_not_include_in_accounts). It stays statistical, so it is still
			# booked as a provision (Dr expense / Cr payable) during accounting.
			if display_amount and frappe.get_cached_value(
				"Salary Component", struct_row.salary_component, "show_on_salary_slip"
			):
				self.add_statistical_info_row(struct_row, display_amount, component_type)
				return True
			if display_amount and component_type == "earnings":
				# Hidden employer provision (e.g. Gratuity): not on the slip, but kept
				# so get_gl_entries can still book Dr expense / Cr payable.
				self.add_employer_provision_row(struct_row, display_amount)
			# Nothing to show this time: no paid days, the condition does not hold,
			# or the component is no longer shown.
			return False

		else:
			if amount is None:
				# the condition does not hold (or the ESI share is not due)
				return False

			# default behavior, the system does not add if component amount is zero
			# if remove_if_zero_valued is unchecked, then ask system to add component row
			remove_if_zero_valued = frappe.get_cached_value(
				"Salary Component", struct_row.salary_component, "remove_if_zero_valued"
			)

			default_amount = 0

			# A fixed amount of nil gives nil like any other amount: the row is written
			# at nil where the component is kept at nil, and no row otherwise. An
			# amount typed on the slip in its place has no base and does not stand
			# (``drop_rows_nothing_gives``).
			if amount or struct_row.amount_based_on_formula or not remove_if_zero_valued:
				default_amount = self.eval_condition_and_formula(struct_row, self.default_data)
				written = self.update_component_row(
					struct_row,
					amount,
					component_type,
					data=self.data,
					default_amount=default_amount,
					remove_if_zero_valued=remove_if_zero_valued,
				)
				# A formula that comes to nothing writes no row (or the row goes again for
				# the unpaid days): the structure gives nothing then, whatever was asked.
				return any(d is written for d in self.get(component_type))
			# nothing to write: the amount is nil and the component is not kept at nil
			return False

	def drop_rows_no_longer_given(self, component_type, components):
		"""Take off the slip the rows of ``components``: the ones the Salary Structure
		has but does not give this time. Rows are kept from one save of a draft to the
		next and only updated, so a row the structure no longer writes (its condition
		stopped holding once the unpaid days were corrected; no employer's share left to
		show) would stay with its old amount: paid or deducted, taxed, and read by the
		PF and ESI returns. A draft saved again is what a new slip would be. So an
		amount typed on the slip for such a component goes too. What an Additional
		Salary put there stays, and so does a tax row: the tax writes it after this
		pass. Returns True when a row went or changed."""
		gone = [
			d
			for d in self.get(component_type)
			if d.salary_component in components
			and not d.additional_salary
			and not d.variable_based_on_taxable_salary
		]
		reset = False
		for d in self.get(component_type):
			if d.salary_component in components and d.additional_salary and flt(d.default_amount):
				# An Additional Salary that overwrote the structure's amount: the structure
				# has no part in the row now, as on a new slip, where it is the Salary
				# Component that says whether the amount is for the paid days.
				d.default_amount = 0
				for attr, value in get_salary_component_data(d.salary_component).items():
					if attr in COMPONENT_ROW_ATTRIBUTES:
						d.set(attr, value)
				reset = True
		if not gone:
			return reset
		self.set(component_type, [d for d in self.get(component_type) if d not in gone])
		self.say_taken_off(
			gone,
			_("Taken off the slip, as neither the Salary Structure nor an Additional Salary gives it now: {0}"),
		)
		return True

	def drop_rows_of_additional_salaries_gone(self, component_type):
		"""Take off the slip what an Additional Salary put there on an earlier save of
		this draft, when it does not apply any more: disabled since, or outside the
		slip's dates now. The row would stay otherwise, and be paid all the same.
		(One that is cancelled has gone before this: see
		``drop_rows_of_cancelled_additional_salaries``.)"""
		linked = [d for d in self.get(component_type) if d.additional_salary]
		if not linked:
			return
		applies = {
			d.name
			for d in get_additional_salaries(self.employee, self.start_date, self.end_date, component_type)
		}
		self.take_off_additional_salary_rows(
			component_type,
			[d for d in linked if d.additional_salary not in applies],
			_("Taken off the slip, as its Additional Salary does not apply now: {0}"),
		)

	def drop_rows_of_cancelled_additional_salaries(self):
		"""Take off the slip what an Additional Salary put there that is cancelled (or
		deleted) now. Done before the slip's links are checked: see ``_validate_links``."""
		linked = {
			d.additional_salary
			for table in TABLES_AN_ADDITIONAL_SALARY_WRITES
			for d in self.get(table) or []
			if d.additional_salary
		}
		if not linked:
			return
		stands = set(
			frappe.get_all(
				"Additional Salary", filters={"name": ("in", list(linked)), "docstatus": ("<", 2)}, pluck="name"
			)
		)
		for component_type in ("earnings", "deductions"):
			self.take_off_additional_salary_rows(
				component_type,
				[
					d
					for d in self.get(component_type)
					if d.additional_salary and d.additional_salary not in stands
				],
				_("Taken off the slip, as its Additional Salary is cancelled: {0}"),
			)
		# An employer's share given by Additional Salary (the arrear of a Payroll
		# Correction). That table is hidden and rebuilt whenever the slip is worked
		# out, but its links are checked with the rest: the row goes here, unsaid.
		self.set(
			"employer_provisions",
			[
				d
				for d in self.get("employer_provisions") or []
				if not d.additional_salary or d.additional_salary in stands
			],
		)

	def take_off_additional_salary_rows(self, component_type, gone, alert):
		"""Take rows an Additional Salary put there off the slip, and say so."""
		if not gone:
			return
		# what an Additional Salary gave was on the slip before this calculation, with
		# or without a name of its own yet (a slip amended or copied has none): it is told
		went = [
			frappe._dict(name=d.additional_salary, salary_component=d.salary_component, amount=d.amount)
			for d in gone
		]
		self.set(component_type, [d for d in self.get(component_type) if d not in gone])
		self.say_taken_off(went, alert)

	def is_working_copy(self):
		"""A copy of a slip worked out for a figure of a later month and thrown away."""
		return getattr(self, "_working_copy", False)

	def say_taken_off(self, rows, alert):
		"""Tell whoever works the slip out which paid or deducted rows went.

		Only of rows the slip came with: saved before, or sent with a new slip (by
		API, by import). One this very calculation wrote (a new slip is worked out
		twice, a table may be gone over again) nobody has seen. Nor of an employer's
		information row. What is kept on the slip is written when it is saved:
		``note_what_went``."""
		if self.is_working_copy():
			return
		rows = [
			d
			for d in rows
			if flt(d.amount)
			and (d.get("name") or not getattr(d, "_written", False))
			and not d.get("statistical_component")
		]
		if rows:
			frappe.msgprint(alert.format(", ".join(d.salary_component for d in rows)), alert=True)

	def note_what_went(self):
		"""Keep on the slip which paid or deducted rows went with this save: slips
		submitted in bulk show the alert to nobody, and the pay now differs from the
		draft someone looked at.

		Told from the slip as it was stored, not from what this calculation took off.
		The form works a slip out without saving it: by the time it is saved the rows
		are off it already, and what is worked out and thrown away leaves no trace. A
		slip that amends another is told from that one. And told from the rows the
		save itself came with, where they are not the stored ones: typed on the slip,
		sent by API or by import, copied from another slip."""
		stored = self.get_doc_before_save()
		if not stored and self.amended_from:
			stored = frappe.get_doc("Salary Slip", self.amended_from)
		came = getattr(self, "_as_it_came", None) or {}

		gone = []
		for component_type in ("earnings", "deductions"):
			before = list(stored.get(component_type)) if stored else []
			known = {(d.salary_component, d.additional_salary or "") for d in before}
			before += [
				d
				for d in came.get(component_type) or []
				if (d.salary_component, d.additional_salary or "") not in known
			]
			# A component's own amount is still on the slip in its own row, or under an
			# Additional Salary that overwrites it. What an Additional Salary gave has
			# gone with its row, whatever else the component still has on the slip.
			own = {
				d.salary_component
				for d in self.get(component_type)
				# a row brought to nil (a component kept at nil) pays nothing any more
				if (not d.additional_salary or flt(d.default_amount)) and flt(d.amount)
			}
			links = {d.additional_salary for d in self.get(component_type)}
			gone += [
				d
				for d in before
				if flt(d.amount)
				and not d.statistical_component
				and (d.additional_salary or d.salary_component) not in (links if d.additional_salary else own)
			]
		if not gone:
			return

		linked = {d.additional_salary for d in gone if d.additional_salary}
		stands = set()
		if linked:
			stands = set(
				frappe.get_all(
					"Additional Salary", filters={"name": ("in", list(linked)), "docstatus": ("<", 2)}, pluck="name"
				)
			)
		cancelled = sorted(linked - stands)
		# Why a component's own row went: the state's rules give professional tax and
		# the welfare fund. Any other row had nothing to give it: the Salary Structure
		# gives nothing for it now, or it was typed on the slip.
		own = [d for d in gone if not d.additional_salary]
		by_state = set()
		if own:
			from indian_hrms_compliance.overrides.state_statutory import mapped_components

			by_state = mapped_components(self.company)
		for note, rows in (
			(
				_("Taken off on saving, as the state's rules give nothing for it now: {0}"),
				[d for d in own if d.salary_component in by_state],
			),
			(
				_(
					"Taken off on saving, as neither the Salary Structure nor an Additional Salary "
					"gives it now (an amount typed on a slip is not kept): {0}"
				),
				[d for d in own if d.salary_component not in by_state],
			),
			(
				_(
					"Taken off on saving, as its Additional Salary does not apply now "
					"(disabled, or outside the slip's dates): {0}"
				),
				[d for d in gone if d.additional_salary in stands],
			),
			(
				_("Taken off, as Additional Salary {0} was cancelled: {1}").format(", ".join(cancelled), "{0}"),
				[d for d in gone if d.additional_salary in cancelled],
			),
		):
			if rows:
				self.add_comment(
					"Info",
					note.format(
						", ".join(
							f"{d.salary_component} ({fmt_money(d.amount, currency=self.currency)})" for d in rows
						)
					),
				)

	def add_accrual_component(self, struct_row, amount):
		"""An accrual earning (e.g. a bonus paid at year end) is not paid on this slip:
		its prorated amount is accrued in the Employee Benefit Ledger and paid later
		through Additional Salary (see the Accrued Earnings report)."""
		if amount is None:  # condition false for this slip
			return

		self.default_data[struct_row.abbr] = flt(amount)
		if struct_row.depends_on_payment_days:
			amount = (
				flt(amount) * flt(self.payment_days) / cint(self.total_working_days)
				if self.total_working_days
				else 0
			)
		amount = flt(amount, struct_row.precision("amount"))
		self.data[struct_row.abbr] = amount
		if not amount or struct_row.is_flexible_benefit:
			# flexible benefits accrue from the employee's benefit allocation instead
			return

		self.append("accrued_benefits", {"salary_component": struct_row.salary_component, "amount": amount})
		self.benefit_ledger_components.append(
			{
				"salary_component": struct_row.salary_component,
				"amount": amount,
				"is_accrual": 1,
				"transaction_type": "Accrual",
				"flexible_benefit": 0,
				"remarks": "Accrual Component assigned via salary structure",
			}
		)

	def add_employer_provision_row(self, struct_row, amount):
		self.append(
			"employer_provisions",
			{
				"salary_component": struct_row.salary_component,
				"abbr": struct_row.abbr,
				"amount": flt(amount, struct_row.precision("amount")),
				"default_amount": flt(amount, struct_row.precision("amount")),
				"depends_on_payment_days": struct_row.depends_on_payment_days,
				"statistical_component": 1,
				"do_not_include_in_total": 1,
				"do_not_include_in_accounts": 1,
				"is_tax_applicable": 0,
			},
		)

	def add_statistical_info_row(self, struct_row, amount, component_type):
		"""Append a statistical (employer-side) component to the slip as an
		information-only row. Shown to the employee, but flagged so it never
		enters gross / net (``do_not_include_in_total``) nor the accrual JE
		(``do_not_include_in_accounts``). The component stays statistical, so the
		amount is still booked as a provision by ``add_statutory_provision_entries``."""
		amount = flt(amount, struct_row.precision("amount"))
		# add_structure_component can run over several passes; find-or-update the
		# existing info row instead of appending a duplicate each time.
		row = next(
			(
				d
				for d in self.get(component_type)
				if d.salary_component == struct_row.salary_component and not d.additional_salary
			),
			None,
		) or self.append(component_type, {})
		row.update(
			{
				"salary_component": struct_row.salary_component,
				"abbr": struct_row.abbr,
				"amount": amount,
				"default_amount": amount,
				"depends_on_payment_days": struct_row.depends_on_payment_days,
				"statistical_component": 1,
				"do_not_include_in_total": 1,
				"do_not_include_in_accounts": 1,
				"is_tax_applicable": 0,
			}
		)
		return self.given(row)

	def get_data_for_eval(self):
		"""Returns data for evaluating formula"""
		data = frappe._dict()
		employee = frappe.get_cached_doc("Employee", self.employee).as_dict()

		if not hasattr(self, "_salary_structure_assignment"):
			self.set_salary_structure_assignment()

		data.update(self._salary_structure_assignment)
		data.update(self.as_dict())
		data.update(employee)

		data.update(self.get_component_abbr_map())

		# shallow copy of data to store default amounts (without payment days) for tax calculation
		default_data = data.copy()

		rows = [d for key in ("earnings", "deductions") for d in self.get(key)]
		own = {d.abbr for d in rows if not d.additional_salary}
		for d in rows:
			if d.additional_salary and d.abbr in own:
				# An Additional Salary beside the structure's own row (an arrear of Basic,
				# say) must not replace it: formulas work on this month's own amount.
				continue
			default_data[d.abbr] = d.default_amount or 0
			data[d.abbr] = d.amount or 0

		return data, default_data

	def get_component_abbr_map(self):
		def _fetch_component_values():
			return {
				component_abbr: 0
				for component_abbr in frappe.get_all("Salary Component", pluck="salary_component_abbr")
			}

		return frappe.cache().get_value(SALARY_COMPONENT_VALUES, generator=_fetch_component_values)

	def esi_stays_covered(self, struct_row) -> bool:
		"""ESI was deducted earlier in this contribution period (April-September or
		October-March), so the employee stays covered until it ends even though the
		wages now fail the structure's condition (S.O. 2351(E) of 8 May 2026)."""
		from indian_hrms_compliance.overrides.esi_generator import stays_covered

		return stays_covered(self, struct_row.salary_component)

	def esi_share_not_due(self, struct_row) -> bool:
		"""No employee's ESI share on an average daily wage within the exempt amount,
		and no employer's share for a person with disability during the three years
		of relief (S.O. 6338(E) of 20 November 2026; Central Rules 2026, rule 19(2))."""
		from indian_hrms_compliance.overrides.esi_generator import share_not_due

		return share_not_due(self, struct_row.salary_component)

	def eval_condition_and_formula(self, struct_row, data, condition_data=None):
		# Eligibility CONDITIONS are judged against the monthly (unprorated)
		# component values (`condition_data`), so a threshold like PF's "monthly
		# basic <= 15000" is tested on the wage RATE, not a prorated mid-month
		# amount — otherwise a late-month joiner's basic (a few days' worth) trips
		# the check and gets PF he isn't due. The FORMULA (the actual amount)
		# stays on `data`, which prorates exactly as before. Callers that don't
		# pass condition_data keep the old behaviour (condition == formula data).
		condition_data = condition_data if condition_data is not None else data
		try:
			condition, formula, amount = struct_row.condition, struct_row.formula, struct_row.amount
			if self.esi_share_not_due(struct_row):
				return None
			if (
				condition
				and not _safe_eval(condition, self.whitelisted_globals, condition_data)
				and not self.esi_stays_covered(struct_row)
			):
				return None
			if struct_row.amount_based_on_formula and formula:
				amount = flt(
					_safe_eval(formula, self.whitelisted_globals, data), struct_row.precision("amount")
				)
			if amount:
				data[struct_row.abbr] = amount

			return amount

		except NameError as ne:
			throw_error_message(
				struct_row,
				ne,
				title=_("Name error"),
				description=_("This error can be due to missing or deleted field."),
			)
		except SyntaxError as se:
			throw_error_message(
				struct_row,
				se,
				title=_("Syntax error"),
				description=_("This error can be due to invalid syntax."),
			)
		except Exception as exc:
			throw_error_message(
				struct_row,
				exc,
				title=_("Error in formula or condition"),
				description=_("This error can be due to invalid formula or condition."),
			)
			raise

	def add_employee_benefits(self):
		"""Flexible benefits (v16 model). The yearly allocation comes from the
		employee's Benefit Application, else the Salary Structure Assignment. Each
		cycle a share is paid or accrued according to the component's payout method;
		both are recorded in the Employee Benefit Ledger on submit."""
		if not self.payroll_period:
			return

		if not hasattr(self, "_salary_structure_assignment"):
			self.set_salary_structure_assignment()
		if not getattr(self, "_salary_structure_assignment", None):
			return

		employee_benefits = self.get_yearly_benefits()
		if employee_benefits:
			employee_benefits = self.get_current_period_employee_benefit_amounts(employee_benefits)
			self.add_current_period_employee_benefits(employee_benefits)

	def get_yearly_benefits(self) -> list:
		self.benefit_details_parent, self.benefit_details_doctype = get_benefits_details_parent(
			self.employee, self.payroll_period.name, self._salary_structure_assignment.name
		)
		if not self.benefit_details_parent:
			return []

		SalaryComponent = frappe.qb.DocType("Salary Component")
		EmployeeBenefitDetail = frappe.qb.DocType(self.benefit_details_doctype)
		return (
			frappe.qb.from_(EmployeeBenefitDetail)
			.join(SalaryComponent)
			.on(EmployeeBenefitDetail.salary_component == SalaryComponent.name)
			.select(
				EmployeeBenefitDetail.salary_component,
				EmployeeBenefitDetail.amount.as_("yearly_amount"),
				SalaryComponent.payout_method,
				SalaryComponent.depends_on_payment_days,
				SalaryComponent.round_to_the_nearest_integer,
				SalaryComponent.final_cycle_accrual_payout,
			)
			.where(EmployeeBenefitDetail.parent == self.benefit_details_parent)
			.where(EmployeeBenefitDetail.parenttype.isin(["Salary Structure Assignment", "Employee Benefit Application"]))
			.where(SalaryComponent.is_flexible_benefit == 1)
			.where(
				SalaryComponent.payout_method.isin(
					[
						"Pay every payroll cycle",
						"Accrue and payout at end of payroll period",
						"Accrue per cycle, pay only on claim",
					]
				)
			)
			.run(as_dict=True)
		)

	def add_current_period_employee_benefits(self, employee_benefits):
		"""Paid shares go to earnings, accrued shares to Accrued Benefits; both are
		queued for the Employee Benefit Ledger."""
		for benefit in employee_benefits:
			if benefit.amount <= 0:
				continue

			earning_component = get_salary_component_data(benefit.salary_component)
			if not earning_component.is_flexible_benefit:
				continue
			# the share is already prorated above: the row must not be prorated again
			earning_component = frappe._dict(earning_component, depends_on_payment_days=0)

			if benefit.is_accrual:
				self.append(
					"accrued_benefits", {"salary_component": benefit.salary_component, "amount": benefit.amount}
				)
			else:
				row = self.update_component_row(earning_component, benefit.amount, "earnings")
				if row and benefit.get("unclaimed_payout"):
					# Indian FBP: a balance paid without bills is salary, so it is taxed
					# even when the component (claimed against bills) is exempt.
					row.is_tax_applicable = 1

			if benefit.is_accrual:
				transaction_type, remarks = "Accrual", "Pro rata flexible benefit accrual"
			elif benefit.get("unclaimed_payout"):
				transaction_type, remarks = "Payout", "Unclaimed flexible benefit paid in the final payroll cycle"
			else:
				transaction_type, remarks = "Payout", "Flexible benefit payout"

			self.benefit_ledger_components.append(
				{
					"salary_component": benefit.salary_component,
					"is_accrual": benefit.is_accrual,
					"amount": flt(benefit.amount),
					"transaction_type": transaction_type,
					"flexible_benefit": 1,
					"yearly_benefit": benefit.get("yearly_amount", 0),
					"remarks": remarks,
				}
			)
			if benefit.get("unclaimed_payout") and benefit.get("accrued_this_cycle"):
				# the final cycle's own share is accrued too, so accrued == paid at year end
				self.benefit_ledger_components.append(
					{
						"salary_component": benefit.salary_component,
						"is_accrual": 1,
						"amount": flt(benefit.accrued_this_cycle),
						"transaction_type": "Accrual",
						"flexible_benefit": 1,
						"yearly_benefit": benefit.get("yearly_amount", 0),
						"remarks": "Pro rata flexible benefit accrual",
					}
				)

	def get_current_period_employee_benefit_amounts(self, employee_benefits):
		"""Share of each yearly benefit for this slip, by payout method."""
		# the year's last cycle, or the employee's own last one (relieved in this slip):
		# accrued benefits are settled now, there is no later slip to pay them
		is_last_payroll_cycle = bool(
			self.payroll_period and getdate(self.payroll_period.end_date) <= getdate(self.end_date)
		) or bool(self.relieving_date and getdate(self.relieving_date) <= getdate(self.end_date))
		total_sub_periods = get_period_factor(
			self.employee, self.start_date, self.end_date, self.payroll_frequency, self.payroll_period
		)[0]
		ledger_map = self._get_benefit_ledger_entries(employee_benefits)
		precision = frappe.get_precision("Employee Benefit Detail", "amount")

		for benefit in employee_benefits:
			current_period_benefit = flt(benefit.yearly_amount) / total_sub_periods if total_sub_periods else 0
			if benefit.depends_on_payment_days:
				current_period_benefit = (
					flt(current_period_benefit) * flt(self.payment_days) / cint(self.total_working_days)
					if cint(self.total_working_days)
					else 0
				)

			total_accrued = ledger_map[benefit.salary_component].get("Accrual", 0)
			total_paid = ledger_map[benefit.salary_component].get("Payout", 0)

			current_period_benefit, is_accrual = self._get_benefit_amount_and_transaction_type(
				benefit, current_period_benefit, total_accrued, total_paid, is_last_payroll_cycle
			)

			current_period_benefit = flt(current_period_benefit, precision)
			if benefit.round_to_the_nearest_integer:
				current_period_benefit = rounded(current_period_benefit or 0)
			benefit.is_accrual = is_accrual
			benefit.amount = current_period_benefit

		return employee_benefits

	def _get_benefit_ledger_entries(self, employee_benefits):
		"""Accrued and paid totals so far this payroll period, by component and type."""
		from collections import defaultdict

		ledger_entries = frappe.get_all(
			"Employee Benefit Ledger",
			filters={
				"employee": self.employee,
				"salary_component": ["in", [benefit.salary_component for benefit in employee_benefits]],
				"payroll_period": self.payroll_period.name,
				"salary_slip": ["!=", self.name or ""],
			},
			fields=["salary_component", "transaction_type", "amount"],
		)
		benefit_ledger_map = defaultdict(lambda: defaultdict(float))
		for entry in ledger_entries:
			benefit_ledger_map[entry["salary_component"]][entry["transaction_type"]] += entry["amount"]

		return benefit_ledger_map

	def _claimed_this_cycle(self, salary_component):
		"""Benefit-claim payouts landing on this slip through Additional Salary."""
		return sum(
			flt(row.amount)
			for row in self.earnings
			if row.salary_component == salary_component and row.get("additional_salary")
		)

	def _get_benefit_amount_and_transaction_type(
		self, benefit, current_period_benefit, total_accrued, total_paid, is_last_payroll_cycle
	):
		yearly = flt(benefit.yearly_amount)
		remaining = yearly - total_accrued
		if 0 <= remaining < current_period_benefit:
			current_period_benefit = max(remaining, 0)  # never past the yearly allocation

		if benefit.payout_method == "Pay every payroll cycle":
			if 0 <= yearly - total_paid < current_period_benefit:
				current_period_benefit = max(yearly - total_paid, 0)
			return current_period_benefit, 0

		claimed = self._claimed_this_cycle(benefit.salary_component)
		total_paid += claimed

		if benefit.payout_method == "Accrue per cycle, pay only on claim":
			if total_paid > total_accrued + current_period_benefit:
				# claimed ahead of accrual: the excess comes out of this cycle's accrual
				current_period_benefit = max(current_period_benefit - (total_paid - total_accrued), 0)
			if not (is_last_payroll_cycle and benefit.final_cycle_accrual_payout):
				return current_period_benefit, 1
		elif not is_last_payroll_cycle:  # Accrue and payout at end of payroll period
			return current_period_benefit, 1

		# final cycle: pay out everything accrued (including this cycle) and unpaid
		benefit.accrued_this_cycle = current_period_benefit
		benefit.unclaimed_payout = 1
		return max(total_accrued + current_period_benefit - total_paid, 0), 0

	def add_additional_salary_components(self, component_type):
		additional_salaries = get_additional_salaries(
			self.employee, self.start_date, self.end_date, component_type
		)

		left = {}  # of each advance recovered here
		for additional_salary in additional_salaries:
			component_data = get_salary_component_data(additional_salary.component)
			remove_if_zero_valued = frappe.get_cached_value(
				"Salary Component", additional_salary.component, "remove_if_zero_valued"
			)
			if component_type == "deductions" and additional_salary.ref_doctype == "Employee Advance":
				advance = additional_salary.ref_docname
				if advance not in left:
					left[advance] = self.left_of_advance(advance)
				additional_salary.amount = min(flt(additional_salary.amount), left[advance])
				left[advance] -= additional_salary.amount
				if not additional_salary.amount:
					continue
			if flt(additional_salary.amount) == 0 and remove_if_zero_valued:
				continue
			if component_type == "earnings" and frappe.get_cached_value(
				"Salary Component", additional_salary.component, "statistical_component"
			):
				# An employer contribution (say employer PF on an arrear): booked as a
				# provision like the structure's own, never paid to the employee.
				self.append(
					"employer_provisions",
					{
						"salary_component": component_data.salary_component,
						"abbr": component_data.abbr,
						"amount": flt(additional_salary.amount),
						"additional_amount": flt(additional_salary.amount),
						"additional_salary": additional_salary.name,
						"statistical_component": 1,
						"do_not_include_in_total": 1,
						"do_not_include_in_accounts": 1,
						"is_tax_applicable": 0,
					},
				)
				continue
			self.update_component_row(
				component_data,
				additional_salary.amount,
				component_type,
				additional_salary,
				is_recurring=additional_salary.is_recurring,
			)

			if component_type == "earnings" and flt(additional_salary.amount) and (
				(additional_salary.ref_doctype == "Employee Benefit Claim" and component_data.is_flexible_benefit)
				or component_data.accrual_component
			):
				# a payout against an earlier accrual: record it in the Employee Benefit Ledger
				if additional_salary.ref_doctype == "Employee Benefit Claim":
					remarks = f"Payout against Employee Benefit Claim {additional_salary.ref_docname}"
					flexible_benefit = 1
				else:
					remarks = "Accrual Component payout via Additional Salary"
					flexible_benefit = 0
				self.benefit_ledger_components.append(
					{
						"salary_component": additional_salary.component,
						"amount": additional_salary.amount,
						"is_accrual": 0,
						"transaction_type": "Payout",
						"flexible_benefit": flexible_benefit,
						"remarks": remarks,
					}
				)

	def left_of_advance(self, name) -> float:
		"""What is still to be recovered. Since the recovery was planned, part of the advance may
		have been claimed as expenses, returned in cash or deducted by another salary."""
		from indian_hrms_compliance.hr.doctype.employee_advance.employee_advance import left_to_recover

		figures = ["paid_amount", "claimed_amount", "return_amount"]
		advance = frappe.db.get_value("Employee Advance", name, figures, as_dict=True)
		return left_to_recover(advance) if advance else 0

	def add_tax_components(self):
		# Calculate variable_based_on_taxable_salary after all components updated in salary slip
		tax_components, self.other_deduction_components = [], []
		for d in self._salary_structure_doc.get("deductions"):
			if d.variable_based_on_taxable_salary == 1 and not d.formula and not flt(d.amount):
				tax_components.append(d.salary_component)
			else:
				self.other_deduction_components.append(d.salary_component)

		# Where the Salary Structure names none: the tax components of the Salary
		# Component master, on every working out. Not by a tax row left on the slip:
		# one taken off by hand would leave the pay untaxed, one typed there would
		# be taxed twice.
		if not tax_components:
			tax_components = self.get_tax_components()
			if self.is_new() and not self.is_working_copy():
				frappe.msgprint(
					_(
						"Added tax components from the Salary Component master as the salary structure didn't have any tax component."
					),
					indicator="blue",
					alert=True,
				)

		self._component_based_variable_tax = {}
		if tax_components and self.payroll_period and self.salary_structure:
			self.tax_slab = self.get_income_tax_slabs()
			self.compute_taxable_earnings_for_year()

		if self.handle_additional_salary_tax_component():
			self._component_based_variable_tax.setdefault(self.additional_salary_component, {})
			self.calculate_variable_tax(self.additional_salary_component, True)
			return

		for tax_component in tax_components:
			self._component_based_variable_tax.setdefault(tax_component, {})
			self.calculate_variable_based_on_taxable_salary(tax_component)
			if self._component_based_variable_tax[tax_component]:
				tax_amount = self._component_based_variable_tax[tax_component]["current_tax_amount"]
				tax_row = get_salary_component_data(tax_component)
				self.update_component_row(tax_row, tax_amount, "deductions")

	def get_tax_components(self) -> list:
		"""
		Returns:
		        list: The tax component of the company; if none is defined for the
		        company, the default one. Never two: each would take the whole tax.
		"""
		tax_components = frappe.cache().get_value(
			TAX_COMPONENTS_BY_COMPANY, self._fetch_tax_components_by_company
		)

		default_tax_components = tax_components.get("default", [])
		found = tax_components.get(self.company, default_tax_components)
		return [self._tax_component_in_use(found)] if len(found) > 1 else found

	def _tax_component_in_use(self, components) -> str:
		"""Of several, the one of the employee's last slip, else of the company's last one: tax
		paid under another component does not count as paid. Else the first by name."""
		ss, sd = frappe.qb.DocType("Salary Slip"), frappe.qb.DocType("Salary Detail")
		for whose in (ss.employee == self.employee, ss.company == self.company):
			last = (
				frappe.qb.from_(ss)
				.join(sd)
				.on(sd.parent == ss.name)
				.select(sd.salary_component)
				.where(whose & (ss.company == self.company) & (ss.docstatus == 1))
				.where((sd.parentfield == "deductions") & sd.salary_component.isin(components) & (sd.amount > 0))
				.orderby(ss.start_date, order=frappe.qb.desc)
				.orderby(sd.salary_component)
				.limit(1)
			).run()
			if last:
				return last[0][0]
		return min(components)

	def _fetch_tax_components_by_company(self) -> dict:
		"""
		Returns:
		    dict: A dictionary containing tax components grouped by company.

		Raises:
		    None
		"""

		tax_components = {}
		sc = frappe.qb.DocType("Salary Component")
		sca = frappe.qb.DocType("Salary Component Account")

		components = (
			frappe.qb.from_(sc)
			.left_join(sca)
			.on(sca.parent == sc.name)
			.select(
				sc.name,
				sca.company,
			)
			.where(sc.variable_based_on_taxable_salary == 1)
			.where(sc.disabled == 0)
		).run(as_dict=True)

		for component in components:
			key = component.company or "default"
			tax_components.setdefault(key, [])
			tax_components[key].append(component.name)

		return tax_components

	def handle_additional_salary_tax_component(self) -> bool:
		component = next(
			(d for d in self.get("deductions") if d.variable_based_on_taxable_salary and d.additional_salary),
			None,
		)

		if not component:
			return False

		additional_salary = frappe.db.get_value(
			"Additional Salary",
			component.additional_salary,
			["amount", "overwrite_salary_structure_amount"],
			as_dict=1,
		)
		self.additional_salary_amount = additional_salary.amount
		self.additional_salary_component = component.salary_component

		if additional_salary.overwrite_salary_structure_amount:
			return True
		else:
			# overwriting disabled, remove addtional salary tax component
			self.get("deductions", []).remove(component)
			return False

	def update_component_row(
		self,
		component_data,
		amount,
		component_type,
		additional_salary=None,
		is_recurring=0,
		data=None,
		default_amount=None,
		remove_if_zero_valued=None,
	):
		component_row = None
		for d in self.get(component_type):
			if d.salary_component != component_data.salary_component:
				continue

			if (not d.additional_salary and (not additional_salary or additional_salary.overwrite)) or (
				additional_salary and additional_salary.name == d.additional_salary
			):
				component_row = d
				break

		if component_row and additional_salary and additional_salary.overwrite and component_row.additional_salary:
			# The row of an earlier save of this draft. The structure's part of it is the
			# row this pass has just written (taken off again below), not what an earlier
			# save found: by that part the amount is paid as it is or for the paid days.
			fresh = next(
				(
					d
					for d in self.get(component_type)
					if d.salary_component == component_data.salary_component and not d.additional_salary
				),
				None,
			)
			if fresh:
				for attr in COMPONENT_ROW_ATTRIBUTES:
					component_row.set(attr, fresh.get(attr))
				component_row.default_amount = flt(fresh.default_amount)

		if additional_salary and additional_salary.overwrite:
			# Additional Salary with overwrite checked, remove default rows of same component
			self.set(
				component_type,
				[
					d
					for d in self.get(component_type)
					if d.salary_component != component_data.salary_component
					or (d.additional_salary and additional_salary.name != d.additional_salary)
					or d == component_row
				],
			)

		if not component_row:
			if not (amount or default_amount) and remove_if_zero_valued:
				return

			component_row = self.append(component_type)
			for attr in COMPONENT_ROW_ATTRIBUTES:
				component_row.set(attr, component_data.get(attr))

		if additional_salary:
			if additional_salary.overwrite:
				component_row.additional_amount = flt(
					flt(amount) - flt(component_row.get("default_amount", 0)),
					component_row.precision("additional_amount"),
				)
			else:
				component_row.default_amount = 0
				component_row.additional_amount = amount

			component_row.is_recurring_additional_salary = is_recurring
			component_row.additional_salary = additional_salary.name
			component_row.deduct_full_tax_on_selected_payroll_date = (
				additional_salary.deduct_full_tax_on_selected_payroll_date
			)
		else:
			component_row.default_amount = default_amount or amount
			component_row.additional_amount = 0
			component_row.deduct_full_tax_on_selected_payroll_date = (
				component_data.deduct_full_tax_on_selected_payroll_date
			)

		component_row.amount = amount

		# Already-final amounts are not prorated again: Arrear / Payroll Correction pay
		# for days of earlier cycles, a benefit claim may cover several cycles, and an
		# accrual payout releases what earlier cycles accrued.
		skip_payment_days_adjustment = (
			additional_salary
			and additional_salary.get("ref_doctype") in ("Arrear", "Payroll Correction", "Employee Benefit Claim")
		) or component_row.get("accrual_component")
		if skip_payment_days_adjustment:
			# final amount: keep tax projections from prorating it again
			component_row.depends_on_payment_days = 0
		else:
			self.update_component_amount_based_on_payment_days(component_row, remove_if_zero_valued)

		if data:
			data[component_row.abbr] = component_row.amount

		return self.given(component_row)

	def given(self, row):
		"""A row written in this working out of the slip: by the Salary Structure, an
		Additional Salary, the state's rules, the tax, a benefit, the timesheets. What
		nothing has written by the end of it goes (``drop_rows_nothing_gives``)."""
		row._given = row._written = True
		return row

	def update_component_amount_based_on_payment_days(self, component_row, remove_if_zero_valued=None):
		component_row.amount = self.get_amount_based_on_payment_days(component_row)[0]

		# remove 0 valued components that have been updated later
		if component_row.amount == 0 and remove_if_zero_valued:
			self.remove(component_row)

	def set_precision_for_component_amounts(self):
		for component_type in ("earnings", "deductions"):
			for component_row in self.get(component_type):
				component_row.amount = flt(component_row.amount, component_row.precision("amount"))

	def calculate_variable_based_on_taxable_salary(self, tax_component):
		if not self.payroll_period:
			frappe.msgprint(
				_("Start and end dates not in a valid Payroll Period, cannot calculate {0}.").format(
					tax_component
				)
			)
			return

		return self.calculate_variable_tax(tax_component)

	def calculate_variable_tax(self, tax_component, has_additional_salary_tax_component=False):
		self.previous_total_paid_taxes = self.get_tax_paid_in_period(
			self.payroll_period.start_date, self.start_date, tax_component
		)

		# Structured tax amount
		eval_locals, default_data = self.get_data_for_eval()
		self.total_structured_tax_amount, __ = calculate_tax_by_tax_slab(
			self.total_taxable_earnings_without_full_tax_addl_components,
			self.tax_slab,
			self.whitelisted_globals,
			eval_locals,
		)

		if has_additional_salary_tax_component:
			self.current_structured_tax_amount = self.additional_salary_amount
		else:
			self.current_structured_tax_amount = (
				self.total_structured_tax_amount - self.previous_total_paid_taxes
			) / self.remaining_sub_periods

		# Total taxable earnings with additional earnings with full tax
		self.full_tax_on_additional_earnings = 0.0
		if self.current_additional_earnings_with_full_tax:
			self.total_tax_amount, __ = calculate_tax_by_tax_slab(
				self.total_taxable_earnings, self.tax_slab, self.whitelisted_globals, eval_locals
			)
			self.full_tax_on_additional_earnings = self.total_tax_amount - self.total_structured_tax_amount

		self.current_tax_amount = max(
			0,
			flt(
				self.current_structured_tax_amount
				if has_additional_salary_tax_component
				else (self.current_structured_tax_amount + self.full_tax_on_additional_earnings)
			),
		)

		self._component_based_variable_tax[tax_component].update(
			{
				"previous_total_paid_taxes": self.previous_total_paid_taxes,
				"total_structured_tax_amount": self.total_structured_tax_amount,
				"current_structured_tax_amount": self.current_structured_tax_amount,
				"full_tax_on_additional_earnings": self.full_tax_on_additional_earnings,
				"current_tax_amount": self.current_tax_amount,
			}
		)

	def get_income_tax_slabs(self):
		income_tax_slab = self._salary_structure_assignment.income_tax_slab

		if not income_tax_slab:
			frappe.throw(
				_("Income Tax Slab not set in Salary Structure Assignment: {0}").format(
					get_link_to_form("Salary Structure Assignment", self._salary_structure_assignment.name)
				),
				title=_("Missing Tax Slab"),
			)

		income_tax_slab_doc = frappe.get_cached_doc("Income Tax Slab", income_tax_slab)
		if income_tax_slab_doc.disabled:
			frappe.throw(_("Income Tax Slab: {0} is disabled").format(income_tax_slab))

		if getdate(income_tax_slab_doc.effective_from) > getdate(self.payroll_period.start_date):
			frappe.throw(
				_("Income Tax Slab must be effective on or before Payroll Period Start Date: {0}").format(
					self.payroll_period.start_date
				)
			)

		return income_tax_slab_doc

	def get_taxable_earnings_for_prev_period(self, start_date, end_date, allow_tax_exemption=False):
		exempted_amount = 0
		taxable_earnings = self.get_salary_slip_details(
			start_date, end_date, parentfield="earnings", is_tax_applicable=1
		)

		if allow_tax_exemption:
			exempted_amount = self.get_salary_slip_details(
				start_date, end_date, parentfield="deductions", exempted_from_income_tax=1
			)

		opening_taxable_earning = self.get_opening_for("taxable_earnings_till_date", start_date, end_date)

		return (taxable_earnings + opening_taxable_earning) - exempted_amount, exempted_amount

	def get_opening_for(self, field_to_select, start_date, end_date):
		return self._opening_figures().get(field_to_select) or 0

	def _opening_figures(self):
		"""Earnings and tax of this tax year from before the system held the salary.

		Read from the assignment in force and, when it carries neither figure, from the
		latest earlier assignment of the year that does: a raise in the middle of the year
		must not drop them.
		"""
		assignment = self._salary_structure_assignment
		year_start = self.payroll_period.start_date
		if getdate(assignment.from_date) < getdate(year_start):
			return {}
		if assignment.get("taxable_earnings_till_date") or assignment.get("tax_deducted_till_date"):
			return assignment

		cached = getattr(self, "_earlier_opening", None)
		if not cached or cached[0] != assignment.name:
			earlier = frappe.get_all(
				"Salary Structure Assignment",
				filters={
					"employee": self.employee,
					"company": self.company,
					"docstatus": 1,
					"name": ("!=", assignment.name),
					"from_date": ("between", [year_start, assignment.from_date]),
				},
				or_filters={
					"taxable_earnings_till_date": (">", 0),
					"tax_deducted_till_date": (">", 0),
				},
				fields=["taxable_earnings_till_date", "tax_deducted_till_date"],
				order_by="from_date desc",
				limit=1,
			)
			cached = self._earlier_opening = (assignment.name, earlier[0] if earlier else {})
		return cached[1]

	def get_salary_slip_details(
		self,
		start_date,
		end_date,
		parentfield,
		salary_component=None,
		is_tax_applicable=None,
		exempted_from_income_tax=0,
		variable_based_on_taxable_salary=0,
		field_to_select="amount",
	):
		ss = frappe.qb.DocType("Salary Slip")
		sd = frappe.qb.DocType("Salary Detail")

		if field_to_select == "amount":
			field = sd.amount
		else:
			field = sd.additional_amount

		query = (
			frappe.qb.from_(ss)
			.join(sd)
			.on(sd.parent == ss.name)
			.select(Sum(field))
			.where(sd.parentfield == parentfield)
			.where(ss.docstatus == 1)
			.where(ss.employee == self.employee)
			.where(ss.company == self.company)
			.where(ss.start_date.between(start_date, end_date))
			.where(ss.end_date.between(start_date, end_date))
		)

		if is_tax_applicable is not None:
			query = query.where(sd.is_tax_applicable == is_tax_applicable)

		if exempted_from_income_tax:
			query = query.where(sd.exempted_from_income_tax == exempted_from_income_tax)

		if variable_based_on_taxable_salary:
			query = query.where(sd.variable_based_on_taxable_salary == variable_based_on_taxable_salary)

		if salary_component:
			query = query.where(sd.salary_component == salary_component)

		result = query.run()

		return flt(result[0][0]) if result else 0.0

	def get_tax_paid_in_period(self, start_date, end_date, tax_component):
		# find total_tax_paid, tax paid for benefit, additional_salary
		total_tax_paid = self.get_salary_slip_details(
			start_date,
			end_date,
			parentfield="deductions",
			salary_component=tax_component,
			variable_based_on_taxable_salary=1,
		)

		tax_deducted_till_date = self.get_opening_for("tax_deducted_till_date", start_date, end_date)

		return total_tax_paid + tax_deducted_till_date

	def get_taxable_earnings(self, allow_tax_exemption=False, based_on_payment_days=0):
		taxable_earnings = 0
		additional_income = 0
		additional_income_with_full_tax = 0
		amount_exempted_from_income_tax = 0

		for earning in self.earnings:
			if based_on_payment_days:
				amount, additional_amount = self.get_amount_based_on_payment_days(earning)
			else:
				if earning.additional_amount:
					amount, additional_amount = earning.amount or 0, earning.additional_amount or 0
				else:
					amount, additional_amount = earning.default_amount or 0, earning.additional_amount or 0

			if earning.is_tax_applicable:
				taxable_earnings += amount - additional_amount
				additional_income += additional_amount

				# Get additional amount based on future recurring additional salary
				if additional_amount and earning.is_recurring_additional_salary:
					additional_income += self.get_future_recurring_additional_amount(
						earning.additional_salary, earning.additional_amount
					)  # Used earning.additional_amount to consider the amount for the full month

				if earning.deduct_full_tax_on_selected_payroll_date:
					additional_income_with_full_tax += additional_amount

		if allow_tax_exemption:
			for ded in self.deductions:
				if ded.exempted_from_income_tax:
					amount, additional_amount = flt(ded.amount), flt(ded.additional_amount)
					if based_on_payment_days:
						amount, additional_amount = self.get_amount_based_on_payment_days(ded)

					taxable_earnings -= flt(amount - additional_amount)
					additional_income -= additional_amount
					amount_exempted_from_income_tax += flt(amount - additional_amount)

					if additional_amount and ded.is_recurring_additional_salary:
						additional_income -= self.get_future_recurring_additional_amount(
							ded.additional_salary, ded.additional_amount
						)  # Used ded.additional_amount to consider the amount for the full month

		return frappe._dict(
			{
				"taxable_earnings": taxable_earnings,
				"additional_income": additional_income,
				"amount_exempted_from_income_tax": amount_exempted_from_income_tax,
				"additional_income_with_full_tax": additional_income_with_full_tax,
			}
		)

	def get_future_recurring_period(
		self,
		additional_salary,
	):
		# the row's own last day, or the employee's where that is earlier
		to_date = min(
			getdate(day)
			for day in (
				frappe.db.get_value("Additional Salary", additional_salary, "to_date", cache=True)
				or self.end_date,
				self.relieving_date,
			)
			if day
		)

		# future month count excluding current
		from_date = getdate(self.start_date)

		# If recurring period end date is beyond the payroll period,
		# last day of payroll period should be considered for recurring period calculation
		if getdate(to_date) > getdate(self.payroll_period.end_date):
			to_date = getdate(self.payroll_period.end_date)

		future_recurring_period = ((to_date.year - from_date.year) * 12) + (to_date.month - from_date.month)

		if future_recurring_period > 0 and to_date.month == from_date.month:
			future_recurring_period -= 1

		return future_recurring_period

	def get_future_recurring_additional_amount(self, additional_salary, monthly_additional_amount):
		future_recurring_additional_amount = 0

		future_recurring_period = self.get_future_recurring_period(additional_salary)

		if future_recurring_period > 0:
			future_recurring_additional_amount = (
				monthly_additional_amount * future_recurring_period
			)  # Used earning.additional_amount to consider the amount for the full month
		return future_recurring_additional_amount

	def get_amount_based_on_payment_days(self, row):
		# A row typed on the slip, or sent by API, comes without the amounts it does
		# not name.
		amount, additional_amount = flt(row.amount), flt(row.additional_amount)
		timesheet_component = self._salary_structure_doc.salary_component

		if not row.additional_salary and not row.default_amount:
			amount, additional_amount = amount, additional_amount
		elif (
			self.salary_structure
			and cint(row.depends_on_payment_days)
			and cint(self.total_working_days)
			and not (
				row.additional_salary and row.default_amount
			)  # to identify overwritten additional salary
			and (
				row.salary_component != timesheet_component
				or getdate(self.start_date) < self.joining_date
				or (self.relieving_date and getdate(self.end_date) > self.relieving_date)
			)
		):
			additional_amount = flt(
				(flt(row.additional_amount) * flt(self.payment_days) / cint(self.total_working_days)),
				row.precision("additional_amount"),
			)
			amount = (
				flt(
					(flt(row.default_amount) * flt(self.payment_days) / cint(self.total_working_days)),
					row.precision("amount"),
				)
				+ additional_amount
			)

		elif (
			not self.payment_days
			and row.salary_component != timesheet_component
			and cint(row.depends_on_payment_days)
		):
			amount, additional_amount = 0, 0
		elif not row.amount and row.additional_amount:
			amount = flt(row.additional_amount)

		# apply rounding
		if frappe.db.get_value(
			"Salary Component", row.salary_component, "round_to_the_nearest_integer", cache=True
		):
			amount, additional_amount = rounded(amount or 0), rounded(additional_amount or 0)

		return amount, additional_amount

	def get_total_exemption_amount(self):
		total_exemption_amount = 0
		if self.tax_slab.allow_tax_exemption:
			if self.deduct_tax_for_unsubmitted_tax_exemption_proof:
				exemption_proof = frappe.db.get_value(
					"Employee Tax Exemption Proof Submission",
					{"employee": self.employee, "payroll_period": self.payroll_period.name, "docstatus": 1},
					"exemption_amount",
					cache=True,
				)
				if exemption_proof:
					total_exemption_amount = exemption_proof
			else:
				declaration = frappe.db.get_value(
					"Employee Tax Exemption Declaration",
					{"employee": self.employee, "payroll_period": self.payroll_period.name, "docstatus": 1},
					"total_exemption_amount",
					cache=True,
				)
				if declaration:
					total_exemption_amount = declaration

		if self.tax_slab.standard_tax_exemption_amount:
			total_exemption_amount += flt(self.tax_slab.standard_tax_exemption_amount)

		return total_exemption_amount

	def get_income_form_other_sources(self):
		return (
			frappe.get_all(
				"Employee Other Income",
				filters={
					"employee": self.employee,
					"payroll_period": self.payroll_period.name,
					"company": self.company,
					"docstatus": 1,
				},
				fields=[agg("SUM", "amount", "total_amount")],
			)[0].total_amount
			or 0.0
		)

	def get_component_totals(self, component_type, depends_on_payment_days=0):
		total = 0.0
		for d in self.get(component_type):
			if not d.do_not_include_in_total:
				if depends_on_payment_days:
					amount = self.get_amount_based_on_payment_days(d)[0]
				else:
					amount = flt(d.amount, d.precision("amount"))
				total += amount
		return total

	def email_salary_slip(self):
		receiver = frappe.db.get_value("Employee", self.employee, "prefered_email", cache=True)
		payroll_settings = frappe.get_single("Payroll Settings")

		subject = f"Salary Slip - from {self.start_date} to {self.end_date}"
		message = _("Please see attachment")
		if payroll_settings.email_template:
			email_template = frappe.get_doc("Email Template", payroll_settings.email_template)
			context = self.as_dict()
			subject = frappe.render_template(email_template.subject, context)
			message = frappe.render_template(email_template.response, context)

		password = None
		if payroll_settings.encrypt_salary_slips_in_emails:
			password = generate_password_for_pdf(payroll_settings.password_policy, self.employee)
			if not payroll_settings.email_template:
				message += "<br>" + _(
					"Note: Your salary slip is password protected, the password to unlock the PDF is of the format {0}."
				).format(payroll_settings.password_policy)

		if receiver:
			posting_date = getdate(self.posting_date)
			email_args = {
				"sender": payroll_settings.sender_email,
				"recipients": [receiver],
				"message": message,
				"subject": subject,
				"attachments": [
					frappe.attach_print(self.doctype, self.name, file_name=self.name, password=password)
				],
				"reference_doctype": self.doctype,
				"reference_name": self.name,
				"send_after": posting_date if posting_date > getdate() else None,
			}
			if not frappe.flags.in_test:
				enqueue(method=frappe.sendmail, queue="short", timeout=300, is_async=True, **email_args)
			else:
				frappe.sendmail(**email_args)
		else:
			msgprint(_("{0}: Employee email not found, hence email not sent").format(self.employee_name))

	def update_status(self, salary_slip=None):
		for data in self.timesheets:
			if data.time_sheet:
				timesheet = frappe.get_doc("Timesheet", data.time_sheet)
				timesheet.salary_slip = salary_slip
				timesheet.flags.ignore_validate_update_after_submit = True
				timesheet.set_status()
				timesheet.save()

	def set_status(self, status=None):
		"""Get and update status"""
		if not status:
			status = self.get_status()
		self.db_set("status", status)

	def process_salary_structure(self, for_preview=0, lwp_days_corrected=None):
		"""Calculate salary after salary structure details have been updated"""
		if self.payroll_frequency:
			self.get_date_details()
		self.pull_emp_details()
		self.get_working_days_details(
			lwp=getattr(self, "_lwp_typed", None),
			for_preview=for_preview,
			lwp_days_corrected=lwp_days_corrected,
		)
		self.calculate_net_pay()

	def pull_emp_details(self):
		account_details = frappe.get_cached_value(
			"Employee", self.employee, ["bank_name", "bank_ac_no", "salary_mode"], as_dict=1
		)
		if account_details:
			self.mode_of_payment = account_details.salary_mode
		self.set_bank_account()

	def set_bank_account(self):
		"""The slip is paid to the employee's approved account (hr/employee_lock.py), never to
		one typed here. A submitted slip keeps the account it was submitted with."""
		account = frappe.db.get_value(
			"Employee", self.employee, ["bank_name", "bank_ac_no", "ifsc_code"], as_dict=True
		)
		if account:
			self.bank_name = account.bank_name
			self.bank_account_no = account.bank_ac_no
			self.ifsc_code = account.ifsc_code

	@frappe.whitelist()
	def process_salary_based_on_working_days(self):
		self.get_working_days_details(lwp=self.leave_without_pay)
		self.calculate_net_pay()

	@frappe.whitelist()
	def set_totals(self):
		self.gross_pay = 0.0
		if self.salary_slip_based_on_timesheet == 1:
			self.calculate_total_for_salary_slip_based_on_timesheet()
		else:
			self.total_deduction = 0.0
			# without the rows shown for information (an employer's share): they are
			# no part of the pay
			if hasattr(self, "earnings"):
				for earning in self.earnings:
					if not earning.do_not_include_in_total:
						self.gross_pay += flt(earning.amount, earning.precision("amount"))
			if hasattr(self, "deductions"):
				for deduction in self.deductions:
					if not deduction.do_not_include_in_total:
						self.total_deduction += flt(deduction.amount, deduction.precision("amount"))
			self.net_pay = (
				flt(self.gross_pay) - flt(self.total_deduction) - flt(self.get("total_loan_repayment"))
			)
		self.set_base_totals()

	def set_base_totals(self):
		self.base_gross_pay = flt(self.gross_pay) * flt(self.exchange_rate)
		self.base_total_deduction = flt(self.total_deduction) * flt(self.exchange_rate)
		self.rounded_total = rounded(self.net_pay or 0)
		self.base_net_pay = flt(self.net_pay) * flt(self.exchange_rate)
		self.base_rounded_total = rounded(self.base_net_pay or 0)
		self.set_net_total_in_words()
		self._set_gross_wages_split()

	# calculate total working hours, earnings based on hourly wages and totals
	def calculate_total_for_salary_slip_based_on_timesheet(self):
		if self.timesheets:
			self.total_working_hours = 0
			for timesheet in self.timesheets:
				if timesheet.working_hours:
					self.total_working_hours += timesheet.working_hours

		wages_amount = self.total_working_hours * self.hour_rate
		self.base_hour_rate = flt(self.hour_rate) * flt(self.exchange_rate)
		salary_component = frappe.db.get_value(
			"Salary Structure", {"name": self.salary_structure}, "salary_component", cache=True
		)
		if self.earnings:
			for i, earning in enumerate(self.earnings):
				if earning.salary_component == salary_component:
					self.earnings[i].amount = wages_amount
				if not earning.do_not_include_in_total:
					self.gross_pay += flt(self.earnings[i].amount, earning.precision("amount"))
		self.net_pay = flt(self.gross_pay) - flt(self.total_deduction)

	def compute_year_to_date(self):
		net, gross = self.paid_earlier_in_the_year()
		self.year_to_date = net + self.net_pay
		self.gross_year_to_date = gross + self.gross_pay

	def paid_earlier_in_the_year(self):
		"""Net and gross pay of the employee's submitted slips earlier in the year."""
		period_start_date, period_end_date = self.get_year_to_date_period()

		# get_all, not get_list: what was paid before does not depend on who saves the
		# slip, nor on what that user may read (as when an Additional Salary is
		# cancelled by someone who may not read salary slips, and the draft is saved)
		salary_slip_sum = frappe.get_all(
			"Salary Slip",
			fields=[agg("SUM", "net_pay", "net_sum"), agg("SUM", "gross_pay", "gross_sum")],
			filters={
				"employee": self.employee,
				"company": self.company,
				"start_date": [">=", period_start_date],
				"end_date": ["<", period_end_date],
				"name": ["!=", self.name],
				"docstatus": 1,
			},
		)
		if not salary_slip_sum:
			return 0.0, 0.0
		return flt(salary_slip_sum[0].net_sum), flt(salary_slip_sum[0].gross_sum)

	def compute_month_to_date(self):
		self.month_to_date = self.paid_earlier_in_the_month() + self.net_pay

	def paid_earlier_in_the_month(self):
		"""Net pay of the employee's submitted slips earlier in the month."""
		first_day_of_the_month = get_first_day(self.start_date)
		salary_slip_sum = frappe.get_all(
			"Salary Slip",
			fields=[agg("SUM", "net_pay", "sum")],
			filters={
				"employee": self.employee,
				"company": self.company,
				"start_date": [">=", first_day_of_the_month],
				"end_date": ["<", self.start_date],
				"name": ["!=", self.name],
				"docstatus": 1,
			},
		)
		return flt(salary_slip_sum[0].sum) if salary_slip_sum else 0.0

	def compute_component_wise_year_to_date(self):
		period_start_date, period_end_date = self.get_year_to_date_period()

		ss = frappe.qb.DocType("Salary Slip")
		sd = frappe.qb.DocType("Salary Detail")

		for key in ("earnings", "deductions"):
			for component in self.get(key):
				year_to_date = 0
				component_sum = (
					frappe.qb.from_(sd)
					.inner_join(ss)
					.on(sd.parent == ss.name)
					.select(Sum(sd.amount).as_("sum"))
					.where(
						(ss.employee == self.employee)
						& (ss.company == self.company)
						& (sd.salary_component == component.salary_component)
						& (ss.start_date >= period_start_date)
						& (ss.end_date < period_end_date)
						& (ss.name != self.name)
						& (ss.docstatus == 1)
					)
				).run()

				year_to_date = flt(component_sum[0][0]) if component_sum else 0.0
				year_to_date += component.amount
				component.year_to_date = year_to_date

	def get_year_to_date_period(self):
		if self.payroll_period:
			period_start_date = self.payroll_period.start_date
			period_end_date = self.payroll_period.end_date
		else:
			# get dates based on fiscal year if no payroll period exists
			fiscal_year = get_fiscal_year(date=self.start_date, company=self.company, as_dict=1)
			period_start_date = fiscal_year.year_start_date
			period_end_date = fiscal_year.year_end_date

		return period_start_date, period_end_date

	def add_leave_balances(self):
		self.set("leave_details", [])

		if frappe.db.get_single_value("Payroll Settings", "show_leave_balances_in_salary_slip"):
			from indian_hrms_compliance.hr.doctype.leave_application.leave_application import get_leave_details

			leave_details = get_leave_details(self.employee, self.end_date, True)

			for leave_type, leave_values in leave_details["leave_allocation"].items():
				self.append(
					"leave_details",
					{
						"leave_type": leave_type,
						"total_allocated_leaves": flt(leave_values.get("total_leaves")),
						"expired_leaves": flt(leave_values.get("expired_leaves")),
						"used_leaves": flt(leave_values.get("leaves_taken")),
						"pending_leaves": flt(leave_values.get("leaves_pending_approval")),
						"available_leaves": flt(leave_values.get("remaining_leaves")),
					},
				)


def get_benefits_details_parent(employee, payroll_period, salary_structure_assignment):
	"""Where an employee's flexible-benefit allocation lives: their submitted
	Employee Benefit Application for the payroll period, else (unless Payroll
	Settings make the application mandatory) the Salary Structure Assignment."""
	employee_benefit_application = frappe.db.get_value(
		"Employee Benefit Application",
		{"employee": employee, "payroll_period": payroll_period, "docstatus": 1},
		"name",
	)
	if employee_benefit_application:
		return employee_benefit_application, "Employee Benefit Application Detail"

	if frappe.db.get_single_value("Payroll Settings", "mandatory_benefit_application"):
		return None, None

	return salary_structure_assignment, "Employee Benefit Detail"


def verify_lwp_days_corrected(employee, start_date, end_date, lwp_days_corrected):
	"""The LWP days an arrear preview adds back must equal what submitted Payroll
	Corrections actually reversed for that slip period."""
	PayrollCorrection = frappe.qb.DocType("Payroll Correction")
	SalarySlip = frappe.qb.DocType("Salary Slip")
	actual_days_reversed = (
		frappe.qb.from_(PayrollCorrection)
		.join(SalarySlip)
		.on(PayrollCorrection.salary_slip_reference == SalarySlip.name)
		.select(Sum(PayrollCorrection.days_to_reverse))
		.where(
			(PayrollCorrection.employee == employee)
			& (PayrollCorrection.docstatus == 1)
			& (SalarySlip.start_date == start_date)
			& (SalarySlip.end_date == end_date)
		)
	).run()
	actual_total = flt(actual_days_reversed[0][0]) if actual_days_reversed else 0.0

	if flt(lwp_days_corrected) != actual_total:
		frappe.throw(
			_(
				"LWP Days Reversed ({0}) does not match actual Payroll Corrections total ({1}) for employee {2} from {3} to {4}"
			).format(lwp_days_corrected, actual_total, employee, start_date, end_date),
			title=_("Invalid LWP Days Reversed"),
		)

	return True


def unlink_ref_doc_from_salary_slip(doc, method=None):
	"""Unlinks accrual Journal Entry from Salary Slips on cancellation"""
	linked_ss = frappe.get_all(
		"Salary Slip", filters={"journal_entry": doc.name, "docstatus": ["<", 2]}, pluck="name"
	)

	if linked_ss:
		for ss in linked_ss:
			ss_doc = frappe.get_doc("Salary Slip", ss)
			frappe.db.set_value("Salary Slip", ss_doc.name, "journal_entry", "")


def mark_salary_slips_paid_on_payment(doc, method=None):
	"""On submit of a payroll Bank/Cash payment Journal Entry, mark the Salary
	Slips it pays as Paid. Slips paid = the employees whose payable line (party =
	Employee, a positive debit referencing a Payroll Entry) is actually present in
	THIS entry — so a partial/split payment marks only those employees. A
	non-employee-wise entry (single aggregate payable line, no party) marks the
	whole referenced run. Only Bank/Cash Entries qualify — never the accrual JV."""
	if doc.get("voucher_type") not in ("Bank Entry", "Cash Entry"):
		return
	runs, emps_by_run = _payroll_payment_refs(doc)
	# an entry that releases withheld salaries pays those slips, not the rest of the run
	released = frappe.get_all(
		"Salary Withholding Cycle", filters={"journal_entry": doc.name, "docstatus": 1}, pluck="name"
	)
	for run in runs:
		filters = {"payroll_entry": run, "docstatus": 1, "status": "Submitted"}
		if released:
			filters["salary_withholding_cycle"] = ("in", released)
		emps = emps_by_run.get(run)
		if emps:
			filters["employee"] = ["in", list(emps)]
		for name in frappe.get_all("Salary Slip", filters=filters, pluck="name"):
			frappe.db.set_value(
				"Salary Slip", name, {"status": "Paid", "journal_entry": doc.name}, update_modified=False
			)


def revert_salary_slips_on_payment_cancel(doc, method=None):
	"""Revert the slips a payment JE marked Paid back to Submitted when it is
	cancelled or deleted. Registered BEFORE unlink_ref_doc_from_salary_slip in
	on_cancel so the journal_entry link still exists to find them by."""
	for name in frappe.get_all(
		"Salary Slip",
		filters={"journal_entry": doc.name, "status": "Paid", "docstatus": 1},
		pluck="name",
	):
		frappe.db.set_value(
			"Salary Slip", name, {"status": "Submitted", "journal_entry": None}, update_modified=False
		)


def _payroll_payment_refs(doc):
	"""From a payment JE's account rows return (set of Payroll Entry names,
	{payroll_entry: {employees actually paid}})."""
	runs, emps_by_run = set(), {}
	for a in doc.get("accounts") or []:
		if a.get("reference_type") == "Payroll Entry" and a.get("reference_name"):
			runs.add(a.reference_name)
			if a.get("party_type") == "Employee" and a.get("party") and flt(a.get("debit")):
				emps_by_run.setdefault(a.reference_name, set()).add(a.party)
	return runs, emps_by_run


def validate_payroll_payment_not_exceeding_net(doc, method=None):
	"""Before submitting a payroll Bank/Cash Entry, refuse to pay any employee more
	than their salary slip's net pay. Cumulative payroll-payable debits across all
	submitted payment entries for the run + this one must not exceed the net —
	guards split payments and hand-edited entries against over-disbursement.
	The same for the run as a whole: an entry with one payable line names nobody."""
	if doc.get("voucher_type") not in ("Bank Entry", "Cash Entry"):
		return

	_refuse_more_than_the_run(doc)

	# This entry's payable debit per (run, employee).
	this_pay = {}
	for a in doc.get("accounts") or []:
		if (
			a.get("reference_type") == "Payroll Entry"
			and a.get("reference_name")
			and a.get("party_type") == "Employee"
			and a.get("party")
			and flt(a.get("debit"))
		):
			key = (a.reference_name, a.party)
			this_pay[key] = this_pay.get(key, 0.0) + flt(a.debit)

	for (run, employee), pay in this_pay.items():
		slip = frappe.db.get_value(
			"Salary Slip",
			{"payroll_entry": run, "employee": employee, "docstatus": 1},
			["base_net_pay", "base_rounded_total", "employee_name"],
			as_dict=True,
		)
		if not slip:
			continue
		net = flt(slip.base_rounded_total) or flt(slip.base_net_pay)
		prior = _prior_payroll_payments(run, employee, doc.name)
		# ₹1 tolerance absorbs rounding differences.
		if flt(prior + pay, 2) > flt(net, 2) + 1.0:
			frappe.throw(
				_(
					"Payment for {0} ({1}) would exceed the salary slip net pay ({2}). "
					"Already paid: {3}. Cannot over-pay."
				).format(slip.employee_name or employee, flt(prior + pay, 2), flt(net, 2), flt(prior, 2)),
				title=_("Over-payment blocked"),
			)


def _refuse_more_than_the_run(doc):
	"""All the submitted payments of a run together, against the net pay of its slips."""
	this_pay = {}
	for a in doc.get("accounts") or []:
		if a.get("reference_type") == "Payroll Entry" and a.get("reference_name"):
			this_pay[a.reference_name] = this_pay.get(a.reference_name, 0.0) + flt(a.debit) - flt(a.credit)

	for run, pay in this_pay.items():
		slips = frappe.get_all(
			"Salary Slip",
			filters={"payroll_entry": run, "docstatus": 1},
			fields=["base_net_pay", "base_rounded_total"],
		)
		if pay <= 0 or not slips:
			continue
		net = sum(flt(slip.base_rounded_total) or flt(slip.base_net_pay) for slip in slips)
		prior = _prior_payroll_payments(run, None, doc.name)
		# a rupee a slip, for what rounding takes off or adds
		if flt(prior + pay, 2) > flt(net, 2) + len(slips):
			frappe.throw(
				_(
					"The payments of {0} would come to {1}, more than the net pay of its salary slips ({2}). "
					"Already paid: {3}."
				).format(run, flt(prior + pay, 2), flt(net, 2), flt(prior, 2)),
				title=_("Over-payment blocked"),
			)


def _prior_payroll_payments(run, employee, exclude_je):
	"""Total payroll-payable debit already booked for (run, employee) across other
	SUBMITTED Bank/Cash Entries; for the whole run when no employee is given."""
	from frappe.query_builder.functions import Sum

	je = frappe.qb.DocType("Journal Entry")
	jea = frappe.qb.DocType("Journal Entry Account")
	query = (
		frappe.qb.from_(jea)
		.join(je)
		.on(jea.parent == je.name)
		.select(Sum(jea.debit))
		.where(
			(je.docstatus == 1)
			& (je.voucher_type.isin(["Bank Entry", "Cash Entry"]))
			& (je.name != exclude_je)
			& (jea.reference_type == "Payroll Entry")
			& (jea.reference_name == run)
		)
	)
	if employee:
		query = query.where((jea.party_type == "Employee") & (jea.party == employee))
	res = query.run()
	return flt(res[0][0]) if res and res[0] and res[0][0] else 0.0


def generate_password_for_pdf(policy_template, employee):
	employee = frappe.get_cached_doc("Employee", employee)
	return policy_template.format(**employee.as_dict())


def get_salary_component_data(component):
	# get_cached_value doesn't work here due to alias "name as salary_component"
	return frappe.db.get_value(
		"Salary Component",
		component,
		(
			"name as salary_component",
			"depends_on_payment_days",
			"salary_component_abbr as abbr",
			"do_not_include_in_total",
			"is_tax_applicable",
			"is_flexible_benefit",
			"accrual_component",
			"variable_based_on_taxable_salary",
			"do_not_include_in_accounts",
			"exempted_from_income_tax",
			"deduct_full_tax_on_selected_payroll_date",
			"round_to_the_nearest_integer",
		),
		as_dict=1,
		cache=True,
	)


def get_payroll_payable_account(company, payroll_entry):
	if payroll_entry:
		payroll_payable_account = frappe.db.get_value(
			"Payroll Entry", payroll_entry, "payroll_payable_account", cache=True
		)
	else:
		payroll_payable_account = frappe.db.get_value(
			"Company", company, "default_payroll_payable_account", cache=True
		)

	return payroll_payable_account


def _calculate_surcharge(base_tax, total_income, is_new_regime, slab_tax_fn):
	"""Surcharge on income tax (FY 2025-26), with marginal relief.

	Rates by total income: >₹50L 10%, >₹1Cr 15%, >₹2Cr 25%, >₹5Cr 37%. Under
	the NEW regime the surcharge is capped at 25% (the 37% tier does not apply).
	Marginal relief caps the combined (tax + surcharge) so it never exceeds the
	amount at the threshold plus the income earned beyond it. ``slab_tax_fn``
	recomputes the pre-surcharge slab tax at an arbitrary income (for the
	threshold comparison)."""
	if base_tax <= 0:
		return 0.0
	tiers = [(5000000, 10), (10000000, 15), (20000000, 25), (50000000, 37)]
	if is_new_regime:
		tiers = [(5000000, 10), (10000000, 15), (20000000, 25)]
	rate = prev_rate = threshold = 0.0
	for thr, r in tiers:
		if total_income > thr:
			prev_rate = rate
			rate, threshold = float(r), float(thr)
	if not rate:
		return 0.0
	surcharge = base_tax * rate / 100.0
	# Marginal relief against the threshold (taxed at the previous tier's rate).
	tax_at_threshold = slab_tax_fn(threshold)
	surcharge_at_threshold = tax_at_threshold * prev_rate / 100.0
	max_total = tax_at_threshold + surcharge_at_threshold + (total_income - threshold)
	if base_tax + surcharge > max_total:
		surcharge = max(max_total - base_tax, 0.0)
	return surcharge


def calculate_tax_by_tax_slab(annual_taxable_earning, tax_slab, eval_globals=None, eval_locals=None):
	from indian_hrms_compliance.regional.india.utils import calculate_tax_with_marginal_relief

	tax_amount = 0
	total_other_taxes_and_charges = 0

	if annual_taxable_earning > tax_slab.tax_relief_limit:
		eval_locals.update({"annual_taxable_earning": annual_taxable_earning})

		def _slab_tax(income):
			t = 0
			for slab in tax_slab.slabs:
				cond = cstr(slab.condition).strip()
				if cond and not eval_tax_slab_condition(cond, eval_globals, eval_locals):
					continue
				if not slab.to_amount and income >= slab.from_amount:
					t += (income - slab.from_amount + 1) * slab.percent_deduction * 0.01
					continue
				if income >= slab.from_amount and income < slab.to_amount:
					t += (income - slab.from_amount + 1) * slab.percent_deduction * 0.01
				elif income >= slab.from_amount and income >= slab.to_amount:
					t += (slab.to_amount - slab.from_amount + 1) * slab.percent_deduction * 0.01
			return t

		tax_amount = calculate_tax_with_marginal_relief(
			tax_slab, _slab_tax(annual_taxable_earning), annual_taxable_earning
		)

		# Surcharge on income tax (high earners). New regime caps at 25%.
		is_new_regime = not cint(tax_slab.get("allow_tax_exemption"))
		surcharge = _calculate_surcharge(
			tax_amount, annual_taxable_earning, is_new_regime, _slab_tax
		)
		tax_amount += surcharge

		# Cess (Health & Education) is levied on income tax + surcharge.
		for d in tax_slab.other_taxes_and_charges:
			if flt(d.min_taxable_income) and flt(d.min_taxable_income) > annual_taxable_earning:
				continue

			if flt(d.max_taxable_income) and flt(d.max_taxable_income) < annual_taxable_earning:
				continue
			other_taxes_and_charges = tax_amount * flt(d.percent) / 100
			tax_amount += other_taxes_and_charges
			total_other_taxes_and_charges += other_taxes_and_charges

	return tax_amount, total_other_taxes_and_charges


def eval_tax_slab_condition(condition, eval_globals=None, eval_locals=None):
	if not eval_globals:
		eval_globals = formula_functions()

	try:
		condition = sanitize_expression(condition)
		if condition:
			return frappe.safe_eval(condition, eval_globals, eval_locals)
	except NameError as err:
		frappe.throw(
			_("{0} <br> This error can be due to missing or deleted field.").format(err),
			title=_("Name error"),
		)
	except SyntaxError as err:
		frappe.throw(_("Syntax error in condition: {0} in Income Tax Slab").format(err))
	except Exception as e:
		frappe.throw(_("Error in formula or condition: {0} in Income Tax Slab").format(e))
		raise


def _group_consecutive_dates(dates: list) -> list:
	"""Split a sorted date list into runs of consecutive calendar days."""
	blocks = []
	for day in dates:
		day = getdate(day)
		if blocks and add_days(blocks[-1][-1], 1) == day:
			blocks[-1].append(day)
		else:
			blocks.append([day])
	return blocks


def get_lwp_or_ppl_for_date_range(employee, start_date, end_date):
	LeaveApplication = frappe.qb.DocType("Leave Application")
	LeaveType = frappe.qb.DocType("Leave Type")

	leaves = (
		frappe.qb.from_(LeaveApplication)
		.inner_join(LeaveType)
		.on(LeaveType.name == LeaveApplication.leave_type)
		.select(
			LeaveApplication.name,
			LeaveType.is_ppl,
			LeaveType.fraction_of_daily_salary_per_leave,
			LeaveType.include_holiday,
			LeaveApplication.from_date,
			LeaveApplication.to_date,
			LeaveApplication.half_day,
			LeaveApplication.half_day_date,
		)
		.where(
			((LeaveType.is_lwp == 1) | (LeaveType.is_ppl == 1))
			& (LeaveApplication.docstatus == 1)
			& (LeaveApplication.status == "Approved")
			& (LeaveApplication.employee == employee)
			& ((LeaveApplication.salary_slip.isnull()) | (LeaveApplication.salary_slip == ""))
			& ((LeaveApplication.from_date <= end_date) & (LeaveApplication.to_date >= start_date))
		)
	).run(as_dict=True)

	leave_date_mapper = frappe._dict()
	for leave in leaves:
		if leave.from_date == leave.to_date:
			leave_date_mapper[leave.from_date] = leave
		else:
			date_diff = (getdate(leave.to_date) - getdate(leave.from_date)).days
			for i in range(date_diff + 1):
				date = add_days(leave.from_date, i)
				leave_date_mapper[date] = leave

	return leave_date_mapper


@frappe.whitelist()
def make_salary_slip_from_timesheet(source_name, target_doc=None):
	target = frappe.new_doc("Salary Slip")
	set_missing_values(source_name, target)
	target.run_method("get_emp_and_working_day_details")

	return target


def set_missing_values(time_sheet, target):
	doc = frappe.get_doc("Timesheet", time_sheet)
	target.employee = doc.employee
	target.employee_name = doc.employee_name
	target.salary_slip_based_on_timesheet = 1
	target.start_date = doc.start_date
	target.end_date = doc.end_date
	target.posting_date = doc.modified
	target.total_working_hours = doc.total_hours
	target.append("timesheets", {"time_sheet": doc.name, "working_hours": doc.total_hours})


def throw_error_message(row, error, title, description=None):
	data = frappe._dict(
		{
			"doctype": row.parenttype,
			"name": row.parent,
			"doclink": get_link_to_form(row.parenttype, row.parent),
			"row_id": row.idx,
			"error": error,
			"title": title,
			"description": description or "",
		}
	)

	message = _(
		"Error while evaluating the {doctype} {doclink} at row {row_id}. <br><br> <b>Error:</b> {error} <br><br> <b>Hint:</b> {description}"
	).format(**data)

	frappe.throw(message, title=title)


def on_doctype_update():
	frappe.db.add_index("Salary Slip", ["employee", "start_date", "end_date"])


def _safe_eval(code: str, eval_globals: dict | None = None, eval_locals: dict | None = None):
	"""Old version of safe_eval from framework.

	Note: current frappe.safe_eval transforms code so if you have nested
	iterations with too much depth then it can hit recursion limit of python.
	There's no workaround for this and people need large formulas in some
	countries so this is alternate implementation for that.

	WARNING: DO NOT use this function anywhere else outside of this file.
	"""
	code = unicodedata.normalize("NFKC", code)

	_check_attributes(code)

	whitelisted_globals = {"int": int, "float": float, "long": int, "round": round}
	if not eval_globals:
		eval_globals = {}

	eval_globals["__builtins__"] = {}
	eval_globals.update(whitelisted_globals)
	return eval(code, eval_globals, eval_locals)  # nosemgrep


def _check_attributes(code: str) -> None:
	import ast

	from frappe.utils.safe_exec import UNSAFE_ATTRIBUTES

	unsafe_attrs = set(UNSAFE_ATTRIBUTES).union(["__"]) - {"format"}

	for attribute in unsafe_attrs:
		if attribute in code:
			raise SyntaxError(f'Illegal rule {frappe.bold(code)}. Cannot use "{attribute}"')

	BLOCKED_NODES = (ast.NamedExpr,)

	tree = ast.parse(code, mode="eval")
	for node in ast.walk(tree):
		if isinstance(node, BLOCKED_NODES):
			raise SyntaxError(f"Operation not allowed: line {node.lineno} column {node.col_offset}")
		if isinstance(node, ast.Attribute) and isinstance(node.attr, str) and node.attr in UNSAFE_ATTRIBUTES:
			raise SyntaxError(f'Illegal rule {frappe.bold(code)}. Cannot use "{node.attr}"')


@frappe.whitelist()
def enqueue_email_salary_slips(names) -> None:
	"""enqueue bulk emailing salary slips"""
	frappe.only_for(("HR Manager", "HR User"))
	import json

	if isinstance(names, str):
		names = json.loads(names)

	frappe.enqueue("indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip.email_salary_slips", names=names)
	frappe.msgprint(
		_("Salary slip emails have been enqueued for sending. Check {0} for status.").format(
			f"""<a href='{frappe.utils.get_url_to_list("Email Queue")}' target='blank'>Email Queue</a>"""
		)
	)


def email_salary_slips(names) -> None:
	email_each([frappe.get_doc("Salary Slip", name) for name in names if frappe.db.exists("Salary Slip", name)])


def email_each(salary_slips) -> None:
	"""One that cannot be printed or sent is logged and does not keep the others from theirs."""
	for salary_slip in salary_slips:
		try:
			salary_slip.email_salary_slip()
		except Exception:
			frappe.log_error(
				title=f"Salary Slip {salary_slip.name} was not emailed", message=frappe.get_traceback()
			)
