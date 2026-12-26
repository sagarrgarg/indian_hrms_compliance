# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

# For license information, please see license.txt


import frappe
from frappe import _
from frappe.model.naming import set_name_from_naming_options
from frappe.utils import get_link_to_form, getdate, pretty_date
from frappe.website.website_generator import WebsiteGenerator

from indian_hrms_compliance.hr.doctype.staffing_plan.staffing_plan import (
	get_active_staffing_plan_details,
	get_designation_counts,
)


class JobOpening(WebsiteGenerator):
	website = frappe._dict(
		template="templates/generators/job_opening.html",
		condition_field="publish",
		page_title_field="job_title",
	)

	def autoname(self):
		set_name_from_naming_options(frappe.get_meta(self.doctype).autoname, self)

	def onload(self):
		if self.job_requisition:
			self.set_onload(
				"requisition_status", frappe.db.get_value("Job Requisition", self.job_requisition, "status")
			)

	def before_insert(self):
		self.check_requisition()

	def after_insert(self):
		if self.job_requisition and not self.flags.approved_requisition:
			frappe.db.set_value("Job Requisition", self.job_requisition, "job_opening", self.name)

	def check_requisition(self):
		"""An opening is for an approved requisition: the MD's approval makes it."""
		if self.flags.approved_requisition:
			return
		# the ported test suites make openings on their own
		if frappe.flags.in_test and not frappe.flags.get("check_direct_add"):
			return
		if not self.job_requisition:
			frappe.throw(
				_(
					"A job opening comes from a Job Requisition: raise one, and it opens by itself "
					"when the HR Head and the MD have approved it."
				),
				title=_("Requisition needed"),
			)
		req = frappe.db.get_value(
			"Job Requisition", self.job_requisition, ["status", "job_opening"], as_dict=True
		)
		if not req or req.status != "Open & Approved":
			frappe.throw(
				_("Job Requisition {0} is not approved: its opening is made by the approval.").format(
					self.job_requisition
				)
			)
		if req.job_opening and frappe.db.exists("Job Opening", req.job_opening):
			frappe.throw(
				_("Job Requisition {0} has the job opening {1} already.").format(
					self.job_requisition, get_link_to_form("Job Opening", req.job_opening)
				)
			)

	def follow_requisition(self):
		"""The place is the requisition's, and its opening is open only while it hires."""
		before = self.get_doc_before_save()
		if before:
			self.job_requisition = before.job_requisition
		if not self.job_requisition:
			return
		req = frappe.db.get_value(
			"Job Requisition",
			self.job_requisition,
			["status", "company", "designation", "department", "no_of_positions"],
			as_dict=True,
		)
		if not req:
			return
		for field in ("company", "designation", "department"):
			if req.get(field):
				self.set(field, req.get(field))
		self.vacancies = req.no_of_positions
		reopened = before and before.status == "Closed" and self.status == "Open"
		if reopened and req.status != "Open & Approved":
			frappe.throw(
				_("Job Requisition {0} is {1}: its opening stays closed.").format(
					get_link_to_form("Job Requisition", self.job_requisition), frappe.bold(_(req.status))
				),
				title=_("Requisition not open"),
			)

	def validate(self):
		self.follow_requisition()
		if not self.route:
			self.route = f"jobs/{frappe.scrub(self.company)}/{frappe.scrub(self.job_title).replace('_', '-')}"
		self.update_closing_date()
		self.validate_dates()
		self.validate_current_vacancies()

	def on_update(self):
		self.tell_requisition_stays_open()

	def on_trash(self):
		"""The requisition and its opening name each other, and Frappe deletes neither while
		the other names it. One still hiring keeps its opening, so Frappe refuses."""
		frappe.db.set_value(
			"Job Requisition",
			{"job_opening": self.name, "status": ("not in", ("Open & Approved", "On Hold"))},
			"job_opening",
			None,
		)
		super().on_trash()

	def update_closing_date(self):
		old_doc = self.get_doc_before_save()
		if not old_doc:
			return

		if old_doc.status == "Open" and self.status == "Closed":
			self.closes_on = None
			if not self.closed_on:
				self.closed_on = getdate()

		elif old_doc.status == "Closed" and self.status == "Open":
			self.closed_on = None

	def validate_dates(self):
		if self.status == "Open":
			self.validate_from_to_dates("posted_on", "closes_on")
		if self.status == "Closed":
			self.validate_from_to_dates("posted_on", "closed_on")

	@frappe.whitelist()
	def get_close_warning(self):
		if not self.is_opening_being_closed():
			return

		if not self.staffing_plan:
			return

		return _(
			"Closing this Job Opening for {1} may not be according to the Staffing Plan {0}.<br><br>"
			"Do you want to close this Job Opening?"
		).format(
			frappe.bold(get_link_to_form("Staffing Plan", self.staffing_plan)),
			frappe.bold(self.designation),
		)

	def validate_current_vacancies(self):
		if self.status == "Closed":
			return

		if not self.staffing_plan:
			staffing_plan = get_active_staffing_plan_details(self.company, self.designation)
			if staffing_plan:
				self.staffing_plan = staffing_plan[0].name
				self.planned_vacancies = staffing_plan[0].vacancies
		elif not self.planned_vacancies:
			self.planned_vacancies = frappe.db.get_value(
				"Staffing Plan Detail",
				{"parent": self.staffing_plan, "designation": self.designation},
				"vacancies",
			)

		if self.flags.approved_requisition or (
			self.job_requisition
			and frappe.db.get_value("Job Requisition", self.job_requisition, "status")
			in ("Open & Approved", "On Hold")
		):
			# two approvers have already weighed this against the plan (hiring SOP, step 3)
			return

		if self.staffing_plan and self.planned_vacancies:
			designation_counts = get_designation_counts(self.designation, self.company, self.name)
			current_count = designation_counts["employee_count"] + designation_counts["job_openings"]

			number_of_positions = frappe.db.get_value(
				"Staffing Plan Detail",
				{"parent": self.staffing_plan, "designation": self.designation},
				"number_of_positions",
			)

			if number_of_positions <= current_count:
				frappe.throw(
					_(
						"Job Openings for the designation {0} are already open or the hiring is complete as per the Staffing Plan {1}"
					).format(
						frappe.bold(self.designation), get_link_to_form("Staffing Plan", self.staffing_plan)
					),
					title=_("Vacancies fulfilled"),
				)

	def is_opening_being_closed(self):
		if self.is_new() or self.status != "Closed":
			return False

		return frappe.db.get_value(self.doctype, self.name, "status") == "Open"

	def tell_requisition_stays_open(self):
		"""Closing the opening (by hand or on its last date) stops new applicants. The
		requisition is filled by the people who join, so it stays approved until then."""
		if self.status != "Closed" or not self.job_requisition or not self.has_value_changed("status"):
			return
		if frappe.db.get_value("Job Requisition", self.job_requisition, "status") != "Open & Approved":
			return
		frappe.msgprint(
			_(
				"No new applicants for this opening. Job Requisition {0} stays approved until its people "
				"have joined; cancel it if you no longer hire."
			).format(get_link_to_form("Job Requisition", self.job_requisition)),
			alert=True,
		)

	def get_context(self, context):
		context.no_of_applications = frappe.db.count("Job Applicant", {"job_title": self.name})
		context.parents = [{"route": "jobs", "title": _("All Jobs")}]
		context.posted_on = pretty_date(self.posted_on)


def close_expired_job_openings():
	today = getdate()

	Opening = frappe.qb.DocType("Job Opening")
	openings = (
		frappe.qb.from_(Opening)
		.select(Opening.name)
		.where((Opening.status == "Open") & (Opening.closes_on.isnotnull()) & (Opening.closes_on < today))
	).run(pluck=True)

	for d in openings:
		# one that cannot be saved does not keep the others open
		frappe.db.savepoint("close_opening")
		try:
			doc = frappe.get_doc("Job Opening", d)
			doc.status = "Closed"
			doc.flags.ignore_permissions = True
			doc.flags.ignore_mandatory = True
			doc.save()
		except Exception:
			frappe.db.rollback(save_point="close_opening")
			frappe.log_error(title=f"Job Opening not closed: {d}")
