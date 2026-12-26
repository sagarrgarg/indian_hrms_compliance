# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Daily tasks made for a holiday or weekly off before the scheduler looked at the holiday
list. The nightly run takes away those of the last months; the older ones go here, once."""


def execute():
	from indian_hrms_compliance.hr.doctype.hrms_task.hrms_task import remove_tasks_of_days_off

	remove_tasks_of_days_off(limit=100000)
