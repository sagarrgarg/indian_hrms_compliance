import frappe

# Rights HR Manager gained on 2026-12-16. Until then no role could submit a Gratuity or an
# Exit Interview, only System Manager an Employee Separation, and HR Manager could not
# cancel an Additional Salary.
GAINED = {
	"Gratuity": ("submit", "cancel", "amend"),
	"Exit Interview": ("submit", "cancel", "amend"),
	"Employee Separation": ("submit", "cancel", "amend"),
	"Additional Salary": ("cancel", "amend"),
}


def execute():
	"""A doctype with Custom DocPerms ignores its standard ones, so on a site that has them
	the rights HR Manager gained would never apply. They are added to HR Manager's own
	custom rule where that rule already lets the role change the document. No site can
	have taken away a right the role never had."""
	for doctype, rights in GAINED.items():
		rules = frappe.get_all(
			"Custom DocPerm",
			filters={"parent": doctype, "role": "HR Manager", "permlevel": 0, "if_owner": 0, "write": 1},
			pluck="name",
		)
		for name in rules:
			frappe.db.set_value("Custom DocPerm", name, dict.fromkeys(rights, 1))
		if rules:
			frappe.clear_cache(doctype=doctype)
