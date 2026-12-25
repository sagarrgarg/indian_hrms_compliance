frappe.listview_settings["Salary Structure"] = {
	add_fields: ["approval_status"],
	get_indicator: (doc) => indian_hrms_compliance.salary_approval.indicator(doc),
	onload: function (list_view) {
		indian_hrms_compliance.salary_approval.list(list_view);
		list_view.page.add_inner_button(__("Bulk Salary Structure Assignment"), function () {
			frappe.set_route("Form", "Bulk Salary Structure Assignment");
		});
	},
};
