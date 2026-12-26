# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""What a month of work scores.

The score of a KRA is the average of what is measured in it:

- each job with a number is a measure of its own: the part of the target reached, at most 100%;
- all jobs with a tick or a file are one measure: the part done of those that fell due;
- all returns and renewals are one measure: the part filed by the due date.

A person's month is their KRA scores by weight, over the KRAs that had something to measure.
Weights that changed within the month count by days. Work taken over from somebody else counts
for whoever did it where they hold that KRA too, and otherwise for nobody.

The month that runs is worked out each time it is looked at. On the 5th of the next one it is
fixed in a Monthly Score, and a later change of targets or weights does not rewrite it.
"""

from collections import Counter, defaultdict

import frappe
from frappe import _
from frappe.utils import (
	add_months,
	cint,
	cstr,
	date_diff,
	flt,
	formatdate,
	get_first_day,
	get_last_day,
	getdate,
	today,
)

from indian_hrms_compliance.hr import work
from indian_hrms_compliance.hr.kpi import compute_kpis, is_done, is_lower_better, is_missed

RECORD = "Monthly Score"


def month_scores(employees, day=None) -> dict:
	"""{employee: {score, kras: [{kra, weight, score, measures: [{label, score, detail}]}]}} for
	everybody of them who had work in the month of the day. A score is None where nothing fell
	due."""
	start, end = getdate(get_first_day(day or today())), getdate(get_last_day(day or today()))
	held = work.held_between(employees, start, end)
	if not held:
		return {}
	measures = defaultdict(list)
	for find in (_numbers, _ticks, _returns):
		for owner, measure in find(held, start, end):
			measures[owner].append(measure)

	scores = {}
	for employee, spans in held.items():
		kras = []
		for kra, weight in _weights(spans).items():
			found = measures.get((employee, kra), [])
			score = flt(sum(m["score"] for m in found) / len(found), 1) if found else None
			kras.append({"kra": kra, "weight": weight, "score": score, "measures": found})
		measured = [row for row in kras if row["score"] is not None]
		total = sum(row["weight"] for row in measured)
		scores[employee] = {
			"score": flt(sum(row["weight"] * row["score"] for row in measured) / total, 1) if total else None,
			"kras": kras,
		}
	return scores


def _weights(spans) -> dict:
	"""{kra: weight} of the month: by the days each assignment was in force."""
	weights, days = defaultdict(float), 0
	for span in spans:
		if not span["kras"]:
			continue  # no work given in these days
		length = date_diff(span["last"], span["first"]) + 1
		days += length
		for kra, weight in span["kras"].items():
			weights[kra] += weight * length
	return {kra: flt(weight / days, 2) for kra, weight in weights.items()}


def _measure(label, score, detail) -> dict:
	return {"label": label, "score": flt(score, 1), "detail": detail}


def _numbers(held, start, end):
	for employee, jobs in compute_kpis(list(held), start, end).items():
		for kpi in jobs.values():
			if not kpi["expected"]:
				continue  # nothing has fallen due yet
			given = kpi["readings"] / kpi["expected"]
			score = kpi["achievement_pct"]
			if score is None:
				score = given * 100  # no number came in, or there is no target to compare with
			elif kpi["rollup_method"] != "Sum" or is_lower_better(kpi):
				# only a total to be reached falls short by itself when a number is missing
				score = min(100, score) * given
			unit = f" {kpi['measurement_unit']}" if kpi["measurement_unit"] else ""
			target = _("at most {0}") if is_lower_better(kpi) else _("target {0}")
			yield (
				(employee, kpi["kra"]),
				_measure(
					kpi["task_name"],
					max(0, min(100, score)),
					f"{_short(kpi['actual_value'])}{unit}, " + target.format(_short(kpi["target_value"])),
				),
			)


def _short(number) -> str:
	return f"{flt(number, 2):g}" if abs(flt(number)) < 1e6 else f"{flt(number):.0f}"


def _ticks(held, start, end):
	done, due = Counter(), Counter()
	for row in frappe.get_all(
		"Goal",
		filters={
			"goal_type": "Task Instance",
			"employee": ("in", list(held)),
			"task_template": ("is", "set"),
			"due_date": ("between", [start, end]),
		},
		fields=[
			"employee",
			"kra",
			"completion_type",
			"status",
			"progress",
			"due_date",
			"submitted_at",
		],
	):
		if row.completion_type == "Numeric Entry":
			continue
		finished = is_done(row)
		if finished or is_missed(row):
			due[(row.employee, row.kra)] += 1
			done[(row.employee, row.kra)] += finished
	for owner, count in due.items():
		yield (
			owner,
			_measure(_("Jobs"), done[owner] / count * 100, _("{0} of {1} done").format(done[owner], count)),
		)


def _returns(held, start, end):
	kras = {kra for spans in held.values() for span in spans for kra in span["kras"]}
	in_time, due = Counter(), Counter()
	for row in frappe.get_all(
		"Compliance Filing",
		filters={
			"kra": ("in", list(kras) or [""]),
			"due_date": ("between", [start, end]),
			"filing_status": ("in", ("Filed", "Late Filed", "Pending", "In Progress")),
			"supplementary": 0,  # payroll changed after it was filed
		},
		fields=["kra", "employee", "due_date", "filing_status", "named_by_hand"],
	):
		filed = row.filing_status == "Filed"
		if not filed and row.filing_status != "Late Filed" and getdate(row.due_date) >= getdate(today()):
			continue
		# a late one moves to whoever does the work now; it was due with somebody else
		person = row.employee
		if not cint(row.named_by_hand) and not _held_on(held.get(person), row.kra, row.due_date):
			person = work.responsible(row.kra, row.due_date)
		due[(person, row.kra)] += 1
		in_time[(person, row.kra)] += filed
	for owner, count in due.items():
		yield (
			owner,
			_measure(
				_("Returns and renewals"),
				in_time[owner] / count * 100,
				_("{0} of {1} in time").format(in_time[owner], count),
			),
		)


def _held_on(spans, kra, day) -> bool:
	return any(kra in span["kras"] and span["first"] <= getdate(day) <= span["last"] for span in spans or [])


# ------------------------------------------------------------------------ fixing a month


def fix_scores(day=None) -> list:
	"""Every night from the 5th on: the month before is fixed for everybody it is not fixed for
	yet. Returns the records made."""
	day = getdate(day or today())
	if day.day < work.SCORES_FIXED_ON:
		return []
	month = getdate(get_first_day(add_months(day, -1)))
	fixed = set(frappe.get_all(RECORD, filters={"month": month}, pluck="employee"))
	employees = set(
		frappe.get_all(
			work.ASSIGNMENT,
			filters={"docstatus": 1, "from_date": ("<=", get_last_day(month))},
			pluck="employee",
			distinct=True,
		)
	)
	made = []
	for employee, found in month_scores(sorted(employees - fixed), month).items():
		if found["score"] is None:
			continue
		frappe.db.savepoint("fix_score")
		try:
			doc = frappe.new_doc(RECORD)
			doc.update({"employee": employee, "month": month})
			doc.take(found)
			doc.insert(ignore_permissions=True)
			made.append(doc.name)
		except Exception:
			frappe.db.rollback(save_point="fix_score")
			frappe.log_error(title=f"Score of {employee} for {month:%m/%Y} could not be fixed")
	_tell(made, month)
	return made


def _tell(made, month):
	"""The employee sees the score; their manager is asked once for a note on each."""
	if not made:
		return
	from indian_hrms_compliance.hr.salary_approval import tell

	label = formatdate(month, "MMMM yyyy")
	waiting = defaultdict(list)
	for row in frappe.get_all(
		RECORD, filters={"name": ("in", made)}, fields=["name", "employee", "score", "manager"]
	):
		doc = frappe.get_doc(RECORD, row.name)
		user = frappe.db.get_value("Employee", row.employee, "user_id")
		if user:
			tell(user, _("Your work in {0}: {1}%.").format(label, f"{row.score:g}"), doc)
		if row.manager:
			waiting[row.manager].append(doc)
	for manager, docs in waiting.items():
		user = frappe.db.get_value("Employee", manager, "user_id")
		if user:
			tell(
				user,
				_("The scores of {0} for {1} people of your team are out. Write a line to each.").format(
					label, len(docs)
				),
				docs[0],
			)


# ------------------------------------------------------------------------------ a year


def year_rows(employee, start, end) -> list:
	"""The KRA rows of an Appraisal from the months fixed between the two days: the weights add
	up to 100, and the scores to the average of the months."""
	months = frappe.get_all(
		RECORD,
		filters={"employee": employee, "month": ("between", [get_first_day(start), getdate(end)])},
		pluck="name",
	)
	by_month = defaultdict(list)
	for row in frappe.get_all(
		"Monthly Score KRA",
		filters={"parent": ("in", months or [""]), "parenttype": RECORD, "measured": 1},
		fields=["parent", "kra", "weight", "score"],
		order_by="parent, idx",
	):
		by_month[row.parent].append(row)
	weights, scores = defaultdict(float), defaultdict(float)
	for rows in by_month.values():
		total = sum(flt(row.weight) for row in rows)
		for row in rows:
			share = flt(row.weight) / total / len(by_month)
			weights[row.kra] += share * 100
			scores[row.kra] += share * flt(row.score)
	rows = [
		{
			"kra": kra,
			"per_weightage": flt(weight, 2),
			"goal_completion": flt(scores[kra] / weight * 100, 2),
			"goal_score": flt(scores[kra], 2),
		}
		for kra, weight in sorted(weights.items(), key=lambda item: -item[1])
	]
	if rows:  # what rounding left over goes to the heaviest
		rows[0]["per_weightage"] = flt(100 - sum(row["per_weightage"] for row in rows[1:]), 2)
	return rows


def month_label(day) -> str:
	return cstr(formatdate(day, "MMM yyyy"))
