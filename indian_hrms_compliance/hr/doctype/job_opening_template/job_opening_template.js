// Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Job Opening Template", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.set_intro(
			__("Choose this template on a Job Opening. The opening itself comes from an approved Job Requisition."),
			"blue",
		);
	},
});
