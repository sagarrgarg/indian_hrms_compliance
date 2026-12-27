# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Every print format of the app prints. One that asks for a field the site no longer has fails
only when somebody presses Print: the payslip did, after a company's logo moved to another field."""

import frappe
from frappe.utils import getdate

from indian_hrms_compliance.tests.test_work import ANNA, WorkFixtures


class TestPrintFormats(WorkFixtures):
	def a_record(self, doctype):
		"""A filled record, written past its own checks: only the paper is looked at."""
		doc = frappe.new_doc(doctype)
		doc.name = f"ZZ Print {doctype}"
		self.fill(doc)
		for table in doc.meta.get_table_fields():
			self.fill(doc.append(table.fieldname, {}))
		doc.update(
			{
				field: value
				for field, value in {
					"employee": self.anna,
					"employee_name": "ZZ Anna",
					"company": self.company,
					"currency": "INR",
				}.items()
				if doc.meta.has_field(field)
			}
		)
		doc.db_insert()
		for row in doc.get_all_children():
			row.name = frappe.generate_hash(length=10)
			row.db_insert()
		return doc.name

	def fill(self, doc):
		for field in doc.meta.fields:
			if field.fieldtype in ("Currency", "Float", "Int"):
				doc.set(field.fieldname, 1)
			elif field.fieldtype == "Date":
				doc.set(field.fieldname, getdate("2026-11-30"))
		if doc.meta.has_field("salary_component"):
			doc.salary_component = "Basic"

	def test_every_format_prints(self):
		modules = frappe.get_all("Module Def", filters={"app_name": "indian_hrms_compliance"}, pluck="name")
		formats = frappe.get_all(
			"Print Format",
			filters={"module": ("in", modules), "disabled": 0, "standard": "Yes"},
			fields=["name", "doc_type"],
		)
		self.assertGreater(len(formats), 10)
		records = {}
		for row in formats:
			with self.subTest(row.name):
				if row.doc_type not in records:
					records[row.doc_type] = self.a_record(row.doc_type)
				paper = frappe.get_print(row.doc_type, records[row.doc_type], row.name)
				self.assertGreater(len(frappe.utils.strip_html(paper).strip()), 40)

	def test_the_payslip_has_the_logo_of_the_company(self):
		frappe.db.set_value("Company", self.company, "company_logo", "/files/zz-logo.png")
		frappe.clear_document_cache("Company", self.company)
		slip = self.a_record("Salary Slip")
		frappe.db.set_value("Salary Slip", slip, "docstatus", 1)
		frappe.set_user(ANNA)  # the button of the app: the employee's own payslip
		self.assertIn("/files/zz-logo.png", frappe.get_print("Salary Slip", slip, "Salary Slip Elegant"))
