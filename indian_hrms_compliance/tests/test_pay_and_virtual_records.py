"""Pay is always worked out, earlier pay this tax year is counted, virtual records stand
for one real employee, and people without a UAN or ESI number are flagged.

- Create Employee needs an active salary structure and makes the assignment in the same
  step: if the assignment fails, no employee is left behind.
- An assignment on an inactive structure is refused; a structure in use by an active
  employee cannot be made inactive; the Command Centre lists the active people whose pay
  is not worked out.
- Salary from an earlier employer since 1 April: the candidate gives it, HR adds the tax
  deducted and ticks it checked; both reach the assignment as opening figures.
- A virtual record is made by an HR Manager from the real employee, in another company,
  copies the person and follows them, cannot be relinked or unticked, closes when the
  real employee leaves, draws no pay and has no exit request.
- No UAN when basic pay is within the EPF ceiling; no ESI number when basic pay is within
  the ESI ceiling (higher for a person with a disability). Virtual records never show.
"""

from unittest.mock import patch

import frappe
from frappe.utils import flt, getdate

from indian_hrms_compliance.hr import employee_lock, pay_assignment, statutory_ids, virtual_employee
from indian_hrms_compliance.hr.doctype.employee_onboarding_application import (
	employee_onboarding_application as eoa,
)
from indian_hrms_compliance.hr.employee_lock import unapproved_accounts
from indian_hrms_compliance.tests.legacy_forms import legacy
from indian_hrms_compliance.tests.pay_fixture import active_structure
from indian_hrms_compliance.tests.utils import HRMSTestSuite

BRANCH = "ZZ PV Branch"
SHIFT = "ZZ PV Shift"
HR_MANAGER = "pv.hrm@example.com"
HR_USER = "pv.hru@example.com"
PERSON = "pv.person@example.com"


def _first(doctype, filters=None):
	return frappe.db.get_value(doctype, filters or {}, "name", order_by="creation asc")


class TestPayAndVirtualRecords(HRMSTestSuite):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.company = _first("Company")
		cls.other_company = _first("Company", {"name": ("!=", cls.company)})
		cls.gender = _first("Gender")
		cls.designation = _first("Designation")
		if not frappe.db.exists("Branch", BRANCH):
			frappe.get_doc({"doctype": "Branch", "branch": BRANCH}).insert(ignore_permissions=True)
		if not frappe.db.exists("Shift Type", SHIFT):
			frappe.get_doc(
				{"doctype": "Shift Type", "name": SHIFT, "start_time": "09:00:00", "end_time": "18:00:00"}
			).insert(ignore_permissions=True)
		cls.leave_policy = _first("Leave Policy", {"docstatus": 1})
		for email, roles in (
			(HR_MANAGER, ("HR Manager", "HR User")),
			(HR_USER, ("HR User",)),
			(PERSON, ("Employee",)),
		):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
					}
				).insert(ignore_permissions=True)
			frappe.get_doc("User", email).add_roles(*roles)
		# made inside the class's transaction: rolled back with it, like the settings
		# the suite switches for its tests
		cls.structure = active_structure(cls.company)

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("pay_virtual")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="pay_virtual")

	# ------------------------------------------------------------------ helpers
	def employee(self, first_name, **extra):
		return (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": first_name,
					"company": self.company,
					"branch": BRANCH,
					"date_of_birth": "1990-05-08",
					"date_of_joining": "2024-01-01",
					"gender": self.gender,
					"status": "Active",
					"create_user_permission": 0,
					**extra,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def assign(self, employee, base, structure=None, from_date="2024-01-01"):
		doc = frappe.get_doc(
			{
				"doctype": "Salary Structure Assignment",
				"employee": employee,
				"salary_structure": structure or self.structure,
				"company": self.company,
				"currency": frappe.get_cached_value("Company", self.company, "default_currency"),
				"from_date": from_date,
				"base": base,
			}
		).insert(ignore_permissions=True)
		doc.submit()
		return doc

	def application(self, **extra):
		frappe.flags.in_web_form = True
		try:
			app = legacy(
				{
					"doctype": "Employee Onboarding Application",
					"first_name": "Pay",
					"last_name": "Candidate",
					"personal_email": f"pv.{frappe.generate_hash(length=6)}@example.com",
					"mobile_no": "9876543210",
					"date_of_birth": "1996-02-02",
					"gender": self.gender,
					"pan_number": "PVCPK1234K",
					"aadhaar_number": "999999990019",
					"bank_ac_no": "123456789012",
					"ifsc_code": "HDFC0001234",
					"photo": "/private/files/pv-photo.jpg",
					"father_spouse_relation": "Father",
					"father_or_spouse_name": "Test Father",
					"has_previous_pf": "No",
					"is_international_worker": "No",
					"prior_employment": "Fresher",
					"dpdp_consent": 1,
					"status": "Pending Verification",
					"target_company": self.company,
					"target_designation": self.designation,
					"documents": [{"document_type": "Aadhaar Card", "document": "/files/pv-aadhaar.pdf"}],
					**extra,
				}
			).insert(ignore_permissions=True)
		finally:
			frappe.flags.in_web_form = False
		return app

	def ready(self, app, **extra):
		app.update(
			{
				"pan_verified": 1,
				"aadhaar_verified": 1,
				"bank_verified": 1,
				"photo_verified": 1,
				"status": "Verified",
				"target_branch": BRANCH,
				"date_of_joining": "2026-12-01",
				"reports_to": self.employee("ZZ PV Manager"),
				"shift_type": SHIFT,
				"salary_structure": self.structure,
				"base": 25000,
				"leave_policy": self.leave_policy,
				"create_user": 0,
				"send_welcome_email": 0,
				"earlier_pay_this_year": "No",
				**extra,
			}
		)
		app.save(ignore_permissions=True)
		return app

	def converted(self, by, **extra):
		"""Fill the form as ``by`` and create the employee as HR."""
		frappe.set_user(by)
		app = self.application()
		frappe.set_user("Administrator")
		self.ready(app, **extra)
		with patch("frappe.db.commit"):
			return app, eoa.create_employee(app.name)["employee"]

	def test_an_account_the_candidate_gave_is_on_the_record(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		app, employee = self.converted("Guest")
		self.assertEqual(app.bank_details_by, "Candidate")
		self.assertEqual(frappe.db.get_value("Employee", employee, "bank_ac_no"), "123456789012")
		self.assertFalse(frappe.db.exists("Employee Profile Change Request", {"employee": employee}))
		self.assertNotIn(employee, unapproved_accounts())

	def test_an_account_hr_typed_waits_for_approval(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		app = self.application()
		self.assertEqual(app.bank_details_by, "HR")  # HR on the candidate's own link
		app, employee = self.converted("Guest", bank_ac_no="999988887777")
		self.assertEqual(app.bank_details_by, "HR")
		self.assertFalse(frappe.db.get_value("Employee", employee, "bank_ac_no"))
		request = frappe.get_doc("Employee Profile Change Request", {"employee": employee})
		self.assertEqual((request.status, request.raised_side), ("Submitted", "HR"))
		# no login: the HR Head or Director decides, with the employee's signed letter
		self.assertEqual(request.waits_for, "HR Head or Director")
		self.assertIn("999988887777", [row.new_value for row in request.changes])

	def test_an_account_on_a_form_from_before_waits_for_approval(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		frappe.set_user("Guest")
		app = self.application()
		frappe.set_user("Administrator")
		self.ready(app)
		app.db_set("bank_details_by", None)
		with patch("frappe.db.commit"):
			employee = eoa.create_employee(app.name)["employee"]
		self.assertFalse(frappe.db.get_value("Employee", employee, "bank_ac_no"))
		self.assertTrue(frappe.db.exists("Employee Profile Change Request", {"employee": employee}))

	def test_a_joiners_login_is_theirs_only_when_the_offer_went_to_it(self):
		"""HR changing the email on the joining form, or typing one for a walk-in, does not get a
		login that approves as the employee."""
		doc = frappe._dict(
			user_id="pv.joiner@example.com",
			personal_email="pv.joiner@example.com",
			job_offer="ZZ-OFFER",
			name="ZZ-EMP",
			first_name="Nobody",
			date_of_birth="1901-01-01",
		)
		offers = (
			({"applicant_email": "PV.Joiner@example.com", "signed_offer": None}, True),
			({"applicant_email": "someone.else@example.com", "signed_offer": None}, False),
			({"applicant_email": "pv.joiner@example.com", "signed_offer": "/private/files/o.pdf"}, False),
		)
		frappe.flags.in_new_employee_setup = True
		try:
			for offer, theirs in offers:
				with patch.object(employee_lock.frappe.db, "get_value", return_value=frappe._dict(offer)):
					with patch.object(employee_lock.frappe.db, "exists", return_value=None):
						self.assertEqual(employee_lock._login_is_theirs(doc), theirs, offer)
			with patch.object(employee_lock.frappe.db, "exists", return_value=None):
				self.assertFalse(employee_lock._login_is_theirs(frappe._dict(doc, job_offer=None)))
		finally:
			frappe.flags.in_new_employee_setup = False

	def check(self, app, label="Earlier salary this tax year"):
		return next(c for c in eoa.setup_checks(app) if c["label"] == label)

	# ------------------------------------------------------- earlier pay this tax year
	def test_earlier_pay_must_be_answered_and_checked(self):
		app = self.application()
		app.date_of_joining = "2026-12-01"
		self.assertFalse(self.check(app)["ok"])
		app.earlier_pay_this_year = "No"
		self.assertTrue(self.check(app)["ok"])
		app.earlier_pay_this_year = "Yes"
		self.assertFalse(self.check(app)["ok"])  # no salary given
		app.earlier_taxable_earnings = 300000
		self.assertFalse(self.check(app)["ok"])  # HR has not checked it
		app.earlier_pay_checked = 1
		self.assertTrue(self.check(app)["ok"])
		# joining on 1 April: nothing earlier in the tax year
		app.earlier_pay_this_year = None
		app.date_of_joining = "2027-04-01"
		self.assertTrue(self.check(app)["ok"])
		self.assertEqual(eoa.tax_year_start("2027-03-31"), getdate("2026-04-01"))

	def test_earlier_tax_cannot_exceed_the_salary_and_no_clears_it(self):
		app = self.application(earlier_pay_this_year="Yes", earlier_taxable_earnings=100000)
		app.earlier_tax_deducted = 150000
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be more than the salary"):
			app.save(ignore_permissions=True)
		app.reload()
		app.update({"earlier_pay_this_year": "No", "earlier_tax_deducted": 5000})
		app.save(ignore_permissions=True)
		self.assertEqual((flt(app.earlier_taxable_earnings), flt(app.earlier_tax_deducted)), (0, 0))

	def test_the_candidate_form_does_not_ask_for_the_tax(self):
		form = frappe.get_doc("Web Form", "employee-onboarding")
		fields = {f.fieldname for f in form.web_form_fields}
		self.assertIn("earlier_taxable_earnings", fields)
		self.assertNotIn("earlier_tax_deducted", fields)
		self.assertNotIn("earlier_pay_checked", fields)

	# ------------------------------------------------------ pay worked out from day one
	def test_create_employee_assigns_pay_with_the_opening_figures(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		app = self.ready(
			self.application(),
			earlier_pay_this_year="Yes",
			earlier_taxable_earnings=300000,
			earlier_tax_deducted=20000,
			earlier_pay_checked=1,
		)
		with patch("frappe.db.commit"):
			out = eoa.create_employee(app.name)
		ssa = frappe.get_all(
			"Salary Structure Assignment",
			filters={"employee": out["employee"], "docstatus": 1},
			fields=["salary_structure", "base", "taxable_earnings_till_date", "tax_deducted_till_date"],
		)
		self.assertEqual(len(ssa), 1)
		self.assertEqual(ssa[0].salary_structure, self.structure)
		self.assertEqual(flt(ssa[0].taxable_earnings_till_date), 300000)
		self.assertEqual(flt(ssa[0].tax_deducted_till_date), 20000)

	def test_no_employee_without_its_pay(self):
		if not self.leave_policy:
			self.skipTest("A submitted Leave Policy is needed.")
		app = self.ready(self.application())
		# the assignment fails: the employee is not kept
		with (
			patch(
				"indian_hrms_compliance.hr.employee_setup._assign_salary",
				side_effect=frappe.ValidationError("ZZ no pay"),
			),
			patch("frappe.db.commit"),
		):
			with self.assertRaisesRegex(frappe.ValidationError, "ZZ no pay"):
				eoa.create_employee(app.name)
		self.assertFalse(frappe.db.exists("Employee", {"pan_number": "PVCPK1234K"}))
		# an inactive structure is refused before anything is made
		frappe.db.set_value("Salary Structure", self.structure, "is_active", "No")
		with patch("frappe.db.commit"):
			with self.assertRaisesRegex(frappe.ValidationError, "is not active"):
				eoa.create_employee(app.name)
		self.assertFalse(frappe.db.exists("Employee", {"pan_number": "PVCPK1234K"}))

	def test_both_previews_show_the_pay_of_the_payslip(self):
		from indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure import (
			get_ctc_preview,
			make_salary_slip,
		)
		from indian_hrms_compliance.payroll.doctype.salary_structure_assignment.salary_structure_assignment import (
			preview_salary,
		)

		person = self.employee("ZZ PV Preview")  # no UAN: PF goes by the structure's formula
		salary = preview_salary(self.structure, base=20000, employee=person)
		ctc = get_ctc_preview(self.structure, base=20000)
		for figure in (
			"gross",
			"bonus_advance",
			"employer_ctc",
			"provisions",
			"total_deduction",
			"net",
			"ctc",
			"total_cost",
		):
			self.assertEqual(flt(salary[figure], 2), flt(ctc[figure], 2), figure)
		pf = next(row for row in salary["deductions"] if row["component"] == "Provident Fund")
		self.assertEqual(pf["amount"], 2400)
		self.assertIn("no UAN", pf["note"])
		self.assertGreater(salary["ctc"], salary["gross"])
		self.assign(person, 20000)
		slip = make_salary_slip(self.structure, employee=person, posting_date="2024-02-01", for_preview=1)
		self.assertEqual((flt(slip.gross_pay), flt(slip.net_pay)), (salary["gross"], salary["net"]))

	def test_an_inactive_structure_cannot_be_assigned(self):
		emp = self.employee("ZZ PV Inactive")
		frappe.db.set_value("Salary Structure", self.structure, "is_active", "No")
		with self.assertRaisesRegex(frappe.ValidationError, "is not active"):
			self.assign(emp, 20000)

	def test_a_structure_in_use_stays_active(self):
		emp = self.employee("ZZ PV In Use")
		self.assign(emp, 20000)
		structure = frappe.get_doc("Salary Structure", self.structure)
		structure.is_active = "No"
		with self.assertRaisesRegex(frappe.ValidationError, "Structure in Use|paid on this structure"):
			structure.save(ignore_permissions=True)
		# once the person has left, it may close
		frappe.db.set_value("Employee", emp, "status", "Left")
		others = pay_assignment.current_assignments(pay_assignment.paid_employees())
		if any(s == self.structure for s in others.values()):
			self.skipTest("Other active employees on the dev site use the test structure.")
		structure.reload()
		structure.is_active = "No"
		structure.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Salary Structure", self.structure, "is_active"), "No")

	def test_people_whose_pay_is_not_worked_out_are_listed(self):
		paid = self.employee("ZZ PV Paid")
		unpaid = self.employee("ZZ PV Unpaid")
		self.assign(paid, 20000)
		self.assertEqual(pay_assignment.without_working_assignment([paid, unpaid]), {unpaid})
		# a later assignment on a structure since closed counts as none
		frappe.db.set_value("Salary Structure", self.structure, "is_active", "No")
		self.assertEqual(pay_assignment.without_working_assignment([paid, unpaid]), {paid, unpaid})
		frappe.db.set_value("Salary Structure", self.structure, "is_active", "Yes")
		# the latest assignment counts, not the first one
		closed = active_structure(self.company, "ZZ Test Pay Structure Closed")
		moved = self.employee("ZZ PV Moved")
		self.assign(moved, 20000, structure=closed, from_date="2024-01-01")
		self.assign(moved, 20000, from_date="2025-01-01")
		frappe.db.set_value("Salary Structure", closed, "is_active", "No")
		self.assertEqual(pay_assignment.without_working_assignment([moved]), set())
		# an old assignment with no structure on it counts as none, and breaks nothing
		blank = self.employee("ZZ PV Blank")
		row = frappe.get_doc(
			{
				"doctype": "Salary Structure Assignment",
				"employee": blank,
				"company": self.company,
				"from_date": "2024-01-01",
				"base": 1000,
				"docstatus": 1,
			}
		)
		row.name = "ZZ-PV-BLANK-SSA"
		row.db_insert()
		self.assertEqual(pay_assignment.without_working_assignment([blank, paid]), {blank})
		# the joiner whose pay starts later has it
		joiner = self.employee("ZZ PV Joiner")
		self.assign(joiner, 20000, from_date="2099-01-01")
		self.assertEqual(pay_assignment.without_working_assignment([joiner]), set())

	# --------------------------------------------------------------- virtual records
	def make_virtual(self, original, **extra):
		frappe.set_user(HR_MANAGER)
		try:
			return virtual_employee.create_virtual_record(
				employee=original,
				company=extra.pop("company", self.other_company),
				designation=self.designation,
				**extra,
			)
		finally:
			frappe.set_user("Administrator")

	def test_hr_manager_makes_a_virtual_record_that_copies_the_person(self):
		original = self.employee(
			"ZZ PV Original", user_id=PERSON, pan_number="PVQPK1234Q", cell_number="9811111111"
		)
		frappe.set_user(HR_USER)
		with self.assertRaises(frappe.PermissionError):
			virtual_employee.create_virtual_record(original, self.other_company, self.designation)
		frappe.set_user("Administrator")
		with self.assertRaisesRegex(frappe.ValidationError, "another company"):
			self.make_virtual(original, company=self.company)
		name = self.make_virtual(original)
		v = frappe.get_doc("Employee", name)
		self.assertEqual((v.is_virtual_employee, v.virtual_of, v.company), (1, original, self.other_company))
		self.assertEqual((v.user_id, v.pan_number, v.cell_number), (PERSON, "PVQPK1234Q", "9811111111"))
		self.assertEqual(v.attendance_not_tracked, 1)
		self.assertFalse(frappe.db.exists("Leave Policy Assignment", {"employee": name}))
		with self.assertRaisesRegex(frappe.ValidationError, "already has the virtual record"):
			self.make_virtual(original)
		# no virtual record of a virtual record
		with self.assertRaisesRegex(frappe.ValidationError, "itself a virtual record"):
			self.make_virtual(name, company=self.company)

	def test_a_virtual_record_keeps_its_person_and_its_link(self):
		original = self.employee("ZZ PV Keep", user_id=PERSON, pan_number="PVKPK1234K")
		other = self.employee("ZZ PV Someone")
		name = self.make_virtual(original)
		v = frappe.get_doc("Employee", name)
		v.first_name = "ZZ Changed"
		v.cell_number = "9800000001"
		v.save(ignore_permissions=True)
		v.reload()
		self.assertEqual(v.first_name, "ZZ PV Keep")
		self.assertFalse(v.cell_number)
		v.virtual_of = other
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed"):
			v.save(ignore_permissions=True)
		v.reload()
		v.is_virtual_employee = 0
		with self.assertRaisesRegex(frappe.ValidationError, "stays virtual"):
			v.save(ignore_permissions=True)

	def test_a_virtual_record_follows_the_real_employee(self):
		original = self.employee("ZZ PV Follow", user_id=PERSON, pan_number="PVFPK1234F")
		name = self.make_virtual(original)
		emp = frappe.get_doc("Employee", original)
		emp.pan_number = "PVGPK1234G"
		emp.cell_number = "9822222222"
		emp.save(ignore_permissions=True)
		self.assertEqual(
			frappe.db.get_value("Employee", name, ["pan_number", "cell_number"]), ("PVGPK1234G", "9822222222")
		)
		emp.reload()
		emp.status = "Left"
		emp.relieving_date = "2026-12-15"
		emp.save(ignore_permissions=True)
		self.assertEqual(
			frappe.db.get_value("Employee", name, ["status", "relieving_date"]),
			("Left", getdate("2026-12-15")),
		)
		# a virtual record alone does not keep the login open
		self.assertFalse(frappe.db.get_value("User", PERSON, "enabled"))

	def test_a_virtual_record_draws_no_pay_and_has_no_exit(self):
		original = self.employee("ZZ PV NoPay", user_id=PERSON)
		name = self.make_virtual(original)
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be paid"):
			frappe.get_doc(
				{
					"doctype": "Salary Structure Assignment",
					"employee": name,
					"salary_structure": active_structure(self.other_company, "ZZ Test Pay Structure Other"),
					"company": self.other_company,
					"from_date": frappe.utils.today(),
					"base": 10000,
				}
			).insert(ignore_permissions=True)
		with self.assertRaisesRegex(frappe.ValidationError, "virtual record"):
			frappe.get_doc(
				{"doctype": "Exit Request", "employee": name, "request_type": "Resignation"}
			).insert(ignore_permissions=True)
		self.assertNotIn(name, pay_assignment.paid_employees())
		frappe.set_user(HR_MANAGER)
		virtual_employee.close_virtual_record(name)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Employee", name, "status"), "Left")
		# the login is the one of the real record, and stays
		self.assertTrue(frappe.db.get_value("User", PERSON, "enabled"))

	def test_ticking_virtual_by_hand_links_the_real_record(self):
		original = self.employee("ZZ PV Real", user_id=PERSON)
		lone = self.employee("ZZ PV Lone")
		doc = frappe.get_doc("Employee", lone)
		doc.is_virtual_employee = 1
		with self.assertRaisesRegex(frappe.ValidationError, "Create Virtual Record|only record"):
			doc.save(ignore_permissions=True)
		second = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "ZZ PV Second",
				"company": self.other_company,
				"date_of_birth": "1990-05-08",
				"date_of_joining": "2024-01-01",
				"gender": self.gender,
				"status": "Active",
				"user_id": PERSON,
				"create_user_permission": 0,
			}
		).insert(ignore_permissions=True)
		frappe.set_user(HR_USER)
		second.is_virtual_employee = 1
		with self.assertRaises(frappe.PermissionError):
			second.save(ignore_permissions=True)
		frappe.set_user(HR_MANAGER)
		second.reload()
		second.is_virtual_employee = 1
		second.save(ignore_permissions=True)
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Employee", second.name, "virtual_of"), original)
		self.assertEqual(frappe.db.get_value("Employee", second.name, "first_name"), "ZZ PV Real")

	# ------------------------------------------------------------------ UAN and ESI
	def test_no_uan_and_no_esi_number_are_judged_on_basic_pay(self):
		low = self.employee("ZZ PV Low")  # basic 18,000: within both ceilings
		mid = self.employee("ZZ PV Mid")  # basic 22,000: within PF (25,000), above ESI (21,000)
		high = self.employee("ZZ PV High")  # basic 30,000: above both
		with_ids = self.employee("ZZ PV Ids", uan_number="100000000017", esic_ip_number="1234567890")
		disabled = self.employee("ZZ PV Disabled")  # basic 24,000, ESI ceiling 25,000
		frappe.db.set_value("Employee", disabled, "differently_abled", 1)
		for emp, base in ((low, 18000), (mid, 22000), (high, 30000), (with_ids, 15000), (disabled, 24000)):
			self.assign(emp, base)
		ours = {low, mid, high, with_ids, disabled}
		self.assertEqual(statutory_ids.monthly_basic([low, mid, high]), {low: 18000, mid: 22000, high: 30000})
		no_uan = statutory_ids.without_uan({"name": ("in", list(ours))}, on="2026-12-20")
		self.assertEqual(no_uan, {low, mid, disabled})
		no_esi = statutory_ids.without_esi_number({"name": ("in", list(ours))})
		self.assertEqual(no_esi, {low, disabled})
		# an old assignment with no structure: basic not known, nothing breaks
		blank = self.employee("ZZ PV No Structure")
		row = frappe.get_doc(
			{
				"doctype": "Salary Structure Assignment",
				"employee": blank,
				"company": self.company,
				"from_date": "2024-01-01",
				"base": 1000,
				"docstatus": 1,
			}
		)
		row.name = "ZZ-PV-NOSTRUCT-SSA"
		row.db_insert()
		self.assertEqual(statutory_ids.monthly_basic([blank, low]), {low: 18000})
		self.assertEqual(statutory_ids.without_uan({"name": ("in", [blank])}), set())
		# a basic of exactly the ceiling is within it
		edge = self.employee("ZZ PV Edge")
		self.assign(edge, 25000)
		self.assertEqual(statutory_ids.without_uan({"name": ("in", [edge])}, on="2026-12-20"), {edge})
		# before 17 September 2026 the EPF ceiling was 15,000
		self.assertEqual(statutory_ids.without_uan({"name": ("in", [low])}, on="2026-09-01"), set())

	def test_virtual_records_are_never_flagged(self):
		original = self.employee("ZZ PV Flag", user_id=PERSON)
		self.assign(original, 15000)
		name = self.make_virtual(original)
		# even one paid from before virtual records drew no pay
		legacy = frappe.get_doc(
			{
				"doctype": "Salary Structure Assignment",
				"employee": name,
				"salary_structure": self.structure,
				"company": self.company,
				"from_date": "2024-01-01",
				"base": 15000,
				"docstatus": 1,
			}
		)
		legacy.name = "ZZ-PV-LEGACY-SSA"
		legacy.db_insert()
		self.assertEqual(statutory_ids.monthly_basic([name]), {name: 15000})
		self.assertNotIn(name, statutory_ids.without_uan({"name": ("in", [original, name])}))
		self.assertNotIn(name, statutory_ids.without_esi_number({"name": ("in", [original, name])}))
		self.assertIn(original, statutory_ids.without_uan({"name": ("in", [original, name])}))
