// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

frappe.ui.form.on("HRMS Notice", {
	setup(frm) {
		frm.set_query("for_department", () =>
			frm.doc.for_company ? { filters: { company: frm.doc.for_company } } : {}
		);
	},

	onload(frm) {
		// Frappe fills a link to Company with the default company on every new form. Here blank
		// means everybody, so only somebody who looks after certain companies keeps it.
		if (frm.is_new() && !frm.doc.title && !frappe.defaults.get_user_permissions()?.Company) {
			frm.doc.for_company = "";
		}
	},

	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.doc.docstatus === 0) {
			const place = [frm.doc.for_company, frm.doc.for_branch, frm.doc.for_department].filter(Boolean);
			frm.set_intro(
				__("Submitting this notice puts it on the notice board of the employee app and notifies {0}.", [
					place.length ? frappe.utils.escape_html(place.join(", ")).bold() : __("everybody").bold(),
				]),
				"blue"
			);
		} else if (frm.doc.docstatus === 1 && frm.perm[0]?.write) {
			frm.events.show_reach(frm);
		}
	},

	show_reach(frm) {
		const name = frm.doc.name;
		frappe
			.call("indian_hrms_compliance.hr.doctype.hrms_notice.hrms_notice.get_reach", { name })
			.then(({ message }) => {
				if (!message || frm.doc.name !== name) return;
				const over = frm.doc.show_until && frm.doc.show_until < frappe.datetime.get_today();
				frm.set_intro(
					(over ? __("Off the notice board since its last day.") + " " : "") +
						__("Read by {0} of {1} people.", [message.read, message.people]),
					over ? "orange" : "blue"
				);
				if (!message.unread.length) return;
				frm.add_custom_button(__("Not Read Yet ({0})", [message.unread.length]), () =>
					frm.events.show_unread(message.unread)
				);
			});
	},

	show_unread(unread) {
		const esc = frappe.utils.escape_html;
		const rows = unread.map(
			(p) => `<tr>
				<td>${frappe.utils.get_form_link("Employee", p.name, true, esc(p.employee_name || p.name))}</td>
				<td>${esc(p.department || "")}</td>
				<td class="text-muted">${p.user_id ? "" : __("No login: tell them yourself")}</td>
			</tr>`
		);
		frappe.msgprint({
			title: __("Not Read Yet"),
			message: `<table class="table table-condensed">
				<tr><th>${__("Employee")}</th><th>${__("Department")}</th><th></th></tr>${rows.join("")}</table>`,
			wide: true,
		});
	},
});
