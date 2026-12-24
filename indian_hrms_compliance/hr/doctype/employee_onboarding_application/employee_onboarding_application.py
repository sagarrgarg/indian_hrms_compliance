# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Self-service onboarding intake.

A candidate fills the public/invite Web Form (guest), which lands here as an
Employee Onboarding Application in 'Pending Verification'. HR verifies, fills
the Employee Setup tab, then Create Employee (create_employee) runs the
setup_new_employee orchestration once every setup check passes and stamps this
application 'Converted'.

This module is the compliance-lock surface for onboarding:
  * Statutory IDs are format-validated at insert (PAN, IFSC, UAN, Aadhaar).
  * Date-of-birth is range-checked against the minimum employment age.
  * DPDP consent is mandatory for guest submissions and the timestamp + source
    IP + consent-text version are stamped on insert (audit trail).
  * Invite tokens are HMAC-signed AND time-bound (default 30 days).
  * Duplicates are caught before insert; guest endpoint is rate-limited.
  * Convert-to-Employee writes a Data Consent record, re-attaches uploaded docs
    to the Employee and lifts the photo to Employee.image — closing the loop.
"""

import base64
import hmac
import json
import re
from hashlib import sha256

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import (
	add_days,
	cint,
	cstr,
	date_diff,
	flt,
	get_datetime,
	getdate,
	now_datetime,
	today,
)

HR_ROLES = ("HR Manager", "HR User", "System Manager")

# Reuse the canonical regexes that the Employee master enforces so the
# onboarding intake and the Employee doctype can never disagree.
from indian_hrms_compliance.overrides.employee_master import (
	AADHAAR_FULL_RE,
	AADHAAR_LAST4_RE,
	IFSC_RE,
	PAN_RE,
	UAN_RE,
	verhoeff_check_aadhaar,
)

from indian_hrms_compliance.hr import offer_flow, onboarding_hub
from indian_hrms_compliance.hr.employee_lock import ACCOUNT
from indian_hrms_compliance.hr.kept_fields import keep
from indian_hrms_compliance.hr.doctype.employee_family_member.employee_family_member import (
	validate_family_members,
)

MOBILE_RE = re.compile(r"^(\+?91)?[6-9]\d{9}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

INVITE_DEFAULT_VALIDITY_DAYS = 30
MIN_EMPLOYMENT_AGE_DEFAULT = 14  # Child Labour (Prohibition and Regulation) Act, 1986
MAX_EMPLOYMENT_AGE = 100

# Default brand palette for the public onboarding form — saffron -> terracotta,
# matching the product's app icon / splash (frontend/branding). A company may
# override these via Company.onboarding_primary_color / _secondary_color.
ONBOARDING_DEFAULT_PRIMARY = "#E16A2C"  # terracotta
ONBOARDING_DEFAULT_SECONDARY = "#F4A04A"  # saffron


def _onboarding_theme(company: str | None) -> dict:
	"""Resolve the onboarding form palette for a company, falling back to the
	brand default when the company is blank or hasn't set custom colours."""
	primary = secondary = None
	if company and frappe.db.exists("Company", company):
		primary, secondary = frappe.db.get_value(
			"Company", company, ["onboarding_primary_color", "onboarding_secondary_color"]
		) or (None, None)
	return {
		"primary_color": primary or ONBOARDING_DEFAULT_PRIMARY,
		"secondary_color": secondary or ONBOARDING_DEFAULT_SECONDARY,
	}

# Documents every candidate MUST upload before an onboarding submission is
# accepted. "Previous Payslip" is additionally required only when Employment
# Background (prior_employment) is left blank — any explicit choice ('Fresher' or
# 'Already an Employee') waives it.
REQUIRED_DOCUMENT_TYPES = ("Aadhaar Card",)
PAYSLIP_DOCUMENT_TYPE = "Previous Payslip"
# Required ONLY when HR attached an offer letter for this candidate to download +
# sign via the invite link (self.offer_letter is set) — if they were sent a letter
# to sign, they must return the signed copy. Plain/open submissions skip it.
SIGNED_OFFER_LETTER_DOCUMENT_TYPE = "Signed Offer Letter"

# Form 11 blocks that only apply when their Yes/No switch is on.
PREVIOUS_PF_FIELDS = (
	"earlier_eps_member", "previous_pf_account_number", "previous_employment_doj",
	"previous_employment_doe", "scheme_certificate_number", "ppo_number",
)
INTERNATIONAL_WORKER_FIELDS = ("country_of_origin", "passport_number", "passport_valid_from", "passport_valid_upto")

# What a candidate must give before the form is accepted, whether they fill it
# from the invite link or HR fills it with a walk-in on the desk: the details the
# web form asks for, so payroll and the statutory returns can run, and a photo.
CANDIDATE_REQUIRED_FIELDS = (
	("mobile_no", "Mobile Number"),
	("date_of_birth", "Date of Birth"),
	("gender", "Gender"),
	("pan_number", "PAN"),
	("aadhaar_number", "Aadhaar"),
	("bank_ac_no", "Bank Account Number"),
	("ifsc_code", "IFSC Code"),
	("prior_employment", "Employment Background"),
	("photo", "Photo"),
)

# What HR sets on a Draft (from a Job Offer or by hand) that the candidate's own
# submission keeps when it absorbs the Draft: the candidate never sees these.
HR_DRAFT_FIELDS = (
	"target_company",
	"target_designation",
	"employment_type",
	"offer_letter",
	"job_applicant",
	"job_offer",
	"employee_onboarding",
	"target_branch",
	"target_department",
	"grade",
	"date_of_joining",
	"reports_to",
	"leave_approver",
	"expense_approver",
	"shift_request_approver",
	"shift_type",
	"salary_structure",
	"base",
	"income_tax_slab",
	"leave_policy",
	"leave_period",
	"probation_months",
)


# HR's four checks, and what each one checked
CHECKED = {
	"pan_verified": ("pan_number",),
	"aadhaar_verified": ("aadhaar_number",),
	"bank_verified": ("bank_ac_no", "ifsc_code"),
	"photo_verified": ("photo",),
}


class EmployeeOnboardingApplication(Document):
	def validate(self):
		self._keep_links()
		self._apply_invite_token()
		self._check_source()
		# what the accepted offer fixed: role, place, joining date, pay, email and mobile
		offer_flow.keep_offer_values(self)
		self._normalise()
		self._check_again_what_changed()
		self._note_who_gave_the_account()
		self._validate_statutory_ids()
		self._validate_form_11()
		self._validate_candidate_submission()
		validate_family_members(self)
		self._validate_dob()
		self._validate_earlier_pay()
		self._validate_required_documents()
		self._validate_status_transitions()

	def _keep_links(self):
		"""Whose form this is, and the employee made from it: written when the offer is
		accepted and by Create Employee, never by a save."""
		if self.is_new():
			self.linked_employee = None
		elif not self.flags.from_offer_acceptance:
			keep(self, ("job_offer", "job_applicant", "employee_onboarding", "linked_employee"))

	def _check_again_what_changed(self):
		"""An ID, a bank account or a photo changed after HR checked it is checked again: pay
		goes to the account that was verified."""
		before = self.get_doc_before_save()
		if not before or before.status in ("Converted", "Rejected"):
			return
		again = []
		for tick, fields in CHECKED.items():
			if before.get(tick) and self.get(tick) and any(
				cstr(before.get(f)) != cstr(self.get(f)) for f in fields
			):
				self.set(tick, 0)
				again.append(_(self.meta.get_label(tick)))
		if not again:
			return
		if self.status == "Verified":
			self.status = "Pending Verification"
			self.verified_by = self.verified_on = None
		frappe.msgprint(
			_("Changed after it was checked, so check it again: {0}.").format(", ".join(again)),
			indicator="orange",
			title=_("Check again"),
		)

	def _note_who_gave_the_account(self):
		"""The candidate gives the account and HR checks it: two sides. An account HR typed has
		one, so the employee approves it once they are in (mark_converted)."""
		before = self.get_doc_before_save()
		account = [cstr(self.get(f)) for f in ACCOUNT]
		if before and account == [cstr(before.get(f)) for f in ACCOUNT]:
			self.bank_details_by = before.bank_details_by
		elif not any(account):
			self.bank_details_by = None
		else:
			# HR logged in on the candidate's private link is still HR
			hr = set(HR_ROLES) & set(frappe.get_roles())
			self.bank_details_by = "Candidate" if self._is_candidates_own() and not hr else "HR"

	def _check_source(self):
		"""A joining form comes from an accepted Job Offer: the draft made on acceptance, the
		candidate's submission of it, or HR filling it at the desk for a walk-in who accepted
		in person. Forms started before offers were required keep their way, flagged
		(legacy_no_offer: set by the patch, carried by a submission of such a form, or by
		server code that loads old forms with flags.started_before_offers)."""
		if self.job_offer:
			self.legacy_no_offer = 0
			if self.is_new():
				offer = frappe.db.get_value("Job Offer", self.job_offer, ["docstatus", "status"], as_dict=True)
				if not offer or offer.docstatus != 1 or offer.status != "Accepted":
					frappe.throw(
						_("Job Offer {0} is not accepted: a joining form opens only from an accepted offer.").format(
							self.job_offer
						),
						title=_("Offer not accepted"),
					)
			return
		if not self.is_new():
			# never turned on by hand
			before = self.get_doc_before_save()
			self.legacy_no_offer = cint(before.legacy_no_offer) if before else cint(self.legacy_no_offer)
			return
		if getattr(self, "_started_before_offers", False) or self.flags.started_before_offers:
			self.legacy_no_offer = 1
			return
		self.legacy_no_offer = 0
		if frappe.session.user == "Guest":
			frappe.throw(_("Open the joining form from the link HR sent you."), title=_("Link needed"))
		frappe.throw(
			_(
				"A joining form comes from an accepted Job Offer: open the offer and use Joining Form. "
				"For a walk-in, add them as a Job Applicant (source Walk In), make the offer and mark it "
				"Accepted in Person."
			),
			title=_("Start from the job offer"),
		)

	def on_update(self):
		self._link_document_files()
		if self.status == "Rejected" and self.has_value_changed("status"):
			self._send_rejection_email()

	def on_trash(self):
		onboarding_hub.release_hub(self)

	def _arrives_for_verification(self) -> bool:
		"""The form reaches HR for verification: a candidate's own submission
		(new, not a Draft), or a walk-in Draft that HR sends for verification.
		Applications already received stay editable without these checks."""
		if self.status == "Draft":
			return False
		if self.is_new():
			return True
		before = self.get_doc_before_save()
		return bool(before and before.status == "Draft")

	def _is_candidates_own(self) -> bool:
		"""Filled by the candidate through the web form, not by HR on the desk."""
		return frappe.session.user == "Guest" or bool(frappe.flags.in_web_form)

	def take_consent_in_person(self):
		"""A walk-in candidate cannot tick the consent box on HR's desk: they sign
		the printed consent page (print format Onboarding Consent) and HR attaches
		it. HR's name and the time are recorded as the consent trail."""
		if not (self.consent_in_person and self.consent_form):
			frappe.throw(
				_(
					"Walk-in: print the consent page (Print, then Onboarding Consent), have the candidate sign it, "
					"tick Consent taken in person and attach the signed page."
				),
				title=_("Consent Needed"),
			)
		self.dpdp_consent = 1
		self.consent_taken_by = frappe.session.user
		self.consent_timestamp = now_datetime()
		self.consent_ip = ""
		self.consent_user_agent = ""
		self.consent_text_version = (
			frappe.db.get_single_value("HR Settings", "employee_consent_text_version") or "1.0"
		)

	def _validate_earlier_pay(self):
		"""Salary from an earlier employer this tax year: the candidate gives the salary,
		HR adds the tax that employer deducted. With no earlier salary nothing is kept."""
		if self.earlier_pay_this_year != "Yes":
			self.earlier_taxable_earnings = 0
			self.earlier_tax_deducted = 0
			self.earlier_pay_checked = 0
			return
		if flt(self.earlier_taxable_earnings) < 0 or flt(self.earlier_tax_deducted) < 0:
			frappe.throw(_("The earlier salary and the tax deducted cannot be below zero."))
		if flt(self.earlier_tax_deducted) > flt(self.earlier_taxable_earnings):
			frappe.throw(_("The tax deducted by the earlier employer cannot be more than the salary paid there."))

	def _validate_candidate_submission(self):
		"""The details the web form asks for and a photo are needed when the form
		arrives for verification, from the candidate or from HR for a walk-in."""
		if not self._arrives_for_verification():
			return
		missing = [_(label) for field, label in CANDIDATE_REQUIRED_FIELDS if not self.get(field)]
		if missing:
			frappe.throw(_("Please fill {0}.").format(", ".join(missing)), title=_("Missing Detail"))

	def _send_rejection_email(self):
		"""Tell the candidate the application was not accepted, with HR's reason."""
		if not self.personal_email:
			return
		company = self.target_company or _("the company")
		message = _("""
			<p>Hello {name},</p>
			<p>Your onboarding form for <b>{company}</b> was not accepted.</p>
			<p>Reason: {reason}</p>
			<p>Please contact HR if you have any questions.</p>
		""").format(
			name=frappe.utils.escape_html(self.first_name or _("Candidate")),
			company=frappe.utils.escape_html(company),
			reason=frappe.utils.escape_html(self.rejection_reason or ""),
		)
		try:
			frappe.sendmail(
				recipients=[self.personal_email],
				subject=_("Your onboarding form for {0}").format(company),
				message=message,
				reference_doctype=self.doctype,
				reference_name=self.name,
				now=False,
			)
		except frappe.OutgoingEmailError:
			# No outgoing email account: the rejection still stands, HR is told.
			frappe.msgprint(
				_("The candidate was not emailed: no outgoing email account is set up."),
				indicator="orange",
				title=_("Email Not Sent"),
			)

	def _link_document_files(self):
		"""Anchor each uploaded document File to THIS application.

		Candidate/web-form uploads land as PRIVATE files, and some arrive with no
		attached_to link (orphans) — typically the PAN/Aadhaar a guest uploads
		into the documents grid. A private orphan file is readable only by its
		owner + System Manager, so an HR User/Manager verifying the application
		gets a permission error opening it. Linking the file to the application
		makes it inherit the application's read permission.

		Only orphans are claimed: a file already attached elsewhere (e.g. cloned
		onto the Employee on conversion, or still held by an invite Draft that
		after_insert will move) is left untouched."""
		if not self.name:
			return
		urls = [row.document for row in self.documents or [] if row.document]
		if self.photo:
			urls.append(self.photo)
		for file_url in urls:
			for f in frappe.get_all(
				"File",
				filters={"file_url": file_url},
				fields=["name", "attached_to_doctype", "attached_to_name"],
			):
				if f.attached_to_doctype or f.attached_to_name:
					continue  # already linked somewhere — don't steal it
				frappe.db.set_value(
					"File",
					f.name,
					{"attached_to_doctype": self.doctype, "attached_to_name": self.name},
					update_modified=False,
				)

	def before_insert(self):
		# The candidate ticks the consent box on the web form. HR filling the form
		# for a walk-in attaches the candidate's signed consent page instead.
		# HR-created drafts may skip it until they are sent for verification.
		if self.status != "Draft" and not self._is_candidates_own():
			self.take_consent_in_person()
		if self.status != "Draft" and not self.dpdp_consent:
			frappe.throw(_("Please tick the consent box to submit your details."))

		if self.dpdp_consent and not self.consent_timestamp:
			self.consent_timestamp = now_datetime()
			# frappe.local.request_ip is set on web requests; falls back to empty on console-created docs.
			self.consent_ip = getattr(frappe.local, "request_ip", None) or ""
			# DPDP evidence trail: IP + User-Agent + timestamp + consent version.
			# (A browser can never expose the device MAC address — UA is the
			# strongest device signature legitimately available to a website.)
			self.consent_user_agent = _request_user_agent()

		# Pin the consent text version that was shown — bumping HR Settings later
		# does NOT retroactively change what this row was captured under.
		if not self.consent_text_version:
			self.consent_text_version = (
				frappe.db.get_single_value("HR Settings", "employee_consent_text_version")
				or "1.0"
			)

		self.submitted_on = self.submitted_on or now_datetime()
		self._check_duplicates()

	def _normalise(self):
		if self.pan_number:
			self.pan_number = self.pan_number.strip().upper()
		if self.aadhaar_number:
			# Strip spaces/dashes/etc — UIDAI prints it as 4-4-4 with spaces.
			self.aadhaar_number = re.sub(r"\D", "", self.aadhaar_number)
			# The legacy last-4 column is auto-derived from the full number, so
			# audits and existing reports keep working without rewiring.
			self.aadhaar_last_4 = self.aadhaar_number[-4:]
		elif self.aadhaar_last_4:
			digits = re.sub(r"\D", "", self.aadhaar_last_4)
			self.aadhaar_last_4 = digits[-4:]
		if self.ifsc_code:
			self.ifsc_code = self.ifsc_code.strip().upper()
		if self.uan_number:
			self.uan_number = re.sub(r"\D", "", self.uan_number)
		if self.get("esic_ip_number"):
			self.esic_ip_number = re.sub(r"\D", "", self.esic_ip_number)
		if self.mobile_no:
			# strip spaces/dashes but keep a leading +
			self.mobile_no = re.sub(r"[^\d+]", "", self.mobile_no)
		if self.personal_email:
			self.personal_email = self.personal_email.strip().lower()
		# Permanent address mirrors current when the candidate opts in. Enforced
		# server-side so it stays correct even if the client toggle was bypassed.
		if self.same_as_current_address:
			self.permanent_address = self.current_address

		# The explicit "Fresher / Already an Employee" choice records the internal
		# is_fresher flag (informational). Only override when a choice was actually
		# made, so HR drafts and direct programmatic sets keep whatever value they
		# were given.
		if self.prior_employment:
			self.is_fresher = 1 if self.prior_employment == "Fresher" else 0

		self._normalise_form_11()

	def _normalise_form_11(self):
		"""PF Declaration (Form 11) fields: tidy text, and keep the previous-PF and
		international-worker blocks consistent with their Yes/No switches so a
		stale value can never print on the form."""
		for field in ("father_or_spouse_name", "previous_pf_account_number", "scheme_certificate_number", "ppo_number"):
			if self.get(field):
				self.set(field, " ".join(self.get(field).split()))
		if self.previous_pf_account_number:
			self.previous_pf_account_number = self.previous_pf_account_number.upper()
		if self.passport_number:
			self.passport_number = re.sub(r"\s", "", self.passport_number).upper()

		# A UAN or an old PF number means they were a member, whatever was ticked.
		if self.uan_number or self.previous_pf_account_number:
			self.has_previous_pf = "Yes"
		if self.has_previous_pf == "Yes":
			self.earlier_eps_member = self.earlier_eps_member or "Yes"
		elif self.has_previous_pf == "No":
			for field in PREVIOUS_PF_FIELDS:
				self.set(field, None)

		if (self.is_international_worker or "No") != "Yes":
			self.is_international_worker = "No"
			for field in INTERNATIONAL_WORKER_FIELDS:
				self.set(field, None)

	def _validate_form_11(self):
		"""What Form 11 cannot be printed without. Enforced on a candidate's own
		submission only — HR drafts and applications received before these fields
		existed stay editable."""
		if self.previous_employment_doj and self.previous_employment_doe:
			if getdate(self.previous_employment_doe) < getdate(self.previous_employment_doj):
				frappe.throw(_("Previous employment: Date of Exit cannot be before Date of Joining."))
		if self.passport_valid_from and self.passport_valid_upto:
			if getdate(self.passport_valid_upto) < getdate(self.passport_valid_from):
				frappe.throw(_("Passport: Valid Upto cannot be before Valid From."))

		if not self._arrives_for_verification():
			return

		if not self.father_or_spouse_name:
			frappe.throw(_("Father's / Spouse's Name is required."), title=_("Missing Detail"))
		if not self.father_spouse_relation:
			self.father_spouse_relation = "Father"
		if not self.has_previous_pf:
			frappe.throw(
				_("Please answer whether you have been a PF member before (Yes / No)."), title=_("Missing Detail")
			)
		if self.has_previous_pf == "Yes":
			if not (self.uan_number or self.previous_pf_account_number):
				frappe.throw(
					_("You said you were a PF member before - give your UAN or your previous PF Account Number."),
					title=_("Missing Detail"),
				)
			if not self.previous_employment_doe:
				frappe.throw(_("Give the Date of Exit from your previous employment."), title=_("Missing Detail"))
		if self.is_international_worker == "Yes":
			missing = [
				label
				for field, label in (
					("country_of_origin", _("Country of Origin")),
					("passport_number", _("Passport Number")),
					("passport_valid_upto", _("Passport Valid Upto")),
				)
				if not self.get(field)
			]
			if missing:
				frappe.throw(
					_("International worker: please fill {0}.").format(", ".join(missing)), title=_("Missing Detail")
				)

	def _validate_statutory_ids(self):
		# These are HARD locks: the data flows directly into Employee + payroll
		# filings, so we mirror what Employee.validate would enforce post-conversion.
		if self.pan_number and not PAN_RE.match(self.pan_number):
			frappe.throw(_("PAN must match format ABCDE1234F (5 letters, 4 digits, 1 letter)."))
		if self.uan_number and not UAN_RE.match(self.uan_number):
			frappe.throw(_("UAN must be exactly 12 digits."))
		if self.ifsc_code and not IFSC_RE.match(self.ifsc_code):
			frappe.throw(_("IFSC must be 4 letters + '0' + 6 alphanumeric (e.g., HDFC0001234)."))
		# Full Aadhaar takes precedence; last-4 is auto-derived from it.
		if self.aadhaar_number:
			if not AADHAAR_FULL_RE.match(self.aadhaar_number):
				frappe.throw(_("Aadhaar must be exactly 12 digits and start with 2-9."))
			if not verhoeff_check_aadhaar(self.aadhaar_number):
				frappe.throw(_("Aadhaar checksum failed — please re-check the number on the card."))
		elif self.aadhaar_last_4 and not AADHAAR_LAST4_RE.match(self.aadhaar_last_4):
			frappe.throw(_("Aadhaar (last 4 digits) must be exactly 4 digits."))
		if self.mobile_no and not MOBILE_RE.match(self.mobile_no):
			frappe.throw(_("Mobile must be a 10-digit Indian number (starting 6/7/8/9), optionally prefixed +91."))
		if self.personal_email and not EMAIL_RE.match(self.personal_email):
			frappe.throw(_("Email format looks invalid."))
		if self.emergency_contact_phone and not MOBILE_RE.match(re.sub(r"[^\d+]", "", self.emergency_contact_phone)):
			frappe.msgprint(
				_("Emergency contact phone doesn't look like a 10-digit Indian mobile — please double-check."),
				indicator="orange",
				title=_("Emergency Contact"),
			)

	def _validate_dob(self):
		if not self.date_of_birth:
			return
		dob = getdate(self.date_of_birth)
		today = getdate()
		if dob > today:
			frappe.throw(_("Date of Birth cannot be in the future."))
		age_years = date_diff(today, dob) // 365
		min_age = cint(frappe.db.get_single_value("HR Settings", "onboarding_min_employment_age")) or MIN_EMPLOYMENT_AGE_DEFAULT
		if age_years < min_age:
			frappe.throw(
				_("Candidate appears to be under {0} years old — onboarding is blocked (Child Labour Act).").format(min_age)
			)
		if age_years < 18:
			frappe.msgprint(
				_("Candidate is under 18 — verify the engagement complies with the Adolescent Labour rules before converting."),
				indicator="orange",
				title=_("Minor Candidate"),
			)
		if age_years > MAX_EMPLOYMENT_AGE:
			frappe.throw(_("Date of Birth implies an age over {0} years — please re-check.").format(MAX_EMPLOYMENT_AGE))

	def _validate_required_documents(self):
		"""Block a candidate submission unless the mandatory documents are
		attached. HR-created drafts (status='Draft') are exempt so HR can stage
		a record before the candidate uploads.

		- Aadhaar Card: always required.
		- Previous Payslip: required only when Employment Background is blank. Both
		  'Fresher' (no prior job) and 'Already an Employee' (an existing employee of
		  this organisation — no external payslip to give) waive it.
		- Signed Offer Letter: required ONLY when an offer letter was attached for
		  this candidate to download + sign via the invite (self.offer_letter set).
		"""
		if self.status == "Draft":
			return

		attached = {
			(row.document_type or "").strip()
			for row in (self.documents or [])
			if row.document and row.document_type
		}

		missing = [d for d in REQUIRED_DOCUMENT_TYPES if d not in attached]
		if not self.prior_employment and PAYSLIP_DOCUMENT_TYPE not in attached:
			missing.append(PAYSLIP_DOCUMENT_TYPE)
		if self.offer_letter and SIGNED_OFFER_LETTER_DOCUMENT_TYPE not in attached:
			missing.append(SIGNED_OFFER_LETTER_DOCUMENT_TYPE)

		if not missing:
			return

		hints = []
		if not self.prior_employment and PAYSLIP_DOCUMENT_TYPE in missing:
			hints.append(
				_("Set your Employment Background (Fresher or Already an Employee) — either choice removes the Previous Payslip requirement.")
			)
		if SIGNED_OFFER_LETTER_DOCUMENT_TYPE in missing:
			hints.append(
				_("Download the offer letter from the banner at the top, sign it, and upload the signed copy as 'Signed Offer Letter'.")
			)

		frappe.throw(
			_("Please attach the following required document(s): {0}.").format(", ".join(missing))
			+ ("<br>" + "<br>".join(hints) if hints else ""),
			title=_("Documents Required"),
		)

	def _validate_status_transitions(self):
		# Block 'Verified' unless every checklist box is ticked. Keeps HR honest
		# and gives Admins a single audit story: when status=Verified, all four
		# checks were green at that moment.
		if self.status == "Verified":
			missing = [
				label
				for field, label in (
					("pan_verified", _("PAN")),
					("aadhaar_verified", _("Aadhaar")),
					("bank_verified", _("Bank A/C + IFSC")),
					("photo_verified", _("Photo")),
				)
				if not self.get(field)
			]
			if missing:
				frappe.throw(
					_("Cannot mark Verified — tick all verification checklist items first. Missing: {0}").format(", ".join(missing)),
					title=_("Verification Checklist Incomplete"),
				)
			was = self.get_doc_before_save()
			if was and was.status == "Verified":
				keep(self, ("verified_by", "verified_on"))
			else:
				self.verified_by, self.verified_on = frappe.session.user, now_datetime()

		if self.status == "Rejected" and not self.rejection_reason:
			frappe.throw(_("Provide a Rejection Reason before rejecting an application."))

		# Converted is stamped only by Create Employee, which links the employee.
		before = self.get_doc_before_save()
		if (
			before
			and before.status == "Draft"
			and self.status not in ("Draft", "Rejected")
			and not self.flags.sending_for_verification
		):
			frappe.throw(
				_("Use Send for Verification: a Draft goes to HR's checks only with the candidate's signed consent."),
				title=_("Not Allowed"),
			)
		if self.status == "Converted" and not (before and before.status == "Converted"):
			frappe.throw(
				_("Use Create Employee on the Employee Setup tab. An application becomes Converted only when its employee is made."),
				title=_("Not Allowed"),
			)
		if before and before.status == "Converted" and self.status != "Converted":
			frappe.throw(_("This application is already Converted; its status cannot change."), title=_("Not Allowed"))

	def _check_duplicates(self):
		# PAN must be unique to a person, so an Active Employee already holding
		# this PAN is almost always a duplicate intake — stop the bleed at the door.
		# EXCEPTION: if this application is linked to the same Employee that
		# holds the PAN (existing-employee update scenario), the "duplicate" is
		# the employee themselves, not a separate person.
		if self.pan_number:
			existing_emp = frappe.db.exists(
				"Employee",
				{"pan_number": self.pan_number, "status": ("!=", "Left")},
			)
			if existing_emp and existing_emp != self.linked_employee:
				frappe.throw(
					_("PAN {0} is already used by Employee {1}. If this is a re-hire, please uninstall the old record or use a different PAN.").format(
						self.pan_number, existing_emp
					)
				)

		# Aadhaar belongs to one person, the same as PAN.
		if self.aadhaar_number:
			existing_emp = frappe.db.exists(
				"Employee",
				{"aadhaar_number": self.aadhaar_number, "status": ("!=", "Left")},
			)
			if existing_emp and existing_emp != self.linked_employee:
				frappe.throw(
					_("Aadhaar {0} is already used by Employee {1}.").format(
						"XXXX-XXXX-" + self.aadhaar_number[-4:], existing_emp
					)
				)

		# An email with an open application for the same target company should
		# block re-submission — typical when a candidate hits 'Submit' twice.
		# Again, applications already linked to the same Employee are an update
		# flow and are not duplicates of each other.
		if self.personal_email:
			open_dup = frappe.db.exists(
				"Employee Onboarding Application",
				{
					"personal_email": self.personal_email,
					"status": ("in", ("Pending Verification", "Verified")),
					"target_company": self.target_company or "",
					"name": ("!=", self.name or ""),
					"linked_employee": ("in", ("", None)),
				},
			)
			if open_dup and not self.linked_employee:
				frappe.throw(
					_("An onboarding application from {0} is already awaiting review ({1}). Please wait for HR to revert.").format(
						self.personal_email, open_dup
					)
				)

	def _apply_invite_token(self):
		"""If the submission carried a valid invite token, flag it as invited
		and apply the HR-locked role fields server-side.

		Token resolution order:
		  1. Draft-backed opaque token (current): the token is a random
		     48-char secret pointing at a Draft application that HR created
		     while generating the invite. ZERO data lives in the token/URL;
		     everything (names, email, company, designation, offer letter)
		     comes from the Draft row. The Draft is absorbed + deleted in
		     after_insert.
		  2. Legacy signed v2 / pipe tokens — links issued before the draft
		     flow keep working until they expire.

		The candidate can't tamper with role fields: in the draft flow they
		never leave the server; in the legacy flow the signature would break.

		An invalid/absent token just means this is a plain public submission —
		not an error."""
		if self.invited:
			return

		# (1) Draft-backed opaque token (the current invite flow).
		draft = (
			_resolve_invite_draft(self.invite_token, throw_on_expired=True)
			if self.invite_token
			else None
		)

		# (1b) HR filing a form for a candidate who has a Draft already: one record,
		# matched by the email. Not for a public visitor: an email address is no
		# proof of who sends the form, the link is (the page puts its token in the
		# submission itself).
		if not draft and self.status != "Draft" and self.personal_email and frappe.session.user != "Guest":
			draft = _resolve_invite_draft_by_email(self.personal_email)

		if draft and draft.name != self.name:
			self.invited = 1
			# Keep the audit trail even when the email fallback (not the token in
			# hand) is what matched the draft.
			if not self.invite_token and draft.invite_token:
				self.invite_token = draft.invite_token
			self.invite_email = draft.invite_email or draft.personal_email
			self.invite_expires_on = draft.invite_expires_on
			for f in HR_DRAFT_FIELDS:
				if draft.get(f):
					self.set(f, draft.get(f))
			for f in ("first_name", "middle_name", "last_name"):
				if draft.get(f) and not self.get(f):
					self.set(f, draft.get(f))
			self._started_before_offers = bool(draft.legacy_no_offer) and not draft.job_offer
			# Absorb the draft after WE are safely inserted (see after_insert).
			self._invite_draft_name = draft.name
			return

		# (2) Legacy signed tokens.
		if not self.invite_token:
			return
		parsed = _verify_invite_token(self.invite_token)
		if not parsed:
			return

		# no code issues these any more: a live one was sent before offers were required
		self._started_before_offers = True
		self.invited = 1
		self.invite_email = parsed.get("email") or self.invite_email
		self.invite_expires_on = parsed.get("expires_on") or self.invite_expires_on

		for src, attr in (
			("target_company", "target_company"),
			("target_designation", "target_designation"),
			("employment_type", "employment_type"),
		):
			val = parsed.get(src)
			if val:
				setattr(self, attr, val)

		# Names from the invite are used only as fallbacks — if the candidate
		# corrected them on the form (e.g. legal vs preferred name), respect that.
		for src, attr in (
			("first_name", "first_name"),
			("middle_name", "middle_name"),
			("last_name", "last_name"),
		):
			if parsed.get(src) and not self.get(attr):
				setattr(self, attr, parsed[src])

	def after_insert(self):
		"""Post-insert duties:
		  1. Count this SUCCESSFUL guest submission toward the daily rate
		     limits — counting here (not before_insert) means failed
		     validation attempts never burn the candidate's allowance.
		  2. If this came from a draft-backed invite, absorb the draft:
		     re-point its File attachments (offer letter) at this row, then
		     delete the placeholder so HR's list shows ONE live record."""
		_count_guest_submission(self)

		draft_name = getattr(self, "_invite_draft_name", None)
		if not draft_name or not frappe.db.exists("Employee Onboarding Application", draft_name):
			return
		try:
			# Files first — frappe.delete_doc would otherwise take the offer
			# letter File down with the draft.
			for file_name in frappe.get_all(
				"File",
				filters={
					"attached_to_doctype": "Employee Onboarding Application",
					"attached_to_name": draft_name,
				},
				pluck="name",
			):
				frappe.db.set_value(
					"File",
					file_name,
					{"attached_to_doctype": self.doctype, "attached_to_name": self.name},
					update_modified=False,
				)
			# the onboarding of the offer now points at this form, not the draft
			if self.get("employee_onboarding"):
				frappe.db.set_value(
					"Employee Onboarding", self.employee_onboarding, "onboarding_application", self.name
				)
			frappe.delete_doc(
				"Employee Onboarding Application",
				draft_name,
				ignore_permissions=True,
				force=True,
			)
		except Exception:
			frappe.log_error(
				title="Onboarding: invite draft absorption failed",
				message=frappe.get_traceback(),
			)


def _request_user_agent() -> str:
	"""Browser User-Agent of the current request, '' outside web context.
	Truncated defensively — UA strings are attacker-controlled input."""
	try:
		req = getattr(frappe.local, "request", None)
		if req is None:
			return ""
		return (req.headers.get("User-Agent") or "")[:500]
	except Exception:
		return ""


def _resolve_invite_draft(token: str, throw_on_expired: bool = False):
	"""Resolve an opaque invite token to its Draft application, or None.

	Tokens are 48-char random secrets (`frappe.generate_hash`) — unguessable,
	carry no data, and die with the draft. Expiry is checked against the
	draft's invite_expires_on; an expired-but-valid token throws (the
	candidate deserves a clear message) when throw_on_expired is set.
	"""
	if not token or len(token) < 32 or "|" in token or token.startswith("v2:"):
		return None
	name = frappe.db.get_value(
		"Employee Onboarding Application",
		{"invite_token": token, "status": "Draft"},
		"name",
	)
	if not name:
		return None
	draft = frappe.get_doc("Employee Onboarding Application", name)
	if draft.invite_expires_on and getdate(draft.invite_expires_on) < getdate():
		if throw_on_expired:
			frappe.throw(_("This invite link has expired. Please request a fresh link from HR."))
		return None
	return draft


def _resolve_invite_draft_by_email(email: str):
	"""Find a candidate's outstanding HR-staged Draft by email, for a form HR files.

	generate_invite_link_full keeps at most one Draft per email ("refresh, don't
	stack"), so there's never ambiguity about which draft to absorb. Only
	NON-expired Drafts qualify — an expired invite must not silently auto-absorb.
	"""
	email = (email or "").strip().lower()
	if not email:
		return None
	name = frappe.db.get_value(
		"Employee Onboarding Application",
		{"personal_email": email, "status": "Draft"},
		"name",
	)
	if not name:
		return None
	draft = frappe.get_doc("Employee Onboarding Application", name)
	if draft.invite_expires_on and getdate(draft.invite_expires_on) < getdate():
		return None
	return draft


# --------------------------------------------------------------- invite tokens
def _invite_secret() -> str:
	"""HMAC secret for LEGACY (v2 / pipe) invite tokens.

	Fail CLOSED: prefer an explicit ``onboarding_invite_secret``, else the
	site's ``encryption_key`` (always present on a real Frappe site). We do
	NOT fall back to a hardcoded constant — signing auth-bearing tokens under
	a publicly-known key would let anyone forge an "invited" submission
	(bypassing the per-email rate limit and setting HR-locked role fields).
	The v3 draft-backed tokens are random secrets resolved via the DB and do
	not use this at all, so this only guards the deprecated legacy path."""
	conf = frappe.local.conf
	secret = conf.get("onboarding_invite_secret") or conf.get("encryption_key")
	if not secret:
		frappe.throw(_("Onboarding invite signing secret is not configured for this site."))
	return secret


def _sign(payload: str) -> str:
	return hmac.new(_invite_secret().encode(), payload.encode(), sha256).hexdigest()[:32]


def _validity_days() -> int:
	configured = cint(frappe.db.get_single_value("HR Settings", "onboarding_invite_validity_days"))
	return configured or INVITE_DEFAULT_VALIDITY_DAYS


def _build_v2_token(payload: dict) -> str:
	"""Build a v2 invite token carrying the full HR-set prefill.

	Format: ``v2:<base64url(json)>.<sig>`` where sig = HMAC over the base64
	body. Compact JSON keys keep the URL short:
	  e=email, x=expires_on, f/m/l=first/middle/last name,
	  c=target_company, d=target_designation, et=employment_type.
	"""
	body_json = json.dumps(payload, separators=(",", ":"), sort_keys=True)
	body_b64 = base64.urlsafe_b64encode(body_json.encode("utf-8")).decode("ascii").rstrip("=")
	return f"v2:{body_b64}.{_sign(body_b64)}"


def _verify_v2_token(token: str):
	"""Verify a v2 invite token and return the JSON payload dict.
	Raises on expiry; returns None on any tamper / parse failure."""
	if not token or not token.startswith("v2:"):
		return None
	try:
		body_b64, sig = token[3:].rsplit(".", 1)
	except ValueError:
		return None
	if not hmac.compare_digest(sig, _sign(body_b64)):
		return None
	# Re-pad the base64 body before decoding (we stripped trailing '=').
	padded = body_b64 + ("=" * ((4 - len(body_b64) % 4) % 4))
	try:
		payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
	except (ValueError, json.JSONDecodeError):
		return None
	expires_on = payload.get("x")
	if expires_on and getdate(expires_on) < getdate():
		frappe.throw(_("This invite link has expired. Please request a fresh link from HR."))
	return payload


def _verify_invite_token(token: str):
	"""Return {email, expires_on, ...} on success. Recognises three token
	shapes, in order of preference:

	  1. v2:<b64>.<sig>      — new format, carries HR prefill
	  2. email|expiry|sig    — current format, just email + expiry
	  3. email|sig           — legacy, no expiry

	An invalid signature / parse failure returns None (silently — public
	submissions without a token are valid). An EXPIRED but otherwise
	well-formed token throws so the candidate sees a clear message.
	"""
	if not token:
		return None

	# v2 format
	if token.startswith("v2:"):
		payload = _verify_v2_token(token)
		if not payload:
			return None
		return {
			"email": (payload.get("e") or "").lower(),
			"expires_on": payload.get("x"),
			"first_name": payload.get("f"),
			"middle_name": payload.get("m"),
			"last_name": payload.get("l"),
			"target_company": payload.get("c"),
			"target_designation": payload.get("d"),
			"employment_type": payload.get("et"),
		}

	# legacy pipe formats
	parts = token.split("|")
	try:
		if len(parts) == 3:
			email, expires_on, sig = parts
			if not hmac.compare_digest(sig, _sign(f"{email}|{expires_on}")):
				return None
			if getdate(expires_on) < getdate():
				frappe.throw(_("This invite link has expired. Please request a fresh link from HR."))
			return {"email": email.lower(), "expires_on": expires_on}
		if len(parts) == 2:
			email, sig = parts
			if hmac.compare_digest(sig, _sign(email.lower())):
				return {"email": email.lower(), "expires_on": None}
	except (ValueError, AttributeError):
		return None
	return None


@frappe.whitelist()
def get_applicant_onboarding_prefill(job_applicant: str) -> dict:
	"""HR-only: resolve an Accepted Job Applicant into the fields the onboarding
	invite needs. Company / designation / employment type are pulled from the
	linked Job Opening; the designation on the applicant takes precedence if set.

	Returns a dict the Desk dialog pre-fills — HR can still edit before sending,
	which matters when the applicant has no Job Opening linked (company blank).
	"""
	frappe.only_for(HR_ROLES)
	ja = frappe.db.get_value(
		"Job Applicant",
		job_applicant,
		["applicant_name", "email_id", "designation", "job_title", "status"],
		as_dict=True,
	)
	if not ja:
		frappe.throw(_("Job Applicant {0} not found.").format(job_applicant))

	company = None
	designation = ja.designation
	employment_type = None
	if ja.job_title and frappe.db.exists("Job Opening", ja.job_title):
		opening = frappe.db.get_value(
			"Job Opening",
			ja.job_title,
			["company", "designation", "employment_type"],
			as_dict=True,
		)
		if opening:
			company = opening.company
			designation = designation or opening.designation
			employment_type = opening.employment_type

	# Split the applicant's full name into first / last for the Employee record.
	name = (ja.applicant_name or "").strip()
	parts = name.split()
	first_name = parts[0] if parts else ""
	last_name = " ".join(parts[1:]) if len(parts) > 1 else ""

	# Has an onboarding application already been created from this applicant /
	# this email? Surface it so HR doesn't double-invite.
	existing = frappe.db.get_value(
		"Employee Onboarding Application",
		{"personal_email": (ja.email_id or "").strip().lower(), "status": ("!=", "Rejected")},
		"name",
	)

	return {
		"first_name": first_name,
		"last_name": last_name,
		"personal_email": ja.email_id,
		"target_company": company,
		"target_designation": designation,
		"employment_type": employment_type,
		"applicant_status": ja.status,
		"existing_application": existing,
	}


@frappe.whitelist(methods=["POST"])
def send_for_verification(name: str) -> str:
	"""Walk-in: HR filled the Draft with the candidate on the desk. With the
	candidate's signed consent page attached, the application goes to HR's
	checks like any submitted form."""
	frappe.only_for(HR_ROLES)
	doc = frappe.get_doc("Employee Onboarding Application", name)
	doc.check_permission("write")
	if doc.status != "Draft":
		frappe.throw(_("Only a Draft can be sent for verification."))
	doc.take_consent_in_person()
	doc.status = "Pending Verification"
	doc.submitted_on = now_datetime()
	doc.flags.sending_for_verification = True
	doc.save()
	return doc.status


@frappe.whitelist(methods=["POST"])
def start_onboarding_from_offer(job_offer: str) -> str:
	"""The joining form of an accepted Job Offer: the open one, or a Draft filled from
	the offer with a fresh invite link. HR sends the link, or fills the form with the
	candidate at the desk."""
	frappe.only_for(HR_ROLES)
	offer = frappe.get_doc("Job Offer", job_offer)
	offer.check_permission("read")
	if offer.docstatus != 1 or offer.status != "Accepted":
		frappe.throw(_("Start onboarding from a submitted Job Offer that the candidate accepted."))
	if not (offer.applicant_email or "").strip():
		frappe.throw(_("The offer has no candidate email: add it to the Job Applicant first."))
	application = offer_flow.joining_form_for(offer).name
	# an offer accepted before the onboarding hub existed gets one now
	onboarding_hub.start(offer, application)
	return application


@frappe.whitelist()
def generate_invite_link_full(
	first_name: str,
	personal_email: str,
	target_company: str,
	target_designation: str,
	middle_name: str | None = None,
	last_name: str | None = None,
	employment_type: str | None = None,
	validity_days: int | None = None,
	send_email: int | bool = 0,
	offer_letter: str | None = None,
	job_applicant: str | None = None,
) -> dict:
	"""HR-only: refresh the DRAFT Employee Onboarding Application of the email and
	hand back an opaque invite link for the candidate. The draft is an accepted
	offer's (made on acceptance) or one started before offers were required; a new
	candidate is invited from their Job Offer, never from here.

	Privacy model (v3):
	  * The URL carries ONLY a random 48-char token — no names, no email, no
	    role. All prefill lives server-side on the Draft row, so browser
	    history / proxy logs / forwarded messages never leak candidate PII.
	  * HR-locked fields (company / designation / employment type / offer
	    letter) never leave the server at all; they're merged from the Draft
	    when the candidate submits.
	  * Regenerating for the same email REFRESHES the existing Draft (new
	    token, new expiry, updated fields) instead of stacking duplicates —
	    and instantly invalidates the previously-shared link.

	`offer_letter` is an optional /files URL (uploaded via the Desk dialog):
	the candidate downloads it through a token-gated endpoint, signs it, and
	uploads the signed copy under Documents (enforced by
	_validate_required_documents).
	"""
	frappe.only_for(HR_ROLES)
	first_name = (first_name or "").strip()
	personal_email = (personal_email or "").strip().lower()
	target_company = (target_company or "").strip()
	target_designation = (target_designation or "").strip()

	if not first_name:
		frappe.throw(_("First name is required to generate an invite."))
	if not personal_email or not EMAIL_RE.match(personal_email):
		frappe.throw(_("A valid candidate email is required."))
	if not target_company or not frappe.db.exists("Company", target_company):
		frappe.throw(_("Target Company is required and must exist."))
	if not target_designation or not frappe.db.exists("Designation", target_designation):
		frappe.throw(_("Target Designation is required and must exist."))
	if employment_type and not frappe.db.exists("Employment Type", employment_type):
		frappe.throw(_("Employment Type {0} does not exist.").format(employment_type))

	days = cint(validity_days) or _validity_days()
	expires_on = add_days(getdate(), days).isoformat()
	token = frappe.generate_hash(length=48)

	# One outstanding Draft per candidate email — refresh, don't stack.
	existing = frappe.db.get_value(
		"Employee Onboarding Application",
		{"personal_email": personal_email, "status": "Draft"},
		"name",
	)
	# A new joining form comes only from an accepted Job Offer (its Joining Form button).
	# Here a draft gets a fresh link: an offer's, or one started before offers were required.
	source = (
		frappe.db.get_value("Employee Onboarding Application", existing, ["job_offer", "legacy_no_offer"])
		if existing
		else None
	)
	if not source or not any(source):
		frappe.throw(
			_(
				"Invite a candidate from their accepted Job Offer: open the offer and use Joining Form, "
				"or Candidate Link before they accept."
			),
			title=_("Start from the job offer"),
		)
	draft = (
		frappe.get_doc("Employee Onboarding Application", existing)
		if existing
		else frappe.new_doc("Employee Onboarding Application")
	)
	draft.update(
		{
			"status": "Draft",
			"first_name": first_name,
			"middle_name": (middle_name or "").strip(),
			"last_name": (last_name or "").strip(),
			"personal_email": personal_email,
			"target_company": target_company,
			"target_designation": target_designation,
			"employment_type": employment_type or "",
			"invited": 1,
			"invite_email": personal_email,
			"invite_token": token,
			"invite_expires_on": expires_on,
		}
	)
	if offer_letter:
		draft.offer_letter = offer_letter
	# Remember the originating applicant so conversion can link the Employee back
	# to the Job Applicant (and trigger the Applicant/Offer -> Accepted cascade).
	if job_applicant and frappe.db.exists("Job Applicant", job_applicant):
		draft.job_applicant = job_applicant
	draft.save(ignore_permissions=True)

	# Bind the uploaded offer-letter File to the draft (keeps it private +
	# findable; after_insert re-points it to the live row on submission).
	if offer_letter:
		file_name = frappe.db.get_value(
			"File", {"file_url": offer_letter, "attached_to_name": ("in", ("", None))}, "name"
		)
		if file_name:
			frappe.db.set_value(
				"File",
				file_name,
				{
					"attached_to_doctype": "Employee Onboarding Application",
					"attached_to_name": draft.name,
					"is_private": 1,
				},
				update_modified=False,
			)

	# Opaque URL — the param name matches the web form's hidden field so it
	# auto-populates; the value is meaningless without our database.
	url = frappe.utils.get_url(f"/onboarding/new?invite_token={frappe.utils.quote(token)}")

	result = {
		"email": personal_email,
		"url": url,
		"expires_on": expires_on,
		"validity_days": days,
		"first_name": first_name,
		"middle_name": middle_name or "",
		"last_name": last_name or "",
		"target_company": target_company,
		"target_designation": target_designation,
		"employment_type": employment_type or "",
		"has_offer_letter": bool(offer_letter),
		"draft": draft.name,
		"sent": False,
	}

	if cint(send_email):
		_send_invite_email(result)
		result["sent"] = True

	return result


@frappe.whitelist(allow_guest=True)
def get_invite_prefill(token: str) -> dict:
	"""Guest endpoint for the public onboarding form: exchange a valid invite
	token for the candidate's prefill. Only the token holder can call this —
	equivalent trust to holding the emailed link itself — and the response is
	limited to what the candidate already knows about themselves plus the role
	labels HR chose. Sensitive role wiring stays server-side."""
	draft = _resolve_invite_draft(token, throw_on_expired=True)
	if not draft:
		frappe.throw(_("This invite link is invalid or has already been used."))
	fixed = {}
	if draft.job_offer:
		# the accepted offer fixed these: shown to the candidate, not editable
		offer = frappe.db.get_value("Job Offer", draft.job_offer, ["ctc", "currency"], as_dict=True) or {}
		fixed = {
			"from_offer": 1,
			"mobile_no": draft.mobile_no or "",
			"target_department": draft.target_department or "",
			"date_of_joining": frappe.format(draft.date_of_joining, {"fieldtype": "Date"})
			if draft.date_of_joining
			else "",
			"ctc": frappe.utils.fmt_money(offer.get("ctc"), currency=offer.get("currency"))
			if offer.get("ctc")
			else "",
		}
	return {
		"first_name": draft.first_name or "",
		"middle_name": draft.middle_name or "",
		"last_name": draft.last_name or "",
		"personal_email": draft.personal_email or "",
		"target_company": draft.target_company or "",
		"target_designation": draft.target_designation or "",
		"has_offer_letter": bool(draft.offer_letter),
		"expires_on": str(draft.invite_expires_on or ""),
		**fixed,
		**_onboarding_theme(draft.target_company),
	}


@frappe.whitelist(allow_guest=True)
def download_offer_letter(token: str):
	"""Guest, token-gated download of the offer letter HR attached to the
	invite draft. The File stays private; this endpoint is the only guest
	path to it, and it dies with the draft (i.e., once the candidate submits
	or the invite expires)."""
	draft = _resolve_invite_draft(token, throw_on_expired=True)
	if not draft or not draft.offer_letter:
		frappe.throw(_("No offer letter is available for this invite."))
	file_doc = frappe.get_doc("File", {"file_url": draft.offer_letter})
	frappe.local.response.filename = file_doc.file_name or "offer-letter.pdf"
	frappe.local.response.filecontent = file_doc.get_content()
	frappe.local.response.type = "download"


def _send_invite_email(payload: dict):
	"""Compose + queue the candidate-facing invite email. Pulled out so both
	generate_invite_link_full(send_email=1) and resend_invite_link share it."""
	candidate_name = " ".join(p for p in (payload.get("first_name"), payload.get("last_name")) if p) or _("Candidate")
	subject = _("Onboarding invitation — {0}").format(payload.get("target_company") or "")
	role_line = (
		_("Role: <b>{0}</b> at <b>{1}</b>.").format(
			payload.get("target_designation") or _("the role offered"),
			payload.get("target_company") or _("the company"),
		)
	)
	offer_line = (
		_("Your offer letter is available on the form — please download it, sign it, and upload the signed copy along with your documents.")
		if payload.get("has_offer_letter")
		else ""
	)
	message = _("""
		<p>Hello {name},</p>
		<p>Welcome! Please complete your onboarding form using the link below. {role_line}</p>
		<p>The link is valid through <b>{expires_on}</b>. Most fields are pre-filled — you only need to fill in your personal details, IDs and bank account. {offer_line}</p>
		<p><a href="{url}">{url}</a></p>
		<p>If you didn't expect this email, please ignore it.</p>
	""").format(
		name=candidate_name,
		role_line=role_line,
		expires_on=payload["expires_on"],
		url=payload["url"],
		offer_line=offer_line,
	)
	frappe.sendmail(recipients=[payload["email"]], subject=subject, message=message, now=False)


@frappe.whitelist()
def email_invite_link(email: str, url: str, expires_on: str | None = None) -> dict:
	"""HR-only: email an ALREADY-generated invite link (the exact URL shown in
	the result dialog) without minting a new token. Used by the "Email to
	Candidate" action so the copied link and the emailed link are identical."""
	frappe.only_for(HR_ROLES)
	email = (email or "").strip().lower()
	if not email or not EMAIL_RE.match(email):
		frappe.throw(_("A valid candidate email is required."))
	if not url:
		frappe.throw(_("No link to email."))
	_send_invite_email(
		{
			"email": email,
			"url": url,
			"expires_on": expires_on or "",
			"first_name": "",
			"last_name": "",
			"target_company": "",
			"target_designation": "",
		}
	)
	return {"sent": True, "email": email}


# --------------------------------------------------------------- convert glue
def setup_checks(doc) -> list[dict]:
	"""What must be true before Create Employee runs, in the order HR fixes it.
	Each row: label, ok, and what to do when it is not ok."""

	def row(label, ok, fix):
		return {"label": label, "ok": bool(ok), "fix": "" if ok else fix}

	return [
		offer_check(doc, row),
		row(
			_("Application Verified"),
			doc.status == "Verified",
			_("Tick the four checks on the HR Review tab, then click Mark Verified."),
		),
		row(_("Photo attached"), doc.photo, _("The candidate's photo is missing.")),
		row(
			_("PAN, Aadhaar, bank account and IFSC"),
			doc.pan_number and doc.aadhaar_number and doc.bank_ac_no and doc.ifsc_code,
			_("Fill the missing IDs on the first tab."),
		),
		row(_("Company and branch"), doc.target_company and doc.target_branch, _("Set the company and the branch.")),
		row(_("Date of joining"), doc.date_of_joining, _("Set the date of joining.")),
		row(_("Reports to"), doc.reports_to, _("Set who the employee reports to.")),
		row(_("Shift"), doc.shift_type, _("Set the shift.")),
		row(
			_("Salary structure and base amount"),
			doc.salary_structure and flt(doc.base) > 0,
			_("Set the salary structure and the base amount."),
		),
		row(_("Leave policy"), doc.leave_policy, _("Set the leave policy.")),
		earlier_pay_check(doc, row),
		*before_joining_check(doc, row),
	]


def offer_check(doc, row):
	"""The joiner comes through an accepted Job Offer whose requisition still has a place.
	A form started before offers were required joins without one, and says so."""
	if not doc.job_offer:
		if doc.get("legacy_no_offer"):
			return row(_("Job offer: none, the form was started before offers were required"), True, "")
		return row(
			_("Accepted job offer"),
			False,
			_("Make the joining form from an accepted Job Offer (requisition, opening, applicant, offer)."),
		)
	problem = offer_flow.joining_problem(doc.job_offer)
	return row(_("Accepted job offer with a free position"), not problem, problem)


def before_joining_check(doc, row):
	"""The onboarding's tasks marked required before the employee is created."""
	hub = doc.get("employee_onboarding")
	if doc.job_offer:
		hub = onboarding_hub.hub_of(doc.job_offer)
		if not hub or frappe.db.get_value("Employee Onboarding", hub, "docstatus") != 1:
			return [
				row(
					_("Before-joining tasks done"),
					False,
					_("The onboarding has not started. On Job Offer {0}, use Candidate > Joining Form.").format(
						doc.job_offer
					),
				)
			]
	if not hub:
		return []
	still_open = onboarding_hub.open_before_joining(hub)
	return [
		row(
			_("Before-joining tasks done"),
			not still_open,
			_("Still open on Employee Onboarding {0}: {1}.").format(hub, ", ".join(still_open)),
		)
	]


def tax_year_start(day):
	"""1 April of the Indian tax year the day falls in."""
	day = getdate(day)
	return getdate(f"{day.year if day.month >= 4 else day.year - 1}-04-01")


def earlier_pay_check(doc, row):
	"""Salary from an earlier employer since 1 April counts towards this year's tax, so it
	is asked of everyone joining after 1 April: the candidate answers on the form, HR
	enters the tax deducted and ticks that it was checked."""
	label = _("Earlier salary this tax year")
	if doc.date_of_joining and getdate(doc.date_of_joining) == tax_year_start(doc.date_of_joining):
		return row(label, True, "")
	if doc.earlier_pay_this_year == "No":
		return row(label, True, "")
	if doc.earlier_pay_this_year == "Yes":
		if flt(doc.earlier_taxable_earnings) <= 0:
			return row(label, False, _("Enter the salary the earlier employer paid since 1 April."))
		return row(
			label,
			doc.earlier_pay_checked,
			_("Enter the tax the earlier employer deducted (0 if none) and tick Earlier pay checked."),
		)
	return row(
		label,
		False,
		_("Answer 'Salary from another employer since 1 April?' on the first tab (ask the candidate)."),
	)


@frappe.whitelist()
def get_setup_checks(name: str) -> dict:
	"""HR-only: the checklist shown on the Employee Setup tab."""
	frappe.only_for(HR_ROLES)
	doc = frappe.get_doc("Employee Onboarding Application", name)
	doc.check_permission("read")
	checks = setup_checks(doc)
	return {"checks": checks, "ready": all(c["ok"] for c in checks), "status": doc.status}


@frappe.whitelist()
def create_employee(name: str) -> dict:
	"""HR-only: make the Employee from a verified application, with the login,
	salary, shift, leave policy and policy acknowledgements, in one go. Refused
	until every setup check passes."""
	from indian_hrms_compliance.hr.employee_setup import get_setup_defaults, setup_new_employee
	from indian_hrms_compliance.hr.joiner_gate import approved_path

	frappe.only_for(HR_ROLES)
	doc = frappe.get_doc("Employee Onboarding Application", name)
	doc.check_permission("write")
	if doc.status == "Converted":
		frappe.throw(_("This application is already Converted to Employee {0}.").format(doc.linked_employee))
	if doc.status == "Rejected":
		frappe.throw(_("This application was Rejected."))
	failing = [c for c in setup_checks(doc) if not c["ok"]]
	if failing:
		frappe.throw(
			_("Fix these first:") + "<br>" + "<br>".join(f"{c['label']}: {c['fix']}" for c in failing),
			title=_("Not Ready"),
		)

	months = cint(doc.probation_months)
	policies = [p.name for p in get_setup_defaults(doc.target_company).get("policies") or []]
	data = {
		"first_name": doc.first_name,
		"middle_name": doc.middle_name,
		"last_name": doc.last_name,
		"company": doc.target_company,
		"department": doc.target_department,
		"branch": doc.target_branch,
		"designation": doc.target_designation,
		"grade": doc.grade,
		"employment_type": doc.employment_type,
		"date_of_joining": doc.date_of_joining,
		"date_of_birth": doc.date_of_birth,
		"gender": doc.gender,
		"pan_number": doc.pan_number,
		"aadhaar_number": doc.aadhaar_number,
		"aadhaar_last_4": doc.aadhaar_last_4,
		"uan_number": doc.uan_number,
		"esic_ip_number": doc.esic_ip_number,
		# an account the candidate did not type waits for the employee's approval (mark_converted)
		**({field: doc.get(field) for field in ACCOUNT} if doc.bank_details_by == "Candidate" else {}),
		"reports_to": doc.reports_to,
		"leave_approver": doc.leave_approver,
		"expense_approver": doc.expense_approver,
		"shift_request_approver": doc.shift_request_approver,
		"default_shift": doc.shift_type,
		"salary_structure": doc.salary_structure,
		"base": doc.base,
		"income_tax_slab": doc.income_tax_slab,
		"payroll_effective_date": doc.date_of_joining,
		# this tax year's salary and tax from the earlier employer, as opening figures
		"taxable_earnings_till_date": flt(doc.earlier_taxable_earnings)
		if doc.earlier_pay_this_year == "Yes"
		else 0,
		"tax_deducted_till_date": flt(doc.earlier_tax_deducted) if doc.earlier_pay_this_year == "Yes" else 0,
		"leave_policy": doc.leave_policy,
		"leave_period": doc.leave_period,
		# On probation the confirmation is due after the months HR set; with no
		# probation the employee is confirmed on the joining date.
		"place_on_probation": 1 if months > 0 else 0,
		"probation_months": months,
		"final_confirmation_date": None if months > 0 else doc.date_of_joining,
		"create_user": cint(doc.create_user),
		"user_email": doc.personal_email,
		"send_welcome_email": cint(doc.send_welcome_email),
		"create_user_permission": 1,
		"policies_to_ack": policies,
		"job_applicant": doc.job_applicant,
		"job_offer": doc.job_offer,
		"job_requisition": doc.job_offer and frappe.db.get_value("Job Offer", doc.job_offer, "job_requisition"),
		"onboarding_application": doc.name,
	}
	# the one way a joiner becomes an Employee (hr/joiner_gate.py)
	with approved_path():
		return setup_new_employee(data)


def mark_converted(application: str, employee: str) -> list:
	"""Stamp the application Converted, link the created Employee, carry over
	application-only fields setup_new_employee doesn't take (emergency contact,
	address, photo), re-attach uploaded documents to the Employee, and write
	the DPDP consent row that closes the audit loop.

	Called by setup_new_employee when run from an application (create_employee).
	Returns what HR should know, in lines.
	"""
	if not application or not frappe.db.exists("Employee Onboarding Application", application):
		return []

	app = frappe.get_doc("Employee Onboarding Application", application)

	emp_updates = {}
	if app.emergency_contact_name:
		emp_updates["person_to_be_contacted"] = app.emergency_contact_name
	if app.emergency_contact_relation:
		emp_updates["relation"] = app.emergency_contact_relation
	if app.emergency_contact_phone:
		emp_updates["emergency_phone_number"] = app.emergency_contact_phone
	if app.current_address:
		emp_updates["current_address"] = app.current_address
	# Permanent address + the "same as current" convenience toggle. When the
	# candidate ticked it, _normalise already mirrored current->permanent on the
	# application; carry both so the Employee shows the same state. set_value
	# bypasses the validate hook (apply_address_copy_rules), so mirror explicitly.
	if app.get("same_as_current_address"):
		emp_updates["permanent_address_same_as_current"] = 1
		emp_updates["permanent_address"] = app.current_address
	elif app.permanent_address:
		emp_updates["permanent_address"] = app.permanent_address
	if app.photo:
		emp_updates["image"] = app.photo
		# HR ticked "Photo is recent + clear" before verifying, and the form
		# checked the face, so this counts as the employee's self photo.
		if app.photo_verified and frappe.get_meta("Employee").has_field("self_photo_checked"):
			emp_updates["self_photo_checked"] = 1
	# mobile_no is captured on the application but the setup page never carried it,
	# so it was being dropped on conversion — persist to Employee.cell_number (the
	# field Travel Request, Job Offer, the profile-change flow and PWA Profile read).
	if app.get("mobile_no"):
		emp_updates["cell_number"] = app.mobile_no
	emp_updates.update(_form_11_employee_values(app))
	if app.get("esic_ip_number") and not frappe.db.get_value("Employee", employee, "esic_ip_number"):
		emp_updates["esic_ip_number"] = app.esic_ip_number
	if emp_updates:
		frappe.db.set_value("Employee", employee, emp_updates)

	# Re-attach uploaded documents to the Employee as File records, so HR can
	# find them on the Employee form rather than chasing back to the application.
	_attach_documents_to_employee(app, employee)

	# Copy the candidate's documents child table onto Employee.documents (same
	# type + file + notes, Verified: HR verified the application), so the
	# structured list survives on the Employee form alongside the loose File
	# attachments above.
	_copy_documents_table_to_employee(app, employee)
	_copy_family_members_to_employee(app, employee)

	# Stamp the application before writing the consent row so the consent row
	# can reference the linked_employee in its audit trail.
	frappe.db.set_value(
		"Employee Onboarding Application",
		application,
		{
			"status": "Converted",
			"linked_employee": employee,
			"verified_by": app.verified_by or frappe.session.user,
			"verified_on": app.verified_on or now_datetime(),
		},
	)

	_record_dpdp_consent(app, employee)
	onboarding_hub.employee_joined(app.get("employee_onboarding"), employee)
	return _ask_for_the_account(app, employee)


def _ask_for_the_account(app, employee: str) -> list:
	"""The bank account HR typed for the candidate, or one on a form from before that was noted:
	a request the employee approves in the app, or the HR Head or Director with the employee's
	signed letter when there is no login that is surely theirs. An account the candidate gave is
	on the record already, and the employee is told which one."""
	from indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request import (
		raise_changes,
	)
	from indian_hrms_compliance.hr.doctype.hrms_task.hrms_task import _safe_pwa_notification

	if not app.bank_ac_no:
		return []
	if app.bank_details_by == "Candidate":
		login = frappe.db.get_value("Employee", employee, "user_id")
		if login:
			_safe_pwa_notification(
				to_user=login,
				message=_(
					"Your salary goes to the bank account ending {0}, from your joining form. If it is not "
					"yours, tell the HR Head or the Director now."
				).format(cstr(app.bank_ac_no)[-4:]),
				ref_type="Employee",
				ref_name=employee,
			)
		return []
	request = raise_changes(
		employee,
		[{"fieldname": field, "new_value": app.get(field)} for field in ACCOUNT if app.get(field)],
		reason=_("From the joining form {0}, where the candidate did not type it.").format(app.name),
		joining=True,
	)[0]
	cheque = next(
		(r.document for r in app.get("documents") or [] if r.document and "cheque" in cstr(r.document_type).lower()),
		None,
	)
	if cheque:
		# the request has its own File row: its approver may not see the joining form
		frappe.get_doc(
			{
				"doctype": "File",
				"file_url": cheque,
				"is_private": 1,
				"attached_to_doctype": request.doctype,
				"attached_to_name": request.name,
				"attached_to_field": "proof",
			}
		).insert(ignore_permissions=True)
		request.db_set("proof", cheque)
	return [
		_("The bank account waits for approval ({0}): the candidate did not type it, so {1} approves it.").format(
			request.name, _("the employee") if request.waits_for == "Employee" else _("the HR Head or Director")
		)
	]


def _form_11_employee_values(app) -> dict:
	"""PF Declaration (Form 11) details the candidate gave, as Employee field
	values. Only fields that exist on Employee and were actually answered."""
	meta = frappe.get_meta("Employee")
	values = {
		"father_or_husband_name": app.get("father_or_spouse_name"),
		"father_spouse_relation": app.get("father_spouse_relation"),
		"marital_status": app.get("marital_status"),
		"previous_pf_account_number": app.get("previous_pf_account_number"),
		"previous_employment_doj": app.get("previous_employment_doj"),
		"previous_employment_doe": app.get("previous_employment_doe"),
		"scheme_certificate_number": app.get("scheme_certificate_number"),
		"ppo_number": app.get("ppo_number"),
		"country_of_origin": app.get("country_of_origin"),
		"passport_number": app.get("passport_number"),
		"date_of_issue": app.get("passport_valid_from"),
		"valid_upto": app.get("passport_valid_upto"),
	}
	if app.get("has_previous_pf"):
		member = app.has_previous_pf == "Yes"
		values["earlier_epf_member"] = "Yes" if member else "No"
		values["earlier_eps_member"] = (app.get("earlier_eps_member") or "Yes") if member else "No"
	if app.get("is_international_worker"):
		values["is_international_worker"] = 1 if app.is_international_worker == "Yes" else 0
	return {f: v for f, v in values.items() if v not in (None, "") and meta.has_field(f)}


def _attach_documents_to_employee(app, employee: str):
	"""Each row in app.documents points at a File. Clone the File against the
	Employee so the candidate's uploads survive even if the application is
	purged (DPDP retention) and so HR sees them on the Employee form. The photo
	is cloned too: it becomes the Employee's image, which the employee can open
	only through a File attached to their own Employee record."""
	urls = [row.document for row in app.get("documents") or [] if row.document]
	if app.get("photo"):
		urls.append(app.photo)
	for file_url in urls:
		try:
			source = frappe.db.get_value(
				"File",
				{"file_url": file_url},
				["name", "file_name", "is_private"],
				as_dict=True,
			)
			if not source:
				continue
			# A second File row attached to Employee (Frappe doesn't enforce uniqueness on file_url).
			if frappe.db.exists(
				"File",
				{
					"attached_to_doctype": "Employee",
					"attached_to_name": employee,
					"file_url": file_url,
				},
			):
				continue
			frappe.get_doc(
				{
					"doctype": "File",
					"file_url": file_url,
					"file_name": source.file_name or (file_url.rsplit("/", 1)[-1]),
					"attached_to_doctype": "Employee",
					"attached_to_name": employee,
					"is_private": source.is_private or 0,
					"folder": "Home/Attachments",
				}
			).insert(ignore_permissions=True)
		except Exception:
			frappe.log_error(
				title="Onboarding: attach document to Employee failed",
				message=frappe.get_traceback(),
			)


def _copy_documents_table_to_employee(app, employee: str):
	"""Mirror app.documents onto Employee.documents (Employee Document) row-for-row.

	HR verified the application before converting it, so the documents arrive Verified.
	Uses low-level child-row inserts rather than a full emp.save(): by the time
	mark_converted runs the in_new_employee_setup flag is already cleared, so a
	save would re-fire the Employee activation hooks (leave setup, policy acks).
	Idempotent — a (document_type, attachment) pair already present is skipped, so
	re-running conversion never duplicates rows."""
	from indian_hrms_compliance.hr.doctype.employee_document_type.employee_document_type import (
		ensure_document_type,
	)

	if not frappe.get_meta("Employee").has_field("documents"):
		return  # sync_custom_fields hasn't run on this site yet
	src_rows = app.get("documents") or []
	if not src_rows:
		return

	table_filters = {
		"parent": employee,
		"parenttype": "Employee",
		"parentfield": "documents",
	}
	existing = {
		(r.document_type, r.attachment)
		for r in frappe.get_all(
			"Employee Document",
			filters=table_filters,
			fields=["document_type", "attachment"],
		)
	}
	idx = frappe.db.count("Employee Document", table_filters)
	verified_on = getdate(app.get("verified_on") or today())

	for row in src_rows:
		if not row.document:
			continue
		document_type = ensure_document_type(row.document_type or "Other")
		key = (document_type, row.document)
		if key in existing:
			continue
		idx += 1
		frappe.get_doc(
			{
				"doctype": "Employee Document",
				"parenttype": "Employee",
				"parent": employee,
				"parentfield": "documents",
				"idx": idx,
				"document_type": document_type,
				"attachment": row.document,
				"status": "Verified",
				"verified_on": verified_on,
				"remarks": row.get("notes"),
			}
		).db_insert()  # the files are attached to the Employee above, not to the row
		existing.add(key)


FAMILY_MEMBER_FIELDS = (
	"member_name", "relation", "date_of_birth", "residing_with_employee", "place_of_residence",
	"pf_nominee_share", "esic_nominee", "guardian_name", "guardian_relation", "address",
)


def _copy_family_members_to_employee(app, employee: str):
	"""Mirror app.family_members onto Employee.family_members (PF Form 2 /
	ESIC Form 1 source). Same low-level inserts as the documents table, and
	idempotent: nothing is copied if the Employee already has family rows."""
	if not frappe.get_meta("Employee").has_field("family_members"):
		return
	rows = app.get("family_members") or []
	table_filters = {"parent": employee, "parenttype": "Employee", "parentfield": "family_members"}
	if not rows or frappe.db.count("Employee Family Member", table_filters):
		return
	for idx, row in enumerate(rows, start=1):
		frappe.get_doc(
			{
				"doctype": "Employee Family Member",
				**table_filters,
				"idx": idx,
				**{f: row.get(f) for f in FAMILY_MEMBER_FIELDS},
			}
		).insert(ignore_permissions=True)


def _record_dpdp_consent(app, employee: str):
	"""Write a Data Consent row for STATUTORY_PAYROLL purpose — the lawful basis
	under which we will hold this person's PAN, UAN, bank details, etc. The
	consent submission timestamp + source IP are carried into the audit notes.
	Best-effort: a failure here does NOT block the conversion (logged only)."""
	if not frappe.db.exists("Data Consent Purpose", "STATUTORY_PAYROLL"):
		return  # DPDP layer not seeded on this site
	try:
		if frappe.db.exists(
			"Data Consent",
			{"employee": employee, "purpose": "STATUTORY_PAYROLL", "consent_status": "Granted"},
		):
			return
		consent = frappe.get_doc(
			{
				"doctype": "Data Consent",
				"employee": employee,
				"purpose": "STATUTORY_PAYROLL",
				"consent_version": app.consent_text_version or "1.0",
				"granted_on": (app.consent_timestamp and getdate(app.consent_timestamp)) or getdate(),
				"consent_method": "Web Form",
				"consent_status": "Granted",
				"notes": _("Captured at onboarding intake {0}. Source IP: {1}. Submitted at {2}.").format(
					app.name, app.consent_ip or _("not captured"), app.consent_timestamp or app.submitted_on or "?"
				),
			}
		)
		consent.insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(
			title="Onboarding: Data Consent write failed",
			message=frappe.get_traceback(),
		)


# --------------------------------------------------------------- guest hooks
GUEST_LIMIT_PER_EMAIL_PER_DAY = 1
GUEST_LIMIT_PER_IP_PER_DAY = 5
GUEST_RATE_WINDOW_SECONDS = 24 * 60 * 60


def before_guest_insert(doc, method=None):
	"""Hook target for the public Web Form. Applies the rate limit BEFORE the
	doc-level validate() runs so a bot can't burn cycles on validation.
	Wired via hooks.py doc_events."""
	if frappe.session.user != "Guest" or doc.flags.from_offer_acceptance:
		return
	_rate_limit_guest_submission(doc)


def _is_invited_submission(doc) -> bool:
	"""True when the submission carries a live HR-issued draft token whose
	email matches the submitted email. An invite is explicit authorization —
	the public per-email throttle must not apply to it (a failed validation
	retry or an HR re-invite on the same day are both legitimate). True
	duplicates are still blocked by _check_duplicates, and the per-IP limit
	below still curbs abuse."""
	if not doc.invite_token:
		return False
	try:
		draft = _resolve_invite_draft(doc.invite_token)
	except Exception:
		return False
	if not draft:
		return False
	draft_email = (draft.personal_email or draft.invite_email or "").strip().lower()
	return bool(draft_email) and draft_email == (doc.personal_email or "").strip().lower()


def _rate_limit_guest_submission(doc):
	"""CHECK-ONLY throttle: one successful submission per email per day, five
	per source IP per day (Redis-backed, 24h TTL). The counters are
	incremented in after_insert (_count_guest_submission) so a submission
	that FAILS validation never burns the candidate's daily allowance —
	that asymmetry is what previously locked out candidates who fixed a
	form error and retried."""
	cache = frappe.cache
	invited = _is_invited_submission(doc)

	email_key = (doc.personal_email or "").strip().lower()
	if email_key and not invited:
		ckey = f"onboarding-rl:email:{email_key}"
		if cint(cache.get_value(ckey, expires=True)) >= GUEST_LIMIT_PER_EMAIL_PER_DAY:
			frappe.throw(
				_("An application from this email was already submitted today. Please reach out to HR if you need to update it."),
				title=_("Already Submitted"),
			)

	ip = getattr(frappe.local, "request_ip", None) or ""
	if ip:
		ikey = f"onboarding-rl:ip:{ip}"
		if cint(cache.get_value(ikey, expires=True)) >= GUEST_LIMIT_PER_IP_PER_DAY:
			frappe.throw(
				_("Too many submissions from this network in a short time. Please try again later."),
				title=_("Rate Limited"),
			)


def _count_guest_submission(doc):
	"""Record a SUCCESSFUL guest submission against the daily limits. Called
	from after_insert — by then every validator has passed and the row is in."""
	if frappe.session.user != "Guest" or doc.flags.from_offer_acceptance:
		return
	cache = frappe.cache
	email_key = (doc.personal_email or "").strip().lower()
	if email_key:
		ckey = f"onboarding-rl:email:{email_key}"
		cache.set_value(
			ckey, cint(cache.get_value(ckey, expires=True)) + 1, expires_in_sec=GUEST_RATE_WINDOW_SECONDS
		)
	ip = getattr(frappe.local, "request_ip", None) or ""
	if ip:
		ikey = f"onboarding-rl:ip:{ip}"
		cache.set_value(
			ikey, cint(cache.get_value(ikey, expires=True)) + 1, expires_in_sec=GUEST_RATE_WINDOW_SECONDS
		)
