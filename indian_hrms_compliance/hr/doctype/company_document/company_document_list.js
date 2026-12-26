// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.listview_settings["Company Document"] = {
	add_fields: ["status", "valid_till"],
	get_indicator(doc) {
		const color = { Valid: "green", "Renewal Due": "orange", Expired: "red", Closed: "gray" }[doc.status];
		return [__(doc.status), color || "gray", `status,=,${doc.status}`];
	},
};
