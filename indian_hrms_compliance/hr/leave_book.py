# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The leave ledger of many employees, read once.

A balance is worked out for one employee and one leave type, and asks the ledger five times. A
report over a few hundred people asked it thousands of times. With a LeaveBook the same functions
of leave_application.py answer from what was read: `leave_balance_on(..., book=book)`."""

from collections import defaultdict

import frappe
from frappe.utils import getdate

from indian_hrms_compliance.utils.holiday_list import (
	get_holiday_list_ranges_for_employees,
	get_holidays_in_ranges_map,
)


class LeaveBook:
	def __init__(self, employees):
		self.employees = list(employees)
		self._allocations = {}
		self._rows = defaultdict(list)
		self._half_days = None
		self._holidays = None
		if not self.employees:
			return
		ledger = frappe.qb.DocType("Leave Ledger Entry")
		for row in (
			frappe.qb.from_(ledger)
			.select(
				ledger.employee,
				ledger.leave_type,
				ledger.from_date,
				ledger.to_date,
				ledger.leaves,
				ledger.transaction_name,
				ledger.transaction_type,
				ledger.holiday_list,
				ledger.is_carry_forward,
				ledger.is_expired,
			)
			.where(
				(ledger.docstatus == 1)
				& ledger.employee.isin(self.employees)
				& ((ledger.leaves < 0) | (ledger.is_expired == 1) | (ledger.is_carry_forward == 1))
			)
		).run(as_dict=True):
			self._rows[(row.employee, row.leave_type)].append(row)

	def allocations(self, employee, date) -> dict:
		"""get_leave_allocation_records of the employee on the day, asked for everybody at once."""
		from indian_hrms_compliance.hr.doctype.leave_application.leave_application import (
			allocation_records_of,
		)

		day = getdate(date)
		if day not in self._allocations:
			self._allocations[day] = allocation_records_of(self.employees, date) if self.employees else {}
		return self._allocations[day].get(employee) or frappe._dict()

	def entries(self, employee, leave_type, from_date, to_date) -> list:
		"""get_leave_entries: what was taken, encashed or expired and touches the period."""
		if not (from_date and to_date):
			return []
		first, last = getdate(from_date), getdate(to_date)
		return [
			row.copy()  # the caller cuts the dates to the period
			for row in self._rows[(employee, leave_type)]
			if (row.leaves < 0 or row.is_expired)
			and (
				first <= row.from_date <= last
				or first <= row.to_date <= last
				or (row.from_date < first and row.to_date > last)
			)
		]

	def half_day_date(self, application):
		"""The day of the half day in a leave application with one."""
		if self._half_days is None:
			with_one = {
				row.transaction_name for rows in self._rows.values() for row in rows if row.leaves % 1
			}
			self._half_days = dict(
				frappe.get_all(
					"Leave Application",
					filters={"name": ("in", list(with_one) or [""])},
					fields=["name", "half_day_date"],
					as_list=True,
				)
			)
		return self._half_days.get(application)

	def holidays(self, employee, leave_type, from_date, to_date) -> int:
		"""How many days of a leave are holidays and not counted. Somebody without a holiday list
		has none here: the leave form stops on that, a report about everybody does not."""
		if self._holidays is None:
			self._read_holidays()
		if leave_type in self._counts_holidays:
			return 0
		first, last = getdate(from_date), getdate(to_date)
		return sum(first <= row.holiday_date <= last for row in self._holidays.get(employee, ()))

	def _read_holidays(self):
		self._counts_holidays = set(
			frappe.get_all("Leave Type", filters={"include_holiday": 1}, pluck="name")
		)
		rows = [row for rows in self._rows.values() for row in rows]
		companies = dict(
			frappe.get_all(
				"Employee",
				filters={"name": ("in", self.employees)},
				fields=["name", "company"],
				as_list=True,
			)
		)
		self._holidays = get_holidays_in_ranges_map(
			get_holiday_list_ranges_for_employees(
				companies, min(row.from_date for row in rows), max(row.to_date for row in rows)
			)
		)

	def carried_forward_until(self, employee, leave_type, to_date, from_date):
		"""get_allocation_expiry_for_cf_leaves"""
		if not (from_date and to_date):
			return ""
		first, last = getdate(from_date), getdate(to_date)
		for row in self._rows[(employee, leave_type)]:
			if (
				row.is_carry_forward
				and row.transaction_type == "Leave Allocation"
				and first <= row.to_date <= last
			):
				return row.to_date
		return ""

	def expired_by_hand(self, employee, leave_type, from_date, end_date) -> float:
		"""get_manually_expired_leaves"""
		if not (from_date and end_date):
			return 0.0
		first, last = getdate(from_date), getdate(end_date)
		for row in self._rows[(employee, leave_type)]:
			if (
				row.is_expired
				and not row.is_carry_forward
				and row.transaction_type == "Leave Allocation"
				and row.from_date >= first
				and row.to_date < last
			):
				return row.leaves
		return 0.0
