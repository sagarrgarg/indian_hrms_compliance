// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

frappe.query_reports["CTC Current vs Last"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "as_on",
			label: __("As On"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "department",
			label: __("Department"),
			fieldtype: "Link",
			options: "Department",
		},
		{
			fieldname: "employee",
			label: __("Employee"),
			fieldtype: "Link",
			options: "Employee",
		},
		{
			fieldname: "only_changed",
			label: __("Only those with a change"),
			fieldtype: "Check",
		},
	],

	formatter(value, row, column, data, default_formatter) {
		// never changed: an empty cell, not a zero
		if (data && !data.last_assignment && ["last_ctc", "change", "change_percent"].includes(column.fieldname)) {
			return "";
		}
		const shown = default_formatter(value, row, column, data);
		// a CTC opens its break-up
		const assignment =
			data && { last_ctc: data.last_assignment, current_ctc: data.current_assignment }[column.fieldname];
		if (assignment) {
			const href = frappe.router.make_url(["query-report", "Employee CTC Break-up"]);
			const query = new URLSearchParams({
				company: data.company,
				employee: data.employee,
				salary_structure_assignment: assignment,
			});
			return `<a href="${href}?${query}">${$("<div>").html(shown).text()}</a>`;
		}
		if (data && ["change", "change_percent"].includes(column.fieldname) && data.change) {
			return `<span class="${data.change > 0 ? "text-success" : "text-danger"}">${shown}</span>`;
		}
		return shown;
	},
};
