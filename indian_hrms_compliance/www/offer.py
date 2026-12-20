# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""The candidate's private offer page: /offer?token=... (hr/offer_flow.py).

Whoever holds the link sees the offer and its pay, and accepts or declines it. Nothing
here needs a login; the 48-character token is the key, and it ends with the offer.
"""

import frappe
from frappe import _

from indian_hrms_compliance.hr.offer_flow import candidate_view, offer_of_token

no_cache = 1


def get_context(context):
	token = frappe.form_dict.get("token") or ""
	offer = offer_of_token(token)
	context.no_cache = 1
	context.show_sidebar = False
	context.title = _("Your Job Offer")
	context.token = token if offer else ""
	context.offer = frappe._dict(candidate_view(offer)) if offer else None
	# a guest session answers with a POST, which carries this token
	context.csrf_token = frappe.sessions.get_csrf_token()
	frappe.db.commit()  # nosemgrep: the guest session and a lapsed status are kept
	return context
