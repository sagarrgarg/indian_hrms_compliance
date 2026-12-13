from datetime import date

import frappe
from frappe import _
from frappe.utils import add_days, formatdate, get_link_to_form, getdate


def get_holiday_dates_between(
	holiday_list: str,
	start_date: str,
	end_date: str,
	skip_weekly_offs: bool = False,
	as_dict: bool = False,
	select_weekly_off: bool = False,
	only_half_days: bool = False,
) -> list:
	Holiday = frappe.qb.DocType("Holiday")
	query = frappe.qb.from_(Holiday).select(Holiday.holiday_date)

	if select_weekly_off:
		query = query.select(Holiday.weekly_off)

	query = query.where(
		(Holiday.parent == holiday_list) & (Holiday.holiday_date.between(start_date, end_date))
	)

	if skip_weekly_offs:
		query = query.where(Holiday.weekly_off == 0)

	if only_half_days:
		query = query.where(Holiday.is_half_day == 1)

	if as_dict:
		return query.run(as_dict=True)

	return query.run(pluck=True)


def get_holiday_dates_between_range(
	assigned_to: str,
	start_date: str,
	end_date: str,
	skip_weekly_offs: bool = False,
	select_weekly_offs: bool = False,
	raise_exception_for_holiday_list: bool = True,
	as_dict: bool = False,
) -> list:
	"""Returns holidays between the dates, honouring holiday list changes within the range"""
	holiday_list_ranges = get_holiday_list_ranges_for_employee(
		assigned_to, start_date, end_date, raise_exception=raise_exception_for_holiday_list
	)
	holidays = get_holidays_in_ranges(holiday_list_ranges, skip_weekly_offs=skip_weekly_offs)

	if as_dict:
		return holidays

	return [holiday.holiday_date for holiday in holidays]


def get_holidays_in_ranges(
	holiday_list_ranges: list[dict], skip_weekly_offs: bool = False
) -> list[frappe._dict]:
	"""Returns holidays falling within the given holiday list ranges in a single query"""
	return get_holidays_in_ranges_map({None: holiday_list_ranges}, skip_weekly_offs).get(None, [])


def get_holidays_in_ranges_map(
	holiday_list_ranges_map: dict[str, list[dict]], skip_weekly_offs: bool = False
) -> dict[str, list[frappe._dict]]:
	"""
	Fetches holidays for many keys (usually employees) in a single query, each restricted to its own
	holiday list ranges.

	{"EMP-001": [{"name", "parent", "holiday_date", "description", "weekly_off"}, ...]}
	"""
	all_ranges = [
		holiday_list_range
		for holiday_list_ranges in holiday_list_ranges_map.values()
		for holiday_list_range in holiday_list_ranges
	]
	if not all_ranges:
		return {}

	Holiday = frappe.qb.DocType("Holiday")
	query = (
		frappe.qb.from_(Holiday)
		.select(Holiday.name, Holiday.parent, Holiday.holiday_date, Holiday.description, Holiday.weekly_off)
		.where(Holiday.parent.isin(list({r["holiday_list"] for r in all_ranges})))
		.where(
			Holiday.holiday_date.between(
				min(getdate(r["from_date"]) for r in all_ranges),
				max(getdate(r["to_date"]) for r in all_ranges),
			)
		)
		.orderby(Holiday.holiday_date)
	)
	if skip_weekly_offs:
		query = query.where(Holiday.weekly_off == 0)

	holidays_by_list = {}
	for holiday in query.run(as_dict=True):
		holidays_by_list.setdefault(holiday.parent, []).append(holiday)

	holidays_map = {}
	for key, holiday_list_ranges in holiday_list_ranges_map.items():
		holidays = [
			holiday
			for holiday_list_range in sorted(holiday_list_ranges, key=lambda r: r["from_date"])
			for holiday in holidays_by_list.get(holiday_list_range["holiday_list"], [])
			if getdate(holiday_list_range["from_date"])
			<= getdate(holiday.holiday_date)
			<= getdate(holiday_list_range["to_date"])
		]
		if holidays:
			holidays_map[key] = holidays

	return holidays_map


def get_holiday_list_ranges_for_employee(
	employee: str,
	start_date: date | str,
	end_date: date | str,
	raise_exception: bool = True,
) -> list[frappe._dict]:
	"""
	Splits [start_date, end_date] into ranges, one per holiday list assigned during it.

	[{"holiday_list": "HL-1", "from_date": date, "to_date": date}, ...]
	"""
	company = frappe.db.get_value("Employee", employee, "company")
	return get_holiday_list_ranges_for_employees(
		{employee: company}, start_date, end_date, raise_exception=raise_exception
	).get(employee, [])


def get_holiday_list_ranges_for_employees(
	employee_company_map: dict[str, str],
	start_date: date | str,
	end_date: date | str,
	raise_exception: bool = False,
) -> dict[str, list[frappe._dict]]:
	"""
	Resolves the holiday list in effect on every date of [start_date, end_date] for many employees
	in a few queries. On each date the list is, in order: the employee's Holiday List Assignment in
	effect, the Employee's Holiday List, the company's assignment in effect, the Company's default
	Holiday List; dates before every assignment with nothing else set use the earliest assignment.
	Without any assignment this is exactly the Employee / Company lookup ERPNext does.

	{"EMP-001": [{"holiday_list": "HL-1", "from_date": date, "to_date": date}, ...]}
	"""
	if not employee_company_map:
		return {}

	start_date = getdate(start_date)
	end_date = getdate(end_date)
	companies = list({company for company in employee_company_map.values() if company})

	assignments = get_holiday_list_assignments(list(employee_company_map) + companies)
	employee_lists, company_lists = get_default_holiday_lists(list(employee_company_map), companies)

	employee_holiday_list_ranges = {}
	for employee, company in employee_company_map.items():
		ranges = resolve_holiday_list_ranges(
			start_date,
			end_date,
			assignments.get(employee, []),
			assignments.get(company, []),
			employee_lists.get(employee),
			company_lists.get(company),
		)

		if ranges:
			employee_holiday_list_ranges[employee] = ranges
		elif raise_exception:
			throw_no_holiday_list_assigned(employee, company, start_date)

	return employee_holiday_list_ranges


def get_default_holiday_lists(employees: list[str], companies: list[str]) -> tuple[dict, dict]:
	"""Holiday List set on the Employee and the Company: used where no assignment applies"""
	employee_lists = (
		dict(
			frappe.get_all(
				"Employee", filters={"name": ("in", employees)}, fields=["name", "holiday_list"], as_list=True
			)
		)
		if employees
		else {}
	)
	company_lists = (
		dict(
			frappe.get_all(
				"Company",
				filters={"name": ("in", companies)},
				fields=["name", "default_holiday_list"],
				as_list=True,
			)
		)
		if companies
		else {}
	)
	return employee_lists, company_lists


def resolve_holiday_list_on(
	as_on: date,
	employee_assignments: list[dict],
	company_assignments: list[dict],
	employee_holiday_list: str | None = None,
	company_holiday_list: str | None = None,
) -> frappe._dict | None:
	"""Holiday list in effect on `as_on`: employee assignment, Employee's list, company assignment,
	Company's list. Dates before every assignment with nothing else set use the earliest assignment."""
	for assignments, default in (
		(employee_assignments, employee_holiday_list),
		(company_assignments, company_holiday_list),
	):
		active = [a for a in assignments if getdate(a.from_date) <= as_on]
		if active:
			return frappe._dict(holiday_list=active[-1].holiday_list, from_date=active[-1].from_date)
		if default:
			return frappe._dict(holiday_list=default, from_date=None)

	for assignments in (employee_assignments, company_assignments):
		if assignments:
			return frappe._dict(holiday_list=assignments[0].holiday_list, from_date=assignments[0].from_date)

	return None


def resolve_holiday_list_ranges(
	start_date: date,
	end_date: date,
	employee_assignments: list[dict],
	company_assignments: list[dict],
	employee_holiday_list: str | None = None,
	company_holiday_list: str | None = None,
) -> list[frappe._dict]:
	"""Splits [start_date, end_date] where an assignment starts and resolves each piece; adjacent
	pieces with the same holiday list are merged."""
	cuts = sorted(
		{
			getdate(a.from_date)
			for a in [*employee_assignments, *company_assignments]
			if start_date < getdate(a.from_date) <= end_date
		}
	)
	starts = [start_date, *cuts]
	ranges = []
	for idx, piece_start in enumerate(starts):
		piece_end = add_days(starts[idx + 1], -1) if idx + 1 < len(starts) else end_date
		resolved = resolve_holiday_list_on(
			piece_start, employee_assignments, company_assignments, employee_holiday_list, company_holiday_list
		)
		if not resolved:
			continue
		last = ranges[-1] if ranges else None
		if last and last.holiday_list == resolved.holiday_list and add_days(last.to_date, 1) == piece_start:
			last.to_date = piece_end
		else:
			ranges.append(
				frappe._dict(holiday_list=resolved.holiday_list, from_date=piece_start, to_date=piece_end)
			)

	return ranges


def fill_uncovered_dates_with_assigned_holiday_list(
	ranges: list[dict],
	employee_assignments: list[dict],
	company_assignments: list[dict],
	start_date: date,
	end_date: date,
) -> list[frappe._dict]:
	"""
	Dates before the first assignment resolve like a single date would. Adjacent ranges using the
	same holiday list are merged.
	"""
	filled = []

	def add_range(holiday_list, from_date, to_date):
		last = filled[-1] if filled else None
		if last and last.holiday_list == holiday_list and add_days(last.to_date, 1) == from_date:
			last.to_date = to_date
		else:
			filled.append(frappe._dict(holiday_list=holiday_list, from_date=from_date, to_date=to_date))

	current = start_date
	for holiday_list_range in [*sorted(ranges, key=lambda r: r["from_date"]), None]:
		gap_end = add_days(holiday_list_range["from_date"], -1) if holiday_list_range else end_date
		if current <= gap_end:
			assignment = resolve_holiday_list_assignment(employee_assignments, company_assignments, current)
			if assignment:
				add_range(assignment.holiday_list, current, gap_end)

		if holiday_list_range:
			add_range(
				holiday_list_range["holiday_list"],
				getdate(holiday_list_range["from_date"]),
				getdate(holiday_list_range["to_date"]),
			)
			current = add_days(holiday_list_range["to_date"], 1)

	return filled


def resolve_holiday_list_assignment(
	employee_assignments: list[dict], company_assignments: list[dict], as_on: date
) -> frappe._dict | None:
	"""
	Latest assignment starting on or before `as_on`, employee first and company second.
	Dates before the first assignment fall back to the earliest one.
	"""
	for assignments in (employee_assignments, company_assignments):
		active = [a for a in assignments if getdate(a.from_date) <= as_on]
		if active:
			return active[-1]

	for assignments in (employee_assignments, company_assignments):
		if assignments:
			return assignments[0]

	return None


def get_holiday_list_assignments(assigned_to_list: list[str]) -> dict[str, list[frappe._dict]]:
	"""Submitted assignments of the given employees and companies, ordered by from_date"""
	assigned_to_list = [assigned_to for assigned_to in assigned_to_list if assigned_to]
	if not assigned_to_list:
		return {}

	HLA = frappe.qb.DocType("Holiday List Assignment")
	assignments = (
		frappe.qb.from_(HLA)
		.select(HLA.assigned_to, HLA.holiday_list, HLA.from_date)
		.where(HLA.assigned_to.isin(assigned_to_list))
		.where(HLA.docstatus == 1)
		.orderby(HLA.assigned_to)
		.orderby(HLA.from_date)
	).run(as_dict=True)

	assignment_map = {}
	for assignment in assignments:
		assignment_map.setdefault(assignment.assigned_to, []).append(assignment)

	return assignment_map


def get_holiday_list_for_employee(
	employee: str | None,
	raise_exception: bool = True,
	as_on: date | str | None = None,
	as_dict: bool = False,
) -> str | frappe._dict | None:
	"""Holiday list in effect for the employee on `as_on` (today by default).

	Registered as ERPNext's `employee_holiday_list` hook (v16), and called directly by this app so
	v15 resolves the same way. Without an employee it resolves the default company's list, like
	ERPNext."""
	as_on = getdate(as_on)
	if employee:
		company, employee_holiday_list = frappe.db.get_value(
			"Employee", employee, ["company", "holiday_list"]
		) or (None, None)
	else:
		company = frappe.db.get_single_value("Global Defaults", "default_company")
		employee_holiday_list = None

	company_holiday_list = (
		frappe.get_cached_value("Company", company, "default_holiday_list") if company else None
	)
	assignments = get_holiday_list_assignments([employee, company])
	resolved = resolve_holiday_list_on(
		as_on,
		assignments.get(employee, []) if employee else [],
		assignments.get(company, []) if company else [],
		employee_holiday_list,
		company_holiday_list,
	)

	if not resolved:
		if raise_exception:
			throw_no_holiday_list_assigned(employee, company, as_on)
		return None

	return resolved if as_dict else resolved.holiday_list


def is_holiday(
	employee: str,
	date: date | str | None = None,
	raise_exception: bool = True,
	only_non_weekly: bool = False,
	with_description: bool = False,
):
	"""ERPNext's employee.is_holiday, resolving the holiday list in effect on `date` on v15 too"""
	date = getdate(date)
	holiday_list = get_holiday_list_for_employee(employee, raise_exception, as_on=date)
	if not holiday_list:
		return (False, []) if with_description else False

	filters = {"parent": holiday_list, "holiday_date": date}
	if only_non_weekly:
		filters["weekly_off"] = 0
	holidays = frappe.get_all("Holiday", filters=filters, pluck="description")

	if with_description:
		return len(holidays) > 0, holidays
	return len(holidays) > 0


def throw_no_holiday_list_assigned(employee: str, company: str, as_on: date):
	frappe.throw(
		_(
			"No Holiday List was found for Employee {0} or their company {1} for date {2}. Set one on the Employee or Company, or assign it through {3}"
		).format(
			frappe.bold(employee),
			frappe.bold(company),
			frappe.bold(formatdate(as_on)),
			get_link_to_form("Holiday List Assignment", label="Holiday List Assignment"),
		)
	)


def get_assigned_holiday_list(assigned_to: str, as_on=None, as_dict: bool = False) -> str:
	"""Holiday list assigned directly to the employee or company on `as_on`"""
	as_on = getdate(as_on)
	assignments = get_holiday_list_assignments([assigned_to]).get(assigned_to, [])
	active = [a for a in assignments if getdate(a.from_date) <= as_on]
	if not active:
		return None

	assignment = active[-1]
	if as_dict:
		return frappe._dict(holiday_list=assignment.holiday_list, from_date=assignment.from_date)

	return assignment.holiday_list


def build_effective_date_ranges_for_holiday_assignments(
	holiday_assignment_map: dict[str, list[dict]],
	start_date: date,
	end_date: date,
) -> dict[str, list[dict]]:
	"""
	Returns map of {assigned_to: [{"holiday_list", "from_date", "to_date"}]} clipped to [start_date, end_date].
	Each assignment stays in effect until the day before the next assignment starts.
	"""
	result = {}
	for assigned_to, assignments in holiday_assignment_map.items():
		ranges = []
		for idx, assignment in enumerate(assignments):
			next_assignment = assignments[idx + 1] if idx + 1 < len(assignments) else None
			effective_to_date = add_days(next_assignment.from_date, -1) if next_assignment else end_date

			from_date = max(getdate(assignment.from_date), start_date)
			effective_to_date = min(getdate(effective_to_date), end_date)

			if from_date <= effective_to_date:
				ranges.append(
					{
						"holiday_list": assignment.holiday_list,
						"from_date": from_date,
						"to_date": effective_to_date,
					}
				)
		if ranges:
			result[assigned_to] = ranges

	return result


def fill_employee_holiday_list_date_gaps_with_company_holiday_list(
	primary_ranges: list[dict],
	fallback_ranges: list[dict],
	start_date: date,
	end_date: date,
) -> list[dict]:
	"""
	For any dates in [start_date, end_date] not covered by primary_ranges,
	fills those gaps using fallback_ranges (typically company assignments).

	Example: employee HLA starts Jan 16, company HLA covers full month →
	Jan 1-15 use the company holiday list, Jan 16-31 use the employee's.
	"""
	if not primary_ranges:
		return fallback_ranges
	if not fallback_ranges:
		return primary_ranges

	result = []
	current = start_date

	for primary in sorted(primary_ranges, key=lambda r: r["from_date"]):
		gap_end = add_days(primary["from_date"], -1)
		if current <= gap_end:
			for fallback in fallback_ranges:
				overlap_start = max(getdate(fallback["from_date"]), current)
				overlap_end = min(getdate(fallback["to_date"]), gap_end)
				if overlap_start <= overlap_end:
					result.append(
						{
							"holiday_list": fallback["holiday_list"],
							"from_date": overlap_start,
							"to_date": overlap_end,
						}
					)
		result.append(primary)
		current = add_days(primary["to_date"], 1)

	if current <= end_date:
		for fallback in fallback_ranges:
			overlap_start = max(getdate(fallback["from_date"]), current)
			overlap_end = min(getdate(fallback["to_date"]), end_date)
			if overlap_start <= overlap_end:
				result.append(
					{
						"holiday_list": fallback["holiday_list"],
						"from_date": overlap_start,
						"to_date": overlap_end,
					}
				)

	return sorted(result, key=lambda r: r["from_date"])


def clip_holiday_list_ranges(holiday_list_ranges: list[dict], start_date: date, end_date: date) -> list[dict]:
	"""Restricts the ranges to [start_date, end_date]"""
	clipped = []
	for holiday_list_range in holiday_list_ranges:
		from_date = max(getdate(holiday_list_range["from_date"]), getdate(start_date))
		to_date = min(getdate(holiday_list_range["to_date"]), getdate(end_date))
		if from_date <= to_date:
			clipped.append(
				frappe._dict(
					holiday_list=holiday_list_range["holiday_list"], from_date=from_date, to_date=to_date
				)
			)

	return clipped


def get_holiday_weekly_off_map(holiday_list: str, start_date: str, end_date: str) -> dict:
	"""{holiday_date: is_weekly_off} for the range — lets callers tell a weekly off
	(Sunday) apart from a festival/national holiday, which the sandwich rule needs."""
	Holiday = frappe.qb.DocType("Holiday")
	rows = (
		frappe.qb.from_(Holiday)
		.select(Holiday.holiday_date, Holiday.weekly_off)
		.where((Holiday.parent == holiday_list) & (Holiday.holiday_date.between(start_date, end_date)))
		.run(as_dict=True)
	)
	return {getdate(row.holiday_date): int(row.weekly_off or 0) for row in rows}


def invalidate_cache(doc, method=None):
	from indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip import HOLIDAYS_BETWEEN_DATES

	frappe.cache().delete_value(HOLIDAYS_BETWEEN_DATES)
