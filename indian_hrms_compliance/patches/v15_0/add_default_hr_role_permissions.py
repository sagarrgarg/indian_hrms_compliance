from indian_hrms_compliance.setup import add_default_hr_permissions


def execute():
	"""HR roles' access on Company, Currency, Account, Cost Center, Role, Project and Task (see
	setup.add_default_hr_permissions), for sites installed before it existed."""
	add_default_hr_permissions()
