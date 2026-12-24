// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.listview_settings["Leave Period"] = {
	onload(listview) {
		if (!frappe.user.has_role(["HR Manager", "System Manager"])) return;
		listview.page.add_inner_button(
			__("Set Up This Year's Leave"),
			indian_hrms_compliance.set_up_this_years_leave,
		);
	},
};
