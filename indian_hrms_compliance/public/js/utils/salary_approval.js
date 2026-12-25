// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

// Salary Structure and Salary Structure Assignment: one person prepares, another approves,
// and submitting is the approval. The rules are on the server (hr/salary_approval.py).
frappe.provide("indian_hrms_compliance.salary_approval");

Object.assign(indian_hrms_compliance.salary_approval, {
	call(method, args) {
		return frappe.xcall(`indian_hrms_compliance.hr.salary_approval.${method}`, args);
	},

	form(frm) {
		const state = frm.doc.__onload?.salary_approval;
		if (!state || frm.is_new() || frm.is_dirty()) return;

		const act = (method, args) => {
			frappe.dom.freeze();
			return this.call(method, { doctype: frm.doctype, names: frm.doc.name, ...args })
				.then(() => frm.reload_doc())
				.finally(() => frappe.dom.unfreeze());
		};
		const esc = frappe.utils.escape_html;

		if (frm.doc.docstatus === 1) {
			// in the place of the standard Cancel, which goes by the rights of the role
			frm.page.clear_secondary_action();
			if (state.may_cancel) {
				frm.page.set_secondary_action(__("Cancel"), () =>
					this.ask_reason(
						(reason) => {
							frappe.dom.freeze();
							this.call("cancel", { doctype: frm.doctype, name: frm.doc.name, reason })
								.then(() => frm.reload_doc())
								.finally(() => frappe.dom.unfreeze());
						},
						__("Reason for cancelling"),
						__("Cancel {0}", [frm.doc.name]),
						__("Cancel it"),
					),
				);
			}
			return;
		}

		// in the place of Submit
		frm.page.clear_primary_action();
		if (state.may_approve) {
			frm.page.set_primary_action(__("Approve"), () =>
				frappe.confirm(
					[state.change && esc(state.change).replace("\n", "<br>"), __("Approve and submit {0}?", [esc(frm.doc.name)])]
						.filter(Boolean)
						.join("<br><br>"),
					() => act("approve", { modified: frm.doc.modified }),
				),
			);
		} else if (state.may_send && !state.nobody) {
			frm.page.set_primary_action(__("Send for Approval"), () => act("send_for_approval"));
		}
		if (state.may_decide) {
			frm.add_custom_button(__("Reject"), () =>
				this.ask_reason((reason) => act("reject", { reason })),
			)
				.addClass("btn-danger")
				.each(indian_hrms_compliance.es_button_style);
		}

		const status = frm.doc.approval_status;
		const who = state.approvers.map(esc).join(", ");
		const lines = [];
		if (state.nobody) {
			lines.push(esc(state.nobody));
		} else if (status === "Pending Approval") {
			lines.push(state.may_decide ? __("Waits for your approval.") : __("Waits for approval by {0}.", [who]));
		} else if (status === "Rejected") {
			lines.push(
				__("Rejected by {0}: {1}", [
					esc(frappe.user.full_name(frm.doc.approved_by)),
					esc(frm.doc.approval_note || ""),
				]),
			);
		} else if (!state.may_approve) {
			lines.push(__("Counts for pay once approved by {0}.", [who]));
		}
		if (state.change) lines.push(...state.change.split("\n").map(esc));
		frm.dashboard.clear_headline();
		frm.set_intro("");
		if (lines.length) {
			frm.set_intro(
				lines.join("<br>"),
				state.nobody || status === "Rejected" ? "red" : status === "Pending Approval" ? "orange" : "blue",
			);
		}
	},

	ask_reason(then, label = __("Reason for rejection"), title = __("Reject"), button = __("Reject")) {
		frappe.prompt(
			[{ fieldname: "reason", fieldtype: "Small Text", label, reqd: 1 }],
			(v) => then(v.reason),
			title,
			button,
		);
	},

	indicator(doc) {
		if (cint(doc.docstatus) !== 0) return;
		const colour = { "Pending Approval": "orange", Rejected: "red" }[doc.approval_status];
		if (colour) {
			return [__(doc.approval_status), colour, `docstatus,=,0|approval_status,=,${doc.approval_status}`];
		}
	},

	// Send, Approve and Reject for the ticked rows
	list(listview) {
		const run = async (method, args) => {
			const names = listview.get_checked_items(true);
			const failed = [];
			let done = 0;
			const size = 25;
			for (let i = 0; i < names.length; i += size) {
				frappe.show_progress(__("Working"), i, names.length);
				try {
					const out = await this.call(method, {
						doctype: listview.doctype,
						names: JSON.stringify(names.slice(i, i + size)),
						...args,
					});
					done += out.done.length;
					failed.push(...out.failed);
				} catch (e) {
					break; // the server's message is on the screen
				}
			}
			frappe.hide_progress();
			listview.clear_checked_items();
			listview.refresh();
			if (failed.length) {
				const esc = frappe.utils.escape_html;
				frappe.msgprint({
					title: __("{0} done, {1} not", [done, failed.length]),
					indicator: "orange",
					message: failed.map((f) => `<b>${esc(f.name)}</b>: ${esc(f.why)}`).join("<br>"),
				});
			} else if (done) {
				frappe.show_alert({ message: __("{0} done", [done]), indicator: "green" });
			}
		};
		const hide = (label) =>
			listview.page.actions
				.find(".menu-item-label")
				.filter((i, el) => decodeURIComponent(el.dataset.label) === label)
				.closest("li")
				.remove();
		this.call("my_part", { doctype: listview.doctype }).then((part) => {
			// Approve submits; a plain Submit or Cancel is refused to whoever is no approver
			hide(__("Submit", null, "Button in list view actions menu"));
			if (!part.approves) hide(__("Cancel", null, "Button in list view actions menu"));
			if (part.sends) {
				listview.page.add_actions_menu_item(
					__("Send for Approval"),
					() => run("send_for_approval"),
					false,
				);
			}
			if (part.approves) {
				listview.page.add_actions_menu_item(
					__("Approve"),
					() =>
						frappe.confirm(
							__("Approve and submit the {0} ticked?", [listview.get_checked_items(true).length]),
							() => run("approve"),
						),
					false,
				);
				listview.page.add_actions_menu_item(
					__("Reject"),
					() => this.ask_reason((reason) => run("reject", { reason })),
					false,
				);
			}
		});
	},
});
