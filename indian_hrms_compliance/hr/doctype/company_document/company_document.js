// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

const COMPANY_DOCUMENT = "indian_hrms_compliance.hr.doctype.company_document.company_document";

frappe.ui.form.on("Company Document", {
	setup(frm) {
		frm.set_query("document_type", () => ({ filters: { kind: "Document" } }));
		frm.set_query("responsible_person", () => ({ filters: { enabled: 1, user_type: "System User" } }));
	},

	refresh(frm) {
		if (frm.is_new()) return;
		frm.trigger("say_expiry");
		const may = frm.doc.__onload || {};
		if (may.may_renew) frm.add_custom_button(__("Renewed"), () => frm.trigger("renew"));
		if (may.may_close) frm.add_custom_button(__("Close"), () => frm.trigger("close"));
	},

	document_type(frm) {
		if (!frm.is_new() || !frm.doc.document_type) return;
		frappe.db.get_value("Compliance Type", frm.doc.document_type, "renew_before_days").then(({ message }) => {
			const days = cint(message?.renew_before_days);
			frm.set_value("renew_before_days", days);
			// a registration without a renewal, as PAN or the certificate of incorporation
			if (!frm.doc.valid_till) frm.set_value("no_expiry", days ? 0 : 1);
		});
	},

	say_expiry(frm) {
		frm.dashboard.clear_headline(); // a save refreshes the form twice
		if (!frm.doc.valid_till || frm.doc.status === "Closed") return;
		const left = frappe.datetime.get_diff(frm.doc.valid_till, frappe.datetime.get_today());
		const day = frappe.datetime.str_to_user(frm.doc.valid_till);
		if (left < 0) {
			frm.dashboard.set_headline_alert(__("Expired on {0}, {1} days ago.", [day, -left]), "red");
		} else if (frm.doc.status === "Renewal Due") {
			frm.dashboard.set_headline_alert(__("Expires on {0}, in {1} days. Start the renewal.", [day, left]), "orange");
		}
	},

	renew(frm) {
		frappe.prompt(
			[
				{ fieldname: "file", fieldtype: "Attach", label: __("Copy of the New Version"), reqd: 1 },
				{
					fieldname: "document_number",
					fieldtype: "Data",
					label: __("Number"),
					default: frm.doc.document_number,
				},
				{ fieldname: "valid_from", fieldtype: "Date", label: __("Valid From") },
				{ fieldname: "no_expiry", fieldtype: "Check", label: __("No Expiry") },
				{
					fieldname: "valid_till",
					fieldtype: "Date",
					label: __("Valid Till"),
					depends_on: "eval:!doc.no_expiry",
					mandatory_depends_on: "eval:!doc.no_expiry",
				},
			],
			(values) =>
				frappe
					.xcall(`${COMPANY_DOCUMENT}.renew`, { name: frm.doc.name, ...values })
					.then(() => {
						frappe.show_alert({ message: __("Renewed. The old version is kept below."), indicator: "green" });
						frm.reload_doc();
					})
					.catch(() => {}),
			__("Renewed"),
			__("Save"),
		);
	},

	close(frm) {
		frappe.prompt(
			[{ fieldname: "reason", fieldtype: "Small Text", label: __("Why It Is No Longer Needed"), reqd: 1 }],
			({ reason }) =>
				frappe
					.xcall(`${COMPANY_DOCUMENT}.close`, { name: frm.doc.name, reason })
					.then(() => frm.reload_doc())
					.catch(() => {}),
			__("Close {0}", [frm.doc.title]),
			__("Close"),
		);
	},
});
