"""Clean error for a list filter on an unknown dotted field.

Frappe's list API (frappe.client.get_list, /api/resource/<doctype>) checks each
filter with frappe.desk.reportview.get_parenttype_and_fieldname. For a dotted
field such as "Salary Detail.salary_component" or "Employee.department" it looks
up the part before the dot as a field of the doctype. When that is no field
(here a doctype name, not the table field "earnings" or the link field
"employee"), it reads `.options` on None and the request fails with
AttributeError: 'NoneType' object has no attribute 'options'. That is a 500 and an
Error Log row, and the caller is not told which filter is wrong.

Seen on production on 2026-12-05 (seven requests from an API client). Frappe
16.66, version-16 and develop all still have it. The guard makes that one case
raise the error Frappe gives for any other bad field (DataError, HTTP 417) and
leaves every valid filter to Frappe. Remove it once Frappe handles the case.
"""

import frappe
from frappe import _

_GUARD_FLAG = "_ihc_unknown_prefix_guard"


def install():
	"""before_request hook: wrap the Frappe function once per worker process."""
	from frappe.desk import reportview

	original = reportview.get_parenttype_and_fieldname
	if getattr(original, _GUARD_FLAG, False):
		return

	def get_parenttype_and_fieldname(field, data):
		if "." in field:
			prefix = field.split(".")[0]
			if not prefix.startswith("tab") and not frappe.get_meta(data.doctype).get_field(prefix):
				frappe.throw(
					_(
						"Field not permitted in query: {0}. '{1}' is not a field of {2}. Use the table"
						" or link field name before the dot, for example 'earnings.salary_component'"
						" or 'employee.department'."
					).format(field, prefix, data.doctype),
					frappe.DataError,
				)
		return original(field, data)

	setattr(get_parenttype_and_fieldname, _GUARD_FLAG, True)
	reportview.get_parenttype_and_fieldname = get_parenttype_and_fieldname
