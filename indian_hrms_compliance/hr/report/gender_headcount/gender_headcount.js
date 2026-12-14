// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.query_reports["Gender Headcount"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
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
			default: frappe.datetime.get_today(),
		},
		{
			fieldname: "branch",
			label: __("Location (Branch)"),
			fieldtype: "Link",
			options: "Branch",
		},
		{
			fieldname: "department",
			label: __("Department"),
			fieldtype: "Link",
			options: "Department",
		},
		{
			fieldname: "include_virtual_employees",
			label: __("Include Virtual Employees"),
			fieldtype: "Check",
		},
	],
};
