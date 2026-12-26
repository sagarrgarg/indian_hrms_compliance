# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Jobs follow the KRA (hr/work.py). What was set up before goes on as it was:

- a job keeps its rule: Who Does It becomes By Rule;
- the proof types Form and Approval Only asked for nothing a tick does not, so they become a
  tick, the second with the manager's check;
- the tasks given out so far keep the target of their job;
- a designation gets the KRAs of its Appraisal Template, and those it was named the owner of;
- whoever stands in for the HR Head (HR Settings > Approvals) can open a KRA Assignment, and
  the HR Head can open a Designation, where its KRAs are listed.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from indian_hrms_compliance.hr import approvers
from indian_hrms_compliance.setup import add_default_hr_permissions, get_custom_fields

UNUSED = "Department Default KRA"


def execute():
	fields = get_custom_fields()
	create_custom_fields(
		{
			"Goal": [f for f in fields["Goal"] if f["fieldname"] == "target_value"],
			"Designation": [f for f in fields["Designation"] if f["fieldname"] in ("kras_section", "kras")],
		},
		ignore_validate=True,
	)
	carry_over_jobs()
	list_work_of_designations()
	for role in approvers.roles(approvers.HIRING_FINAL):
		if frappe.db.exists("Role", role):
			approvers.give_read("KRA Assignment", role)
	custom = {"parent": "Designation", "permlevel": 0}
	if frappe.db.exists("Custom DocPerm", custom) and not frappe.db.exists(
		"Custom DocPerm", {**custom, "role": "HR Manager"}
	):
		add_default_hr_permissions()
	remove_unused()


def carry_over_jobs():
	frappe.db.sql("UPDATE `tabHRMS Task` SET done_by = 'By Rule' WHERE IFNULL(done_by, '') = ''")
	frappe.db.sql(
		"UPDATE `tabHRMS Task` SET requires_approval = 1, approver_resolution = IFNULL(NULLIF(approver_resolution, ''), 'Reports To'), risk_tier = 'Critical' WHERE completion_type = 'Approval Only'"
	)
	for doctype in ("HRMS Task", "Goal"):
		frappe.db.sql(
			f"UPDATE `tab{doctype}` SET completion_type = 'Checkbox' WHERE completion_type IN ('Form', 'Approval Only')"
		)
	frappe.db.sql(
		"""UPDATE `tabGoal` g JOIN `tabHRMS Task` t ON t.name = g.task_template
		SET g.target_value = t.target_value
		WHERE g.goal_type = 'Task Instance' AND g.target_value = 0"""
	)


def list_work_of_designations():
	if frappe.db.count("Designation KRA"):
		return
	work = {}
	for row in frappe.db.sql(
		"""SELECT d.name AS designation, g.key_result_area AS kra, g.per_weightage AS weight
		FROM `tabDesignation` d
		JOIN `tabAppraisal Template Goal` g
			ON g.parent = d.appraisal_template AND g.parenttype = 'Appraisal Template'
		JOIN `tabKRA` k ON k.name = g.key_result_area
		ORDER BY d.name, g.idx""",
		as_dict=True,
	):
		work.setdefault(row.designation, {}).setdefault(row.kra, row.weight)
	if frappe.db.has_column("KRA", "owner_designation"):
		for row in frappe.db.sql(
			"""SELECT k.name AS kra, d.name AS designation FROM `tabKRA` k
			JOIN `tabDesignation` d ON d.name = k.owner_designation
			WHERE k.status = 'Active' ORDER BY k.name""",
			as_dict=True,
		):
			work.setdefault(row.designation, {}).setdefault(row.kra, 0)
	for designation, kras in work.items():
		for idx, (kra, weight) in enumerate(kras.items(), start=1):
			frappe.get_doc(
				{
					"doctype": "Designation KRA",
					"parenttype": "Designation",
					"parentfield": "kras",
					"parent": designation,
					"idx": idx,
					"kra": kra,
					"weight": weight,
				}
			).db_insert()


def remove_unused():
	"""Default KRAs of a Department: nothing ever read them."""
	frappe.delete_doc("Custom Field", "Department-default_kras", ignore_missing=True, force=True)
	if frappe.db.table_exists(UNUSED) and frappe.db.count(UNUSED):
		return  # keep what somebody typed in
	frappe.delete_doc("DocType", UNUSED, ignore_missing=True, force=True)
