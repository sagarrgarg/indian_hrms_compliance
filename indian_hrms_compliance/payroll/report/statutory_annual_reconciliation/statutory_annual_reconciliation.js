// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["Statutory Annual Reconciliation"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			reqd: 1,
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "from_date",
			label: __("From Month"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.defaults.get_user_default("year_start_date") || frappe.datetime.year_start(),
		},
		{
			fieldname: "to_date",
			label: __("To Month"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.defaults.get_user_default("year_end_date") || frappe.datetime.year_end(),
		},
	],
	formatter(value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);
		if (column.fieldname.endsWith("_difference") && data && Math.abs(data[column.fieldname] || 0) >= 1) {
			value = `<span style="color: var(--red-600); font-weight: 600">${value}</span>`;
		}
		return value;
	},
};
