# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who decides for whom inside one company, and that it never goes in a circle.

An approver of a company is somebody with an active Employee record in it. A person who works
for several companies has a record in each, a virtual one where they are not paid, and stands
in each company by the record there.

The lines go from an employee to whoever decides for them: the reporting manager, the approver
on their record and the department head. If A decides for B, and B for C, then C does not decide for A, however long the chain.
The three kinds of request are looked at one by one, each together with the managers and heads:
two people may decide one about the other's leave and the other about the one's claims, unless
one of them is the other's manager.

A circle is refused where a line is set: Employee, its change requests and Department. One from
before is reported by Org Integrity Finding. The approvers of a department serve everybody in
it, also those above them, so they are no line: hr/request_approvers.py leaves out whoever
would close a circle. Acting heads stand in for a while and are no line either.
"""

import frappe
from frappe import _

# document: its approver field, the field on the Employee, the table on the Department
KINDS = {
	"Leave Application": ("leave_approver", "leave_approver", "leave_approvers"),
	"Expense Claim": ("expense_approver", "expense_approver", "expense_approvers"),
	"Shift Request": ("approver", "shift_request_approver", "shift_request_approver"),
}
APPROVER_FIELDS = tuple(own for _field, own, _table in KINDS.values())
APPROVER_TABLES = tuple(table for _field, _own, table in KINDS.values())
LINE_FIELDS = ("reports_to", "department", "company", "status", *APPROVER_FIELDS)
HEAD = "department_head"


class Lines:
	"""The lines of one company, read once."""

	def __init__(self, company, also=None):
		Employee, User = frappe.qb.DocType("Employee"), frappe.qb.DocType("User")
		wanted = Employee.status == "Active"
		if also:  # whoever asks, though they have left
			wanted |= Employee.name == also
		self.company = company
		self.pay = None  # hr/request_approvers.py asks for them only when it needs them
		self.people = {
			row.name: row
			for row in (
				frappe.qb.from_(Employee)
				.left_join(User)
				.on(User.name == Employee.user_id)
				.select(
					Employee.name,
					Employee.employee_name,
					Employee.designation,
					Employee.user_id,
					Employee.department,
					Employee.reports_to,
					*(Employee[field] for field in APPROVER_FIELDS),
					User.enabled,
					User.full_name,
				)
				.where((Employee.company == company) & wanted)
				.orderby(Employee.creation)
			).run(as_dict=True)
		}
		self.by_login = {}
		for row in self.people.values():
			if row.user_id:
				self.by_login.setdefault(row.user_id, row.name)
		has_head = frappe.get_meta("Department").has_field(HEAD)
		self.departments = {
			row.name: row
			for row in frappe.get_all(
				"Department", fields=["name", "parent_department", "disabled", *([HEAD] if has_head else [])]
			)
		}
		self.tables = {}
		for row in frappe.get_all(
			"Department Approver",
			filters={"parenttype": "Department"},
			fields=["parent", "parentfield", "approver"],
			order_by="idx",
		):
			self.tables.setdefault((row.parent, row.parentfield), []).append(row.approver)

	# ------------------------------------------------------------ what a save would make of them
	def put_employee(self, doc):
		old = self.people.get(doc.name) or frappe._dict(enabled=1)
		self.people[doc.name] = frappe._dict(
			old,
			name=doc.name,
			employee_name=doc.employee_name or doc.name,
			**{field: doc.get(field) for field in ("user_id", "department", "reports_to", *APPROVER_FIELDS)},
		)
		if doc.get("user_id"):
			self.by_login.setdefault(doc.user_id, doc.name)

	def put_department(self, doc):
		self.departments[doc.name] = frappe._dict(
			name=doc.name,
			parent_department=doc.parent_department,
			disabled=doc.disabled,
			department_head=doc.get(HEAD),
		)
		for table in APPROVER_TABLES:
			self.tables[(doc.name, table)] = [row.approver for row in doc.get(table) or []]

	# ----------------------------------------------------------------------------- the lines
	def record_of(self, value) -> str | None:
		"""The record in this company of a login, or of an employee, of another company too."""
		if not value or value in self.people:
			return value or None
		if value in self.by_login:
			return self.by_login[value]
		user = frappe.db.get_value("Employee", value, "user_id")
		return self.by_login.get(user) if user else None

	def _departments_of(self, employee) -> list:
		"""The department and those above it, nearest first."""
		name, found = self.people[employee].department, []
		while name in self.departments and name not in found:
			found.append(name)
			name = self.departments[name].parent_department
		return found

	def named(self, employee, kind) -> list:
		"""The approver on the record, then those of the departments. An approver of a department
		is decided on by those before them in its table; otherwise two of one table would decide
		about each other. They are in the list themselves, where they stand."""
		_field, _own, table = KINDS[kind]
		found = [self.own(employee, kind)]
		for department in self._departments_of(employee):
			if self.departments[department].disabled:
				continue
			for login in self.tables.get((department, table), ()):
				record = self.record_of(login)
				found.append(record)
				if record == employee:
					break
		return [record for record in dict.fromkeys(found) if record]

	def manager(self, employee) -> str | None:
		return self.record_of(self.people[employee].reports_to)

	def head(self, employee) -> str | None:
		"""The head of the nearest department that has one, not oneself."""
		for department in self._departments_of(employee):
			head = self.record_of(self.departments[department].get(HEAD))
			if head and head != employee:
				return head
		return None

	def own(self, employee, kind) -> str | None:
		"""The approver on the employee's record."""
		return self.record_of(self.people[employee].get(KINDS[kind][1]))

	def above(self, employee, kind, heads=False, departments=False) -> list:
		"""Everybody with a line from this employee, never the employee. departments: with the
		approvers of the departments, who are only offered."""
		found = [self.manager(employee), self.own(employee, kind)]
		if departments:
			found += self.named(employee, kind)
		if heads:
			found.append(self.head(employee))
		return [record for record in dict.fromkeys(found) if record and record != employee]

	def can_decide(self, employee) -> bool:
		return bool(self.people[employee].user_id and self.people[employee].enabled)

	def path(self, start, end, above) -> list | None:
		"""The shortest way up from start to end, both included. above: employee -> lines."""
		came_from, waiting = {start: None}, [start]
		for here in waiting:
			if here == end:
				way = [here]
				while came_from[here]:
					here = came_from[here]
					way.append(here)
				return way[::-1]
			for record in above(here):
				if record not in came_from:
					came_from[record] = here
					waiting.append(record)
		return None

	def names(self, way) -> str:
		return " → ".join(self.people[record].employee_name or record for record in way)


# ------------------------------------------------------------------------------- where they are set
def check_employee(doc, method=None):
	"""Employee validate, after the manager is filled in: no new line closes a circle."""
	if doc.status != "Active" or not doc.company:
		return
	if not doc.is_new() and not any(doc.has_value_changed(field) for field in LINE_FIELDS):
		return
	lines = Lines(doc.company)
	had = {kind: lines.above(doc.name, kind, heads=True) if doc.name in lines.people else [] for kind in KINDS}
	lines.put_employee(doc)
	for kind in KINDS:
		_refuse_circle(lines, kind, {doc.name: had[kind]})


def check_department(doc, method=None):
	"""Department validate: its approvers work for its company, and no new line closes a circle."""
	before = doc.get_doc_before_save()
	if doc.company:
		_check_approvers(doc, before)
	if doc.is_new() or not doc.company or doc.disabled:
		return
	lines = Lines(doc.company)
	touched = [name for name in lines.people if doc.name in lines._departments_of(name)]
	had = {kind: {name: lines.above(name, kind, heads=True) for name in touched} for kind in KINDS}
	lines.put_department(doc)
	for kind in KINDS:
		_refuse_circle(lines, kind, had[kind])


def _check_approvers(doc, before):
	for table in APPROVER_TABLES:
		kept = {row.approver for row in (before.get(table) or [])} if before else set()
		for row in doc.get(table) or []:
			if row.approver and row.approver not in kept:
				check_works_for(row.approver, doc.company)


def check_works_for(user, company):
	"""An approver has an active record in the company, a virtual one if need be."""
	if frappe.db.exists("Employee", {"user_id": user, "company": company, "status": "Active"}):
		return
	from indian_hrms_compliance.hr.people import name_of

	frappe.throw(
		_(
			"{0} has no active employee record in {1}, so they cannot approve there. Choose somebody "
			"of {1}, or give them a virtual record there."
		).format(frappe.bold(name_of(user)), company),
		title=_("Choose another approver"),
	)


def _refuse_circle(lines, kind, had):
	"""had: {employee: the lines from before}."""

	def above(employee):
		return lines.above(employee, kind, heads=True)

	for employee, old in had.items():
		for record in above(employee):
			if record in old:
				continue
			way = lines.path(record, employee, above)
			if way:
				frappe.throw(
					_(
						"This makes approval go in a circle: {0}. Each of them is decided on by the next. "
						"Choose a manager, department head or approver who does not stand below this person."
					).format(frappe.bold(lines.names([employee, *way]))),
					title=_("Approval in a circle"),
				)


def circles(company) -> list:
	"""[(kind, [employees, the first one last again])] there are now, each person in one of a kind."""
	lines, found = Lines(company), []
	for kind in KINDS:

		def above(employee, kind=kind):
			return lines.above(employee, kind, heads=True)

		seen = set()
		for employee in lines.people:
			if employee in seen:
				continue
			for record in above(employee):
				way = lines.path(record, employee, above)
				if way:
					seen.update(way)
					found.append((kind, lines.names([employee, *way]), employee))
					break
	return found


def stands_below(user, employee_user, company) -> bool:
	"""Whether the one user reports to the other in the company, over any number of managers."""
	if not user or not employee_user or not company:
		return False
	record = frappe.db.get_value(
		"Employee", {"user_id": user, "company": company, "status": "Active"}, ["name", "reports_to"], as_dict=True
	)
	seen = set()
	while record and record.reports_to and record.name not in seen:
		seen.add(record.name)
		record = frappe.db.get_value(
			"Employee", record.reports_to, ["name", "reports_to", "user_id"], as_dict=True
		)
		if record and record.user_id == employee_user:
			return True
	return False
