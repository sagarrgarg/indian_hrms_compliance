# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Keep one Salary Component Account row per (component, company).

Creating a company re-seeded the standard components with
insert(ignore_if_duplicate=True); the parent insert was skipped but the per-company
child rows were written again, so every new company added one duplicate row per
existing company to every component. Keep the row that has accounts filled (else
the oldest) and delete the rest.
"""

import frappe


def execute():
	dupes = frappe.db.sql(
		"""select parent, company from `tabSalary Component Account`
		where parenttype = 'Salary Component' and company is not null
		group by parent, company having count(*) > 1""",
		as_dict=True,
	)
	for d in dupes:
		rows = frappe.get_all(
			"Salary Component Account",
			filters={"parent": d.parent, "parenttype": "Salary Component", "company": d.company},
			fields=["name", "account", "payable_account", "creation"],
			order_by="creation asc",
		)
		keep = next((r for r in rows if r.account or r.payable_account), rows[0])
		for r in rows:
			if r.name != keep.name:
				frappe.db.delete("Salary Component Account", {"name": r.name})

	for component in {d.parent for d in dupes}:
		rows = frappe.get_all(
			"Salary Component Account", filters={"parent": component, "parenttype": "Salary Component"},
			pluck="name", order_by="idx asc, creation asc",
		)
		for idx, name in enumerate(rows, start=1):
			frappe.db.set_value("Salary Component Account", name, "idx", idx, update_modified=False)
