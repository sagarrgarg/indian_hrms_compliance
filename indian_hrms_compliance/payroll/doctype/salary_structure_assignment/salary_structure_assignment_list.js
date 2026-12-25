frappe.listview_settings["Salary Structure Assignment"] = {
	add_fields: ["approval_status"],
	get_indicator: (doc) => indian_hrms_compliance.salary_approval.indicator(doc),
	onload: (listview) => indian_hrms_compliance.salary_approval.list(listview),
};
