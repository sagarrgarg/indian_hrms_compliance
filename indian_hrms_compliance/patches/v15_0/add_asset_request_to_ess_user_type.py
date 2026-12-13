import frappe

from indian_hrms_compliance.setup import append_docperms_to_user_type, get_user_types_data


def execute():
	"""Let Employee Self Service users raise Asset Requests and read Employee Document Types.
	Adds only the doctypes the user type lacks, so a site's own changes stay."""
	if not frappe.db.exists("User Type", "Employee Self Service"):
		return
	docperms = get_user_types_data()["Employee Self Service"]["doctypes"]
	doc = frappe.get_doc("User Type", "Employee Self Service")
	append_docperms_to_user_type(
		{dt: docperms[dt] for dt in ("Asset Request", "Employee Document Type")}, doc
	)
	doc.flags.ignore_links = True
	doc.save(ignore_permissions=True)
