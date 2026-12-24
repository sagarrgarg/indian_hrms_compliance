// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

// The statutory returns once filed (server rules: overrides/filed_returns.py): the form is
// closed, and a role chosen in HR Settings > Approvals can reopen a return marked as filed by mistake.
// Loaded for each return via doctype_js; the handlers are registered once.

frappe.provide("indian_hrms_compliance");

if (!indian_hrms_compliance.filed_return) {
	indian_hrms_compliance.filed_return = {
		refresh(frm) {
			const filed = !frm.is_new() && frm.doc.filing_status === "Filed";
			frm.meta.fields.forEach((df) => {
				if (frappe.model.layout_fields.includes(df.fieldtype)) return;
				if (df.set_only_once || df.fieldname === "notes") return;
				// the receipt often comes after filing: it can still be filled in once
				const awaited =
					["challan_number", "ack_number"].includes(df.fieldname) && !frm.doc[df.fieldname];
				frm.set_df_property(df.fieldname, "read_only", filed && !awaited ? 1 : df.read_only || 0);
			});
			if (!filed) return;

			frm.set_intro(__("Filed on {0}. A filed return is not changed.", [
				frappe.datetime.str_to_user(frm.doc.filed_on) || "—",
			]), "blue");
			if (!frm.doc.__onload?.may_reopen) return;
			frm.add_custom_button(
				__("Reopen"),
				() =>
					frappe.prompt(
						{
							fieldname: "reason",
							label: __("Why is it reopened?"),
							fieldtype: "Small Text",
							reqd: 1,
							description: __("Only for a return marked as filed by mistake. The reason stays on the return."),
						},
						({ reason }) =>
							frappe
								.call({
									method: "indian_hrms_compliance.overrides.filed_returns.reopen_return",
									args: { doctype: frm.doctype, name: frm.doc.name, reason },
									freeze: true,
								})
								.then(() => frm.reload_doc()),
						__("Reopen {0}", [frm.doc.name]),
						__("Reopen")
					),
				__("Actions")
			);
		},
	};

	[
		"PF ECR Filing",
		"ESI Monthly Contribution",
		"ESI Half Yearly Return",
		"Professional Tax Return",
		"LWF Return",
		"TDS Return Form 24Q",
	].forEach((doctype) =>
		frappe.ui.form.on(doctype, { refresh: indian_hrms_compliance.filed_return.refresh })
	);
}
