# Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


import frappe
from frappe import _
from frappe.desk.doctype.dashboard_chart.dashboard_chart import get_result
from frappe.utils import add_months, getdate
from frappe.utils.dateutils import get_period

from indian_hrms_compliance.compat import agg


# Not in Frappe's cache of charts: that keeps one result for everybody, and this one depends on
# whom the user may see and on the filters.
@frappe.whitelist()
def get_data(
	chart_name: str | None = None,
	chart: str | None = None,
	no_cache: str | None = None,
	filters: str | None = None,
	from_date: str | None = None,
	to_date: str | None = None,
	timespan: str | None = None,
	time_interval: str | None = None,
	heatmap_year: str | None = None,
) -> dict[str, list]:
	# the filters of a chart can be cleared: then the last twelve months of whoever the user may see
	filters = frappe.parse_json(filters) or {}
	to_date = filters.get("to_date") or getdate()
	from_date = filters.get("from_date") or add_months(to_date, -12)
	interval = filters.get("time_interval") or "Monthly"

	permitted_fields = frappe.model.get_permitted_fields("Employee", user=frappe.session.user)

	hiring = (
		get_records(from_date, to_date, "date_of_joining", filters.get("company"))
		if "date_of_joining" in permitted_fields
		else []
	)

	attrition = (
		get_records(from_date, to_date, "relieving_date", filters.get("company"))
		if "relieving_date" in permitted_fields
		else []
	)

	hiring_data = get_result(hiring, interval, from_date, to_date, "Count")
	attrition_data = get_result(attrition, interval, from_date, to_date, "Count")

	return {
		"labels": [get_period(r[0], interval) for r in hiring_data],
		"datasets": [
			{"name": _("Hiring Count"), "values": [r[1] for r in hiring_data]},
			{"name": _("Attrition Count"), "values": [r[1] for r in attrition_data]},
		],
	}


def get_records(from_date: str, to_date: str, datefield: str, company: str) -> tuple[tuple[str, float, int]]:
	filters = [
		["Employee", datefield, ">=", from_date],
		["Employee", datefield, "<=", to_date],
	]
	if company:
		filters.append(["Employee", "company", "=", company])

	data = frappe.db.get_list(
		"Employee",
		fields=[f"{datefield} as _unit", agg("SUM", 1, "total"), agg("COUNT", "*", "count")],
		filters=filters,
		group_by="_unit",
		order_by="_unit asc",
		as_list=True,
		ignore_ifnull=True,
	)

	return data
