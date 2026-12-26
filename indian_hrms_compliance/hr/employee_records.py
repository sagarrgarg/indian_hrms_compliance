# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The records about an employee, and the field that says whose they are. hr/employee_access.py
limits who sees them; hooks.py reads this list, so nothing is imported here."""

# their own only: pay, tax and grievances
OWN = {
	"Salary Slip": "employee",
	"Employee Grievance": "raised_by",
	"Employee Benefit Application": "employee",
	"Employee Benefit Claim": "employee",
	"Employee Benefit Ledger": "employee",
	"Employee Other Income": "employee",
	"Employee Tax Exemption Declaration": "employee",
	"Employee Tax Exemption Proof Submission": "employee",
	"Data Erasure Request": "employee",
	"Leave Encashment": "employee",
	"Payroll Correction": "employee",
	"Salary Withholding": "employee",
}
# their own and those of the people below them
TEAM = {
	"Employee": "name",
	"Appraisal": "employee",
	"Asset Request": "employee",
	"Attendance": "employee",
	"Attendance Request": "employee",
	"Compensatory Leave Request": "employee",
	"Employee Advance": "employee",
	"Employee Checkin": "employee",
	"Employee Incentive": "employee",
	"Employee Promotion": "employee",
	"Employee Referral": "referrer",
	"Employee Transfer": "employee",
	"Expense Claim": "employee",
	"KRA Assignment": "employee",
	"Leave Application": "employee",
	"Retention Bonus": "employee",
	"Shift Assignment": "employee",
	"Shift Request": "employee",
	"Shift Schedule Assignment": "employee",
	"Employee Performance Feedback": "employee",
	"Timesheet": "employee",
	"Training Feedback": "employee",
	"Travel Request": "employee",
}
# no Company on the record: a User Permission on companies counts for the company of the employee
NO_COMPANY = {
	"Compensatory Leave Request": "employee",
	"Data Access Log": "subject_employee",
	"Data Erasure Request": "employee",
	"Employee Benefit Ledger": "employee",
	"Employee Checkin": "employee",
	"Employee Skill Map": "employee",
	"Training Feedback": "employee",
}
# about a place in the chart, below this employee
BELOW = {"Job Requisition": "reports_to"}
# besides, what the user wrote about somebody else
WRITTEN_BY = {"Employee Performance Feedback": "user"}
