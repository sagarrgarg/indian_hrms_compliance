# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Org graph for the 3D org chart.

Returns the reporting hierarchy (reports_to) with each node's level (depth),
sibling breadth index, and the KRA / Task (SOP) items that hang off it on the
Z axis. HR-only; company-scoped to the caller's company by default.
"""

from collections import Counter

import frappe

from indian_hrms_compliance.hr.employee_access import only_readable

COCKPIT_ROLES = ("HR Manager", "HR User", "System Manager")


@frappe.whitelist()
def get_org_graph(company: str | None = None) -> dict:
	frappe.only_for(COCKPIT_ROLES)

	if not company:
		user = frappe.session.user
		if user != "Administrator":
			company = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "company")

	from indian_hrms_compliance.api import _hr_company_scope

	mine = _hr_company_scope(frappe.session.user)
	if mine is not None and company not in mine:
		company = mine[0]

	emp_filters = {"status": "Active"}
	if company:
		emp_filters["company"] = company

	employees = frappe.get_all(
		"Employee",
		filters=only_readable(emp_filters),
		fields=["name", "employee_name", "designation", "department", "reports_to", "image"],
	)
	emp_set = {e.name for e in employees}

	# Open/overdue task counts per employee (Z-axis health).
	today = frappe.utils.nowdate()
	open_tasks, overdue_tasks = Counter(), Counter()
	for goal in frappe.get_all(
		"Goal",
		filters={
			"goal_type": "Task Instance",
			"employee": ("in", list(emp_set)),
			"status": ("in", ("Pending", "In Progress")),
		},
		fields=["employee", "due_date"],
	):
		open_tasks[goal.employee] += 1
		if goal.due_date and str(goal.due_date) < today:
			overdue_tasks[goal.employee] += 1

	# KRAs and jobs of each employee: by their KRA Assignment, designation or all-active.
	tasks = frappe.get_all(
		"HRMS Task",
		filters={"status": "Active"} | ({"company": company} if company else {}),
		fields=[
			"name", "task_name", "kra", "completion_type", "risk_tier", "done_by",
			"assigned_to_designation", "applicable_to_all_active",
		],
	)

	from indian_hrms_compliance.hr import work

	held = {e: {row.kra for row in rows} for e, rows in work.held_by(list(emp_set)).items()}

	def tasks_for(emp):
		out = []
		for t in tasks:
			if (
				t.kra in held.get(emp.name, ())
				if t.done_by == "KRA Holders"
				else t.applicable_to_all_active
				or (t.assigned_to_designation and t.assigned_to_designation == emp.designation)
			):
				out.append(
					{
						"name": t.name,
						"label": t.task_name,
						"kra": t.kra,
						"kind": "KPI Metric" if t.completion_type == "Numeric Entry" else "Individual Task",
						# Risk tier drives the Z-axis colour — Critical work should be
						# visible at a glance across the whole org.
						"risk_tier": t.risk_tier or "Routine",
					}
				)
		return out

	# Compute level (depth) by walking reports_to within the set.
	parent_of = {e.name: (e.reports_to if e.reports_to in emp_set else None) for e in employees}

	def depth(name, _seen=None):
		_seen = _seen or set()
		p = parent_of.get(name)
		if not p or p in _seen:
			return 0
		_seen.add(name)
		return 1 + depth(p, _seen)

	nodes = []
	for e in employees:
		z_items = tasks_for(e)
		nodes.append(
			{
				"id": e.name,
				"label": e.employee_name or e.name,
				"designation": e.designation,
				"department": e.department,
				"parent": parent_of.get(e.name),
				"level": depth(e.name),
				"image": e.image,
				"open_tasks": open_tasks.get(e.name, 0),
				"overdue_tasks": overdue_tasks.get(e.name, 0),
				"kras": sorted({t["kra"] for t in z_items if t["kra"]} | held.get(e.name, set())),
				"sops": z_items,  # Task / KPI items on the Z axis (key kept for API compat)
			}
		)

	# Sibling breadth index per (parent, level) for X positioning.
	by_parent = {}
	for n in sorted(nodes, key=lambda x: x["label"]):
		by_parent.setdefault(n["parent"], []).append(n)
	for _parent, sibs in by_parent.items():
		for i, n in enumerate(sibs):
			n["sibling_index"] = i
			n["sibling_count"] = len(sibs)

	return {"company": company, "nodes": nodes, "count": len(nodes)}
