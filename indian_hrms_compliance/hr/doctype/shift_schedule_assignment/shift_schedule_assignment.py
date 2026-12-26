# Copyright (c) 2024, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, format_date, get_link_to_form, get_weekday, getdate, nowdate

from indian_hrms_compliance.hr.doctype.shift_assignment.shift_assignment import (
	MultipleShiftError,
	OverlappingShiftError,
)
from indian_hrms_compliance.hr.doctype.shift_assignment_tool.shift_assignment_tool import (
	create_shift_assignment,
)
from indian_hrms_compliance.utils.jobs import on_its_own


class ShiftScheduleAssignment(Document):
	def validate(self):
		self.validate_existing_shift_assignments()

	def validate_existing_shift_assignments(self):
		if self.has_value_changed("create_shifts_after") and not self.is_new():
			existing_shift_assignments, last_shift_end_date = self.get_existing_shift_assignments()
			if existing_shift_assignments:
				frappe.throw(
					msg=_(
						"Shift assignments for {0} after {1} are already created. Please change {2} date to a date later than {3} {4}"
					).format(
						frappe.bold(self.shift_schedule),
						frappe.bold(self.create_shifts_after),
						frappe.bold("Create Shifts After"),
						frappe.bold(last_shift_end_date),
						(
							"<br><br><ul><li>"
							+ "</li><li>".join(
								get_link_to_form("Shift Assignment", shift)
								for shift in existing_shift_assignments
							)
							+ "</li></ul>"
						),
					),
					title=_("Existing Shift Assignments"),
				)

	def get_existing_shift_assignments(self):
		shift_schedule_assignment = frappe.qb.DocType("Shift Schedule Assignment")
		shift_assignment = frappe.qb.DocType("Shift Assignment")

		query = (
			frappe.qb.from_(shift_assignment)
			.inner_join(shift_schedule_assignment)
			.on(shift_assignment.shift_schedule_assignment == shift_schedule_assignment.name)
			.select(shift_assignment.name, shift_assignment.end_date)
			.where(
				(shift_assignment.end_date >= self.create_shifts_after)
				& (shift_assignment.status == "Active")
				& (shift_assignment.employee == self.employee)
			)
			.orderby(shift_assignment.end_date)
		)

		existing_shifts = query.run(as_dict=True)

		existing_shift_assignments = [shift.name for shift in existing_shifts]
		last_shift_end_date = existing_shifts[-1].end_date if existing_shifts else None

		return existing_shift_assignments, last_shift_end_date

	def create_shifts(self, start_date: str, end_date: str | None = None, skip_overlaps: bool = False) -> None:
		"""One Shift Assignment for each run of consecutive days of the schedule.

		"Every 2 Weeks" counts from the first shift of the schedule, so a later run goes on in
		the same weeks. ``skip_overlaps``: a day on which the employee has another shift keeps that
		one, and the schedule goes on (the hourly job has nobody to tell)."""
		shift_schedule = frappe.get_doc("Shift Schedule", self.shift_schedule)
		every = {"Every Week": 1, "Every 2 Weeks": 2, "Every 3 Weeks": 3, "Every 4 Weeks": 4}[
			shift_schedule.frequency
		]
		repeat_on_days = {day.day for day in shift_schedule.repeat_on_days}

		date = getdate(start_date)
		end_date = getdate(end_date) if end_date else add_days(date, 90)
		last_day = frappe.db.get_value("Employee", self.employee, "relieving_date")
		if last_day:
			end_date = min(end_date, getdate(last_day))
		first_day = self.first_shift_day() or date

		def is_on(day):
			return (day - first_day).days // 7 % every == 0 and get_weekday(day) in repeat_on_days

		block_start = None
		while date <= end_date:
			next_day = add_days(date, 1)
			if is_on(date):
				block_start = block_start or date
				if date == end_date or not is_on(next_day):
					self.create_individual_assignment(
						shift_schedule.shift_type, block_start, date, skip_overlaps
					)
					block_start = None
			date = next_day

	def first_shift_day(self):
		first = frappe.get_all(
			"Shift Assignment",
			filters={"shift_schedule_assignment": self.name},
			order_by="start_date",
			limit=1,
			pluck="start_date",
		)
		return first[0] if first else None

	def create_individual_assignment(self, shift_type, start_date, end_date, skip_overlaps=False):
		savepoint = "shift_of_schedule"
		try:
			frappe.db.savepoint(savepoint)
			create_shift_assignment(
				self.employee,
				self.company,
				shift_type,
				start_date,
				end_date,
				self.shift_status,
				self.shift_location,
				self.name,
			)
		except (MultipleShiftError, OverlappingShiftError):
			if not skip_overlaps:
				raise
			frappe.db.rollback(save_point=savepoint)
			frappe.clear_messages()
			if start_date != end_date:
				for n in range((end_date - start_date).days + 1):
					day = add_days(start_date, n)
					self.create_individual_assignment(shift_type, day, day, skip_overlaps)
		self.db_set("create_shifts_after", end_date, update_modified=False)


def process_auto_shift_creation():
	left = set(frappe.get_all("Employee", filters={"status": "Left"}, pluck="name"))
	for row in frappe.get_all(
		"Shift Schedule Assignment",
		filters={"enabled": 1, "create_shifts_after": ["<=", nowdate()]},
		fields=["name", "employee"],
	):
		if row.employee in left:
			continue
		with on_its_own(f"Shifts of the schedule {row.name}"):
			doc = frappe.get_doc("Shift Schedule Assignment", row.name)
			start_date = getdate(doc.create_shifts_after)
			doc.create_shifts(add_days(start_date, 1), skip_overlaps=True)
			if getdate(doc.create_shifts_after) == start_date:
				continue  # their last day is reached: no more shifts to make
			text = _(
				"Shift Assignments created for the schedule between {0} and {1} via background job"
			).format(frappe.bold(format_date(start_date)), frappe.bold(format_date(doc.create_shifts_after)))
			doc.add_comment(comment_type="Info", text=text)
