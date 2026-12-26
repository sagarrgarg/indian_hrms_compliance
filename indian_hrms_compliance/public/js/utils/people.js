// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

// People by name and designation, not by login (server side: hr/people.py).

const APP = "indian_hrms_compliance";
const OF_ERPNEXT = ["Employee", "Department"];

const app_of = (doctype) => {
	const module = doctype && frappe.get_meta(doctype)?.module;
	return module && (frappe.boot.module_app || {})[frappe.scrub(module)];
};

// a field about the login itself: the User ID of an Employee, User in Frappe's access records
const shows_login = (doctype, fieldname) =>
	(doctype === "Employee" && fieldname === "user_id") ||
	(fieldname === "user" && app_of(doctype) === "frappe");

export const is_ours = (doctype) => OF_ERPNEXT.includes(doctype) || app_of(doctype) === APP;

// Whom a person field of an HR document offers: the people of the company of the document
const people_of = (frm) => () => {
	const { company, employee } = frm?.doc || {};
	const filters = {};
	if (company) filters.company = company;
	else if (employee && typeof employee === "string") filters.employee = employee;
	return { filters };
};

const Link = frappe.ui.form.ControlLink.prototype;
const place = (control) => [control.df?.parent || control.doctype, control.df?.fieldname];

const { is_title_link, set_custom_query } = Link;
Link.is_title_link = function () {
	if (this.get_options() === "User" && shows_login(...place(this))) return false;
	return is_title_link.call(this);
};

// every search of a link field comes through here, in a form, in a row of a table and in a filter
Link.set_custom_query = function (args) {
	if (this.get_options() === "User" && !shows_login(...place(this)) && is_ours(place(this)[0])) {
		if (!this.get_query && !this.df.get_query) this.get_query = people_of(this.frm);
		this.df.filter_description = __("Active employees who can sign in");
		// a login is made with the employee, not from here
		this.df.only_select = 1;
	}
	return set_custom_query.call(this, args);
};

// a login made from an address alone has that address for a name
const name_or_nothing = (name) => (name?.includes?.("@") ? __("Name not available") : name);

const { get_link_title } = frappe.utils;
frappe.utils.get_link_title = (doctype, name) => {
	const title = get_link_title(doctype, name);
	return doctype === "User" ? name_or_nothing(title) : title;
};

const { user_info } = frappe;
frappe.user_info = (uid) => {
	const info = user_info(uid);
	return { ...info, fullname: name_or_nothing(info.fullname) };
};

// a name that came after the page was drawn
frappe.form.link_formatters["User"] = (value, doc, df) => {
	if (!value || shows_login(df?.parent || doc?.doctype, df?.fieldname)) return value;
	return frappe.utils.get_link_title("User", value) || frappe.user_info(value).fullname;
};

// A formatter on the field comes before the one for links: the login where the login is meant
$(document).on("form-load", (event, frm) => {
	for (const { fieldtype, options, fieldname } of frm.meta?.fields || []) {
		if (fieldtype !== "Link" || options !== "User" || !shows_login(frm.doctype, fieldname)) continue;
		const df = frappe.meta.get_docfield(frm.doctype, fieldname);
		if (df) df.formatter = (value) => frappe.utils.escape_html(value || "");
	}
});
