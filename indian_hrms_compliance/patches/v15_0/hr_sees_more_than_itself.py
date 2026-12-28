from indian_hrms_compliance.hr.hr_logins import lift_all


def execute():
	"""HR logins that were kept to their own Employee record see the people they look after."""
	lift_all()
