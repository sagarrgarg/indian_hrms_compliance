# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Who does which piece of work, on which day.

A KRA is a piece of work: GST, TDS, Billing. Who does it is written on the employee's
approved KRA Assignment and nowhere else. Jobs, SOPs, statutory returns and company
documents hang on the KRA, so handing the KRA to somebody hands them all of it.

The assignment in force on a day is the latest approved one that has started. There is no end
date to keep: the next one takes over, and a cancelled one gives the day back to the one
before. It counts while the employee is active and in the company it was made in.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_months,
	flt,
	get_first_day,
	get_link_to_form,
	getdate,
	now_datetime,
	today,
)

from indian_hrms_compliance.hr.doctype.kra.kra import effective_dri
from indian_hrms_compliance.utils.settings import hr_setting

ASSIGNMENT = "KRA Assignment"
# HR Settings > Approvals > Work: When work is approved
ACCEPTS, DIRECT = "Employee accepts it", "Assigned directly"
# the scores of a month are fixed on this day of the next one
SCORES_FIXED_ON = 5


def first_open_day(day=None):
	"""The first day whose scores are not fixed yet: work can be changed from there on."""
	day = getdate(day or today())
	return getdate(get_first_day(day if day.day >= SCORES_FIXED_ON else add_months(day, -1)))


# ----------------------------------------------------------------------- who does what


def in_force(day=None, employees=None, companies=None) -> dict:
	"""{employee: {name, from_date}} of the assignments that count on the day."""
	conditions, values = "", {"day": getdate(day or today())}
	for field, wanted in (("employee", employees), ("company", companies)):
		if wanted is None:
			continue
		if not wanted:
			return {}
		conditions += f" AND s.{field} IN %({field})s"
		values[field] = tuple(wanted)
	rows = frappe.db.sql(
		f"""
		SELECT s.name, s.employee, s.from_date
		FROM `tabKRA Assignment` s
		JOIN `tabEmployee` e ON e.name = s.employee AND e.company = s.company AND e.status = 'Active'
		WHERE s.docstatus = 1 AND s.from_date <= %(day)s {conditions}
		ORDER BY s.from_date DESC, s.creation DESC
		""",
		values,
		as_dict=True,
	)
	latest = {}
	for row in rows:
		latest.setdefault(row.employee, row)
	return latest


def held_by(employees, day=None) -> dict:
	"""{employee: [{kra, weight, backup}]} on the day."""
	return _rows_of(in_force(day, employees=employees))


def _rows_of(assignments) -> dict:
	employee_of = {row.name: employee for employee, row in assignments.items()}
	held = defaultdict(list)
	if employee_of:
		for row in frappe.get_all(
			"KRA Assignment Item",
			filters={"parent": ("in", list(employee_of)), "parenttype": ASSIGNMENT},
			fields=["parent", "kra", "weight", "backup"],
			order_by="parent, idx",
		):
			held[employee_of[row.parent]].append(row)
	return dict(held)


def holders(kra: str, day=None) -> list:
	"""Everybody who does this work on the day, whoever has done it longest first."""
	company = frappe.db.get_value("KRA", kra, "company")
	if not company:
		return []
	assignments = in_force(day, companies=[company])
	held = _rows_of(assignments)
	doing = [e for e, rows in held.items() if any(r.kra == kra for r in rows)]
	if len(doing) > 1:
		since = _since({e: assignments[e].from_date for e in doing}, kra)
		doing.sort(key=lambda e: (since[e], e))
	return doing


def held_between(employees, start, end) -> dict:
	"""{employee: [{kras: {kra: weight}, first, last}]}: the assignments that counted between the
	two days, one after the other."""
	if not employees:
		return {}
	start, end = getdate(start), getdate(end)
	rows = frappe.db.sql(
		"""
		SELECT s.name, s.employee, s.from_date
		FROM `tabKRA Assignment` s
		JOIN `tabEmployee` e ON e.name = s.employee AND e.company = s.company AND e.status = 'Active'
		WHERE s.docstatus = 1 AND s.from_date <= %s AND s.employee IN %s
		ORDER BY s.from_date, s.creation
		""",
		(end, tuple(employees)),
		as_dict=True,
	)
	by_employee = defaultdict(dict)
	for row in rows:
		by_employee[row.employee][getdate(row.from_date)] = row.name  # of one day the last counts
	kras = defaultdict(dict)
	for row in frappe.get_all(
		"KRA Assignment Item",
		filters={"parent": ("in", [row.name for row in rows] or [""]), "parenttype": ASSIGNMENT},
		fields=["parent", "kra", "weight"],
		order_by="parent, idx",
	):
		kras[row.parent][row.kra] = flt(row.weight)
	held = {}
	for employee, begins in by_employee.items():
		days = list(begins)
		spans = [
			{
				"kras": kras[begins[day]],
				"first": max(day, start),
				"last": min(getdate(add_days(following, -1)), end) if following else end,
			}
			for day, following in zip(days, [*days[1:], None], strict=True)
		]
		held[employee] = [span for span in spans if span["first"] <= span["last"]]
	return held


def _since(employees: dict, kra) -> dict:
	"""{employee: the day from which they have held the KRA without a break}, for
	{employee: the day their assignment in force began}."""
	since = {employee: getdate(day) for employee, day in employees.items()}
	rows = frappe.get_all(
		ASSIGNMENT,
		filters={"employee": ("in", list(employees)), "docstatus": 1, "from_date": ("<=", max(since.values()))},
		fields=["name", "employee", "from_date"],
		order_by="from_date desc, creation desc",
	)
	with_it = set(
		frappe.get_all(
			"KRA Assignment Item",
			filters={"parent": ("in", [r.name for r in rows] or [""]), "parenttype": ASSIGNMENT, "kra": kra},
			pluck="parent",
		)
	)
	broken = set()
	for row in rows:
		began = getdate(row.from_date)
		if row.employee in broken or began > getdate(employees[row.employee]):
			continue
		if row.name in with_it:
			since[row.employee] = began
		else:
			broken.add(row.employee)
	return since


def responsible(kra: str, day=None) -> str | None:
	"""The one employee who answers for something of this KRA, as a return or a licence. Of
	several holders it is the accountable person of the KRA, or whoever has held it longest.
	With no holder it is the accountable person, so that nothing is left with nobody."""
	doing = holders(kra, day)
	row = frappe.db.get_value("KRA", kra, ["dri", "acting_dri", "acting_until"], as_dict=True)
	accountable = effective_dri(row) if row else None
	if doing:
		return accountable if accountable in doing else doing[0]
	return accountable if _is_active(accountable) else None


def doers(kra: str, day=None) -> list:
	"""Who the jobs of the KRA go to: its holders. Work that had a holder and lost them, by an
	exit or a transfer, goes to the accountable person until somebody has it again."""
	doing = holders(kra, day)
	if doing or not was_given(kra, day):
		return doing
	person = responsible(kra, day)
	return [person] if person else []


def was_given(kra: str, day=None) -> bool:
	"""Whether anybody ever held the KRA up to the day."""
	return bool(
		frappe.db.sql(
			"""
			SELECT 1 FROM `tabKRA Assignment Item` i
			JOIN `tabKRA Assignment` s ON s.name = i.parent AND i.parenttype = 'KRA Assignment'
			WHERE s.docstatus = 1 AND s.from_date <= %s AND i.kra = %s LIMIT 1
			""",
			(getdate(day or today()), kra),
		)
	)


def _is_active(employee) -> bool:
	return bool(employee) and frappe.db.get_value("Employee", employee, "status") == "Active"


def backup(employee: str, kra: str | None, day=None) -> str | None:
	"""Who does this work while the employee is on leave, when the assignment names somebody
	who is still active."""
	for row in held_by([employee], day).get(employee, []) if kra else []:
		if row.kra == kra and _is_active(row.backup):
			return row.backup
	return None


def target_for(task, employee: str | None, day=None) -> float:
	"""The target of a job for this employee: their own when the assignment gives one. ``task``:
	name or a row with name and target_value."""
	if isinstance(task, str):
		task = frappe.db.get_value("HRMS Task", task, ["name", "target_value"], as_dict=True)
	if not task:
		return 0.0
	assignment = in_force(day, employees=[employee]).get(employee) if employee else None
	own = assignment and frappe.db.get_value(
		"KRA Assignment Target", {"parent": assignment.name, "task": task.get("name")}, "target_value"
	)
	return flt(task.get("target_value") if own is None else own)


def kras_around(employee: str) -> set:
	"""The KRAs the employee does, is the backup for, or answers for as the accountable person."""
	company = frappe.db.get_value("Employee", employee, "company")
	stood_in_for = frappe.db.sql_list(
		"""
		SELECT DISTINCT s.employee FROM `tabKRA Assignment Item` i
		JOIN `tabKRA Assignment` s ON s.name = i.parent AND i.parenttype = 'KRA Assignment'
		WHERE i.backup = %s AND s.docstatus = 1
		""",
		employee,
	)
	kras = {
		row.kra
		for holder, rows in _rows_of(
			in_force(employees=[employee, *stood_in_for], companies=[company])
		).items()
		for row in rows
		if employee in (holder, row.backup)
	}
	for row in frappe.get_all(
		"KRA",
		filters={"status": "Active"},
		or_filters={"dri": employee, "acting_dri": employee},
		fields=["name", "dri", "acting_dri", "acting_until"],
	):
		if employee in (row.dri, effective_dri(row)):
			kras.add(row.name)
	return kras


# ------------------------------------------------------------- the work of a designation


def usual_work(designation: str | None, company: str | None) -> list:
	"""The KRAs the designation may have in this company, with their usual weights."""
	if not (designation and company):
		return []
	return frappe.db.sql(
		"""
		SELECT d.kra, d.weight
		FROM `tabDesignation KRA` d
		JOIN `tabKRA` k ON k.name = d.kra AND k.status = 'Active' AND k.company = %s
		WHERE d.parent = %s AND d.parenttype = 'Designation'
		ORDER BY d.idx
		""",
		(company, designation),
		as_dict=True,
	)


@frappe.whitelist()
def get_usual_work(employee: str) -> list:
	"""For the button on the form."""
	frappe.has_permission(ASSIGNMENT, "create", throw=True)
	frappe.has_permission("Employee", "read", employee, throw=True)
	return usual_work(*frappe.db.get_value("Employee", employee, ["designation", "company"]))


def draft_for(employee: str, from_date) -> str | None:
	"""A draft with the work of the employee's designation, for HR to complete. None when the
	designation lists no work or the employee has an assignment already."""
	work = usual_work(*frappe.db.get_value("Employee", employee, ["designation", "company"]))
	if not work or frappe.db.exists(ASSIGNMENT, {"employee": employee, "docstatus": ("<", 2)}):
		return None
	# with weights on some only, those are the ones everybody of the designation does
	usual = [row for row in work if flt(row.weight)] or work
	doc = frappe.get_doc(
		{
			"doctype": ASSIGNMENT,
			"employee": employee,
			"from_date": from_date,
			"kras": [{"kra": row.kra, "weight": flt(row.weight)} for row in usual],
		}
	)
	return doc.insert(ignore_permissions=True).name


def draft_for_joiner(doc, method=None):
	"""Employee after_insert. A joiner is not refused over it."""
	flags = frappe.flags
	if flags.in_import or flags.in_patch or flags.in_migrate or flags.in_install or doc.status != "Active":
		return
	frappe.db.savepoint("work_of_joiner")
	try:
		draft_for(doc.name, doc.date_of_joining or today())
	except Exception:
		frappe.db.rollback(save_point="work_of_joiner")
		frappe.log_error(title=f"No KRA Assignment drafted for {doc.name}")


@frappe.whitelist(methods=["POST"])
def draft_for_designation(designation: str, company: str, from_date: str) -> dict:
	"""Drafts for everybody of the designation who has no assignment yet."""
	frappe.has_permission(ASSIGNMENT, "create", throw=True)
	if not usual_work(designation, company):
		frappe.throw(_("{0} lists no KRAs of {1}.").format(designation, company))
	made = []
	for row in frappe.get_list(
		"Employee",
		filters={"designation": designation, "company": company, "status": "Active"},
		fields=["name", "date_of_joining"],
		limit_page_length=0,
	):
		name = draft_for(row.name, max(getdate(from_date), getdate(row.date_of_joining or from_date)))
		if name:
			made.append(name)
	return {"made": made}


# ------------------------------------------------------------------------ handing over


@frappe.whitelist(methods=["POST"])
def hand_over(
	kra: str, to_employee: str, from_date: str, weight: float, from_employee: str | None = None
) -> dict:
	"""Give a KRA to somebody, and take it from whoever has it when ``from_employee`` is named.
	Makes a draft for each of them; the other weights keep their proportions."""
	frappe.has_permission(ASSIGNMENT, "create", throw=True)
	weight = flt(weight)
	if not 0 < weight <= 100:
		frappe.throw(_("The weight is between 1 and 100."))
	if from_employee == to_employee:
		frappe.throw(_("Choose two different employees."))
	receiving = _work_now(to_employee, from_date)
	if any(row["kra"] == kra for row in receiving):
		frappe.throw(_("{0} does this work already.").format(_name_of(to_employee)))
	made = [
		_draft(to_employee, from_date, [*_scaled(receiving, 100 - weight), {"kra": kra, "weight": weight}])
	]
	if from_employee:
		giving = _work_now(from_employee, from_date)
		if not any(row["kra"] == kra for row in giving):
			frappe.throw(_("{0} does not do this work.").format(_name_of(from_employee)))
		rest = [row for row in giving if row["kra"] != kra]
		made.append(_draft(from_employee, from_date, _scaled(rest, 100)))
	return {"made": made}


def _name_of(employee) -> str:
	return frappe.db.get_value("Employee", employee, "employee_name") or employee


def _work_now(employee, day) -> list:
	return [
		{"kra": row.kra, "weight": flt(row.weight), "backup": row.backup}
		for row in held_by([employee], day).get(employee, [])
	]


def _scaled(rows, total) -> list:
	"""The rows with weights in the same proportions, whole numbers that add up to the total."""
	now = sum(row["weight"] for row in rows)
	if not now:
		return []
	rows = [{**row, "weight": int(row["weight"] / now * total)} for row in rows]
	# what rounding down left over goes to the heaviest
	max(rows, key=lambda row: row["weight"])["weight"] += total - sum(row["weight"] for row in rows)
	return [row for row in rows if row["weight"] > 0]


def _draft(employee, from_date, rows) -> str:
	waiting = frappe.db.get_value(ASSIGNMENT, {"employee": employee, "docstatus": 0})
	if waiting:
		frappe.throw(
			_("{0} has a draft already: {1}. Finish or delete it first.").format(
				_name_of(employee), get_link_to_form(ASSIGNMENT, waiting)
			)
		)
	present = in_force(from_date, employees=[employee]).get(employee)
	return (
		frappe.get_doc(
			{
				"doctype": ASSIGNMENT,
				"employee": employee,
				"from_date": from_date,
				"kras": rows,
				# targets of a KRA that went are dropped when it is saved
				"targets": frappe.get_all(
					"KRA Assignment Target",
					filters={"parent": present.name if present else ""},
					fields=["task", "target_value"],
					order_by="idx",
				),
			}
		)
		.insert()
		.name
	)


def pass_on(kras=None):
	"""What hangs on these KRAs goes to whoever holds them now. Runs after an assignment is
	approved or cancelled; the nightly jobs do the same for those that start that day."""
	from indian_hrms_compliance.hr import compliance_owner
	from indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy import follow_holders
	from indian_hrms_compliance.hr.doctype.hrms_task.hrms_task import instantiate_due_tasks

	instantiate_due_tasks(kras=kras)
	follow_holders(kras)
	compliance_owner.refresh(compliance_owner.companies_of(kras) if kras else None)


# ---------------------------------------------------------------------- the employee's part


def asks_acceptance() -> bool:
	"""HR Settings > Approvals > Work: whether the employee accepts work that is approved now."""
	return hr_setting("work_acceptance", ACCEPTS) != DIRECT


def not_accepted(filters: dict, get=frappe.get_all, **kw) -> list:
	"""The assignments among these that wait for their employee to accept them. The only place that
	says which do: approved while HR Settings asked for it, not accepted, and it still asks."""
	if not asks_acceptance():
		return []
	waiting = {"docstatus": 1, "accepted_on": ("is", "not set"), "needs_acceptance": 1}
	return get(ASSIGNMENT, filters={**filters, **waiting}, limit_page_length=0, **kw)


def _open_to(employee: str) -> dict:
	"""The assignment in force and those to come."""
	present = in_force(employees=[employee]).get(employee)
	return {"employee": employee, "from_date": (">=", present.from_date if present else today())}


def to_accept(employee: str) -> list:
	"""Approved assignments, in force or coming, that the employee has not accepted yet."""
	return not_accepted(_open_to(employee), fields=["name", "from_date"], order_by="from_date")


def assigned(employee: str) -> list:
	"""Those the employee was given without being asked: they read them, with nothing to accept."""
	asked = {row.name for row in to_accept(employee)}
	rows = frappe.get_all(
		ASSIGNMENT,
		filters={**_open_to(employee), "docstatus": 1, "accepted_on": ("is", "not set")},
		fields=["name", "from_date"],
		order_by="from_date",
	)
	return [row for row in rows if row.name not in asked]


@frappe.whitelist()
def names_not_accepted(names: str | list) -> list:
	"""For the list in the desk: which of its rows wait for their employee."""
	names = [str(name) for name in frappe.parse_json(names) or []]
	return not_accepted({"name": ("in", names)}, get=frappe.get_list, pluck="name") if names else []


@frappe.whitelist(methods=["POST"])
def accept(name: str) -> dict:
	"""The employee has read their work and takes it on. Nobody does it for them."""
	doc = frappe.get_doc(ASSIGNMENT, name)
	user = frappe.db.get_value("Employee", doc.employee, "user_id")
	if user != frappe.session.user or (frappe.session.data or {}).get("impersonated_by"):
		frappe.throw(_("Only the employee accepts their own work."), frappe.PermissionError)
	if doc.docstatus != 1:
		frappe.throw(_("This is not approved."))
	if not doc.accepted_on:
		if not not_accepted({"name": name}):
			frappe.throw(_("This work was assigned to you directly. There is nothing to accept."))
		doc.db_set("accepted_on", now_datetime(), notify=True)
		doc.add_comment("Info", _("accepted this work"))
	return {"name": name, "accepted_on": str(doc.accepted_on)}
