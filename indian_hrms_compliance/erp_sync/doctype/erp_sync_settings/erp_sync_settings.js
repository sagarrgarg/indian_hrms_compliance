frappe.ui.form.on("ERP Sync Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Connections"), () => frappe.set_route("List", "ERP Connection"));
		frm.add_custom_button(__("Companies"), () => frappe.set_route("List", "ERP Company Link"));
		frm.add_custom_button(__("Exchange Log"), () => frappe.set_route("List", "ERP Sync Message"));
		frm.trigger("show_health");
	},
	show_health(frm) {
		frappe.xcall("indian_hrms_compliance.erp_sync.admin.health").then((rows) => {
			const esc = frappe.utils.escape_html;
			const box = frm.get_field("health").$wrapper.empty();
			if (!rows.length) {
				box.append(`<p class="text-muted">${__("No ERP is connected yet. Add one under Connections.")}</p>`);
				return;
			}
			const count = (row, status) => {
				const n = row.counts[status] || 0;
				if (!n) return "0";
				const route = `/app/erp-sync-message?connection=${encodeURIComponent(row.name)}&direction=Out&status=${encodeURIComponent(status)}`;
				return `<a href="${route}"><b>${n}</b></a>`;
			};
			const lines = rows.map((row) => `<tr>
				<td><a href="/app/erp-connection/${encodeURIComponent(row.name)}">${esc(row.name)}</a></td>
				<td><span class="indicator-pill ${row.colour}">${esc(row.state)}</span></td>
				<td>${row.last_seen ? frappe.datetime.comment_when(row.last_seen) : __("never")}</td>
				<td>${count(row, "Waiting")}</td><td>${count(row, "Sent")}</td><td>${count(row, "On Hold")}</td>
				<td>${count(row, "Refused")}</td><td>${count(row, "Failed")}</td>
				<td>${row.companies.map((c) => `${esc(c.company)}: ${esc(c.flows.join(", ") || __("nothing on"))}`).join("<br>")}</td>
			</tr>`);
			box.append(`<table class="table table-bordered"><thead><tr>
				<th>${__("ERP")}</th><th>${__("State")}</th><th>${__("Last Call")}</th><th>${__("Waiting")}</th>
				<th>${__("Sent, No Answer Yet")}</th><th>${__("On Hold")}</th><th>${__("Refused")}</th><th>${__("Failed")}</th>
				<th>${__("Companies")}</th></tr></thead><tbody>${lines.join("")}</tbody></table>`);
		});
	},
});
