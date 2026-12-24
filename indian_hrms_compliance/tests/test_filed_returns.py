"""The statutory returns as records (overrides/filed_returns.py): the status and the payroll
figures move only by the return's own actions, a filed return stays as filed, and the HR
Manager can reopen one with a reason."""

import json
import pathlib

import frappe
from frappe.utils import today

from indian_hrms_compliance.overrides import filed_returns
from indian_hrms_compliance.overrides.lwf_return_generator import mark_lwf_return_filed
from indian_hrms_compliance.overrides.pf_ecr_generator import mark_pf_ecr_filed
from indian_hrms_compliance.tests.test_hiring_flow import HR_EXEC, HR_HEAD, HiringFixtures

PF = "PF ECR Filing"
MONTH = "2031-05-01"


class TestFiledReturns(HiringFixtures):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("returns")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="returns")

	# ------------------------------------------------------------------ builders
	def draft(self, doctype=PF, **fields):
		values = {"wage_month": MONTH, "establishment_code": "ZZ/1"} if doctype == PF else {}
		return frappe.get_doc({"doctype": doctype, "company": self.company, **values, **fields}).insert()

	def generated(self, **fields):
		"""As generate_pf_ecr leaves it, without needing payroll behind it."""
		doc = self.draft(**fields)
		doc.append(
			"rows",
			{"employee": self.sub, "employee_name": "ZZ Sub", "uan": "100000000001", "epf_wages": 15000},
		)
		doc.update({"filing_status": "Generated", "total_remittance": 3750, "challan_amount": 3750})
		filed_returns.save_step(doc)
		return doc

	def filed(self, challan=None, **fields):
		doc = self.generated(**fields)
		mark_pf_ecr_filed(doc.name, challan)
		return doc.reload()

	def refused(self, call, *args, says="", error=frappe.ValidationError, **kwargs):
		with self.assertRaises(error) as caught:
			call(*args, **kwargs)
		self.assertIn(says, str(caught.exception))

	def change(self, doc, field, value):
		fresh = frappe.get_doc(doc.doctype, doc.name)
		fresh.set(field, value)
		fresh.save()

	@staticmethod
	def state():
		values = {"state_code": "ZZ", "state_name": "ZZ State"}
		return frappe.get_doc({"doctype": "Indian State", **values}).insert().name

	def calendar_row(self, **fields):
		return frappe.get_doc(
			{
				"doctype": "Compliance Filing",
				"company": self.company,
				"return_type": "PF ECR",
				"period_label": "May 2031",
				"period_start": MONTH,
				"period_end": "2031-05-31",
				"due_date": "2031-06-15",
				"filing_status": "Pending",
				**fields,
			}
		).insert()

	# ------------------------------------------------------------------ the form
	def test_a_new_ecr_filing_can_be_saved_from_its_form(self):
		script = pathlib.Path(frappe.get_app_path("indian_hrms_compliance", "public/js/pf_ecr_filing.js"))
		self.assertNotIn("disable_save", script.read_text())
		frappe.set_user(HR_HEAD)
		self.assertEqual(self.draft().filing_status, "Draft")

	# ------------------------------------------------------------------ before filing
	def test_a_return_starts_as_a_draft(self):
		doc = self.draft(filing_status="Filed", filed_on="2031-06-01")
		self.assertEqual((doc.filing_status, doc.filed_on), ("Draft", None))

	def test_any_day_of_the_month_is_that_month(self):
		first = self.draft(wage_month="2031-05-20")
		self.assertEqual(str(first.wage_month), MONTH)
		self.refused(self.draft, wage_month="2031-05-03", says="already exists")

	def test_company_and_month_are_fixed_once_saved(self):
		doc = self.draft()
		self.refused(self.change, doc, "wage_month", "2031-06-01", error=frappe.CannotChangeConstantError)

	def test_status_and_figures_are_not_changed_by_hand(self):
		doc = self.generated()
		for field, value in (
			("filing_status", "Filed"),
			("filed_on", today()),
			("total_remittance", 1),
			("supplementary", 1),
			("rows", []),
		):
			with self.subTest(field):
				self.refused(self.change, doc, field, value, says="by hand")
		row = frappe.get_doc(PF, doc.name)
		row.rows[0].epf_wages = 1
		self.refused(row.save, says="Rows")
		# what HR does fill in
		self.change(doc, "notes", "Checked")
		self.change(doc, "challan_number", "CH-1")

	def test_a_form_that_sends_the_same_values_back_is_saved(self):
		doc = self.generated()
		sent = json.loads(frappe.get_doc(PF, doc.name).as_json())
		sent["notes"] = "From the form"
		frappe.get_doc(sent).save()
		self.assertEqual(frappe.db.get_value(PF, doc.name, "notes"), "From the form")

	# ------------------------------------------------------------------ once filed
	def test_a_filed_return_does_not_change(self):
		doc = self.filed(challan="CH-1")
		for field, value in (
			("filing_status", "Draft"),
			("establishment_code", "ZZ/2"),
			("challan_number", "CH-2"),
			("rows", []),
		):
			with self.subTest(field):
				self.refused(self.change, doc, field, value, says="is filed")
		self.change(doc, "notes", "Paid from the current account")
		self.refused(frappe.delete_doc, PF, doc.name, says="cannot be deleted")

	def test_the_challan_number_is_filled_in_once(self):
		doc = self.filed()
		self.change(doc, "challan_number", "CH-1")
		self.refused(self.change, doc, "challan_number", "CH-2", says="is filed")

	def test_the_other_returns_follow_the_same_rule(self):
		for doctype in filed_returns.RETURNS:
			with self.subTest(doctype):
				events = frappe.get_hooks("doc_events")[doctype]
				self.assertIn(
					"indian_hrms_compliance.overrides.filed_returns.guard_return", events["validate"]
				)
				self.assertIn(
					"indian_hrms_compliance.overrides.filed_returns.guard_deletion", events["on_trash"]
				)

		state = self.state()
		doc = self.draft("LWF Return", state=state, period_start="2031-01-01", period_end="2031-06-30")
		self.refused(self.change, doc, "filing_status", "Filed", says="by hand")
		doc.filing_status = "Generated"
		filed_returns.save_step(doc)
		mark_lwf_return_filed(doc.name)
		self.refused(self.change, doc, "period_label", "Other", says="is filed")

		year = frappe.db.get_value("Fiscal Year", {}, "name", order_by="year_start_date desc")
		half = self.draft("ESI Half Yearly Return", fiscal_year=year, period="Apr-Sep")
		# HR files this one by hand; then it is closed like the rest
		self.change(half, "filing_status", "Filed")
		self.refused(self.change, half, "filing_status", "Draft", says="is filed")

	# ------------------------------------------------------------------ undoing
	def test_the_hr_manager_reopens_with_a_reason(self):
		row = self.calendar_row()
		doc = self.filed(challan="CH-1")
		row.reload()
		self.assertEqual((row.filing_status, row.linked_filing_name), ("Filed", doc.name))

		frappe.set_user(HR_EXEC)
		self.refused(filed_returns.reopen_return, PF, doc.name, "Mistake", error=frappe.PermissionError)
		# not even with write access to the return
		frappe.set_user("Administrator")
		frappe.share.add(PF, doc.name, HR_EXEC, write=1)
		frappe.set_user(HR_EXEC)
		self.refused(
			filed_returns.reopen_return,
			PF,
			doc.name,
			"Mistake",
			says="Only the role HR Manager",
			error=frappe.PermissionError,
		)
		frappe.set_user(HR_HEAD)
		self.refused(filed_returns.reopen_return, PF, doc.name, "  ", says="why")
		self.refused(filed_returns.reopen_return, "Salary Slip", doc.name, "x", says="not a statutory return")
		filed_returns.reopen_return(PF, doc.name, "Marked by mistake")
		frappe.set_user("Administrator")
		doc.reload()
		row.reload()
		self.assertEqual((doc.filing_status, doc.filed_on), ("Generated", None))
		self.assertEqual((row.filing_status, row.filed_on, row.penalty_amount), ("In Progress", None, 0))
		said = frappe.get_all(
			"Comment", {"reference_name": doc.name, "comment_type": "Info"}, pluck="content"
		)
		self.assertTrue([c for c in said if "Marked by mistake" in c])
		self.refused(filed_returns.reopen_return, PF, doc.name, "Again", says="not filed")

	def test_a_return_with_a_supplementary_after_it_is_not_reopened(self):
		doc = self.filed()
		more = self.draft()
		self.assertEqual(more.supplementary, 1)
		self.refused(filed_returns.reopen_return, PF, doc.name, "Mistake", says=more.name)
		frappe.delete_doc(PF, more.name)
		filed_returns.reopen_return(PF, doc.name, "Mistake")

	def test_a_draft_can_be_deleted_and_opens_its_calendar_row_again(self):
		row = self.calendar_row()
		doc = self.draft()
		row.reload()
		self.assertEqual((row.filing_status, row.linked_filing_name), ("In Progress", doc.name))
		frappe.set_user(HR_HEAD)
		frappe.delete_doc(PF, doc.name)
		row.reload()
		self.assertEqual((row.filing_status, row.linked_filing_name), ("Pending", None))
