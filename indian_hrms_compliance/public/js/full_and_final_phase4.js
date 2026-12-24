// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

// Full and Final Statement add-ons: settle every line in one click, generate the
// exit letters, and jump to the Exit Request. Notice, gratuity, leave encashment
// and TDS lines are recomputed on every save.
frappe.ui.form.on("Full and Final Statement", {
	refresh(frm) {
		// what the statement could not settle by itself, one point per line
		const points = (frm.doc.settlement_notes || "").split("\n").filter(Boolean);
		if (frm.doc.docstatus === 0) {
			let intro = "";
			if (points.length) {
				const list = points.map((point) => `<li>${frappe.utils.escape_html(point)}</li>`).join("");
				intro = `<b>${__("Needs attention before paying")}</b><ul class="mb-0">${list}</ul>`;
			}
			// one person prepares, another submits (full_and_final_statement.py)
			if (frm.doc.prepared_by) {
				const who = frappe.utils.escape_html(frappe.user.full_name(frm.doc.prepared_by));
				intro += `<div>${
					frm.doc.prepared_by === frappe.session.user
						? __("You prepared this statement. Another HR Manager checks and submits it.")
						: __("Prepared by {0}. Check it and submit it without changing it.", [who])
				}</div>`;
			}
			if (intro) frm.set_intro(intro, points.length ? "orange" : "blue");
		}
		if (frm.is_new()) return;

		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(__("Mark All Settled"), () => {
				[...(frm.doc.payables || []), ...(frm.doc.receivables || [])].forEach((row) => {
					row.status = "Settled";
				});
				frm.refresh_field("payables");
				frm.refresh_field("receivables");
				frm.dirty();
				frm.save();
			});
			frm.add_custom_button(__("Generate Exit Letters"), () => {
				frappe.call({
					method: "indian_hrms_compliance.overrides.full_and_final_extension.generate_exit_letters_from_fnf",
					args: { fnf_name: frm.doc.name },
					freeze: true,
					freeze_message: __("Generating exit letters..."),
					callback: (r) => {
						if (r.message && r.message.length) {
							frappe.show_alert({
								message: __("Generated {0} letters. Open from the Appointment Letter list.", [
									r.message.length,
								]),
								indicator: "green",
							});
						}
					},
				});
			});
		}

		if (frm.doc.exit_request) {
			frm.add_custom_button(
				__("Exit Request"),
				() => frappe.set_route("Form", "Exit Request", frm.doc.exit_request),
				__("View")
			);
		}
	},
});
