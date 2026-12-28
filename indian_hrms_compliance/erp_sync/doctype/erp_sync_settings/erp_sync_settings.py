# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, get_url
from frappe.utils.password import set_encrypted_password

from indian_hrms_compliance.erp_sync import wire


class ERPSyncSettings(Document):
	def validate(self):
		if self.allow_http and not frappe.conf.developer_mode:
			frappe.throw(_("Plain http is for a test bench in developer mode only."))
		try:
			self.site_url = wire.clean_url(self.site_url or get_url(), allow_http=cint(self.allow_http))
		except wire.WireError as reason:
			frappe.throw(_(str(reason)), title=_("Address of this HRMS"))
		# the public half is worked out here and never taken from the form
		self.public_key = frappe.db.get_single_value(self.doctype, "public_key") or None
		if not self.public_key:
			private_key, self.public_key = wire.new_key_pair()
			set_encrypted_password(self.doctype, self.doctype, private_key, "private_key")
		self.private_key = "*" * 10
		self.site_code = wire.code_of(self.public_key)
