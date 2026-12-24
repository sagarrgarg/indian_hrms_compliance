// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.listview_settings["Salary Component"] = {
	onload(listview) {
		if (!frappe.user.has_role(["HR Manager", "System Manager"])) return;
		listview.page.add_inner_button(
			__("Sync Accounts"),
			indian_hrms_compliance.sync_salary_component_accounts,
		);
	},
};
