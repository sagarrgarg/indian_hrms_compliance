// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("KRA Assignment", {
	setup(frm) {
		frm.set_query("employee", () => ({ filters: { status: "Active" } }));
		frm.set_query("kra", "kras", () => ({
			filters: { status: "Active", company: frm.doc.company || "" },
		}));
		frm.set_query("backup", "kras", () => ({
			filters: {
				status: "Active",
				company: frm.doc.company || "",
				name: ["!=", frm.doc.employee || ""],
			},
		}));
		frm.set_query("task", "targets", () => ({
			filters: {
				completion_type: "Numeric Entry",
				status: "Active",
				kra: ["in", (frm.doc.kras || []).map((row) => row.kra).filter(Boolean)],
			},
		}));
	},

	refresh(frm) {
		indian_hrms_compliance.salary_approval.form(frm);
		frm.trigger("show_total");
		if (frm.doc.docstatus === 0 && frm.doc.employee && frm.doc.approval_status !== "Pending Approval") {
			frm.add_custom_button(__("Fill from Designation"), () => frm.trigger("fill"));
		}
	},

	employee(frm) {
		if (frm.doc.employee && !(frm.doc.kras || []).length) frm.trigger("fill");
	},

	// the work the designation lists; HR takes off what this person does not do
	fill(frm) {
		frappe.xcall("indian_hrms_compliance.hr.work.get_usual_work", { employee: frm.doc.employee }).then((rows) => {
			const there = new Set((frm.doc.kras || []).map((row) => row.kra));
			const missing = rows.filter((row) => !there.has(row.kra));
			if (!missing.length) {
				if (frm.doc.kras?.length || !frm.doc.designation) return;
				frappe.show_alert(__("The designation {0} lists no KRAs of this company.", [frm.doc.designation]));
				return;
			}
			frm.doc.kras = (frm.doc.kras || []).filter((row) => row.kra);
			missing.forEach((row) => frm.add_child("kras", { kra: row.kra, weight: row.weight }));
			frm.refresh_field("kras");
			frm.dirty();
			frm.trigger("show_total");
		});
	},

	show_total(frm) {
		const total = (frm.doc.kras || []).reduce((sum, row) => sum + flt(row.weight), 0);
		if (frm.doc.docstatus === 0) frm.doc.total_weight = flt(total, 2);
		frm.refresh_field("total_weight");
		frm.set_df_property(
			"total_weight",
			"description",
			frm.doc.docstatus === 0 && frm.doc.kras?.length && flt(total, 2) !== 100
				? `<span class="text-danger">${__("The weights have to add up to 100.")}</span>`
				: "",
		);
	},
});

frappe.ui.form.on("KRA Assignment Item", {
	weight: (frm) => frm.trigger("show_total"),
	kras_remove: (frm) => frm.trigger("show_total"),
});
