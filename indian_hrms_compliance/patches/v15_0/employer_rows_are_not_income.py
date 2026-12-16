"""An employer's share shown on a salary slip is not the employee's income.

Its tax flag was fetched from the Salary Component whenever a draft slip was saved
again, and stayed on. The slip then taxed the share, and every later slip of the
year adds up the taxable rows of the earlier ones, so the share stayed in the
income of the year. Two kinds of row are the employer's, and neither is ever
taxable: the welfare fund share named on the Statutory Component Mapping, and
the information row of a statistical component (employer's PF, ESI). The flag
comes off the ones already stored; no amount is touched.
"""

import frappe
from frappe.query_builder.functions import IfNull


def execute():
	row = frappe.qb.DocType("Salary Detail")
	employers = (
		(row.statistical_component == 1)
		& (row.do_not_include_in_accounts == 1)
		& (IfNull(row.additional_salary, "") == "")
	)
	welfare = frappe.get_all(
		"Statutory Component Mapping",
		filters={"lwf_employer_component": ("is", "set")},
		pluck="lwf_employer_component",
	)
	if welfare:
		employers = employers | row.salary_component.isin(welfare)
	(
		frappe.qb.update(row)
		.set(row.is_tax_applicable, 0)
		.where(
			(row.parenttype == "Salary Slip")
			& (row.parentfield == "earnings")
			& (row.do_not_include_in_total == 1)
			& (row.is_tax_applicable == 1)
			& employers
		)
	).run()
