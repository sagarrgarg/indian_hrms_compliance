frappe.listview_settings["HRMS Policy"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const colour = { Active: "green", Superseded: "orange", Retired: "gray" }[doc.status];
		return colour && [__(doc.status), colour, `status,=,${doc.status}`];
	},
};
