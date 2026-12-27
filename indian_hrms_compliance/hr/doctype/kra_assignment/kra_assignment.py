# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The work of one employee from a date: the KRAs they do, the weight of each, who stands in,
and their own targets. One person prepares it, another approves it (hr/salary_approval.py),
and the employee accepts it, unless HR Settings assigns it directly. It is never changed: other work is a new assignment from a later
date. hr/work.py reads it for the jobs, returns and documents that follow the KRA."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, formatdate, get_link_to_form, getdate

from indian_hrms_compliance.hr import work

WAITING = "Pending Approval"
USUAL_MOST = 6


class KRAAssignment(Document):
	def before_insert(self):
		self.accepted_on = None
		self.needs_acceptance = 0

	def validate(self):
		self._take_from_employee()
		self._check_kras()
		self._check_targets()
		self._check_date()
		if self.docstatus == 1 or self.approval_status == WAITING:
			self._check_complete()

	def _take_from_employee(self):
		person = frappe.db.get_value(
			"Employee",
			self.employee,
			["employee_name", "designation", "department", "company", "status", "date_of_joining"],
			as_dict=True,
		)
		if not person or person.status != "Active":
			frappe.throw(_("{0} is not an active employee.").format(frappe.bold(self.employee)))
		if person.date_of_joining and getdate(self.from_date) < getdate(person.date_of_joining):
			frappe.throw(_("The employee joined on {0}.").format(formatdate(person.date_of_joining)))
		for field in ("employee_name", "designation", "department", "company"):
			self.set(field, person.get(field))

	def _check_kras(self):
		seen = set()
		for row in self.kras:
			kra = frappe.db.get_value("KRA", row.kra, ["company", "status"], as_dict=True)
			if not kra or kra.company != self.company:
				frappe.throw(
					_("Row {0}: {1} is not a KRA of {2}.").format(row.idx, frappe.bold(row.kra), self.company)
				)
			if kra.status != "Active":
				frappe.throw(_("Row {0}: {1} is archived.").format(row.idx, frappe.bold(row.kra)))
			if row.kra in seen:
				frappe.throw(_("Row {0}: {1} is there twice.").format(row.idx, frappe.bold(row.kra)))
			seen.add(row.kra)
			if flt(row.weight) < 0:
				frappe.throw(_("Row {0}: a weight cannot be negative.").format(row.idx))
			self._check_backup(row)
		self.total_weight = flt(sum(flt(row.weight) for row in self.kras), 2)

	def _check_backup(self, row):
		row.backup_name = None
		if not row.backup:
			return
		person = frappe.db.get_value(
			"Employee", row.backup, ["employee_name", "status", "company"], as_dict=True
		)
		if (
			row.backup == self.employee
			or not person
			or person.status != "Active"
			or person.company != self.company
		):
			frappe.throw(
				_("Row {0}: the backup is another active employee of {1}.").format(row.idx, self.company)
			)
		row.backup_name = person.employee_name

	def _check_targets(self):
		kras, seen, kept = {row.kra for row in self.kras}, set(), []
		for row in self.targets:
			job = frappe.db.get_value(
				"HRMS Task",
				row.task,
				["kra", "completion_type", "task_name", "target_value", "measurement_unit"],
				as_dict=True,
			)
			if not job or job.kra not in kras:
				continue  # its KRA was taken off
			if job.completion_type != "Numeric Entry":
				frappe.throw(_("{0} has no target: it does not ask for a number.").format(job.task_name))
			if row.task in seen:
				frappe.throw(_("{0} has two targets.").format(frappe.bold(job.task_name)))
			if flt(row.target_value) < 0:
				frappe.throw(_("The target of {0} cannot be negative.").format(frappe.bold(job.task_name)))
			seen.add(row.task)
			row.task_name = job.task_name
			row.standard_target = job.target_value
			row.measurement_unit = job.measurement_unit
			kept.append(row)
		if len(kept) != len(self.targets):
			self.set("targets", kept)

	def _approved(self, **filters):
		"""The latest approved assignment of the employee besides this one."""
		rows = frappe.get_all(
			self.doctype,
			filters={
				"employee": self.employee,
				"company": self.company,
				"docstatus": 1,
				"name": ("!=", self.name or ""),
				**filters,
			},
			fields=["name", "from_date"],
			order_by="from_date desc, creation desc",
			limit=1,
		)
		return rows[0] if rows else None

	def _check_date(self):
		latest = self._approved()
		if not latest:
			return  # the first one starts whenever the work did
		if getdate(self.from_date) <= getdate(latest.from_date):
			frappe.throw(
				_("{0} starts on {1}. Choose a later date, or cancel it first.").format(
					get_link_to_form(self.doctype, latest.name), formatdate(latest.from_date)
				)
			)
		if getdate(self.from_date) < work.first_open_day():
			frappe.throw(
				_("The scores before {0} are fixed. Choose a date from there on.").format(
					formatdate(work.first_open_day())
				)
			)

	def _check_complete(self):
		if not self.kras:
			if not self._approved():
				frappe.throw(_("Choose the KRAs this person does."))
			return  # all work is taken from them
		empty = [str(row.idx) for row in self.kras if not flt(row.weight)]
		if empty:
			frappe.throw(_("Give a weight in row {0}, or take the KRA off.").format(", ".join(empty)))
		if self.total_weight != 100:
			frappe.throw(_("The weights add up to {0}%, not 100%.").format(f"{self.total_weight:g}"))
		if len(self.kras) > USUAL_MOST:
			frappe.msgprint(
				_("{0} KRAs are many for one person. 4 to 6 keep the score clear.").format(len(self.kras)),
				indicator="orange",
				alert=True,
			)

	def before_submit(self):
		# as HR Settings says on this day; changing it later asks nobody who was not asked before
		self.needs_acceptance = int(work.asks_acceptance())

	def on_submit(self):
		self._pass_on()
		self._tell_employee()

	def _tell_employee(self):
		"""One message, in the app, as a push and on the desk. The approval stands without it."""
		user = frappe.db.get_value("Employee", self.employee, "user_id")
		if not user:
			return
		from indian_hrms_compliance.hr.salary_approval import tell

		shown = len(frappe.local.message_log or [])
		frappe.db.savepoint("tell_employee")
		try:
			tell(user, self._news(), self)
		except Exception:
			frappe.db.rollback(save_point="tell_employee")
			frappe.local.message_log = (frappe.local.message_log or [])[:shown]
			frappe.log_error(title=f"Employee not told of {self.name}")

	def _news(self) -> str:
		day = formatdate(self.from_date)
		if not self.kras:
			news = _("From {0} no work is assigned to you.").format(day)
			return f"{news} {_('Please read and accept it.')}" if self.needs_acceptance else news
		if self.needs_acceptance:
			news = _("Your work from {0} is ready. Please read and accept it.").format(day)
		else:
			news = _("Your work from {0} has been assigned. Open Tasks to see it.").format(day)
		if getdate(self.from_date) > getdate():
			news += " " + _("It starts on that day, not today.")
		return news

	def on_cancel(self):
		self._pass_on()

	def _pass_on(self):
		"""The KRAs of this assignment and of the one before may have another holder now."""
		before = self._approved(from_date=("<=", self.from_date))
		kras = {row.kra for row in self.kras}
		if before:
			kras |= set(frappe.get_all("KRA Assignment Item", filters={"parent": before.name}, pluck="kra"))
		if kras:
			frappe.enqueue(
				"indian_hrms_compliance.hr.work.pass_on",
				queue="long",
				kras=sorted(kras),
				enqueue_after_commit=True,
			)
