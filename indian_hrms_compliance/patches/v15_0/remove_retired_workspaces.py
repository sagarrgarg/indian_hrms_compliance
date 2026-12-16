import frappe

RETIRED = (
	"Employee Lifecycle",
	"Expense Claims",
	"HR & Payroll",
	"HRMS Overview",
	"Leaves",
	"Performance",
	"Recruitment",
	"Shift & Attendance",
	"Salary Payout",
	"Tax & Benefits",
)


def execute():
	"""Remove the ten workspaces the HR and Payroll sidebars replaced.

	Frappe deletes a workspace whose file is gone only when the record is marked standard, and
	records imported before that flag existed are not. So they go by name here: the public
	ones of this app's two modules only, never somebody's private page of the same title.
	"""
	for name in RETIRED:
		if frappe.db.exists("Workspace", {"name": name, "module": ("in", ("HR", "Payroll")), "public": 1}):
			frappe.delete_doc("Workspace", name, force=True, ignore_permissions=True, ignore_missing=True)
