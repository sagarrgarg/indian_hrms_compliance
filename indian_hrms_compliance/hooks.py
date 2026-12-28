import frappe

from indian_hrms_compliance.hr.employee_records import NO_COMPANY as _NO_COMPANY
from indian_hrms_compliance.hr.employee_records import OWN as _OWN
from indian_hrms_compliance.hr.employee_records import TEAM as _TEAM

app_name = "indian_hrms_compliance"
app_title = "Indian HRMS & Compliance"
app_publisher = "Frappe Technologies Pvt. Ltd."
app_description = "Modern HR and Payroll Software"
app_email = "contact@frappe.io"
app_license = "GNU General Public License (v3)"
required_apps = ["frappe/erpnext"]
source_link = "http://github.com/frappe/indian_hrms_compliance"

add_to_apps_screen = [
	{
		"name": "indian_hrms_compliance",
		"logo": "/assets/indian_hrms_compliance/images/frappe-hr-logo.svg",
		"title": "Indian HRMS & Compliance",
		# v16 serves the desk at /desk (it redirects /app there); v15 at /app
		"route": ("/desk" if int(frappe.__version__.split(".")[0]) >= 16 else "/app") + "/hr-command-centre",
		"has_permission": "indian_hrms_compliance.hr.utils.check_app_permission",
	}
]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/indian_hrms_compliance/css/indian_hrms_compliance.css"
app_include_js = [
	"indian_hrms_compliance.bundle.js",
]
app_include_css = "indian_hrms_compliance.bundle.css"

# website

# include js, css files in header of web template
# web_include_css = "/assets/indian_hrms_compliance/css/indian_hrms_compliance.css"
# web_include_js = "/assets/indian_hrms_compliance/js/indian_hrms_compliance.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "indian_hrms_compliance/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
doctype_js = {
	"Employee": [
		"public/js/erpnext/employee.js",
		"public/js/employee_accountability.js",
		# last: it locks the fields the scripts before it set up
		"public/js/employee_change_request.js",
	],
	"Job Offer": "public/js/erpnext/job_offer.js",
	"Full and Final Statement": "public/js/full_and_final_phase4.js",
	"Company": "public/js/erpnext/company.js",
	"Designation": "public/js/erpnext/designation.js",
	"Department": ["public/js/erpnext/department.js", "public/js/department_governance.js"],
	"Timesheet": "public/js/erpnext/timesheet.js",
	"Payment Entry": "public/js/erpnext/payment_entry.js",
	"Journal Entry": "public/js/erpnext/journal_entry.js",
	"Delivery Trip": "public/js/erpnext/delivery_trip.js",
	"Bank Transaction": "public/js/erpnext/bank_transaction.js",
	"PF ECR Filing": ["public/js/pf_ecr_filing.js", "public/js/filed_return.js"],
	"ESI Monthly Contribution": ["public/js/esi_monthly_contribution.js", "public/js/filed_return.js"],
	"ESI Half Yearly Return": ["public/js/esi_half_yearly_return.js", "public/js/filed_return.js"],
	"TDS Return Form 24Q": ["public/js/tds_return_form_24q.js", "public/js/filed_return.js"],
	"Professional Tax Return": ["public/js/professional_tax_return.js", "public/js/filed_return.js"],
	"LWF Return": ["public/js/lwf_return.js", "public/js/filed_return.js"],
	"Compliance Filing": "public/js/compliance_filing.js",
	"Compliance Return Definition": "public/js/compliance_return_definition.js",
	"Standing Orders": "public/js/standing_orders.js",
	"Works Committee": "public/js/works_committee.js",
	"Gig Platform Worker": "public/js/gig_platform_worker.js",
	"OSH Annual Return Form 26": "public/js/osh_annual_return_form_26.js",
	"Grievance Redressal Committee": "public/js/grievance_redressal_committee.js",
}
# Phase 6E — Company form gets an extra JS for Labour Code applicability check.
# Appended outside the dict literal to avoid clobbering the Company entry from
# erpnext/company.js if a downstream patch also touches it.
doctype_js["Company"] = ["public/js/erpnext/company.js", "public/js/labour_code_company_check.js"]

# Phase 6D — DPDP form scripts (append-only).
doctype_js["Data Consent"] = "public/js/data_consent.js"
doctype_js["Data Erasure Request"] = "public/js/data_erasure_request.js"
doctype_js["DPDP Compliance Profile"] = "public/js/dpdp_compliance_profile.js"

# Cadence — shared "Generate rows / Preview dates" helpers for any doctype that
# carries a `cadence_schedule` child table. Appended as a list so the existing
# CRD script is preserved.
doctype_js["Compliance Return Definition"] = [
	"public/js/compliance_return_definition.js",
	"public/js/cadence_schedule.js",
]
doctype_js["HRMS Task"] = ["public/js/cadence_schedule.js", "public/js/hrms_task.js"]
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

calendars = ["Leave Application"]

# Generators
# ----------

# automatically create page for each record of this doctype
website_generators = ["Job Opening"]

website_route_rules = [
	{"from_route": "/indian_hrms_compliance/<path:app_path>", "to_route": "indian_hrms_compliance"},
	{"from_route": "/hr/<path:app_path>", "to_route": "roster"},
]
# Jinja
# ----------

# add methods and filters to jinja environment
jinja = {
	"methods": [
		"indian_hrms_compliance.compat.money_in_words",
	],
}

# Installation
# ------------

# before_install = "indian_hrms_compliance.install.before_install"
after_install = "indian_hrms_compliance.install.after_install"
after_migrate = [
	"indian_hrms_compliance.utils.settings.seed_missing_defaults",
	"indian_hrms_compliance.setup.sync_custom_fields",
	"indian_hrms_compliance.setup.sync_india_compliance_fields",
	"indian_hrms_compliance.setup.add_indexes",
	"indian_hrms_compliance.setup.seed_letter_templates",
	"indian_hrms_compliance.setup.seed_grievance_types",
	"indian_hrms_compliance.setup.reconcile_attendance_request_status",
	"indian_hrms_compliance.setup.reconcile_hrms_task_risk_tiers",
	"indian_hrms_compliance.setup.backfill_reports_to_from_heads",
	"indian_hrms_compliance.setup.seed_governance_profile",
	"indian_hrms_compliance.setup.seed_backdated_attendance_role",
	"indian_hrms_compliance.setup.seed_hiring_roles",
	"indian_hrms_compliance.hr.doctype.compliance_type.compliance_type.seed",
	# the roles above exist: HR Settings names who approves what
	"indian_hrms_compliance.hr.approvers.seed",
	# old virtual records get their link to the real employee (needs sync_custom_fields first)
	"indian_hrms_compliance.hr.virtual_employee.link_virtual_records",
	"indian_hrms_compliance.setup.apply_property_setters",
	"indian_hrms_compliance.hr.employee_access.hide_private_fields",
	"indian_hrms_compliance.compat.hide_half_day_holidays",
	"indian_hrms_compliance.compat.prune_missing_workspace_links",
	"indian_hrms_compliance.regional.india.tax_defaults.seed_all",
	"indian_hrms_compliance.setup.update_select_perm_after_install",
	"indian_hrms_compliance.payroll.salary_component_accounts.backfill",
	"indian_hrms_compliance.overrides.company.ensure_hr_default_accounts_backfill",
]

setup_wizard_complete = "indian_hrms_compliance.subscription_utils.update_erpnext_access"

# Uninstallation
# ------------

before_uninstall = "indian_hrms_compliance.uninstall.before_uninstall"
# after_uninstall = "indian_hrms_compliance.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "indian_hrms_compliance.utils.before_app_install"
after_app_install = "indian_hrms_compliance.setup.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

before_app_uninstall = "indian_hrms_compliance.setup.before_app_uninstall"
# after_app_uninstall = "indian_hrms_compliance.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "indian_hrms_compliance.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

permission_query_conditions = {
	"HRMS Policy": "indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy.get_permission_query_conditions",
	"HRMS Notice": "indian_hrms_compliance.hr.doctype.hrms_notice.hrms_notice.get_permission_query_conditions",
	"Employee Policy Acknowledgement": "indian_hrms_compliance.hr.doctype.employee_policy_acknowledgement.employee_policy_acknowledgement.get_permission_query_conditions",
	"Goal": "indian_hrms_compliance.overrides.goal.get_permission_query_conditions",
	"Monthly Score": "indian_hrms_compliance.hr.doctype.monthly_score.monthly_score.get_permission_query_conditions",
	"POSH Complaint": "indian_hrms_compliance.overrides.posh_access.posh_complaint_query",
	"Job Requisition": "indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.get_permission_query_conditions",
	"Job Opening": "indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.opening_query_conditions",
	"Job Applicant": "indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.applicant_query_conditions",
	"Employee Profile Change Request": "indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request.get_permission_query_conditions",
	"PWA Notification": "indian_hrms_compliance.hr.employee_access.notification_conditions",
	# HR, and whoever looks after it
	"Compliance Filing": "indian_hrms_compliance.hr.compliance_owner.filing_conditions",
	"Company Document": "indian_hrms_compliance.hr.compliance_owner.document_conditions",
	# their own, or their team's, whatever User Permissions the login has
	**{
		doctype: "indian_hrms_compliance.hr.employee_access.query_conditions"
		for doctype in {**_OWN, **_TEAM, **_NO_COMPANY}
	},
	# an exit HR raised is kept from the person until it is approved
	"Exit Request": "indian_hrms_compliance.hr.doctype.exit_request.exit_request.query_conditions",
}

has_permission = {
	"HRMS Policy": "indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy.has_permission",
	"HRMS Notice": "indian_hrms_compliance.hr.doctype.hrms_notice.hrms_notice.has_permission",
	"Employee Policy Acknowledgement": "indian_hrms_compliance.hr.doctype.employee_policy_acknowledgement.employee_policy_acknowledgement.has_permission",
	"Monthly Score": "indian_hrms_compliance.hr.doctype.monthly_score.monthly_score.has_permission",
	"POSH Complaint": "indian_hrms_compliance.overrides.posh_access.posh_complaint_has_permission",
	# Row-level teeth for Task Instances — query conditions only scope reads, so
	# without this an Employee could save any other employee's Task Instance.
	"Goal": "indian_hrms_compliance.overrides.goal.has_permission",
	# a Hiring Manager sees their own part of the org chart only
	"Job Requisition": "indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.has_permission",
	"Job Opening": "indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.opening_has_permission",
	"Job Applicant": "indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.applicant_has_permission",
	"Employee Profile Change Request": "indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request.has_permission",
	"PWA Notification": "indian_hrms_compliance.hr.employee_access.notification_permission",
	"Compliance Filing": "indian_hrms_compliance.hr.compliance_owner.has_permission",
	"Company Document": "indian_hrms_compliance.hr.compliance_owner.has_permission",
	**{
		doctype: "indian_hrms_compliance.hr.employee_access.has_permission"
		for doctype in {**_OWN, **_TEAM, **_NO_COMPANY}
	},
	"Exit Request": "indian_hrms_compliance.hr.doctype.exit_request.exit_request.has_permission",
	# the papers on an Employee record are as private as its private fields
	"File": "indian_hrms_compliance.hr.employee_access.file_permission",
}

extend_bootinfo = "indian_hrms_compliance.boot.extend_bootinfo"

# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

has_upload_permission = {"Employee": "erpnext.setup.doctype.employee.employee.has_upload_permission"}

# DocType Class
# ---------------
# Custom naming-series tokens — adds .FY. (fiscal year) support to naming series.
naming_series_variables = {
	"FY": "indian_hrms_compliance.utils.naming.get_fiscal_year",
}

# Override standard doctype classes

override_doctype_class = {
	"Employee": "indian_hrms_compliance.overrides.employee_master.EmployeeMaster",
	"Timesheet": "indian_hrms_compliance.overrides.employee_timesheet.EmployeeTimesheet",
	"Payment Entry": "indian_hrms_compliance.overrides.employee_payment_entry.EmployeePaymentEntry",
	"Project": "indian_hrms_compliance.overrides.employee_project.EmployeeProject",
}

# Request Events
# --------------
# A list filter on an unknown dotted field crashed Frappe's list API with
# AttributeError (500); the guard turns it into a clean 417 naming the filter.
before_request = [
	"indian_hrms_compliance.overrides.reportview_guard.install",
	"indian_hrms_compliance.hr.addresses.install",
]
after_request = ["indian_hrms_compliance.hr.addresses.name_people"]
before_job = ["indian_hrms_compliance.hr.addresses.install"]

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"*": {"validate": "indian_hrms_compliance.hr.employee_access.guard_company"},
	# the papers of an employee change stay what the approver saw. Before validate, which
	# already moves the file on the disk
	"File": {
		"before_validate": "indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request.guard_paper",
		"on_trash": [
			"indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request.guard_paper",
			"indian_hrms_compliance.hr.employee_papers.guard_file",
		],
	},
	"User": {
		"validate": [
			"erpnext.setup.doctype.employee.employee.validate_employee_role",
			"indian_hrms_compliance.overrides.employee_master.update_approver_user_roles",
			"indian_hrms_compliance.hr.people.name_instead_of_address",
		],
		"on_update": [
			# a disabled login hands its onboarding tasks on
			"indian_hrms_compliance.hr.onboarding_hub.on_user_update",
			# whoever becomes HR is not kept to their own Employee record any more
			"indian_hrms_compliance.hr.hr_logins.on_user_update",
		],
	},
	"Company": {
		"validate": "indian_hrms_compliance.overrides.company.validate_default_accounts",
		"after_insert": "indian_hrms_compliance.payroll.salary_component_accounts.ensure_company_rows",
		"on_update": [
			"indian_hrms_compliance.overrides.company.make_company_fixtures",
			"indian_hrms_compliance.overrides.company.set_default_hr_accounts",
			"indian_hrms_compliance.overrides.compliance_calendar.seed_compliance_return_definitions",
		],
		"on_trash": "indian_hrms_compliance.overrides.company.handle_linked_docs",
	},
	"Salary Component": {
		"validate": "indian_hrms_compliance.payroll.salary_component_accounts.ensure_component_rows",
	},
	"Holiday List": {
		"validate": "indian_hrms_compliance.compat.neutralise_half_day_holidays",
		"on_update": "indian_hrms_compliance.utils.holiday_list.invalidate_cache",
		"on_trash": "indian_hrms_compliance.utils.holiday_list.invalidate_cache",
	},
	"Fiscal Year": {
		"after_insert": [
			"indian_hrms_compliance.payroll.doctype.payroll_period.payroll_period.create_national_payroll_period_from_fiscal_year",
			"indian_hrms_compliance.hr.leave_period_setup.create_leave_period_from_fiscal_year",
		],
	},
	"Timesheet": {"validate": "indian_hrms_compliance.hr.utils.validate_active_employee"},
	"Payment Entry": {
		"validate": [
			"indian_hrms_compliance.overrides.full_and_final_extension.refuse_payment_outside_statement",
			"indian_hrms_compliance.erp_sync.claims.guard_payment",
		],
		"on_submit": [
			"indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.update_payment_for_expense_claim",
			"indian_hrms_compliance.overrides.employee_payment_entry.update_paid_amounts",
		],
		"on_cancel": [
			"indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.update_payment_for_expense_claim",
			"indian_hrms_compliance.overrides.employee_payment_entry.update_paid_amounts",
		],
		"on_update_after_submit": "indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.update_payment_for_expense_claim",
	},
	# claims that a company's own ERP books and pays
	"Expense Claim": {
		event: f"indian_hrms_compliance.erp_sync.claims.{event}"
		for event in ("before_submit", "on_submit", "before_cancel", "on_cancel", "on_trash")
	},
	"Unreconcile Payment": {
		"on_submit": "indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.update_payment_for_expense_claim",
	},
	"Journal Entry": {
		"validate": [
			"indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.validate_expense_claim_in_jv",
			"indian_hrms_compliance.erp_sync.claims.guard_payment",
		],
		"before_submit": "indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip.validate_payroll_payment_not_exceeding_net",
		"on_submit": [
			"indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.update_payment_for_expense_claim",
			"indian_hrms_compliance.hr.doctype.full_and_final_statement.full_and_final_statement.update_full_and_final_statement_status",
			"indian_hrms_compliance.payroll.doctype.salary_withholding.salary_withholding.update_salary_withholding_payment_status",
			"indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip.mark_salary_slips_paid_on_payment",
		],
		"on_update_after_submit": "indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.update_payment_for_expense_claim",
		"on_cancel": [
			"indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip.revert_salary_slips_on_payment_cancel",
			"indian_hrms_compliance.hr.doctype.expense_claim.expense_claim.update_payment_for_expense_claim",
			"indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip.unlink_ref_doc_from_salary_slip",
			"indian_hrms_compliance.hr.doctype.full_and_final_statement.full_and_final_statement.update_full_and_final_statement_status",
			"indian_hrms_compliance.payroll.doctype.salary_withholding.salary_withholding.update_salary_withholding_payment_status",
		],
		"on_trash": "indian_hrms_compliance.payroll.doctype.salary_slip.salary_slip.revert_salary_slips_on_payment_cancel",
	},
	"Loan": {"validate": "indian_hrms_compliance.hr.utils.validate_loan_repay_from_salary"},
	"Department": {
		"validate": [
			"indian_hrms_compliance.overrides.org_tree.validate_department_head",
			"indian_hrms_compliance.hr.approval_lines.check_department",
		],
		"on_update": "indian_hrms_compliance.overrides.org_tree.propagate_department_head",
	},
	"Employee": {
		# a new employee comes only from Create Employee on an onboarding application
		"before_insert": "indian_hrms_compliance.hr.joiner_gate.guard_employee_insert",
		# an employee is changed by an approved request, never by a save (hr/employee_lock.py)
		"before_validate": "indian_hrms_compliance.hr.employee_lock.guard_employee",
		"before_rename": "indian_hrms_compliance.hr.employee_lock.guard_rename",
		"validate": [
			# a virtual record is its real employee's person: identity copied, link fixed
			"indian_hrms_compliance.hr.virtual_employee.keep_virtual_identity",
			# the onboarding's tasks required before the employee is made (hr/onboarding_hub.py)
			"indian_hrms_compliance.hr.onboarding_hub.check_before_joining",
			"indian_hrms_compliance.hr.joiner_gate.keep_hired_through",
			"indian_hrms_compliance.hr.people.refuse_address_as_name",
			"indian_hrms_compliance.overrides.employee_master.validate_statutory_id_formats",
			"indian_hrms_compliance.overrides.employee_master.validate_unique_statutory_person",
			"indian_hrms_compliance.overrides.employee_master.validate_person_data_consistency",
			"indian_hrms_compliance.overrides.employee_master.auto_set_primary_employer",
			"indian_hrms_compliance.overrides.employee_master.validate_single_primary_employer",
			"indian_hrms_compliance.overrides.employee_master.validate_virtual_employee",
			"indian_hrms_compliance.overrides.employee_master.validate_branch_required",
			"indian_hrms_compliance.hr.doctype.employee_family_member.employee_family_member.validate_family_members",
			"indian_hrms_compliance.hr.doctype.employee_document.employee_document.validate_documents",
			# the copies on the Documents tab and the table below them (hr/employee_papers.py)
			"indian_hrms_compliance.hr.employee_papers.keep_papers",
			"indian_hrms_compliance.overrides.employee_master.validate_approver_company",
			"indian_hrms_compliance.overrides.accountability_lifecycle.block_status_change_if_accountability_pending",
			"indian_hrms_compliance.overrides.employee_master.auto_set_probation_schedule",
			"indian_hrms_compliance.overrides.employee_master.apply_biometric_id_rules",
			"indian_hrms_compliance.overrides.employee_master.apply_address_copy_rules",
			"indian_hrms_compliance.overrides.labour_code_uan.validate_uan_aadhaar_linking",
			"indian_hrms_compliance.overrides.org_tree.validate_scoped_designation",
			"indian_hrms_compliance.overrides.org_tree.derive_reports_to",
			# 'Attendance not tracked' pays a full month without attendance: HR Manager only
			"indian_hrms_compliance.hr.untracked.guard_employee",
			"indian_hrms_compliance.overrides.org_tree.validate_reports_to_company",
			# nobody decides for somebody who decides for them, over any number of people
			"indian_hrms_compliance.hr.approval_lines.check_employee",
			# a photo changed outside the self photo flows must be taken again in the app
			"indian_hrms_compliance.hr.self_photo.reset_on_image_change",
		],
		"on_update": [
			"indian_hrms_compliance.hr.virtual_employee.follow_original",
			# whoever left cannot sign in, and is signed out
			"indian_hrms_compliance.overrides.employee_master.close_login",
			"indian_hrms_compliance.overrides.employee_master.update_approver_role",
			"indian_hrms_compliance.overrides.employee_master.auto_assign_leave_policy_on_activation",
			"indian_hrms_compliance.overrides.employee_master.enroll_in_active_policies_on_activation",
			"indian_hrms_compliance.overrides.employee_master.publish_update",
			# someone who stops being active hands their onboarding tasks on
			"indian_hrms_compliance.hr.onboarding_hub.on_employee_update",
			# since when the record has its login, and its approved bank account
			"indian_hrms_compliance.hr.employee_lock.remember",
		],
		"after_insert": [
			"indian_hrms_compliance.overrides.employee_master.update_job_applicant_and_offer",
			"indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.on_employee_joined",
			# a draft KRA Assignment with the work of the designation, for HR to complete
			"indian_hrms_compliance.hr.work.draft_for_joiner",
		],
		"on_trash": [
			"indian_hrms_compliance.overrides.employee_master.update_employee_transfer",
			"indian_hrms_compliance.hr.onboarding_hub.undo_joining",
			"indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request.delete_with_employee",
		],
		"after_delete": [
			"indian_hrms_compliance.overrides.employee_master.publish_update",
			"indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.on_employee_deleted",
		],
	},
	"Project": {"validate": "indian_hrms_compliance.controllers.employee_boarding_controller.update_employee_boarding_status"},
	"Task": {"on_update": "indian_hrms_compliance.controllers.employee_boarding_controller.update_task"},
	"Job Applicant": {
		"validate": "indian_hrms_compliance.overrides.job_applicant.detect_internal_applicant",
	},
	"Employee Onboarding Application": {
		"before_insert": "indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application.before_guest_insert",
		"validate": "indian_hrms_compliance.hr.people.refuse_address_as_name",
	},
	# When a check-in is recorded (manual, biometric import, or PWA), every HR
	# viewer of the Org Attendance roll-call should see the bucket shift.
	"Employee Checkin": {
		# a punch from the phone counts only for yourself, now, on a shift that allows the
		# phone, with your location (SOP HR-03); HR and punch machines are not touched
		"validate": "indian_hrms_compliance.hr.phone_punch.guard_checkin",
		"on_trash": "indian_hrms_compliance.hr.phone_punch.guard_checkin_delete",
		"after_insert": [
			"indian_hrms_compliance.api.publish_org_attendance_refetch",
			# Straggler biometric punches for an already-Absent older day trigger a
			# one-shot recompute/repost so late syncs self-heal without a watermark.
			"indian_hrms_compliance.hr.doctype.employee_checkin.employee_checkin.heal_late_checkin",
		],
	},
	# Leave Application approved/cancelled also moves an employee between the
	# on_leave and not_yet_in / in_now buckets.
	"Leave Application": {
		"on_update_after_submit": "indian_hrms_compliance.api.publish_org_attendance_refetch",
		"on_submit": "indian_hrms_compliance.api.publish_org_attendance_refetch",
		# days a submitted salary slip has paid are closed (SOP HR-03)
		"before_submit": "indian_hrms_compliance.hr.attendance_lock.guard_leave_application",
		"before_cancel": "indian_hrms_compliance.hr.attendance_lock.guard_leave_application",
	},
	# Back-dated attendance requests beyond the HR-Settings months threshold can
	# only be submitted by an HRMS Master Manager (the configured approval role).
	# after_insert notifies the reporting manager a new request awaits action —
	# Attendance Request has no approver field so it lacks the Leave/Expense/Shift
	# mixin's notify_approver.
	"Attendance Request": {
		"after_insert": "indian_hrms_compliance.api.notify_approver_of_new_request",
		"before_submit": [
			"indian_hrms_compliance.hr.request_approvers.forbid_own_decision",
			"indian_hrms_compliance.overrides.attendance_backdated.guard_attendance_request",
			"indian_hrms_compliance.hr.attendance_lock.guard_attendance_request",
		],
		"before_cancel": "indian_hrms_compliance.hr.attendance_lock.guard_attendance_request",
	},
	# Employee Advance likewise lacks the approver-notify mixin — tell the
	# approver when a fresh one is raised. (An Exit Request notifies its own.)
	"Employee Advance": {
		"after_insert": "indian_hrms_compliance.api.notify_approver_of_new_request",
	},
	# Marked Attendance (scheduler overnight + HR mid-day) flips an employee
	# between Present / Absent / On Leave on the past-date roll-call.
	"Attendance": {
		"before_submit": [
			"indian_hrms_compliance.overrides.attendance_backdated.guard_attendance",
			"indian_hrms_compliance.hr.attendance_lock.guard_attendance",
		],
		"before_cancel": "indian_hrms_compliance.hr.attendance_lock.guard_attendance",
		"on_submit": "indian_hrms_compliance.api.publish_org_attendance_refetch",
		"on_update_after_submit": "indian_hrms_compliance.api.publish_org_attendance_refetch",
		"on_cancel": "indian_hrms_compliance.api.publish_org_attendance_refetch",
	},
	"Appraisal": {
		"onload": "indian_hrms_compliance.overrides.appraisal.show_kra_performance",
	},
	"Employee Separation": {
		"after_insert": "indian_hrms_compliance.overrides.employee_separation_no_dues.clone_no_dues_from_template",
		"on_update": [
			"indian_hrms_compliance.overrides.employee_separation_no_dues.route_no_dues_todos",
			"indian_hrms_compliance.overrides.employee_separation_no_dues.close_no_dues_todos_on_cleared",
		],
		"before_submit": [
			"indian_hrms_compliance.overrides.employee_separation_no_dues.block_submit_if_no_dues_pending",
			"indian_hrms_compliance.overrides.accountability_lifecycle.block_submit_if_accountability_pending",
		],
	},
	# what gives an employee days, pay or a post: nobody submits their own
	**{
		doctype: {"before_submit": "indian_hrms_compliance.hr.request_approvers.forbid_own_decision"}
		for doctype in (
			"Arrear",
			"Asset Request",
			"Compensatory Leave Request",
			"Employee Benefit Claim",
			"Employee Incentive",
			"Employee Promotion",
			"Payroll Correction",
			"Probation Review",
			"Retention Bonus",
			"Shift Request",
			"Travel Request",
		)
	},
	**{
		doctype: {
			"validate": "indian_hrms_compliance.hr.request_approvers.forbid_own_record",
			"on_trash": "indian_hrms_compliance.hr.request_approvers.forbid_own_record",
		}
		for doctype in ("Appointment Letter", "Disciplinary Action")
	},
	"Employee Transfer": {
		"before_submit": "indian_hrms_compliance.hr.request_approvers.forbid_own_decision",
		"validate": "indian_hrms_compliance.overrides.accountability_lifecycle.warn_mover_accountability",
	},
	"Full and Final Statement": {
		"validate": "indian_hrms_compliance.overrides.full_and_final_extension.compute_phase4_lines",
		"after_insert": "indian_hrms_compliance.hr.doctype.exit_request.exit_request.sync_settlement",
		"before_submit": [
			"indian_hrms_compliance.hr.request_approvers.forbid_own_decision",
			"indian_hrms_compliance.hr.doctype.exit_request.exit_request.sync_settlement",
		],
		"on_submit": [
			"indian_hrms_compliance.overrides.full_and_final_extension.withdraw_pending_recoveries",
			"indian_hrms_compliance.overrides.full_and_final_extension.make_exit_letters_on_submit",
			"indian_hrms_compliance.hr.doctype.exit_request.exit_request.sync_settlement",
		],
		"on_cancel": "indian_hrms_compliance.hr.doctype.exit_request.exit_request.sync_settlement",
		"on_trash": "indian_hrms_compliance.hr.doctype.exit_request.exit_request.sync_settlement",
	},
	"Gratuity": {
		"before_submit": "indian_hrms_compliance.hr.request_approvers.forbid_own_decision",
		"on_submit": "indian_hrms_compliance.overrides.full_and_final_extension.refresh_statements",
	},
	"Leave Encashment": {
		"before_submit": "indian_hrms_compliance.hr.request_approvers.forbid_own_decision",
		"on_submit": "indian_hrms_compliance.overrides.full_and_final_extension.refresh_statements",
	},
	"Workflow Action": {
		"after_insert": "indian_hrms_compliance.overrides.posh_access.drop_workflow_action",
	},
	"Employee Grievance": {
		"before_submit": "indian_hrms_compliance.hr.request_approvers.forbid_own_decision",
		"validate": "indian_hrms_compliance.overrides.grievance_workflow.compute_sla_due_date",
		"on_update": "indian_hrms_compliance.overrides.grievance_workflow.route_grievance_todos",
	},
	# prepared by one person, approved by another (hr/salary_approval.py)
	"Salary Structure": {
		"onload": "indian_hrms_compliance.hr.salary_approval.say_state",
		"validate": [
			"indian_hrms_compliance.overrides.salary_structure_validator.validate_salary_structure",
			"indian_hrms_compliance.hr.salary_approval.guard_draft",
		],
		"before_submit": "indian_hrms_compliance.hr.salary_approval.approve_on_submit",
		"before_update_after_submit": [
			# stays active while active employees are paid on it (hr/pay_assignment.py)
			"indian_hrms_compliance.hr.pay_assignment.guard_structure_deactivation",
			"indian_hrms_compliance.hr.salary_approval.guard_approved",
		],
		"before_cancel": "indian_hrms_compliance.hr.salary_approval.guard_cancel",
		"before_rename": "indian_hrms_compliance.hr.salary_approval.guard_merge",
	},
	"Salary Structure Assignment": {
		"onload": "indian_hrms_compliance.hr.salary_approval.say_state",
		"before_submit": [
			"indian_hrms_compliance.hr.request_approvers.forbid_own_decision",
			"indian_hrms_compliance.hr.salary_approval.approve_on_submit",
		],
		"before_update_after_submit": "indian_hrms_compliance.hr.salary_approval.guard_approved",
		"before_cancel": "indian_hrms_compliance.hr.salary_approval.guard_cancel",
		"before_rename": "indian_hrms_compliance.hr.salary_approval.guard_merge",
		"validate": [
			"indian_hrms_compliance.overrides.employee_master.block_salary_for_virtual_employee",
			"indian_hrms_compliance.hr.pay_assignment.refuse_inactive_structure",
			"indian_hrms_compliance.overrides.salary_structure_validator.validate_salary_structure_assignment",
			"indian_hrms_compliance.hr.salary_approval.guard_draft",
		],
	},
	# the KRAs of an employee, by the same two people
	"KRA Assignment": {
		"onload": "indian_hrms_compliance.hr.salary_approval.say_state",
		"validate": "indian_hrms_compliance.hr.salary_approval.guard_draft",
		"before_submit": [
			"indian_hrms_compliance.hr.request_approvers.forbid_own_decision",
			"indian_hrms_compliance.hr.salary_approval.approve_on_submit",
		],
		"before_update_after_submit": "indian_hrms_compliance.hr.salary_approval.guard_approved",
		"before_cancel": "indian_hrms_compliance.hr.salary_approval.guard_cancel",
	},
	# Once PF has been deducted on a Basic, no later slip may carry a lower one.
	"Salary Slip": {
		"validate": "indian_hrms_compliance.overrides.salary_structure_validator.validate_salary_slip_basic_floor",
		# a payroll that is in the company's ERP already and changes is taken back there
		"on_submit": "indian_hrms_compliance.erp_sync.salary.slip_changed",
		"on_cancel": "indian_hrms_compliance.erp_sync.salary.slip_changed",
	},
	"PF ECR Filing": {
		"onload": "indian_hrms_compliance.overrides.filed_returns.say_who_reopens",
		"validate": "indian_hrms_compliance.overrides.filed_returns.guard_return",
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
		"on_trash": "indian_hrms_compliance.overrides.filed_returns.guard_deletion",
	},
	"ESI Monthly Contribution": {
		"onload": "indian_hrms_compliance.overrides.filed_returns.say_who_reopens",
		"validate": "indian_hrms_compliance.overrides.filed_returns.guard_return",
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
		"on_trash": "indian_hrms_compliance.overrides.filed_returns.guard_deletion",
	},
	"ESI Half Yearly Return": {
		"onload": "indian_hrms_compliance.overrides.filed_returns.say_who_reopens",
		"validate": "indian_hrms_compliance.overrides.filed_returns.guard_return",
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
		"on_trash": "indian_hrms_compliance.overrides.filed_returns.guard_deletion",
	},
	"TDS Return Form 24Q": {
		"onload": "indian_hrms_compliance.overrides.filed_returns.say_who_reopens",
		"validate": "indian_hrms_compliance.overrides.filed_returns.guard_return",
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
		"on_trash": "indian_hrms_compliance.overrides.filed_returns.guard_deletion",
	},
	"TDS Challan": {
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
	},
	"Professional Tax Return": {
		"onload": "indian_hrms_compliance.overrides.filed_returns.say_who_reopens",
		"validate": "indian_hrms_compliance.overrides.filed_returns.guard_return",
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
		"on_trash": "indian_hrms_compliance.overrides.filed_returns.guard_deletion",
	},
	"LWF Return": {
		"onload": "indian_hrms_compliance.overrides.filed_returns.say_who_reopens",
		"validate": "indian_hrms_compliance.overrides.filed_returns.guard_return",
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
		"on_trash": "indian_hrms_compliance.overrides.filed_returns.guard_deletion",
	},
	"Form 16": {
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
	},
	"POSH Annual Report": {
		"on_update": "indian_hrms_compliance.overrides.compliance_calendar.auto_link_filing_on_save",
	},
}

# Scheduled Tasks
# ---------------

scheduler_events = {
	"all": [
		"indian_hrms_compliance.hr.doctype.interview.interview.send_interview_reminder",
	],
	"hourly_long": [
		"indian_hrms_compliance.hr.doctype.shift_type.shift_type.process_auto_attendance_for_all_shifts",
		"indian_hrms_compliance.hr.doctype.shift_schedule_assignment.shift_schedule_assignment.process_auto_shift_creation",
	],
	"daily": [
		"indian_hrms_compliance.controllers.employee_reminders.send_birthday_reminders",
		"indian_hrms_compliance.controllers.employee_reminders.send_work_anniversary_reminders",
		"indian_hrms_compliance.hr.doctype.interview.interview.send_daily_feedback_reminder",
		# offers nobody answered by their valid-till date lapse and free the position
		"indian_hrms_compliance.hr.offer_flow.lapse_offers",
		# onboarding tasks held by someone who left or lost their login go on
		"indian_hrms_compliance.hr.onboarding_hub.reassign_orphaned",
		"indian_hrms_compliance.hr.doctype.shift_assignment.shift_assignment.mark_expired_shift_assignments_as_inactive",
		"indian_hrms_compliance.hr.doctype.job_opening.job_opening.close_expired_job_openings",
		"indian_hrms_compliance.hr.doctype.probation_review.probation_review.create_probation_review_reminders",
		"indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy.supersede_due_versions",
		"indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy.follow_holders",
		"indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy.send_overdue_policy_ack_reminders",
		"indian_hrms_compliance.hr.doctype.hrms_task.hrms_task.instantiate_due_tasks",
		"indian_hrms_compliance.hr.doctype.hrms_task.hrms_task.send_upcoming_task_reminders",
		"indian_hrms_compliance.hr.doctype.hrms_task.hrms_task.send_overdue_task_reminders",
		"indian_hrms_compliance.hr.doctype.hrms_task.hrms_task.archive_old_completed_task_instances",
		# from the 5th on: the month before, for everybody it is not fixed for yet
		"indian_hrms_compliance.hr.scores.fix_scores",
		"indian_hrms_compliance.hr.doctype.org_integrity_finding.org_integrity_finding.run_org_integrity_check",
		"indian_hrms_compliance.overrides.grievance_workflow.send_overdue_grievance_reminders",
		"indian_hrms_compliance.hr.doctype.posh_complaint.posh_complaint.send_posh_overdue_reminders",
		"indian_hrms_compliance.hr.missing_attendance.send_missing_attendance_alerts",
		"indian_hrms_compliance.hr.doctype.exit_request.exit_request.process_exits",
		# a bank account written past the approval, on the database itself
		"indian_hrms_compliance.hr.employee_lock.report_unapproved_accounts",
		# a request whose employee left meanwhile goes to the HR Head or Director
		"indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request.hand_over_open_requests",
	],
	"daily_long": [
		"indian_hrms_compliance.erp_sync.messages.clear_old",
		# Builds the statutory dues from payroll before reminding: too heavy for the short queue.
		"indian_hrms_compliance.overrides.compliance_calendar.send_compliance_calendar_reminders",
		"indian_hrms_compliance.hr.doctype.leave_ledger_entry.leave_ledger_entry.process_expired_allocation",
		"indian_hrms_compliance.hr.utils.generate_leave_encashment",
		"indian_hrms_compliance.hr.utils.allocate_earned_leaves",
	],
	"weekly": [
		"indian_hrms_compliance.controllers.employee_reminders.send_reminders_in_advance_weekly",
	],
	"monthly": [
		"indian_hrms_compliance.controllers.employee_reminders.send_reminders_in_advance_monthly",
		"indian_hrms_compliance.overrides.labour_code_applicability.monthly_labour_code_compliance_check",
	],
}

# Phase 6D — DPDP wiring (append-only).
#
# doc_events onload hooks for sensitive doctypes — the access logger
# decides which fields on each doctype trigger an audit row. Appended
# outside the doc_events dict literal so we don't merge-collide with
# existing entries (Employee already has 6 validate hooks).
# The event is "onload", which Frappe fires when a form is opened
# (frappe.desk.form.load.run_onload). It used to be registered as
# "on_load", an event Frappe never fires, so nothing was logged.
_dpdp_on_load = "indian_hrms_compliance.overrides.dpdp_access_logger.log_form_load_access"
for _dt in (
	"Employee",
	"Salary Slip",
	"Form 16",
	"Salary Structure Assignment",
	"Employee Tax Exemption Declaration",
	"Employee Tax Exemption Proof Submission",
	"POSH Complaint",
):
	_entry = doc_events.setdefault(_dt, {})
	_existing = _entry.get("onload")
	if _existing is None:
		_entry["onload"] = _dpdp_on_load
	elif isinstance(_existing, list):
		if _dpdp_on_load not in _existing:
			_existing.append(_dpdp_on_load)
	elif isinstance(_existing, str):
		if _existing != _dpdp_on_load:
			_entry["onload"] = [_existing, _dpdp_on_load]
del _dt, _entry, _existing

# An employee is changed by an approved request only (hr/employee_lock.py). A row of one of
# its tables can be written on its own through the API, past the Employee's own events.
for _dt in (
	"Employee Family Member",
	"Employee Education",
	"Employee Document",
	"Employee External Work History",
	"Employee Internal Work History",
):
	_entry = doc_events.setdefault(_dt, {})
	_entry["before_validate"] = _entry["on_trash"] = "indian_hrms_compliance.hr.employee_lock.guard_row"
del _dt, _entry
# The same for the tables of what somebody is paid (hr/salary_approval.py).
for _dt in ("Salary Detail", "Employee Benefit Detail", "Salary Structure Branch", "Employee Cost Center"):
	_entry = doc_events.setdefault(_dt, {})
	_entry["before_validate"] = _entry["on_trash"] = "indian_hrms_compliance.hr.salary_approval.guard_row"
del _dt, _entry
# ERPNext's Bank Account of an employee is the approved one: a Payment Entry pays to it.
doc_events.setdefault("Bank Account", {})["validate"] = (
	"indian_hrms_compliance.hr.employee_lock.check_party_account"
)

# Weekly: DPDP retention purge.
scheduler_events.setdefault("weekly", []).append(
	"indian_hrms_compliance.overrides.dpdp_purge_scheduler.run_data_retention_purge"
)
# Monthly: DPDP SDF readiness reminder.
scheduler_events.setdefault("monthly", []).append(
	"indian_hrms_compliance.overrides.dpdp_sdf_checklist.send_sdf_readiness_reminder"
)

advance_payment_doctypes = ["Leave Encashment", "Gratuity", "Employee Advance"]
# ERPNext v16 reads this name instead (v15 ignores it)
advance_payment_payable_doctypes = ["Leave Encashment", "Gratuity", "Employee Advance"]

invoice_doctypes = ["Expense Claim"]

# ERPNext v16 asks this for an employee's holiday list (Employee, Holiday List
# Assignment, Company, with dates). v15 has no such hook: our own callers import
# the resolver directly.
employee_holiday_list = ["indian_hrms_compliance.utils.holiday_list.get_holiday_list_for_employee"]

period_closing_doctypes = ["Payroll Entry"]

accounting_dimension_doctypes = [
	"Expense Claim",
	"Expense Claim Detail",
	"Expense Taxes and Charges",
	"Payroll Entry",
	"Leave Encashment",
]

bank_reconciliation_doctypes = ["Expense Claim"]

# Both post their own GL, so Repost Accounting Ledger can regenerate it after a data
# correction — no cancel/amend needed.
repost_allowed_doctypes = ["Salary Slip", "Expense Claim"]

# Documents whose submitted changes the Audit Trail reviews (Frappe HR v16)
audit_trail_doctypes = ["Expense Claim", "Payroll Entry", "Salary Slip", "Leave Encashment", "Gratuity"]

# Testing
# -------

before_tests = "indian_hrms_compliance.tests.test_utils.before_tests"

# Overriding Methods
# -----------------------------

# get matching queries for Bank Reconciliation
get_matching_queries = "indian_hrms_compliance.hr.utils.get_matching_queries"

# ERPNext doctypes for Global Search
global_search_doctypes = {
	"Default": [
		{"doctype": "Salary Slip", "index": 19},
		{"doctype": "Leave Application", "index": 20},
		{"doctype": "Expense Claim", "index": 21},
		{"doctype": "Employee Grade", "index": 37},
		{"doctype": "Job Opening", "index": 39},
		{"doctype": "Job Applicant", "index": 40},
		{"doctype": "Job Offer", "index": 41},
		{"doctype": "Salary Structure Assignment", "index": 42},
		{"doctype": "Appraisal", "index": 43},
	],
}

# a person is chosen and shown by name and designation, not by login (hr/people.py)
standard_queries = {"User": "indian_hrms_compliance.hr.people.user_query"}

override_whitelisted_methods = {
	"frappe.desk.search.search_link": "indian_hrms_compliance.hr.people.search_link",
	"frappe.utils.global_search.search": "indian_hrms_compliance.hr.addresses.search",
	"frappe.core.doctype.data_import.data_import.download_template": "indian_hrms_compliance.hr.addresses.download_template",
	# it saves the employee, which only an approved request or a flow of its own may
	"erpnext.setup.doctype.employee.employee.create_user": "indian_hrms_compliance.hr.employee_lock.create_user",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
override_doctype_dashboards = {
	"Employee": "indian_hrms_compliance.overrides.dashboard_overrides.get_dashboard_for_employee",
	"Holiday List": "indian_hrms_compliance.overrides.dashboard_overrides.get_dashboard_for_holiday_list",
	"Task": "indian_hrms_compliance.overrides.dashboard_overrides.get_dashboard_for_project",
	"Project": "indian_hrms_compliance.overrides.dashboard_overrides.get_dashboard_for_project",
	"Timesheet": "indian_hrms_compliance.overrides.dashboard_overrides.get_dashboard_for_timesheet",
	"Bank Account": "indian_hrms_compliance.overrides.dashboard_overrides.get_dashboard_for_bank_account",
	"Bank": "indian_hrms_compliance.overrides.dashboard_overrides.get_dashboard_for_bank",
	"Salary Structure": "indian_hrms_compliance.overrides.dashboard_overrides.get_dashboard_for_salary_structure",
}

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

ignore_links_on_delete = ["PWA Notification", "Push Registration", "ERP Sync Message"]

# who knocked and was not let in (erp_sync/gate.py)
default_log_clearing_doctypes = {"ERP Sync Refusal": 180}

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"indian_hrms_compliance.auth.validate"
# ]

# Translation
# --------------------------------

# Make link fields search translated document names for these DocTypes
# Recommended only for DocTypes which have limited documents with untranslated names
# For example: Role, Gender, etc.
# translated_search_doctypes = []

company_data_to_be_ignored = [
	"Salary Component Account",
	"Salary Structure",
	"Salary Structure Assignment",
	"Payroll Period",
	"Income Tax Slab",
	"Leave Policy Assignment",
	"Employee Onboarding Template",
	"Employee Separation Template",
]
