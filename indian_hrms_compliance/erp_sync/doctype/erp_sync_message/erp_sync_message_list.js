frappe.listview_settings["ERP Sync Message"] = {
	get_indicator(doc) {
		const colours = { Done: "green", Waiting: "blue", Sent: "blue", "On Hold": "orange", Refused: "red", Failed: "red", "Not Needed": "gray" };
		return [__(doc.status), colours[doc.status], `status,=,${doc.status}`];
	},
};
