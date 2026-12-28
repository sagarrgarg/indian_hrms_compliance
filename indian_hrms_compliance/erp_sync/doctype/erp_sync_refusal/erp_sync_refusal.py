# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe.model.document import Document
from frappe.query_builder import Interval
from frappe.query_builder.functions import Now


class ERPSyncRefusal(Document):
	@staticmethod
	def clear_old_logs(days=180):
		table = frappe.qb.DocType("ERP Sync Refusal")
		frappe.db.delete(table, filters=(table.creation < (Now() - Interval(days=days))))
