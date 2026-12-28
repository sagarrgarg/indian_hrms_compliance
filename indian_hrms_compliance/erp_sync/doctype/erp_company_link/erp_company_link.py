# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from indian_hrms_compliance.erp_sync import MESSAGE, names, people, salary
from indian_hrms_compliance.erp_sync.connections import SWITCH, lists_of

# set by a step of its own, which checks first
KEPT = ("send_salary", "salary_from")


class ERPCompanyLink(Document):
	def validate(self):
		before = self.get_doc_before_save()
		self.update({field: before.get(field) if before else None for field in KEPT})
		if before and (before.connection, before.erp_company) != (self.connection, self.erp_company):
			if frappe.db.exists(MESSAGE, {"company": self.company, "status": ("!=", "Not Needed")}):
				frappe.throw(_("Entries were exchanged with {0} already. It cannot be changed.").format(before.erp_company))
			self.names = []
		self.one_company_once()
		self.one_name_once()
		if any(cint(self.get(switch)) for switch in SWITCH.values()):
			self.check_books()
		if cint(self.sync_claims) and not (before and cint(before.sync_claims)):
			names.refuse_unmatched(self, "Expense Claim")
		if self.employees:
			people.check_pairs(self, self.erp_employees())

	def erp_employees(self) -> list:
		return (lists_of(self.connection).get(self.erp_company) or {}).get("employees") or []

	def on_trash(self):
		if frappe.db.exists(MESSAGE, {"company": self.company}):
			frappe.throw(_("Entries were exchanged for {0}. Switch everything off instead.").format(self.company))

	def one_company_once(self):
		other = frappe.db.get_value(
			self.doctype,
			{"connection": self.connection, "erp_company": self.erp_company, "name": ("!=", self.name)},
			"name",
		)
		if other:
			frappe.throw(_("{0} in this ERP is linked to {1} already.").format(self.erp_company, other))

	def one_name_once(self):
		self.names = [row for row in self.names if row.hrms_name and row.erp_name]
		seen = set()
		for row in self.names:
			if (row.kind, row.hrms_name) in seen:
				frappe.throw(_("{0} {1} is there twice.").format(_(row.kind), row.hrms_name))
			seen.add((row.kind, row.hrms_name))

	def check_books(self):
		erp = lists_of(self.connection).get(self.erp_company)
		if not erp:
			frappe.throw(
				_("The ERP has not named a company {0}. Connect it, or press Sync Now there.").format(
					frappe.bold(self.erp_company)
				)
			)
		own = frappe.get_cached_value("Company", self.company, "default_currency")
		if erp.get("currency") != own:
			frappe.throw(
				_("{0} keeps its books in {1} here and in {2} in the ERP. That is not supported.").format(
					self.company, own, erp.get("currency")
				)
			)

	def stored(self):
		"""The buttons act on what is saved, not on the copy the form sends along."""
		frappe.only_for("System Manager")
		return frappe.get_doc(self.doctype, self.name, for_update=True)

	@frappe.whitelist()
	def switch_salary_on(self, start_date: str):
		salary.switch_on(self.stored(), start_date)

	@frappe.whitelist()
	def switch_salary_off(self):
		salary.switch_off(self.stored())

	@frappe.whitelist()
	def confirm_name(self, kind: str, hrms_name: str, erp_name: str):
		"""Somebody says that these two are the same."""
		link = self.stored()
		if kind != names.DIMENSION and not frappe.db.exists(kind, {"name": hrms_name, "company": link.company}):
			frappe.throw(_("{0} {1} does not belong to {2}.").format(_(kind), hrms_name, link.company))
		if kind != names.DIMENSION:
			payable = any(
				(row["kind"], row["hrms_name"]) == (kind, hrms_name) and row.get("payable")
				for row in names.in_use(link, "Expense Claim")
			)
			problem = names.Names(link).problem(kind, hrms_name, erp_name, payable)
			if problem:
				frappe.throw(problem)
		row = next((r for r in link.names if (r.kind, r.hrms_name) == (kind, hrms_name)), None)
		if row:
			row.erp_name = erp_name
		else:
			link.append("names", {"kind": kind, "hrms_name": hrms_name, "erp_name": erp_name})
		link.save()

	@frappe.whitelist()
	def likely_employees(self) -> list:
		"""Pairs to look over. They count once somebody saves them."""
		link = self.stored()
		return people.likely_pairs(link, link.erp_employees())


@frappe.whitelist()
def check_page(name: str) -> dict:
	"""The names in use and their match in the ERP, the payrolls on both sides, and what to know."""
	link = frappe.get_doc("ERP Company Link", name)
	link.check_permission("read")
	return {
		"names": {flow: names.check(link, flow) for flow in ("Salary", "Expense Claim")},
		"payrolls": salary.comparison(link) if link.salary_from else [],
		"notes": salary.notes(link),
	}
