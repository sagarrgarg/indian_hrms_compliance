// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

// Phase 6C — Compliance Filing form add-ons.
//
//   - Indicator banner when overdue.
//   - "Open Linked Filing" button when linked_filing_doctype + linked_filing_name set.
//   - "Mark as Filed" for HR and whoever looks after the return, with its proof.
//   - "Waive" and "Reopen" for HR, with the reason.
//   - A renewal is done on the Company Document itself.

const COMPLIANCE_FILING = "indian_hrms_compliance.hr.doctype.compliance_filing.compliance_filing";

frappe.ui.form.on("Compliance Filing", {
	setup(frm) {
		frm.set_query("return_type", () => ({ filters: { kind: "Return" } }));
		frm.set_query("responsible_person", () => ({ filters: { enabled: 1, user_type: "System User" } }));
	},

	refresh(frm) {
		if (frm.is_new()) return;
		const may = frm.doc.__onload || {};
		const renewal = frm.doc.linked_filing_doctype === "Company Document";

		// Overdue indicator banner.
		const today = frappe.datetime.get_today();
		const is_overdue =
			frm.doc.due_date &&
			frappe.datetime.str_to_obj(frm.doc.due_date) < frappe.datetime.str_to_obj(today) &&
			!["Filed", "Late Filed", "Waived", "Not Applicable"].includes(frm.doc.filing_status);

		if (is_overdue) {
			let text = __("Overdue: was due {0}, {1} day(s) ago.", [
				frappe.datetime.str_to_user(frm.doc.due_date),
				frappe.datetime.get_diff(today, frm.doc.due_date),
			]);
			if (frm.doc.penalty_amount) {
				text +=
					" " +
					__("Interest, damages and fees so far: about {0}.", [
						format_currency(frm.doc.penalty_amount, "INR", 0),
					]);
			}
			if (may.may_file) {
				text += " " + __("If it is already paid, use Actions > Mark as Filed with the payment date.");
			}
			frm.dashboard.set_headline(`<span style="color:#c0392b"><strong>${text}</strong></span>`);
		}

		// Open Linked Filing.
		if (frm.doc.linked_filing_doctype && frm.doc.linked_filing_name) {
			frm.add_custom_button(
				renewal ? __("Open Document") : __("Open Linked Filing"),
				() => {
					frappe.set_route(
						"Form",
						frm.doc.linked_filing_doctype,
						frm.doc.linked_filing_name
					);
				},
				__("Actions")
			);
		}

		if (may.may_reopen) {
			frm.add_custom_button(__("Reopen"), () => frm.trigger("reopen"), __("Actions"));
		}

		if (may.may_file) {
			frm.add_custom_button(
				__("Mark as Filed"),
				() => {
					frappe.prompt(
						[
							{
								label: __("Acknowledgement or Challan Number"),
								fieldname: "acknowledgement_number",
								fieldtype: "Data",
								default: frm.doc.acknowledgement_number,
							},
							{
								label: __("Copy"),
								fieldname: "proof",
								fieldtype: "Attach",
								description: __("The number or the copy: one of them is needed."),
							},
							{
								label: __("Paid / Filed On"),
								fieldname: "filed_on",
								fieldtype: "Date",
								default: frappe.datetime.get_today(),
								reqd: 1,
							},
							{
								label: __("Amount Paid"),
								fieldname: "amount_filed",
								fieldtype: "Currency",
								default: frm.doc.amount_filed || 0,
							},
						],
						(values) => {
							frappe.call({
								method: `${COMPLIANCE_FILING}.mark_as_filed`,
								args: {
									name: frm.doc.name,
									acknowledgement_number: values.acknowledgement_number || "",
									proof: values.proof || "",
									filed_on: values.filed_on,
									amount_filed: values.amount_filed || 0,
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
						__("Mark Compliance Filing as Filed"),
						__("Confirm")
					);
				},
				__("Actions")
			);

		}

		if (may.may_waive) {
			frm.add_custom_button(
				__("Waive"),
				() => {
					frappe.prompt(
						[
							{
								label: __("Reason"),
								fieldname: "reason",
								fieldtype: "Small Text",
								reqd: 1,
							},
						],
						(values) => {
							frappe.call({
								method: `${COMPLIANCE_FILING}.waive`,
								args: { name: frm.doc.name, reason: values.reason },
								freeze: true,
								callback: () => {
									frappe.show_alert({
										message: __("Waived."),
										indicator: "orange",
									});
									frm.reload_doc();
								},
							});
						},
						__("Waive Compliance Filing"),
						__("Confirm")
					);
				},
				__("Actions")
			);
		}
	},

	reopen(frm) {
		frappe.prompt(
			[{ label: __("Reason"), fieldname: "reason", fieldtype: "Small Text", reqd: 1 }],
			({ reason }) =>
				frappe
					.xcall(`${COMPLIANCE_FILING}.reopen`, { name: frm.doc.name, reason })
					.then(() => frm.reload_doc())
					.catch(() => {}),
			__("Reopen"),
			__("Reopen")
		);
	},
});
