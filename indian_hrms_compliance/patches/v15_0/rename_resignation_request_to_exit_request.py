import frappe

OLD, NEW = "Resignation Request", "Exit Request"


def execute():
	"""Resignation Request becomes Exit Request: it also covers termination,
	retirement, end of contract, absconding and death. Runs before model sync so
	the existing table and every link to it carry over."""
	if not frappe.db.exists("DocType", OLD) or frappe.db.exists("DocType", NEW):
		return

	frappe.rename_doc("DocType", OLD, NEW, force=True)
	# The rename follows Link fields; role permissions customised on the site
	# are keyed by plain text.
	frappe.db.set_value("Custom DocPerm", {"parent": OLD}, "parent", NEW, update_modified=False)

	# The approval workflow is replaced by the status field. Left active it would
	# keep emailing workflow actions for states the new document never enters.
	for workflow in frappe.get_all("Workflow", filters={"document_type": ("in", (OLD, NEW))}, pluck="name"):
		frappe.delete_doc("Workflow", workflow, force=True, ignore_permissions=True)
	frappe.db.delete("Workflow Action", {"reference_doctype": ("in", (OLD, NEW))})
	frappe.clear_cache()
