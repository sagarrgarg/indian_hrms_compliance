# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""A mail address does not leave an HR document through a file, the history of a form, a search or
a message (hr/addresses.py). The User ID of an employee stays, and a System Manager gets all."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.desk import query_report, reportview
from frappe.desk.form import load
from frappe.utils.response import Response

from indian_hrms_compliance.hr import addresses
from indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request import (
	shown,
)
from indian_hrms_compliance.tests.test_app_rules import AppFixtures
from indian_hrms_compliance.tests.test_approvers import SYSTEM
from indian_hrms_compliance.tests.test_hiring_flow import HR_HEAD
from indian_hrms_compliance.tests.test_work import ANNA, BINA

OUTSIDE = "zz.home@outside.example.com"
CSV = {"delimiter": ",", "quoting": 1}


class TestAddresses(AppFixtures):
	def setUp(self):
		super().setUp()
		addresses.install()
		frappe.db.set_value("Employee", self.anna, "personal_email", OUTSIDE)
		self.name = frappe.db.get_value("User", ANNA, "full_name")

	def file(self, doctype="Employee", fields=("name", "user_id", "personal_email"), **filters):
		"""What the export of a list writes, in the request and in the job alike."""
		params = frappe._dict(
			doctype=doctype,
			fields=[f"`tab{doctype}`.`{field}`" for field in fields],
			filters=filters,
			file_format_type="CSV",
			as_list=True,
		)
		return reportview._export_query(params, dict(CSV), populate_response=False)[2].decode()

	def test_a_file_of_employees_shows_the_user_id_and_no_other_address(self):
		frappe.set_user(HR_HEAD)
		text = self.file(name=self.anna)
		self.assertIn(ANNA, text)
		self.assertNotIn(OUTSIDE, text)
		self.assertIn(addresses.COVERED, text)

	def test_a_login_in_a_file_is_a_name(self):
		doc = self.raw("Leave Application", employee=self.anna, company=self.company, leave_approver=BINA)
		frappe.set_user(HR_HEAD)
		text = self.file("Leave Application", ("name", "leave_approver"), name=doc.name)
		self.assertNotIn("@", text)
		self.assertIn(frappe.db.get_value("User", BINA, "full_name"), text)

	def test_an_excel_file_is_covered_as_well(self):
		from io import BytesIO

		from openpyxl import load_workbook

		frappe.set_user(HR_HEAD)
		params = frappe._dict(
			doctype="Employee",
			fields=["`tabEmployee`.`name`", "`tabEmployee`.`personal_email`"],
			filters={"name": self.anna},
			file_format_type="Excel",
			as_list=True,
		)
		content = reportview._export_query(params, {}, populate_response=False)[2]
		cells = [str(cell) for row in load_workbook(BytesIO(content)).active.values for cell in row]
		self.assertIn(self.anna, cells)
		self.assertFalse([cell for cell in cells if "@" in cell])

	def test_a_system_manager_gets_the_file_as_it_is(self):
		frappe.set_user(SYSTEM)
		frappe.get_doc("User", SYSTEM).add_roles("HR Manager")
		self.assertIn(OUTSIDE, self.file(name=self.anna))

	def test_the_files_of_other_apps_are_not_touched(self):
		todo = frappe.get_doc({"doctype": "ToDo", "description": "ZZ call", "allocated_to": HR_HEAD}).insert(
			ignore_permissions=True
		)
		frappe.set_user(HR_HEAD)
		with patch("frappe.permissions.can_export", return_value=True):
			self.assertIn(HR_HEAD, self.file("ToDo", ("name", "allocated_to"), name=todo.name))
		self.assertFalse(frappe.flags.addresses_covered)

	def test_a_file_of_a_report(self):
		answer = {
			"columns": [
				{"fieldname": "employee", "label": "Employee", "fieldtype": "Data"},
				{"fieldname": "user_id", "label": "User ID", "fieldtype": "Data"},
				{"fieldname": "by", "label": "Approved By", "fieldtype": "Data"},
			],
			"result": [{"employee": self.anna, "user_id": ANNA, "by": f"{BINA}, {OUTSIDE}"}],
		}
		report = frappe.db.get_value("Report", {"ref_doctype": "Employee", "module": "HR"})
		frappe.set_user(HR_HEAD)
		with patch.object(query_report, "run", return_value=answer):
			text = query_report._export_query(
				frappe._dict(report_name=report, file_format_type="CSV", filters={}),
				dict(CSV),
				populate_response=False,
			)[2].decode()
		self.assertIn(ANNA, text)
		self.assertNotIn(BINA, text)
		self.assertNotIn(OUTSIDE, text)
		self.assertIn(frappe.db.get_value("User", BINA, "full_name"), text)

	def test_a_file_that_failed_leaves_the_next_one_alone(self):
		frappe.set_user(HR_HEAD)
		with patch.object(reportview, "DatabaseQuery", side_effect=ValueError):
			self.assertRaises(ValueError, self.file)
		self.assertFalse(frappe.flags.addresses_covered)

	def template(self, records="all"):
		asked = {
			"Leave Application": ["name", "employee", "leave_approver"],
			"Employee": ["name", "user_id", "personal_email"],
		}
		out = {}
		for doctype, fields in asked.items():
			with patch("frappe.core.doctype.data_import.data_import.download_template") as frappes:
				addresses.download_template(
					doctype, export_fields=json.dumps({doctype: fields}), export_records=records
				)
			out[doctype] = frappes.call_args.kwargs["export_fields"][doctype]
		return out

	def test_a_file_to_read_in_again_has_no_column_of_addresses(self):
		frappe.set_user(HR_HEAD)
		self.assertEqual(
			self.template(), {"Leave Application": ["name", "employee"], "Employee": ["name", "user_id"]}
		)
		# an empty one is there to be filled in
		self.assertIn("leave_approver", self.template("blank_template")["Leave Application"])
		frappe.set_user(SYSTEM)
		self.assertIn("personal_email", self.template()["Employee"])

	def test_the_history_of_a_form(self):
		frappe.get_doc(
			{
				"doctype": "Version",
				"ref_doctype": "Employee",
				"docname": self.anna,
				"data": json.dumps(
					{
						"changed": [
							["personal_email", "old@outside.example.com", OUTSIDE],
							["leave_approver", None, BINA],
							["user_id", "", ANNA],
						],
						"row_changed": [["education", 0, "x", [["school_univ", BINA, "ZZ School"]]]],
						"added": [["education", {"school_univ": OUTSIDE}]],
						"removed": [],
					}
				),
			}
		).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Automated Message",
				"subject": "ZZ told",
				"content": "ZZ",
				"recipients": f"{OUTSIDE}, {BINA}",
				"reference_doctype": "Employee",
				"reference_name": self.anna,
			}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_HEAD)
		load.get_docinfo(doctype="Employee", name=self.anna)
		docinfo = frappe.response.pop("docinfo")
		bina = frappe.db.get_value("User", BINA, "full_name")
		data = next(json.loads(row.data) for row in docinfo.versions if "school_univ" in row.data)
		self.assertEqual(
			data["changed"],
			[
				["personal_email", addresses.COVERED, addresses.COVERED],
				["leave_approver", None, bina],
				["user_id", "", ANNA],
			],
		)
		self.assertEqual(data["row_changed"][0][3], [["school_univ", bina, "ZZ School"]])
		self.assertEqual(data["added"][0][1], {"school_univ": addresses.COVERED})
		told = next(row for row in docinfo.automated_messages if row["subject"] == "ZZ told")
		self.assertEqual(told["recipients"], f"{addresses.COVERED}, {bina}")

	def test_a_search_finds_by_an_address_and_does_not_show_it(self):
		found = [
			frappe._dict(doctype="Employee", name=self.anna, content=f"Personal Email : {OUTSIDE}"),
			frappe._dict(doctype="Contact", name="x", content=f"Email : {OUTSIDE}"),
		]
		with patch("frappe.utils.global_search.search", return_value=found):
			rows = addresses.search("zz.home")
		self.assertEqual(rows[0].content, f"Personal Email : {addresses.COVERED}")
		self.assertIn(OUTSIDE, rows[1].content)

	def test_what_a_change_request_asks_for(self):
		meta = frappe.get_meta("Employee")
		approver = frappe._dict(
			fieldname="leave_approver", fieldtype="Link", options="User", parent="Employee"
		)
		bina = frappe.db.get_value("User", BINA, "full_name")
		self.assertEqual(shown(approver, BINA), bina)
		self.assertEqual(shown(meta.get_field("user_id"), ANNA), ANNA)

		doc = frappe.new_doc("Employee Profile Change Request")
		doc.append("changes", {"fieldname": "personal_email", "old_value": OUTSIDE, "new_value": BINA})
		doc.append("changes", {"fieldname": "user_id", "new_value": ANNA})
		doc.append("changes", {"fieldname": "education", "new_value": f"1. School: {OUTSIDE}"})
		doc.append("changes", {"fieldname": "cell_number", "new_value": "12345"})
		doc.before_print()
		self.assertEqual(
			[(row.old_value, row.new_value) for row in doc.changes],
			[
				(addresses.COVERED, addresses.COVERED),
				("", ANNA),
				("", f"1. School: {addresses.COVERED}"),
				("", "12345"),
			],
		)

	def answer(self, status=403, **data):
		response = Response(json.dumps(data), status=status, mimetype="application/json")
		addresses.name_people(response, SimpleNamespace())
		return json.loads(response.get_data())

	def test_a_refusal_names_the_person(self):
		frappe.set_user(HR_HEAD)
		message = json.dumps({"message": f"User <strong>{ANNA}</strong> has no access"})
		out = self.answer(_server_messages=json.dumps([message]), exception=f"PermissionError: {ANNA}")
		self.assertEqual(
			json.loads(json.loads(out["_server_messages"])[0])["message"],
			f"User <strong>{self.name}</strong> has no access",
		)
		self.assertEqual(out["exception"], f"PermissionError: {self.name}")
		# what was typed and is nobody's login is said as it was typed
		self.assertEqual(
			self.answer(417, exception=f"{ANNA}: {OUTSIDE} is not valid")["exception"],
			f"{self.name}: {OUTSIDE} is not valid",
		)
		# the data of an answer is data
		self.assertEqual(self.answer(200, message=[ANNA], _server_messages="[]")["message"], [ANNA])

	def test_a_name_cannot_break_the_answer_or_the_page(self):
		frappe.db.set_value("User", ANNA, "full_name", 'Anna "\\ <b>x</b>')
		frappe.set_user(HR_HEAD)
		message = json.dumps({"message": f"User {ANNA}"})
		out = self.answer(_server_messages=json.dumps([message]))
		said = json.loads(json.loads(out["_server_messages"])[0])["message"]
		self.assertNotIn("<b>", said)
		self.assertNotIn("@", said)

	def test_a_visitor_does_not_learn_whose_an_address_is(self):
		frappe.set_user("Guest")
		self.assertIn(ANNA, self.answer(401, exception=f"{ANNA} cannot sign in")["exception"])

	def test_a_system_manager_reads_the_login(self):
		frappe.set_user(SYSTEM)
		self.assertIn(ANNA, self.answer(417, exception=f"{ANNA} is disabled")["exception"])

	def test_every_request_and_job_has_them(self):
		for hook in ("before_request", "before_job"):
			self.assertIn("indian_hrms_compliance.hr.addresses.install", frappe.get_hooks(hook))
		self.assertIn("indian_hrms_compliance.hr.addresses.name_people", frappe.get_hooks("after_request"))
		before = reportview._export_query, load.get_docinfo
		addresses.install()
		self.assertEqual((reportview._export_query, load.get_docinfo), before)  # once a process
		self.assertIn(load.get_docinfo, frappe.whitelisted)

	def test_contact_fields_are_known_as_addresses(self):
		"""The desk covers a field by its kind, so each of them has to be of that kind."""
		for doctype in frappe.get_all("DocType", {"module": ("in", ("HR", "Payroll"))}, pluck="name"):
			for df in frappe.get_meta(doctype).fields:
				if df.fieldtype == "Data" and (
					"email" in df.fieldname or "e-mail" in (df.label or "").lower()
				):
					with self.subTest(doctype=doctype, field=df.fieldname):
						self.assertEqual(df.options, "Email")
		for fieldname in ("company_email", "personal_email", "prefered_email"):
			self.assertTrue(frappe.get_meta("Employee").get_field(fieldname).print_hide)
