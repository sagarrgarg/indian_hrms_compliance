frappe.listview_settings["Employee Policy Acknowledgement"] = {
	add_fields: ["status"],
	// a draft here is one waiting for the employee
	has_indicator_for_draft: true,
	get_indicator(doc) {
		const colour = { Pending: "orange", Acknowledged: "green", Closed: "gray" }[doc.status];
		return colour && [__(doc.status), colour, `status,=,${doc.status}`];
	},
};
