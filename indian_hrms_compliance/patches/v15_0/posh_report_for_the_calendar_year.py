import frappe
from frappe.utils import add_days, cint, getdate

from indian_hrms_compliance.overrides.compliance_calendar import (
	POSH_REPORT_DAYS_AFTER_YEAR_END,
	POSH_REPORT_NOTE,
)

REPORT = "POSH Annual Report"


def execute():
	"""The POSH annual report is for the calendar year (the Act, s.21), and is
	customarily given by 31 January. It was kept by fiscal year, with a calendar
	row that fell due on 31 December a year later."""
	carry_reports()
	move_definitions()
	move_calendar_rows()


def carry_reports():
	"""A report kept for a fiscal year becomes the report of the calendar year that
	fiscal year began in, where nine of its twelve months lie."""
	if not frappe.db.has_column(REPORT, "fiscal_year"):
		return
	reports = frappe.db.sql(
		"""select name, fiscal_year from `tabPOSH Annual Report`
		where ifnull(calendar_year, '') = '' and ifnull(fiscal_year, '') != ''""",
		as_dict=True,
	)
	for report in reports:
		began = frappe.db.get_value("Fiscal Year", report.fiscal_year, "year_start_date")
		if began:
			frappe.db.set_value(
				REPORT, report.name, "calendar_year", str(getdate(began).year), update_modified=False
			)


def move_definitions():
	"""Only where the date is still the one this app shipped."""
	shipped = frappe.get_all(
		"Compliance Return Definition",
		filters={"return_type": REPORT, "due_offset_from": "Calendar Year End", "due_offset_days": 0},
		fields=["name", "notes"],
	)
	for definition in shipped:
		frappe.db.set_value(
			"Compliance Return Definition",
			definition.name,
			{
				"due_offset_days": POSH_REPORT_DAYS_AFTER_YEAR_END,
				"notes": definition.notes or POSH_REPORT_NOTE,
			},
			update_modified=False,
		)


def move_calendar_rows():
	"""A row for April to March follows its report to the calendar year, or goes when
	no report was made for it: the daily job raises the calendar-year row."""
	rows = frappe.get_all(
		"Compliance Filing",
		filters={"return_type": REPORT},
		fields=["name", "period_start", "linked_filing_name"],
	)
	for row in rows:
		if not row.period_start or getdate(row.period_start).month != 4:
			continue
		year = row.linked_filing_name and cint(
			frappe.db.get_value(REPORT, row.linked_filing_name, "calendar_year")
		)
		if not year:
			frappe.delete_doc("Compliance Filing", row.name, ignore_permissions=True, force=True)
			continue
		last = getdate(f"{year}-12-31")
		frappe.db.set_value(
			"Compliance Filing",
			row.name,
			{
				"period_label": str(year),
				"period_start": getdate(f"{year}-01-01"),
				"period_end": last,
				"due_date": add_days(last, POSH_REPORT_DAYS_AFTER_YEAR_END),
			},
			update_modified=False,
		)
