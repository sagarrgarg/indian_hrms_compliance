frappe.listview_settings["KRA Assignment"] = {
	add_fields: ["approval_status", "accepted_on", "from_date"],
	get_indicator(doc) {
		if (cint(doc.docstatus) === 1) {
			return doc.accepted_on
				? [__("Accepted"), "green", "accepted_on,is,set|docstatus,=,1"]
				: [__("Not Accepted Yet"), "yellow", "accepted_on,is,not set|docstatus,=,1"];
		}
		return indian_hrms_compliance.salary_approval.indicator(doc);
	},
	onload: (listview) => indian_hrms_compliance.salary_approval.list(listview),
};
