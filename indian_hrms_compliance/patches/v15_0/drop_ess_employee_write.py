import frappe


def execute():
	"""Employee Self Service users could write their own Employee record, so through the REST
	API an employee could change their reports_to, leave approver, holiday list or status, or
	mark their own documents verified. The app never writes the Employee as the employee: the
	profile changes go through a Profile Update Request that HR applies, and documents through
	api/documents.py. Read only from here on."""
	if not frappe.db.exists("User Type", "Employee Self Service"):
		return
	doc = frappe.get_doc("User Type", "Employee Self Service")
	rows = [row for row in doc.user_doctypes if row.document_type == "Employee" and row.write]
	if not rows:
		return
	for row in rows:
		row.write = 0
	doc.flags.ignore_links = True
	doc.save(ignore_permissions=True)
