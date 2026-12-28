# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

from indian_hrms_compliance.erp_sync import LINK, SETTINGS, wire

# written by the connection itself, never by hand
KEPT = ("status", "public_key", "site_code", "requested_on", "approved_on", "approved_by", "last_seen")


class ERPConnection(Document):
	def validate(self):
		http = cint(frappe.db.get_single_value(SETTINGS, "allow_http")) and frappe.conf.developer_mode
		try:
			self.site_url = wire.clean_url(self.site_url, allow_http=http)
		except wire.WireError as reason:
			frappe.throw(_(str(reason)), title=_("Address of the ERP"))
		before = self.get_doc_before_save()
		if not before:
			self.update({**dict.fromkeys(KEPT), "status": "Not Connected"})
			return
		self.update({field: before.get(field) for field in KEPT})
		if before.site_url != self.site_url:
			# the address is part of every signature: another address is another site
			self.forget()

	def forget(self):
		self.update({**dict.fromkeys(KEPT), "status": "Not Connected"})

	def on_trash(self):
		if frappe.db.exists(LINK, {"connection": self.name}):
			frappe.throw(_("Companies are linked to this ERP. Remove their ERP Company Link first."))

	@frappe.whitelist()
	def approve(self, code: str):
		"""Let the ERP in. The administrator types the code its own page shows."""
		frappe.only_for("System Manager")
		row = frappe.db.get_value(self.doctype, self.name, ["status", "public_key"], as_dict=True, for_update=True)
		if row.status != "Waiting for Approval":
			frappe.throw(_("There is nothing to approve. Press Connect on the ERP first."))
		if not wire.same_code(code, row.public_key):
			frappe.throw(
				_(
					"This is not the code of the site that asked. Read it again on the ERP, in HRMS Client "
					"Settings. If it still differs, another site used this address: do not approve."
				),
				title=_("The Codes Differ"),
			)
		self.db_set({"status": "Connected", "approved_on": now_datetime(), "approved_by": frappe.session.user})
		self.add_comment("Info", _("Approved"))

	@frappe.whitelist()
	def block(self):
		frappe.only_for("System Manager")
		self.db_set("status", "Blocked")
		self.add_comment("Info", _("Blocked"))

	@frappe.whitelist()
	def reset(self):
		"""Forget the key: the ERP connects and is approved again."""
		frappe.only_for("System Manager")
		self.forget()
		self.db_set({field: self.get(field) for field in KEPT})
		self.add_comment("Info", _("Reset"))
