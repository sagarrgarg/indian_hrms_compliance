// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

const ACK =
	"indian_hrms_compliance.hr.doctype.employee_policy_acknowledgement.employee_policy_acknowledgement";

frappe.ui.form.on("Employee Policy Acknowledgement", {
	setup(frm) {
		frm.set_query("policy", () => ({
			filters: { docstatus: 1, status: "Active", ...(frm.doc.company && { company: frm.doc.company }) },
		}));
	},

	refresh(frm) {
		if (frm.is_new() || frm.doc.status !== "Pending") return;
		if (frm.doc.__onload?.is_own) {
			frm.add_custom_button(__("Acknowledge"), () => frm.events.acknowledge(frm)).addClass("btn-primary");
		} else if (frm.perm[0]?.write) {
			frm.add_custom_button(__("Record Signed Copy"), () => frm.events.record_signed_copy(frm));
		}
	},

	// the policy is read before it is signed
	async acknowledge(frm) {
		const policy = await frappe.db.get_doc("HRMS Policy", frm.doc.policy);
		const dialog = new frappe.ui.Dialog({
			title: `${policy.policy_name} · ${__("Version")} ${policy.version}`,
			size: "large",
			fields: [{ fieldtype: "HTML", fieldname: "policy" }],
			primary_action_label: __("I Acknowledge"),
			primary_action() {
				dialog.disable_primary_action();
				frappe
					.call({ method: `${ACK}.acknowledge_policy`, args: { name: frm.doc.name }, freeze: true })
					.then(() => {
						dialog.hide();
						frm.reload_doc();
					})
					.catch(() => dialog.enable_primary_action());
			},
		});
		const pdf = policy.attachment
			? `<p><a href="${encodeURI(policy.attachment)}" target="_blank" rel="noopener">${__(
					"Open the PDF"
			  )}</a></p>`
			: "";
		const steps = (policy.steps || []).length
			? `<ol>${policy.steps
					.map((row) => `<li>${frappe.utils.escape_html(row.step_text)}</li>`)
					.join("")}</ol>`
			: "";
		dialog.fields_dict.policy.$wrapper.html(
			`<div style="max-height:55vh;overflow:auto">${steps}${frappe.dom.remove_script_and_style(
				policy.content_html || ""
			)}</div>${pdf}<hr><p><em>${frappe.utils.escape_html(frm.doc.signed_text || "")}</em></p>`
		);
		dialog.show();
	},

	record_signed_copy(frm) {
		frappe.prompt(
			{
				fieldname: "signed_copy",
				label: __("Signed Copy"),
				fieldtype: "Attach",
				reqd: 1,
				description: __("A scan or photo of the copy signed by {0}, for an employee without a login.", [
					frm.doc.employee_name,
				]),
			},
			({ signed_copy }) =>
				frappe
					.call({
						method: `${ACK}.record_signed_copy`,
						args: { name: frm.doc.name, signed_copy },
						freeze: true,
					})
					.then(() => frm.reload_doc()),
			__("Record Signed Copy"),
			__("Record")
		);
	},
});
