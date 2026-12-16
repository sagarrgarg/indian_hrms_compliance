# Copyright (c) 2023, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""An employee's loans on a Full and Final Statement (with the Lending app).

A loan still open at exit goes on the statement at what closes it on the day, and the
statement repays it when it is submitted. Written against Lending 16: a loan is
brought up to date by Lending's own accrual and demand runs, as a salary slip does
before it deducts an instalment, and repaid through a Loan Repayment.
"""

from typing import TYPE_CHECKING

import frappe
from frappe.utils import flt, nowdate

from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip_loan_utils import if_lending_app_installed

if TYPE_CHECKING:
	from indian_hrms_compliance.hr.doctype.full_and_final_statement.full_and_final_statement import (
		FullandFinalStatement,
	)

# money is out on the loan: before these nothing was disbursed, after them nothing is owed
OPEN = ("Partially Disbursed", "Disbursed", "Active")
# what the person saving the statement must be allowed to do in Lending
NEEDED = (("Loan", "read"), ("Loan Repayment", "submit"), ("Process Loan Interest Accrual", "submit"))


@if_lending_app_installed
def open_loans(employee, company):
	"""The employee's loans with money still out, oldest first."""
	return frappe.get_all(
		"Loan",
		filters={
			"applicant_type": "Employee",
			"applicant": employee,
			"company": company,
			"docstatus": 1,
			"status": ("in", OPEN),
		},
		pluck="name",
		order_by="creation",
	)


def may_settle_loans() -> bool:
	return all(frappe.has_permission(doctype, ptype) for doctype, ptype in NEEDED)


@if_lending_app_installed
def bring_up_to_date(loans, on_date):
	"""Interest accrued and instalments demanded up to the day. Without this Lending
	quotes a loan its scheduler has not reached at the principal alone."""
	from lending.loan_management.doctype.process_loan_demand.process_loan_demand import (
		process_daily_loan_demands,
	)
	from lending.loan_management.doctype.process_loan_interest_accrual.process_loan_interest_accrual import (
		process_loan_interest_accrual_for_loans,
	)

	for loan in loans:
		product, term_loan = frappe.db.get_value("Loan", loan, ["loan_product", "is_term_loan"])
		if not term_loan or frappe.db.exists(
			"Process Loan Demand", {"loan": loan, "posting_date": on_date, "docstatus": 1}
		):
			continue
		process_loan_interest_accrual_for_loans(posting_date=on_date, loan_product=product, loan=loan)
		# Lending keeps this run to System Managers and offers the switch for callers like this
		process_daily_loan_demands(
			posting_date=on_date, loan_product=product, loan=loan, ignore_permissions=True
		)


@if_lending_app_installed
def loan_closing_amount(loan, on_date=None):
	"""What closes the loan on the day, as Lending books it: its quote for a closure
	less the interest it only projects past the last accrual. A repayment is not booked
	against that part: paid, it sits on the loan as an excess to refund and the loan
	stays open."""
	from lending.loan_management.doctype.loan_repayment.loan_repayment import calculate_amounts

	amounts = calculate_amounts(loan, on_date or nowdate(), "Loan Closure")
	return flt(flt(amounts["payable_amount"]) - flt(amounts.get("unaccrued_interest")), 2)


@if_lending_app_installed
def repay_loans(doc: "FullandFinalStatement"):
	"""on_submit: each loan on the statement is repaid with what the statement recovers
	for it, dated the statement's day. The journal entry made from the statement then
	credits the account the repayment was received on."""
	for line in doc.receivables:
		if line.reference_document_type != "Loan" or not line.reference_document or flt(line.amount) <= 0:
			continue
		frappe.get_doc(
			{
				"doctype": "Loan Repayment",
				"against_loan": line.reference_document,
				"company": doc.company,
				"posting_date": doc.transaction_date,
				"value_date": doc.transaction_date,
				"amount_paid": flt(line.amount),
				# Lending refuses this type when the amount does not close the loan
				"repayment_type": "Loan Closure",
				"reference_number": doc.name,
				"reference_date": doc.transaction_date,
			}
		).insert().submit()


@if_lending_app_installed
def cancel_loan_repayments(doc: "FullandFinalStatement"):
	"""on_cancel: the repayments this statement made are taken back."""
	for name in frappe.get_all(
		"Loan Repayment", filters={"reference_number": doc.name, "docstatus": 1}, pluck="name"
	):
		frappe.get_doc("Loan Repayment", name).cancel()
