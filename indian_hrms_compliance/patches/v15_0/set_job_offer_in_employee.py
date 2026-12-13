import frappe
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	"""Employee.job_offer links a hire to the offer it came from (Frappe HR v16). The
	field is also kept by setup.sync_custom_fields; it is created here because the
	backfill below runs before after_migrate."""
	create_custom_fields(
		{
			"Employee": [
				{
					"fieldname": "job_offer",
					"fieldtype": "Link",
					"label": _("Job Offer"),
					"options": "Job Offer",
					"insert_after": "job_applicant",
					"depends_on": "eval:doc.job_offer",
					"read_only": 1,
				},
			]
		},
		ignore_validate=True,
	)

	if not frappe.db.has_column("Employee", "job_applicant"):
		return

	for employee in frappe.get_all(
		"Employee",
		filters={"job_applicant": ["is", "set"], "job_offer": ["is", "not set"]},
		fields=["name", "job_applicant"],
	):
		job_offer = frappe.db.get_value(
			"Job Offer",
			{"job_applicant": employee.job_applicant, "docstatus": ["!=", 2]},
			"name",
			order_by="creation desc",
		)
		if job_offer:
			frappe.db.set_value("Employee", employee.name, "job_offer", job_offer, update_modified=False)
