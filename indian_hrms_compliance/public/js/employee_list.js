// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

// Employee list: only a System Manager adds an employee directly
// (hr/joiner_gate.py). Everyone else gets "Add Joiner", which opens a new
// Employee Onboarding Application: send the invite link from it, or fill it in
// with a walk-in candidate.
(() => {
	const settings = (frappe.listview_settings["Employee"] = frappe.listview_settings["Employee"] || {});
	const erpnext_onload = settings.onload;
	settings.onload = function (listview) {
		if (erpnext_onload) erpnext_onload.call(this, listview);
		if (frappe.model.can_create("Employee")) return;
		if (!frappe.model.can_create("Employee Onboarding Application")) return;
		// The list clears its primary button for a doctype the user cannot create,
		// and sets it again after a row is unticked: put Add Joiner there each time.
		listview.set_primary_action = function () {
			this.page.set_primary_action(
				__("Add Joiner"),
				() => frappe.new_doc("Employee Onboarding Application"),
				"add"
			);
		};
		listview.set_primary_action();
	};
})();
