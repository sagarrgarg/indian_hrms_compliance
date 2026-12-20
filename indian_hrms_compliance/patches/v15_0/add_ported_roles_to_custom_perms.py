import frappe

# Roles the Frappe HR v16 port, or this app since, added to these doctypes' standard permissions.
PORTED_ROLES = {
	"Employee Advance": ["HR Manager", "HR User"],  # HR approves advances
	"Employee Document Type": ["HR Manager", "HR User", "Employee"],
	"Interview Type": ["Interviewer"],
	"Job Applicant": ["HR Manager", "System Manager"],
	"Job Applicant Source": ["HR Manager", "System Manager"],
	# the MD reads the offers whose pay above the band they approve (2026-12-20)
	"Job Offer": ["HR Manager", "System Manager", "Hiring Approver"],
	"Job Offer Term Template": ["HR User"],
	"Job Opening": ["HR Manager", "System Manager"],
	"Job Opening Template": ["HR Manager", "HR User"],
	"Job Requisition": ["HR Manager", "HR User"],
	"KRA": ["HR Manager", "HR User"],
	"Leave Control Panel": ["HR Manager"],
	"Offer Term": ["HR Manager", "System Manager"],
	"Payroll Settings": ["HR Manager"],  # HR sets the sandwich and arrear rules
	# HR roles Frappe HR v16 has and this fork's older base lacked (2026-12-16)
	"Additional Salary": ["HR Manager"],
	"Bulk Salary Structure Assignment": ["HR Manager"],
	"Employee Onboarding": ["HR User"],
	"Employee Onboarding Template": ["HR Manager", "HR User"],
	"Employee Separation": ["HR Manager", "HR User"],
	"Employee Separation Template": ["HR Manager", "HR User"],
	"Employee Skill Map": ["HR Manager", "HR User"],
	"Exit Interview": ["HR Manager", "HR User"],
	"Expense Claim Type": ["HR User"],
	"Leave Block List": ["HR Manager"],
	"Salary Component": ["HR Manager"],
	"Skill": ["HR User"],
	"Training Event": ["HR User"],
	"Training Feedback": ["HR User"],
	"Training Program": ["HR User"],
	"Training Result": ["HR User"],
	"Travel Request": ["HR Manager", "HR User"],
	"Purpose of Travel": ["HR Manager", "HR User"],
}


def execute():
	"""Once a doctype has Custom DocPerms, Frappe ignores its standard ones. Many sites have
	them without anyone choosing to: the Employee Self Service user type adds its role through
	Custom DocPerms, and Frappe first copies the standard rules of the day across. On such a site
	the roles the v16 port added never applied. For example, Employee Document Type (renamed from
	Identification Document Type, where only System Manager had access) stayed closed to HR and
	employees.

	Adds just the ported roles' standard rules to Custom DocPerms that lack them. A site's own
	choices are kept: no site can have removed a role the doctype did not have."""
	for doctype, roles in PORTED_ROLES.items():
		if not frappe.db.exists("DocType", doctype):
			continue
		custom = frappe.get_all("Custom DocPerm", filters={"parent": doctype}, fields=["role", "permlevel", "if_owner"])
		if not custom:
			continue  # the standard permissions apply as they are
		have = {(p.role, p.permlevel, p.if_owner) for p in custom}

		for perm in frappe.get_all("DocPerm", filters={"parent": doctype, "role": ["in", roles]}, fields="*"):
			if (perm.role, perm.permlevel, perm.if_owner) in have:
				continue
			perm.pop("name", None)
			custom_perm = frappe.new_doc("Custom DocPerm")
			custom_perm.update(perm)
			custom_perm.insert(ignore_permissions=True)

		frappe.clear_cache(doctype=doctype)
