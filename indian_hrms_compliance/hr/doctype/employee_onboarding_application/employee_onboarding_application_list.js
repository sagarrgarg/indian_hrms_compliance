// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt
//
// List view of Employee Onboarding Application.
//
// A joining form comes from an accepted Job Offer (its Joining Form button, or the
// candidate accepting on the link), so the list offers no invite of its own.

const APP_DOCTYPE = "Employee Onboarding Application";

frappe.listview_settings[APP_DOCTYPE] = {
	add_fields: ["status", "submitted_on", "target_company", "target_designation"],
	get_indicator(doc) {
		const map = {
			Draft: ["Draft", "gray", "status,=,Draft"],
			"Pending Verification": [__("Pending"), "orange", "status,=,Pending Verification"],
			Verified: [__("Verified"), "blue", "status,=,Verified"],
			Converted: [__("Converted"), "green", "status,=,Converted"],
			Rejected: [__("Rejected"), "red", "status,=,Rejected"],
		};
		return map[doc.status];
	},
};
