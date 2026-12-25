// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

// Phase 6B-1 — PF ECR Filing form add-ons.
//
//   - "Generate ECR" button on Draft → calls
//     pf_ecr_generator.generate_pf_ecr, then reloads to show rows + file.
//   - "Mark as Filed" button on Generated → prompts for challan number,
//     calls pf_ecr_generator.mark_pf_ecr_filed.
//   - Download: the .txt for EPFO's portal, and the same rows as a CSV for Excel.

frappe.ui.form.on("PF ECR Filing", {
	onload(frm) {
		if (frm.is_new()) frm.trigger("company");
	},

	// the code is mandatory: take it from the company, where it is kept
	company(frm) {
		if (!frm.doc.company) return;
		frappe.db.get_value("Company", frm.doc.company, "pf_establishment_code").then(({ message }) => {
			if (message?.pf_establishment_code) {
				frm.set_value("establishment_code", message.pf_establishment_code);
			}
		});
	},

	refresh(frm) {
		if (frm.is_new()) return;

		// Generate ECR — only on Draft (or re-generate on Generated for fix-ups).
		if (frm.doc.filing_status === "Draft" || frm.doc.filing_status === "Generated") {
			const label = frm.doc.filing_status === "Generated" ? __("Regenerate ECR") : __("Generate ECR");
			frm.add_custom_button(
				label,
				() => {
					frappe.confirm(
						frm.doc.filing_status === "Generated"
							? __("This will overwrite existing rows + the attached ECR file. Continue?")
							: __("Generate the ECR from submitted Salary Slips for this wage month?"),
						() => {
							frappe.call({
								method: "indian_hrms_compliance.overrides.pf_ecr_generator.generate_pf_ecr",
								args: { pf_ecr_filing_name: frm.doc.name },
								freeze: true,
								freeze_message: __("Generating ECR..."),
								callback: (r) => {
									if (r.message) {
										frappe.show_alert({
											message: __("ECR generated: {0} member(s), challan ₹{1}.", [
												r.message.total_members,
												format_currency(r.message.total_remittance),
											]),
											indicator: "green",
										});
										frm.reload_doc();
									}
								},
							});
						}
					);
				},
				__("Actions")
			);
		}

		// Mark as Filed — only on Generated.
		if (frm.doc.filing_status === "Generated") {
			frm.add_custom_button(
				__("Mark as Filed"),
				() => {
					frappe.prompt(
						[
							{
								label: __("Challan Number"),
								fieldname: "challan_number",
								fieldtype: "Data",
								description: __("Enter the EPFO challan number after payment."),
							},
						],
						(values) => {
							frappe.call({
								method: "indian_hrms_compliance.overrides.pf_ecr_generator.mark_pf_ecr_filed",
								args: {
									pf_ecr_filing_name: frm.doc.name,
									challan_number: values.challan_number || "",
								},
								freeze: true,
								callback: () => {
									frappe.show_alert({
										message: __("Marked as Filed."),
										indicator: "green",
									});
									frm.reload_doc();
								},
							});
						},
						__("Mark PF ECR as Filed"),
						__("Confirm")
					);
				},
				__("Actions")
			);
		}

		// Quick download link.
		if (frm.doc.ecr_file) {
			frm.add_custom_button(
				__("ECR File for the Portal (.txt)"),
				() => window.open(frm.doc.ecr_file),
				__("Download")
			);
			frm.add_custom_button(
				__("Same Rows for Excel (.csv)"),
				() =>
					window.open(
						"/api/method/indian_hrms_compliance.overrides.pf_ecr_generator.download_pf_ecr_csv?" +
							new URLSearchParams({ pf_ecr_filing_name: frm.doc.name })
					),
				__("Download")
			);
		}
	},
});
