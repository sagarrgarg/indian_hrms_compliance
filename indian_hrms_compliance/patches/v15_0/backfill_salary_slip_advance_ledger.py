"""Give advance recoveries posted by Salary Slips their Advance Payment Ledger rows.

Salary Slips posted their advance-recovery GL rows without advance_voucher_type/no, so
ERPNext never wrote an Advance Payment Ledger row for them: the recovery lived only in
Employee Advance.return_amount, set by hand. The next ledger event on the advance (a
cash return, a payment, a run of set_total_advance_paid) rebuilt return_amount from
the ledger and dropped those recoveries, so the employee looked as if they still owed
the money.

This writes the missing rows from each submitted slip's own GL rows, with ERPNext's own
builder, then rebuilds every affected advance from the ledger. A slip whose recovery
already has its row is skipped, so the patch is safe to run again. An advance that
cannot be rebuilt (e.g. its recoveries now exceed what is unclaimed) is left as it is
and reported in the Error Log.
"""

import frappe

from indian_hrms_compliance import compat


def execute():
	if not compat.ledger_tracks_gl_advances():
		return

	from erpnext.accounts.utils import get_payment_ledger_entries

	gle = frappe.qb.DocType("GL Entry")
	rows = (
		frappe.qb.from_(gle)
		.select("*")
		.where(gle.voucher_type == "Salary Slip")
		.where(gle.is_cancelled == 0)
		.where(gle.against_voucher_type == "Employee Advance")
		.where(gle.against_voucher.isnotnull())
	).run(as_dict=True)
	if not rows:
		return

	# A recovery split across cost centres is several GL rows for one (slip, advance):
	# decide per pair, so a pair is either fully backfilled or left alone.
	pairs = {(row.voucher_no, row.against_voucher) for row in rows}
	done = {
		pair
		for pair in pairs
		if frappe.db.exists(
			"Advance Payment Ledger Entry",
			{
				"voucher_type": "Salary Slip",
				"voucher_no": pair[0],
				"against_voucher_type": "Employee Advance",
				"against_voucher_no": pair[1],
				"delinked": 0,
			},
		)
	}

	for row in rows:
		if (row.voucher_no, row.against_voucher) in done:
			continue
		row.advance_voucher_type = "Employee Advance"
		row.advance_voucher_no = row.against_voucher
		for entry in get_payment_ledger_entries([row]):
			if entry.doctype != "Advance Payment Ledger Entry":
				continue
			aple = frappe.get_doc(entry)
			aple.flags.ignore_permissions = 1
			# rebuilt once per advance below, not once per row
			aple.flags.update_outstanding = "No"
			aple.submit()

	for advance in sorted({pair[1] for pair in pairs}):
		if not frappe.db.exists("Employee Advance", advance):
			continue
		try:
			frappe.get_doc("Employee Advance", advance).set_total_advance_paid()
		except Exception:
			frappe.log_error(
				title=f"Advance ledger backfill: could not rebuild Employee Advance {advance}",
				message=frappe.get_traceback(),
			)
