"""Frappe HR v16 merges Interview Round into Interview Type: a type now carries the
designation, expected skills, expected rating and interviewers, and an Interview
links to its type.

Upstream renames each round's type to the round name, and has that patch switched
off: two rounds sharing one type cannot both be renamed. Here every round becomes
an Interview Type of the same name instead (merged into a type that already has
that name), and interviews and feedback are pointed at it. Runs after the schema
sync, while the Interview Round table and the old interview_round columns remain.
"""

import frappe


def execute():
	set_interview_type_names()

	if not frappe.db.table_exists("Interview Round"):
		return

	for round_ in frappe.db.sql("select * from `tabInterview Round`", as_dict=True):
		merge_round_into_type(round_)

	if frappe.db.has_column("Interview", "interview_round"):
		frappe.db.sql(
			"""update `tabInterview` set interview_type = interview_round
			where ifnull(interview_round, '') != ''"""
		)
	if frappe.db.has_column("Interview Feedback", "interview_round"):
		frappe.db.sql(
			"""update `tabInterview Feedback` set interview_type = interview_round
			where ifnull(interview_round, '') != ''"""
		)
	frappe.db.sql(
		"""update `tabInterview Feedback` feedback
		join `tabInterview` interview on interview.name = feedback.interview
		set feedback.interview_type = interview.interview_type
		where ifnull(feedback.interview_type, '') = '' and ifnull(interview.interview_type, '') != ''"""
	)


def set_interview_type_names():
	"""Interview Type is named by interview_type_name now (it was a prompt)."""
	frappe.db.sql(
		"""update `tabInterview Type` set interview_type_name = name
		where ifnull(interview_type_name, '') = ''"""
	)


def merge_round_into_type(round_):
	if frappe.db.exists("Interview Type", round_.name):
		interview_type = frappe.get_doc("Interview Type", round_.name)
	else:
		interview_type = frappe.new_doc("Interview Type")
		interview_type.interview_type_name = round_.name

	if not interview_type.description and round_.get("interview_type"):
		interview_type.description = frappe.db.get_value(
			"Interview Type", round_.interview_type, "description"
		)
	interview_type.designation = interview_type.designation or round_.get("designation")
	interview_type.expected_average_rating = interview_type.expected_average_rating or round_.get(
		"expected_average_rating"
	)

	if not interview_type.expected_skill_set:
		for skill in get_rows("Expected Skill Set", round_.name, ["skill", "description"]):
			interview_type.append("expected_skill_set", skill)

	existing = {row.user for row in interview_type.interviewers}
	for interviewer in get_rows("Interviewer", round_.name, ["user"]):
		if interviewer.user and interviewer.user not in existing:
			interview_type.append("interviewers", interviewer)
			existing.add(interviewer.user)

	interview_type.flags.ignore_permissions = True
	interview_type.flags.ignore_links = True
	interview_type.flags.ignore_mandatory = True
	interview_type.save()


def get_rows(doctype: str, parent: str, fields: list[str]) -> list:
	return frappe.get_all(
		doctype,
		filters={"parent": parent, "parenttype": "Interview Round"},
		fields=fields,
		order_by="idx",
	)
