// Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Employee Separation", {
	setup: function (frm) {
		frm.add_fetch("employee_separation_template", "company", "company");
		frm.add_fetch("employee_separation_template", "department", "department");
		frm.add_fetch("employee_separation_template", "designation", "designation");
		frm.add_fetch("employee_separation_template", "employee_grade", "employee_grade");
	},

	refresh: function (frm) {
		if (frm.doc.docstatus === 1 && frm.doc.employee && frappe.model.can_create("Full and Final Statement")) {
			frm.add_custom_button(__("Full and Final Statement"), () =>
				frappe
					.call({
						method: "indian_hrms_compliance.overrides.full_and_final_extension.make_full_and_final",
						args: { employee: frm.doc.employee },
						freeze: true,
					})
					.then((r) => {
						if (!r.message) return;
						if (r.message.name) {
							frappe.set_route("Form", "Full and Final Statement", r.message.name);
						} else {
							const doclist = frappe.model.sync(r.message.doc);
							frappe.set_route("Form", doclist[0].doctype, doclist[0].name);
						}
					}),
				__("Create")
			);
		}
		if (frm.doc.employee) {
			frm.add_custom_button(
				__("Employee"),
				function () {
					frappe.set_route("Form", "Employee", frm.doc.employee);
				},
				__("View"),
			);
		}
		if (frm.doc.project) {
			frm.add_custom_button(
				__("Project"),
				function () {
					frappe.set_route("Form", "Project", frm.doc.project);
				},
				__("View"),
			);
			frm.add_custom_button(
				__("Task"),
				function () {
					frappe.set_route("List", "Task", { project: frm.doc.project });
				},
				__("View"),
			);
		}
	},

	employee_separation_template: function (frm) {
		frm.set_value("activities", "");
		if (frm.doc.employee_separation_template) {
			frappe.call({
				method: "indian_hrms_compliance.controllers.employee_boarding_controller.get_onboarding_details",
				args: {
					parent: frm.doc.employee_separation_template,
					parenttype: "Employee Separation Template",
				},
				callback: function (r) {
					if (r.message) {
						$.each(r.message, function (i, d) {
							var row = frappe.model.add_child(
								frm.doc,
								"Employee Boarding Activity",
								"activities",
							);
							$.extend(row, d);
						});
					}
					refresh_field("activities");
				},
			});
		}
	},
});
