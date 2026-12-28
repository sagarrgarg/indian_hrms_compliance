// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

const POLICY = "indian_hrms_compliance.hr.doctype.hrms_policy.hrms_policy";

frappe.ui.form.on("HRMS Policy", {
	setup(frm) {
		frm.set_query("kra", () => ({
			filters: { status: "Active", ...(frm.doc.company && { company: frm.doc.company }) },
		}));
	},

	onload(frm) {
		// opened from a KRA or the library the kind is filled in already, and nothing has changed
		if (frm.is_new() && !frm.doc.policy_name) frm.trigger("ask_signature");
	},

	// what an SOP is asked for: a signature where it is somebody's work, none in the library
	kind: (frm) => frm.trigger("ask_signature"),
	kra: (frm) => frm.trigger("ask_signature"),
	ask_signature(frm) {
		if (frm.is_new()) frm.set_value("requires_acknowledgement", frm.doc.kind === "SOP" && !frm.doc.kra ? 0 : 1);
	},

	refresh(frm) {
		if (frm.doc.kind === "SOP") {
			frappe.xcall(`${POLICY}.get_topics`).then((topics) => frm.set_df_property("topic", "options", topics));
		}
		if (frm.is_new()) return;
		const link = (name) => frappe.utils.get_form_link("HRMS Policy", name, true);

		if (frm.doc.docstatus === 0) {
			frm.set_intro(
				frm.doc.supersedes
					? __("Submitting this version publishes it, and it replaces {0}.", [link(frm.doc.supersedes)])
					: __("Submitting publishes it. After that it changes only through a new version."),
				"blue"
			);
			return;
		}
		if (frm.doc.superseded_by) {
			frm.set_intro(
				__("Replaced by {0} from {1}.", [
					link(frm.doc.superseded_by),
					frappe.datetime.str_to_user(frm.doc.superseded_date),
				]),
				"orange"
			);
		} else if (frappe.model.can_create("HRMS Policy")) {
			frm.set_intro(__("This is published and does not change. Use New Version to change it."), "blue");
			frm.add_custom_button(__("New Version"), () => frm.events.new_version(frm)).addClass("btn-primary");
		}
		if (frm.doc.status === "Active" && frm.perm[0]?.submit) {
			frm.add_custom_button(__("Retire"), () => frm.events.retire(frm));
		}
	},

	new_version(frm) {
		frappe.call({
			method: `${POLICY}.next_version_of`,
			args: { name: frm.doc.name },
			callback: ({ message }) =>
				frappe.prompt(
					{
						fieldname: "version",
						label: __("New Version"),
						fieldtype: "Data",
						reqd: 1,
						default: message,
						description: __("Higher than {0}.", [frm.doc.version]),
					},
					({ version }) =>
						frappe
							.call({
								method: `${POLICY}.make_new_version`,
								args: { name: frm.doc.name, version },
								freeze: true,
							})
							.then((r) => r.message && frappe.set_route("Form", "HRMS Policy", r.message)),
					__("New Version of {0}", [frm.doc.policy_name]),
					__("Create Draft")
				),
		});
	},

	retire(frm) {
		frappe.prompt(
			{
				fieldname: "reason",
				label: __("Reason for Retiring"),
				fieldtype: "Small Text",
				reqd: 1,
				description: __("It goes out of force today, with nothing in its place."),
			},
			({ reason }) =>
				frappe
					.call({
						method: `${POLICY}.retire_policy`,
						args: { name: frm.doc.name, reason },
						freeze: true,
					})
					.then(() => frm.reload_doc()),
			__("Retire {0}", [frm.doc.policy_name]),
			__("Retire")
		);
	},
});
