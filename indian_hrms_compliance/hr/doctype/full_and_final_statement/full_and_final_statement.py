# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, get_fullname, get_link_to_form, strip_html, today

from indian_hrms_compliance.hr import employee_lock
from indian_hrms_compliance.hr.doctype.full_and_final_statement.full_and_final_statement_loan_utils import (
	cancel_loan_repayments,
	loan_closing_amount,
	repay_loans,
)

# exits whose reason has to stand on the statement in words
REASON_NEEDED = ("Termination", "Absconding")


class FullandFinalStatement(Document):
	def before_validate(self):
		if self.docstatus == 0:
			self.note_who_prepared()
		else:
			self.refuse_unsaved_changes()

	def before_insert(self):
		self.get_outstanding_statements()

	def validate(self):
		self.validate_relieving_date()
		self.get_assets_statements()
		self.set_total_asset_recovery_cost()
		self.set_totals()

	def note_who_prepared(self):
		"""One person prepares the statement, another checks and submits it. The maker is who last
		saved it by hand, not the daily job or a document that refreshes it."""
		before = self.get_doc_before_save()
		self.prepared_by = before.prepared_by if before else None
		if not self.flags.ignore_permissions and frappe.session.user != "Administrator":
			self.prepared_by = frappe.session.user

	def refuse_unsaved_changes(self):
		"""What is submitted is what was prepared: a change made with the submit has no checker."""
		if frappe.session.user == "Administrator":
			return
		before = self.get_doc_before_save()
		if not before:
			frappe.throw(_("Save the statement first. Then another person checks and submits it."))
		self.refuse_if_changed(employee_lock.changed_fields(before, self))

	def refuse_if_changed(self, fields):
		if fields:
			frappe.throw(
				_("Save the statement first ({0}). Then another person checks and submits it.").format(
					", ".join(_(df.label or df.fieldname) for df in fields)
				),
				title=_("Changed since it was prepared"),
			)

	def validate_checker(self):
		if frappe.session.user == "Administrator":
			return
		if self.prepared_by == frappe.session.user:
			frappe.throw(
				_("{0} prepared this statement, so another HR Manager checks and submits it.").format(
					frappe.bold(get_fullname(self.prepared_by))
				),
				frappe.PermissionError,
				title=_("Somebody else submits it"),
			)
		# the lines are worked out again on submit: a salary slip or a claim may have come since
		before = self.get_doc_before_save()
		self.refuse_if_changed(
			[
				self.meta.get_field(total)
				for total in ("total_payable_amount", "total_receivable_amount")
				if flt(self.get(total), 2) != flt(before.get(total), 2)
			]
		)

	def before_submit(self):
		self.validate_checker()
		self.validate_description()
		self.validate_settlement("payables")
		self.validate_settlement("receivables")
		self.validate_drafts()
		self.validate_assets()

	def validate_description(self):
		kind = self.get("exit_request") and frappe.db.get_value(
			"Exit Request", self.exit_request, "request_type"
		)
		if kind in REASON_NEEDED and not strip_html(self.description or "").strip():
			frappe.throw(
				_("Write in the Description why {0} leaves ({1}).").format(
					self.employee_name or self.employee, _(kind)
				),
				title=_("Reason missing"),
			)

	def validate_drafts(self):
		"""A draft Gratuity or Leave Encashment has booked nothing (and taken no leave
		off the balance): paying it from here would debit a payable never credited."""
		drafts = [
			get_link_to_form(d.reference_document_type, d.reference_document)
			for d in self.payables
			if flt(d.amount)
			and d.reference_document
			and d.reference_document_type in ("Gratuity", "Leave Encashment")
			and frappe.db.get_value(d.reference_document_type, d.reference_document, "docstatus") == 0
		]
		if drafts:
			frappe.throw(
				_("Submit {0} first. A draft books nothing, so this statement cannot pay it.").format(
					", ".join(drafts)
				),
				title=_("Draft Documents"),
			)

	def on_submit(self):
		repay_loans(self)
		if not self.pays_or_recovers_anything():
			# every line is paid through a salary slip or is nil: no payment entry will
			# ever come to mark the statement Paid
			self.db_set("status", "Paid")

	def pays_or_recovers_anything(self) -> bool:
		return bool(
			any(flt(d.amount) > 0 and not d.paid_via_salary_slip for d in self.payables)
			or any(flt(d.amount) > 0 for d in self.receivables)
			or flt(self.total_asset_recovery_cost)
		)

	def on_cancel(self):
		self.ignore_linked_doctypes = ("GL Entry",)
		cancel_loan_repayments(self)

	def validate_relieving_date(self):
		if not self.relieving_date:
			frappe.throw(
				_("Please set {0} for Employee {1}").format(
					frappe.bold(_("Relieving Date")),
					get_link_to_form("Employee", self.employee),
				),
				title=_("Missing Relieving Date"),
			)

	def validate_settlement(self, component_type):
		for data in self.get(component_type, []):
			if data.status == "Unsettled":
				frappe.throw(
					_("Settle all Payables and Receivables before submission"),
					title=_("Unsettled Transactions"),
				)

	def validate_assets(self):
		pending_returns = []

		for data in self.assets_allocated:
			if data.action == "Return":
				if data.status == "Owned":
					pending_returns.append(_("Row {0}: {1}").format(data.idx, frappe.bold(data.asset_name)))
			elif data.action == "Recover Cost":
				data.status = "Owned"

		if pending_returns:
			msg = _("All allocated assets should be returned before submission")
			msg += "<br><br>"
			msg += ", ".join(d for d in pending_returns)
			frappe.throw(msg, title=_("Pending Asset Returns"))

	@frappe.whitelist()
	def get_outstanding_statements(self):
		if not self.relieving_date:
			frappe.throw(
				_("Set Relieving Date for Employee: {0}").format(get_link_to_form("Employee", self.employee))
			)

		# No blank line per kind of document: a line with a type and no document cannot
		# be saved in the form. What is open is listed when the statement is saved.
		if not self.payables:
			self.add_withheld_salary_slips()
		self.get_assets_statements()

	def get_assets_statements(self):
		if not len(self.get("assets_allocated", [])):
			for data in self.get_assets_movement():
				self.append("assets_allocated", data)

	def set_total_asset_recovery_cost(self):
		total_cost = 0
		for data in self.assets_allocated:
			if data.action == "Recover Cost":
				if not data.description:
					data.description = _("Asset Recovery Cost for {0}: {1}").format(
						data.reference, data.asset_name
					)
				total_cost += flt(data.cost)

		self.total_asset_recovery_cost = flt(total_cost, self.precision("total_asset_recovery_cost"))

	def set_totals(self):
		total_payable = sum(flt(row.amount) for row in self.payables)
		total_receivable = sum(flt(row.amount) for row in self.receivables)

		self.total_payable_amount = flt(total_payable, self.precision("total_payable_amount"))
		self.total_receivable_amount = flt(
			total_receivable + flt(self.total_asset_recovery_cost),
			self.precision("total_receivable_amount"),
		)

	def add_withheld_salary_slips(self):
		salary_slips = frappe.get_all(
			"Salary Slip",
			filters={
				"employee": self.employee,
				"status": "Withheld",
				"docstatus": ("!=", 2),
			},
			fields=["name", "net_pay"],
		)

		for slip in salary_slips:
			self.append(
				"payables",
				{
					"status": "Unsettled",
					"component": "Salary Slip",
					"reference_document_type": "Salary Slip",
					"reference_document": slip.name,
					"amount": slip.net_pay,
					"paid_via_salary_slip": 1,
				},
			)

	def get_assets_movement(self):
		asset_movements = frappe.get_all(
			"Asset Movement Item",
			filters={"docstatus": 1},
			fields=["asset", "from_employee", "to_employee", "parent", "asset_name"],
			or_filters={"from_employee": self.employee, "to_employee": self.employee},
		)

		data = []
		inward_movements = []
		outward_movements = []
		for movement in asset_movements:
			if movement.to_employee and movement.to_employee == self.employee:
				inward_movements.append(movement)

			if movement.from_employee and movement.from_employee == self.employee:
				outward_movements.append(movement)

		for movement in inward_movements:
			outwards_count = [movement.asset for movement in outward_movements].count(movement.asset)
			inwards_counts = [movement.asset for movement in inward_movements].count(movement.asset)

			if inwards_counts > outwards_count:
				cost = frappe.db.get_value("Asset", movement.asset, "total_asset_cost")
				data.append(
					{
						"reference": movement.parent,
						"asset_name": movement.asset_name,
						"date": frappe.db.get_value("Asset Movement", movement.parent, "transaction_date"),
						"actual_cost": cost,
						"cost": cost,
						"action": "Return",
						"status": "Owned",
					}
				)
		return data

	@frappe.whitelist()
	def create_journal_entry(self):
		precision = frappe.get_precision("Journal Entry Account", "debit_in_account_currency")
		jv = frappe.new_doc("Journal Entry")
		jv.company = self.company
		jv.voucher_type = "Bank Entry"
		jv.posting_date = today()

		difference = self.net_payable()

		for data in self.payables:
			if flt(data.amount) > 0 and not data.paid_via_salary_slip:
				account_dict = {
					"account": data.account,
					"debit_in_account_currency": flt(data.amount, precision),
					"user_remark": data.remark,
				}
				if data.reference_document_type in ["Expense Claim", "Gratuity", "Leave Encashment"]:
					account_dict["party_type"] = "Employee"
					account_dict["party"] = self.employee
				if data.reference_document_type == "Expense Claim" and data.reference_document:
					# the claim itself is marked reimbursed when the entry is submitted
					account_dict["reference_type"] = "Expense Claim"
					account_dict["reference_name"] = data.reference_document

				jv.append("accounts", account_dict)

		for data in self.receivables:
			if flt(data.amount) > 0:
				account_dict = {
					"account": data.account,
					"credit_in_account_currency": flt(data.amount, precision),
					"user_remark": data.remark,
				}
				if data.reference_document_type == "Employee Advance":
					account_dict["party_type"] = "Employee"
					account_dict["party"] = self.employee
					if data.reference_document:
						# the advance itself is marked returned when the entry is submitted
						account_dict["reference_type"] = "Employee Advance"
						account_dict["reference_name"] = data.reference_document
						account_dict["is_advance"] = "Yes"

				jv.append("accounts", account_dict)

		for data in self.assets_allocated:
			if data.action == "Recover Cost":
				jv.append(
					"accounts",
					{
						"account": data.account,
						"credit_in_account_currency": flt(data.cost, precision),
						"party_type": "Employee",
						"party": self.employee,
						"user_remark": data.description,
					},
				)

		if difference:
			jv.append(
				"accounts",
				{
					"account": self.bank_account(),
					"credit_in_account_currency": difference if difference > 0 else 0,
					"debit_in_account_currency": -(difference) if difference < 0 else 0,
					"reference_type": self.doctype,
					"reference_name": self.name,
				},
			)
		else:
			# what is owed to the employee and what the employee owes cancel out:
			# nothing passes through the bank, the entry only sets one against the other
			jv.voucher_type = "Journal Entry"
		# the entry settles this statement whatever is later changed on its rows
		jv.full_and_final_statement = self.name
		# Left empty, the form fills in the cost centre of the user's own default company,
		# and an entry of any other company is then refused.
		cost_center = self.cost_center()
		for row in jv.accounts:
			row.cost_center = cost_center
			self.set_party(row)
		return jv

	def set_party(self, row):
		"""ERPNext refuses a line on a receivable or payable account that names no party,
		and a line that names one on an account of any other type but equity. An account
		of no type takes either, and keeps what the line was given."""
		if not row.account:
			return
		account_type = frappe.db.get_value("Account", row.account, "account_type")
		if account_type in ("Receivable", "Payable"):
			row.party_type, row.party = "Employee", self.employee
		elif account_type and account_type != "Equity":
			row.party_type = row.party = None

	def net_payable(self):
		"""What the statement's own entry pays the employee, or takes when negative. What a
		salary slip pays is on the statement but not in that entry."""
		paid_here = sum(
			flt(d.amount) for d in self.payables if flt(d.amount) > 0 and not d.paid_via_salary_slip
		)
		return flt(paid_here - flt(self.total_receivable_amount), self.precision("total_payable_amount"))

	def money_moved_by(self, entry):
		"""Above zero when a journal entry moves the statement's money the way its payment
		does, below zero when it moves it back: a reversal."""
		moved = sum(
			flt(row.credit_in_account_currency) - flt(row.debit_in_account_currency)
			for row in entry.accounts
			if row.reference_type == self.doctype and row.reference_name == self.name
		)
		return moved * self.net_payable()

	def reversed_by(self, entry) -> bool:
		"""True when a journal entry takes the settlement back instead of making it. Where
		no money passes through the bank the rows cannot tell, so ERPNext's own mark of
		a reversing entry decides."""
		moved = self.money_moved_by(entry)
		return moved < 0 or (not moved and bool(entry.get("reversal_of")))

	def bank_account(self):
		"""Where the settlement is likely paid from: the account of the mode the salary is
		paid by, else the company's bank account. HR can change it on the entry."""
		mode = frappe.db.get_value("Employee", self.employee, "salary_mode")
		account = mode and frappe.db.get_value(
			"Mode of Payment Account", {"parent": mode, "company": self.company}, "default_account"
		)
		return account or frappe.get_cached_value("Company", self.company, "default_bank_account")

	def cost_center(self):
		"""The employee's payroll cost centre when it is one of this company, else the company's."""
		own = frappe.db.get_value("Employee", self.employee, "payroll_cost_center")
		if own and frappe.db.get_value("Cost Center", own, "company") == self.company:
			return own
		return frappe.get_cached_value("Company", self.company, "cost_center")

	def update_reference_document_payment_status(self, payable):
		doc = frappe.get_doc(payable.reference_document_type, payable.reference_document)
		if self.docstatus == 1 and self.status == "Paid":
			# the line is what was still open on the document, so it is now paid in full
			total = doc.amount if doc.doctype == "Gratuity" else doc.encashment_amount
			doc.db_set("paid_amount", total)
			doc.set_status(update=True)
		else:
			# back to what its own payment entries paid, usually nothing
			doc.set_total_advance_paid()

	def update_linked_payable_documents(self):
		"""update payment status in linked payable documents"""
		for payable in self.payables:
			# a line with no document has nothing to update, and one a salary slip pays
			# is not paid by this statement
			if (
				payable.reference_document_type in ["Gratuity", "Leave Encashment"]
				and payable.reference_document
				and not payable.paid_via_salary_slip
			):
				self.update_reference_document_payment_status(payable)


@frappe.whitelist()
def get_account_and_amount(ref_doctype, ref_document, company, posting_date=None):
	"""For the form: an amount of somebody's pay, so only for whoever settles exits."""
	frappe.has_permission("Full and Final Statement", "write", throw=True)
	return account_and_amount(ref_doctype, ref_document, company, posting_date)


def account_and_amount(ref_doctype, ref_document, company, posting_date=None):
	if not ref_doctype or not ref_document:
		return None

	if ref_doctype == "Salary Slip":
		salary_details = frappe.db.get_value(
			"Salary Slip", ref_document, ["payroll_entry", "net_pay"], as_dict=1
		)
		amount = salary_details.net_pay
		payable_account = (
			frappe.db.get_value("Payroll Entry", salary_details.payroll_entry, "payroll_payable_account")
			if salary_details.payroll_entry
			else None
		)
		return [payable_account, amount]

	if ref_doctype == "Gratuity":
		payable_account, amount, paid = frappe.db.get_value(
			"Gratuity", ref_document, ["payable_account", "amount", "paid_amount"]
		)
		# less what its own payment entries have paid already
		return [payable_account, flt(amount) - flt(paid)]

	if ref_doctype == "Expense Claim":
		details = frappe.db.get_value(
			"Expense Claim",
			ref_document,
			["payable_account", "grand_total", "total_amount_reimbursed", "total_advance_amount"],
			as_dict=True,
		)
		payable_account = details.payable_account
		amount = details.grand_total - (details.total_amount_reimbursed + details.total_advance_amount)
		return [payable_account, amount]

	if ref_doctype == "Loan":
		# what closes it on the day, not every instalment still to come: interest that
		# has not run yet is not owed by someone who repays now
		payment_account = frappe.db.get_value("Loan", ref_document, "payment_account")
		return [payment_account, loan_closing_amount(ref_document, posting_date)]

	if ref_doctype == "Employee Advance":
		details = frappe.db.get_value(
			"Employee Advance",
			ref_document,
			["advance_account", "paid_amount", "claimed_amount", "return_amount"],
			as_dict=1,
		)
		payment_account = details.advance_account
		amount = details.paid_amount - (details.claimed_amount + details.return_amount)
		return [payment_account, amount]

	if ref_doctype == "Leave Encashment":
		amount, paid, payable_account = frappe.db.get_value(
			"Leave Encashment", ref_document, ["encashment_amount", "paid_amount", "payable_account"]
		)
		# the account the encashment itself was booked to, so that paying it clears it
		payable_account = payable_account or frappe.get_cached_value(
			"Company", company, "default_payroll_payable_account"
		)
		return [payable_account, flt(amount) - flt(paid)]


def update_full_and_final_statement_status(doc, method=None):
	"""A journal entry submitted or cancelled: the statements it settles follow, and their
	exits. They are the one the entry was made from and any its rows name."""
	from indian_hrms_compliance.hr.doctype.exit_request.exit_request import sync_settlement

	statements = dict.fromkeys(
		[
			doc.get("full_and_final_statement"),
			*(
				entry.reference_name
				for entry in doc.accounts
				if entry.reference_type == "Full and Final Statement"
			),
		]
	)
	for name in filter(None, statements):
		fnf = frappe.get_doc("Full and Final Statement", name)
		reverses = fnf.reversed_by(doc)
		if doc.docstatus == 1 and not reverses and fnf.status == "Paid":
			frappe.throw(
				_(
					"Full and Final Statement {0} is already paid: this entry would pay it a second time."
				).format(name),
				title=_("Already Paid"),
			)
		# a reversal takes the payment back, and cancelling the reversal restores it
		paid = (doc.docstatus == 1) != reverses
		fnf.db_set("status", "Paid" if paid else "Unpaid")
		fnf.notify_update()
		fnf.update_linked_payable_documents()
		sync_settlement(fnf, "payment")
