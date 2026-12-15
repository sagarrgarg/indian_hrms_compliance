# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Work out CTC and Annual Gross Earning again on Salary Structure Assignments
with the shared calculation (payroll.ctc), so the stored CTC equals what the
Employee CTC Break-up report shows. It now adds the employer LWF of the employee's
state. Only figures that change are written; nothing else on the assignment is
touched."""

import frappe
from frappe.utils import flt


def execute():
	for name in frappe.get_all("Salary Structure Assignment", filters={"docstatus": ("<", 2)}, pluck="name"):
		try:
			doc = frappe.get_doc("Salary Structure Assignment", name)
			old = (flt(doc.ctc, 2), flt(doc.annual_gross_earning, 2))
			doc.calculate_ctc_and_gross()
			new = (flt(doc.ctc, 2), flt(doc.annual_gross_earning, 2))
			if new != old and any(new):
				doc.db_set({"ctc": new[0], "annual_gross_earning": new[1]}, update_modified=False)
		except Exception:
			frappe.log_error(title=f"CTC recompute failed: {name}", message=frappe.get_traceback())
		finally:
			frappe.clear_messages()
