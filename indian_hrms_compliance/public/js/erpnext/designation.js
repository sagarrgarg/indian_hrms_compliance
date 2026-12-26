// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Designation", {
	setup(frm) {
		frm.set_query("kra", "kras", () => ({ filters: { status: "Active" } }));
	},

	refresh(frm) {
		if (frm.is_new() || !(frm.doc.kras || []).length || !frappe.model.can_create("KRA Assignment")) return;
		// a draft for everybody of the designation without one; HR corrects and sends them
		frm.add_custom_button(__("Draft KRA Assignments"), () => {
			frappe.prompt(
				[
					{
						fieldname: "company",
						fieldtype: "Link",
						options: "Company",
						label: __("Company"),
						default: frappe.defaults.get_user_default("Company"),
						reqd: 1,
					},
					{
						fieldname: "from_date",
						fieldtype: "Date",
						label: __("From Date"),
						default: frappe.datetime.month_start(),
						reqd: 1,
						description: __("Whoever joined later starts on their joining date."),
					},
				],
				(values) =>
					frappe
						.xcall("indian_hrms_compliance.hr.work.draft_for_designation", {
							designation: frm.doc.name,
							...values,
						})
						.then(({ made }) => {
							if (!made.length) {
								frappe.msgprint(__("Everybody of this designation has a KRA Assignment already."));
								return;
							}
							frappe.set_route("List", "KRA Assignment", { name: ["in", made] });
						})
						.catch(() => {}),
				__("Draft KRA Assignments"),
				__("Make Drafts"),
			);
		});
	},
});
