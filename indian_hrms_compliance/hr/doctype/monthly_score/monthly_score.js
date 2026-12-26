// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

const SCORE = "indian_hrms_compliance.hr.doctype.monthly_score.monthly_score";

frappe.ui.form.on("Monthly Score", {
	refresh(frm) {
		frm.disable_save();
		const ask = (label, method, field) =>
			frm.add_custom_button(label, () =>
				frappe.prompt(
					field,
					(values) =>
						frappe
							.call({ method: `${SCORE}.${method}`, args: { name: frm.doc.name, ...values }, freeze: true })
							.then(() => frm.reload_doc()),
					label,
					__("Save"),
				),
			);
		if (frm.doc.__onload?.may_note) {
			ask(frm.doc.manager_note ? __("Change the Note") : __("Write a Note"), "write_note", {
				fieldname: "note",
				fieldtype: "Small Text",
				label: __("Note"),
				reqd: 1,
				default: frm.doc.manager_note,
				description: __("What went well, and what to do better next month."),
			});
		}
		if (frm.doc.__onload?.may_work_out) {
			ask(__("Work Out Again"), "work_out_again", {
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("What Was Wrong"),
				reqd: 1,
			});
		}
	},
});
