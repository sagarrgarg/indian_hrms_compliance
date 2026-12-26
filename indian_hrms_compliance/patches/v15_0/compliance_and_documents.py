# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

"""Returns and company documents follow the KRA (hr/compliance_owner.py). What is on the
calendar goes on as it was:

- the kinds of return become records of Compliance Type, under the names they had;
- an open return keeps its person. One that differs from the person on its Compliance Return
  Definition was named by hand, and stays when a KRA takes the kind over;
- whoever looks after a return can open it, also on a site with its own rules for the doctype.
"""

import frappe

from indian_hrms_compliance.hr import approvers, compliance_owner
from indian_hrms_compliance.hr.doctype.compliance_type.compliance_type import seed


def execute():
	seed()
	mark_named_by_hand()
	approvers.give_read(compliance_owner.FILING, "Employee")
	compliance_owner.refresh()


def mark_named_by_hand():
	frappe.db.sql(
		"""
		UPDATE `tabCompliance Filing` f SET f.named_by_hand = 1
		WHERE f.filing_status IN %(open)s AND IFNULL(f.responsible_person, '') != ''
		AND NOT EXISTS (
			SELECT 1 FROM `tabCompliance Return Definition` d
			WHERE d.company = f.company AND d.return_type = f.return_type
			AND IFNULL(d.state, '') = IFNULL(f.state, '')
			AND d.responsible_person = f.responsible_person
		)
		""",
		{"open": compliance_owner.OPEN_FILING},
	)
