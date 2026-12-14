"""Fill the blank Period Label (and Period Type) on Professional Tax and LWF
Returns. New returns get them before naming; this covers the ones saved before.
Names are left alone."""

import frappe

from indian_hrms_compliance.payroll.return_period import set_period_fields


def execute():
	for doctype in ("Professional Tax Return", "LWF Return"):
		if not frappe.db.table_exists(doctype):
			continue
		for row in frappe.get_all(
			doctype,
			filters={"period_label": ("in", ("", None))},
			fields=["name", "period_start", "period_end", "period_label", "period_type"],
		):
			doc = frappe.get_doc(doctype, row.name)
			set_period_fields(doc)
			frappe.db.set_value(
				doctype,
				row.name,
				{"period_label": doc.period_label, "period_type": doc.period_type},
				update_modified=False,
			)
