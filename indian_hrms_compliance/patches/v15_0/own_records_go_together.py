from indian_hrms_compliance.hr.hr_logins import keep_all_together


def execute():
	"""A login kept to one of its own records sees the others of the same person as well."""
	keep_all_together()
