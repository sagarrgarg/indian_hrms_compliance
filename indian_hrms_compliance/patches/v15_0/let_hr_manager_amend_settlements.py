import frappe


def execute():
	"""HR Manager gained the right to amend a Full and Final Statement on 2026-12-25. A site
	with Custom DocPerms on it ignores the standard rights, so the right is added to HR
	Manager's own rule where that rule already lets the role cancel one."""
	doctype = "Full and Final Statement"
	rules = frappe.get_all(
		"Custom DocPerm",
		filters={"parent": doctype, "role": "HR Manager", "permlevel": 0, "if_owner": 0, "cancel": 1},
		pluck="name",
	)
	for name in rules:
		frappe.db.set_value("Custom DocPerm", name, "amend", 1)
	if rules:
		frappe.clear_cache(doctype=doctype)
