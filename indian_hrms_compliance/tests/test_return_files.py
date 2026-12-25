# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The files HR takes to the EPFO and ESIC portals."""

import csv
import datetime
import io
import unittest
from unittest.mock import patch

import frappe

from indian_hrms_compliance.overrides import esi_generator as esi
from indian_hrms_compliance.overrides import pf_ecr_generator as pf

MEMBER = {
	"uan": "100200300400",
	"employee_name": "Asha, Devi",
	"gross_wages": 20000.4,
	"epf_wages": 15000,
	"eps_wages": 15000,
	"edli_wages": 15000,
	"epf_contribution": 1800,
	"eps_contribution": 1250,
	"epf_eps_diff": 550,
	"ncp_days": 2,
	"refund_of_advances": 0,
}
FIELDS = ["20000", "15000", "15000", "15000", "1800", "1250", "550", "2", "0"]


class TestTheProvidentFundFiles(unittest.TestCase):
	def test_the_file_for_the_portal(self):
		self.assertEqual(
			pf._build_ecr_txt([MEMBER, MEMBER]),
			("#~#".join(["100200300400", "Asha, Devi", *FIELDS]) + "\n") * 2,
		)

	def test_the_csv_holds_the_same_rows_under_a_heading(self):
		heading, row = csv.reader(io.StringIO(pf._build_ecr_csv([MEMBER])))
		self.assertEqual((len(heading), heading[0], heading[-1]), (11, "UAN", "REFUND OF ADVANCES"))
		self.assertEqual(row, ["100200300400", "Asha, Devi", *FIELDS])

	def test_the_csv_is_for_whoever_may_read_the_filing(self):
		filing = frappe._dict(name="ZZ-PF-1", rows=[frappe._dict(MEMBER)])
		filing.check_permission = lambda permission: None
		frappe.local.response = frappe._dict()
		with patch.object(frappe, "get_doc", return_value=filing):
			pf.download_pf_ecr_csv("ZZ-PF-1")
			self.assertEqual((frappe.response.filename, frappe.response.type), ("ZZ-PF-1.csv", "download"))
			self.assertIn("100200300400", frappe.response.filecontent)

			def refuse(permission):
				raise frappe.PermissionError

			filing.check_permission = refuse
			self.assertRaises(frappe.PermissionError, pf.download_pf_ecr_csv, "ZZ-PF-1")


class TestTheInsuranceFile(unittest.TestCase):
	def sheet(self, **row):
		import xlrd

		base = {
			"ip_number": "0234567890",
			"employee_name": "A. B 2",
			"no_of_days": 26,
			"total_wages": 12000.4,
		}
		content = esi._build_esi_xls([base | row])
		self.assertEqual(content[:8].hex(), "d0cf11e0a1b11ae1")  # Excel 97-2003, not .xlsx
		self.book = xlrd.open_workbook(file_contents=content, formatting_info=True)
		return self.book.sheet_by_index(0)

	def test_it_is_esics_template(self):
		sheet = self.sheet()
		self.assertEqual((sheet.name, sheet.nrows, sheet.ncols), ("Sheet1", 2, 6))
		self.assertEqual(sheet.row_values(0)[:4], list(esi.ESIC_TEMPLATE_HEADINGS[:4]))
		self.assertTrue(sheet.cell_value(0, 5).startswith(" Last Working Day"))

	def test_every_cell_is_text(self):
		sheet = self.sheet(last_working_day=datetime.date(2026, 11, 9))
		for column in range(6):
			cell = sheet.cell(1, column)
			self.assertEqual(cell.ctype, 1, column)
			style = self.book.xf_list[cell.xf_index]
			self.assertEqual(self.book.format_map[style.format_key].format_str, "@")

	def test_a_row(self):
		self.assertEqual(self.sheet().row_values(1), ["0234567890", "A B", "26", "12000", "0", ""])

	def test_who_left_goes_in_with_the_code_and_the_day(self):
		row = self.sheet(
			no_of_days=0,
			total_wages=0,
			reason_code_for_zero=esi.RETRENCHED,
			last_working_day=datetime.date(2026, 11, 9),
		).row_values(1)
		self.assertEqual(row[2:], ["0", "0", "10", "09/11/2026"])
