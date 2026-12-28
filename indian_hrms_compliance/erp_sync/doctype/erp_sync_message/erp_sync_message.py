# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from indian_hrms_compliance.erp_sync import messages


class ERPSyncMessage(Document):
	@frappe.whitelist()
	def retry(self):
		frappe.only_for(("System Manager", "HR Manager"))
		self.check_permission("read")
		messages.retry(frappe.get_doc(self.doctype, self.name, for_update=True))

	@frappe.whitelist()
	def send_anyway(self):
		"""What was held back for somebody to look at goes, and who let it go is kept."""
		frappe.only_for(("System Manager", "HR Manager"))
		self.check_permission("read")
		# the form sends its own copy of the document: what counts is what is stored
		message = frappe.get_doc(self.doctype, self.name, for_update=True)
		if message.status != "On Hold" or not message.may_be_released:
			frappe.throw(_("This entry is not one that waits for your yes."))
		message.db_set({"released_by": frappe.session.user, "released_on": now_datetime(), "status": "Waiting"})
