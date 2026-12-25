// Copyright (c) 2018, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Salary Structure Assignment", {
	setup: function (frm) {
		frm.set_query("employee", function () {
			return {
				query: "erpnext.controllers.queries.employee_query",
				filters: { company: frm.doc.company, is_virtual_employee: 0 },
			};
		});
		frm.set_query("salary_structure", function () {
			// This company's structures plus company-independent templates, limited
			// to ones valid for the employee's branch (or with no branch set).
			return {
				query: "indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure.salary_structure_query",
				filters: { company: frm.doc.company, employee: frm.doc.employee },
			};
		});

		frm.set_query("income_tax_slab", function () {
			return { filters: { docstatus: 1 } };
		});

		frm.set_query("payroll_payable_account", function () {
			var company_currency = erpnext.get_currency(frm.doc.company);
			return {
				filters: {
					company: frm.doc.company,
					root_type: "Liability",
					is_group: 0,
					account_currency: ["in", [frm.doc.currency, company_currency]],
				},
			};
		});

		frm.set_query("cost_center", "payroll_cost_centers", function () {
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
				},
			};
		});
	},

	refresh: function (frm) {
		indian_hrms_compliance.salary_approval.form(frm);
		frm.trigger("toggle_opening_balances_section");

		// Available pre-save: tweak base / variable / leave encashment and see
		// the formula-computed payslip.
		frm.add_custom_button(
			__("Preview Salary"),
			() => frm.trigger("open_salary_preview"),
			__("Actions"),
		);

		// CTC ladder for this assignment's base + the employee's actual UAN.
		frm.add_custom_button(
			__("Preview CTC"),
			() => {
				if (!frm.doc.salary_structure) {
					frappe.msgprint(__("Set a Salary Structure first."));
					return;
				}
				const open = (uan) =>
					indian_hrms_compliance.show_ctc_preview({
						salary_structure: frm.doc.salary_structure,
						base: frm.doc.base,
						variable: frm.doc.variable,
						uan_number: uan,
						title: __("CTC Preview — {0}", [
							frm.doc.employee_name || frm.doc.employee || frm.doc.salary_structure,
						]),
					});
				if (frm.doc.employee) {
					frappe.db
						.get_value("Employee", frm.doc.employee, "uan_number")
						.then((r) => open(r.message && r.message.uan_number ? 1 : 0));
				} else {
					open(0);
				}
			},
			__("Actions"),
		);

		if (frm.doc.docstatus != 1) return;

		frm.add_custom_button(
			__("Payroll Entry"),
			() => {
				frappe.model.with_doctype("Payroll Entry", () => {
					const doc = frappe.model.get_new_doc("Payroll Entry");
					frappe.set_route("Form", "Payroll Entry", doc.name);
				});
			},
			__("Create"),
		);
		frm.page.set_inner_btn_group_as_primary(__("Create"));

		frm.add_custom_button(
			__("Preview Salary Slip"),
			function () {
				frm.trigger("preview_salary_slip");
			},
			__("Actions"),
		);
	},

	employee: function (frm) {
		if (frm.doc.employee) {
			frm.trigger("set_payroll_cost_centers");
			frm.trigger("toggle_opening_balances_section");
		} else {
			frm.set_value("payroll_cost_centers", []);
		}
	},

	company: function (frm) {
		if (frm.doc.company) {
			frappe.db.get_value(
				"Company",
				frm.doc.company,
				"default_payroll_payable_account",
				(r) => {
					frm.set_value("payroll_payable_account", r.default_payroll_payable_account);
				},
			);
		}
	},

	preview_salary_slip: function (frm) {
		frappe.db.get_value(
			"Salary Structure",
			frm.doc.salary_structure,
			"salary_slip_based_on_timesheet",
			(r) => {
				const print_format = r.salary_slip_based_on_timesheet
					? "Salary Slip based on Timesheet"
					: "Salary Slip Standard";
				frappe.call({
					method: "indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure.make_salary_slip",
					args: {
						source_name: frm.doc.salary_structure,
						employee: frm.doc.employee,
						posting_date: frm.doc.from_date,
						as_print: 1,
						print_format: print_format,
						for_preview: 1,
					},
					callback: function (r) {
						const new_window = window.open();
						new_window.document.write(r.message);
					},
				});
			},
		);
	},

	open_salary_preview: function (frm) {
		indian_hrms_compliance.show_ctc_preview({
			for_employee: 1,
			salary_structure: frm.doc.salary_structure,
			employee: frm.doc.employee,
			base: frm.doc.base,
			variable: frm.doc.variable,
			income_tax_slab: frm.doc.income_tax_slab,
			title: __("Salary Preview — {0}", [
				frm.doc.employee_name || frm.doc.employee || frm.doc.salary_structure,
			]),
		});
	},

	set_payroll_cost_centers: function (frm) {
		if (frm.doc.payroll_cost_centers && frm.doc.payroll_cost_centers.length < 1) {
			frappe.call({
				method: "set_payroll_cost_centers",
				doc: frm.doc,
				callback: function (data) {
					refresh_field("payroll_cost_centers");
				},
			});
		}
	},

	toggle_opening_balances_section: function (frm) {
		if (!frm.doc.from_date || !frm.doc.employee || !frm.doc.salary_structure) return;

		frm.call("are_opening_entries_required").then((data) => {
			if (data.message) {
				frm.set_df_property("opening_balances_section", "hidden", 0);
			} else {
				frm.set_df_property("opening_balances_section", "hidden", 1);
			}
		});
	},

	from_date: function (frm) {
		if (frm.doc.from_date) {
			frm.trigger("toggle_opening_balances_section");
		}
	},

	income_tax_slab: function (frm) {
		frm.trigger("toggle_opening_balances_section");
	},
});
