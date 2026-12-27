# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from frappe.model.document import Document


class PushRegistration(Document):
	"""The last time a device of the user was registered for push messages (hr/push.py)."""
