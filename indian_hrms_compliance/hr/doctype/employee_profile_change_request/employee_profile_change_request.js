// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

const PCR = "indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request.";

frappe.ui.form.on("Employee Profile Change Request", {
	refresh(frm) {
		const colour = { Submitted: "orange", Approved: "green", Rejected: "red", Withdrawn: "gray" }[frm.doc.status];
		if (colour) frm.page.set_indicator(__(frm.doc.status), colour);
		if (frm.is_new()) {
			// raised from the Employee or the app, never typed here
			frm.set_intro(__("Open the employee and use Request Change."), "orange");
			frm.disable_save();
			return;
		}
		frm.add_custom_button(__("Open Employee"), () => frappe.set_route("Form", "Employee", frm.doc.employee));
		const name = frm.doc.name;
		frappe.call({ method: PCR + "get_request_review", args: { name } }).then((r) => {
			if (r.message && frm.doc.name === name) show_review(frm, r.message);
		});
	},
});

function show_review(frm, review) {
	const esc = frappe.utils.escape_html;
	const cell = (v, fieldname) =>
		`<td style="white-space:pre-line;word-break:break-word">${
			indian_hrms_compliance.covered_text(v, fieldname) || `<span class="text-muted">${__("empty")}</span>`
		}</td>`;
	const open = review.status === "Submitted";
	const notes = [...review.warnings, ...(review.missing ? [review.missing] : [])]
		.map((w) => `<div class="alert alert-warning" style="margin-bottom:8px">${esc(w)}</div>`)
		.join("");
	frm.get_field("review_html").$wrapper.html(`${notes}
		<table class="table table-bordered" style="font-size:13px;table-layout:fixed">
			<thead><tr><th style="width:24%">${__("Field")}</th>
			<th>${open ? __("Now on the record") : __("Was")}</th><th>${__("Asked for")}</th></tr></thead>
			<tbody>${review.changes
				.map(
					(c) =>
						`<tr><td>${esc(c.label)}</td>${cell(c.current, c.fieldname)}${cell(c.new, c.fieldname)}</tr>`
				)
				.join("")}</tbody></table>`);
	if (!open) return;

	const reload = () => frm.reload_doc();
	if (review.can_decide) {
		frm.set_intro(__("Waits for your approval."), "blue");
		if (!review.missing) {
			frm.page.set_primary_action(__("Approve"), () =>
				frappe.confirm(__("Change the employee's record as shown?"), () =>
					frappe
						.call({ method: PCR + "approve_profile_change_request", args: { name: review.name }, freeze: true })
						.then(reload)
				)
			);
		}
		frm.add_custom_button(__("Reject"), () =>
			frappe.prompt(
				[
					{
						fieldname: "comment",
						fieldtype: "Small Text",
						label: __("Reason"),
						reqd: 1,
						description: __("Shown to the employee and to whoever asked."),
					},
				],
				({ comment }) =>
					frappe
						.call({
							method: PCR + "reject_profile_change_request",
							args: { name: review.name, comment },
							freeze: true,
						})
						.then(reload),
				__("Reject Request"),
				__("Reject")
			)
		);
	} else {
		frm.set_intro(esc(review.why_not), "orange");
	}
	if (review.can_withdraw) {
		frm.add_custom_button(__("Withdraw"), () =>
			frappe.confirm(__("Take this request back? Nothing on the employee's record changes."), () =>
				frappe
					.call({ method: PCR + "withdraw_profile_change_request", args: { name: review.name }, freeze: true })
					.then(reload)
			)
		);
	}
	if (review.missing) frm.add_custom_button(__("Attach Papers"), () => attach_papers(frm, review));
}

function attach_papers(frm, review) {
	const fields = [
		["proof", __("Cancelled Cheque or Passbook"), review.proof],
		["signed_letter", __("Letter Signed by the Employee"), review.signed_letter],
	]
		.filter(([, , have]) => !have)
		.map(([fieldname, label]) => ({ fieldname, label, fieldtype: "Attach" }));
	const dialog = new frappe.ui.Dialog({
		title: __("Attach Papers"),
		fields,
		primary_action_label: __("Attach"),
		primary_action(values) {
			frappe
				.call({ method: PCR + "attach_papers", args: { name: review.name, ...values }, freeze: true })
				.then((r) => {
					if (!r.message) return;
					dialog.hide();
					frm.reload_doc();
				});
		},
	});
	dialog.show();
}
