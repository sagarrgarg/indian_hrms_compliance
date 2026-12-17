import frappe
from frappe.query_builder.functions import Count
from frappe.utils import cint, today

from indian_hrms_compliance.hr.doctype.job_requisition.job_requisition import (
	HIRING_MANAGER,
	MD,
	_scoped,
	is_hr,
	joined,
	own_employees,
	team_of,
)

# requisitions shown on the chart as seats: asked for and not yet given up
SEAT_STATUSES = ("Pending", "Waiting for MD", "Sent Back", "Open & Approved", "On Hold")


@frappe.whitelist()
def get_org_chart(company: str | None = None) -> dict:
	"""Everything the org chart page draws, in one call.

	People (active employees) and departments for both views, the open requisitions as seats
	on the places they were raised for, and the staffing plan in force. Requisitions and leaving
	dates are shown to those who work with hiring only: HR, the MD and Hiring Managers (their
	own part of the chart, through the requisition's permission rules).
	"""
	user = frappe.session.user
	roles = set(frappe.get_roles(user))
	companies = frappe.get_list("Company", pluck="name", order_by="name")
	if company and company not in companies:
		frappe.throw(frappe._("You cannot see company {0}.").format(company), frappe.PermissionError)
	scope = [company] if company else companies
	hiring = is_hr(user) or bool(roles & {MD, HIRING_MANAGER})

	people = frappe.get_all(
		"Employee",
		filters={"status": "Active", "company": ("in", scope or [""])},
		fields=[
			"name as id",
			"employee_name as name",
			"designation",
			"department",
			"company",
			"branch",
			"reports_to",
			"image",
			"relieving_date",
		],
		order_by="employee_name",
	)
	for person in people:
		if not hiring or not person.relieving_date or str(person.relieving_date) < today():
			person.relieving_date = None

	departments = frappe.get_all(
		"Department",
		filters={"company": ("in", scope or [""]), "disabled": 0},
		fields=["name", "department_name", "parent_department", "company", "department_head", "is_group"],
		order_by="department_name",
	)

	seats, plans = [], []
	if hiring:
		seats = frappe.get_list(
			"Job Requisition",
			filters={"status": ("in", SEAT_STATUSES), "company": ("in", scope or [""])},
			fields=[
				"name",
				"designation",
				"no_of_positions",
				"status",
				"reports_to",
				"department",
				"company",
				"request_type",
				"replaces",
				"replaces_name",
				"in_plan",
				"job_opening",
				"expected_by",
			],
			order_by="creation",
		)
		for seat in seats:
			asked = cint(seat.no_of_positions)
			seat.open = max(asked - joined(seat.name), 0) if seat.status == "Open & Approved" else asked
		plans = frappe.db.sql(
			"""select sp.name as plan, sp.company, sp.department, spd.designation,
				spd.number_of_positions as planned
			from `tabStaffing Plan Detail` spd join `tabStaffing Plan` sp on spd.parent = sp.name
			where sp.docstatus = 1 and sp.from_date <= %(today)s and sp.to_date >= %(today)s
			and sp.company in %(scope)s""",
			{"today": today(), "scope": tuple(scope or [""])},
			as_dict=True,
		)

	if is_hr(user):
		can_ask = "all"
	elif _scoped(user):
		# a Hiring Manager asks for their own team and the teams under it
		can_ask = sorted(team_of(own_employees(user)))
	else:
		can_ask = []

	return {
		"companies": companies,
		"company": company,
		"people": people,
		"departments": departments,
		"seats": seats,
		"plans": plans,
		"hiring": hiring,
		"can_ask": can_ask,
		"me": own_employees(user),
	}


@frappe.whitelist()
def get_children(parent=None, company=None, exclude_node=None):
	"""Kept for the mobile hierarchy chart and old links."""
	filters = [["status", "=", "Active"]]
	if company and company != "All Companies":
		filters.append(["company", "=", company])

	if parent and company and parent != company:
		filters.append(["reports_to", "=", parent])
	else:
		filters.append(["reports_to", "=", ""])

	if exclude_node:
		filters.append(["name", "!=", exclude_node])

	employees = frappe.get_all(
		"Employee",
		fields=[
			"employee_name as name",
			"name as id",
			"lft",
			"rgt",
			"reports_to",
			"image",
			"designation as title",
		],
		filters=filters,
		order_by="name",
	)

	for employee in employees:
		employee.connections = get_connections(employee.id, employee.lft, employee.rgt)
		employee.expandable = bool(employee.connections)

	return employees


def get_connections(employee: str, lft: int, rgt: int) -> int:
	Employee = frappe.qb.DocType("Employee")
	query = (
		frappe.qb.from_(Employee)
		.select(Count(Employee.name))
		.where((Employee.lft > lft) & (Employee.rgt < rgt) & (Employee.status == "Active"))
	).run()

	return query[0][0]
