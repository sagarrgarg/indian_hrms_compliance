frappe.ui.form.on("ERP Company Link", {
	refresh(frm) {
		frm.trigger("load_names");
		if (frm.is_new()) return;
		const manager = frappe.user.has_role("System Manager");
		const call = (method, args) => frm.call(method, args).then(() => frm.reload_doc());
		frm.add_custom_button(__("Exchange Log"), () => frappe.set_route("List", "ERP Sync Message", { company: frm.doc.company }));
		if (manager && !frm.doc.send_salary) {
			frm.add_custom_button(__("Send Salary to the ERP"), () =>
				frappe.prompt(
					{
						fieldname: "start_date", fieldtype: "Date", reqd: 1, label: __("From payrolls that start on"),
						description: __("Earlier payrolls are not sent. The HRMS goes on booking salary in its own ledger too."),
					},
					({ start_date }) => call("switch_salary_on", { start_date }),
					__("Send Salary to the ERP"),
					__("Switch On")
				)
			);
		}
		if (manager && frm.doc.send_salary) {
			frm.add_custom_button(__("Stop Sending Salary"), () =>
				frappe.confirm(__("Send no more payrolls to the ERP? Those sent stay there."), () => call("switch_salary_off"))
			);
		}
		if (manager) {
			frm.fields_dict.employees.grid.add_custom_button(__("Suggest Pairs"), () =>
				frm.call("likely_employees").then(({ message }) => {
					for (const pair of message || []) frm.add_child("employees", pair);
					frm.refresh_field("employees");
					frappe.show_alert(message?.length ? __("{0} likely pairs added. Look them over, then save.", [message.length]) : __("No likely pairs were found."));
				})
			);
		}
		frm.trigger("show_check");
	},
	connection: (frm) => frm.trigger("load_names"),
	erp_company: (frm) => frm.trigger("load_names"),
	load_names(frm) {
		if (!frm.doc.connection || !frappe.user.has_role("System Manager")) return;
		const { connection, erp_company } = frm.doc;
		frappe.xcall("indian_hrms_compliance.erp_sync.admin.names_in_erp", { connection, erp_company }).then((erp) => {
			frm.erp = erp;
			frm.set_df_property("erp_company", "options", erp.companies);
			frm.events.offer_names(frm, erp);
		});
	},
	offer_names(frm, erp) {
		const people = (erp.employees || []).map((e) => ({ value: e.name, label: e.employee_name, description: e.name }));
		frm.fields_dict.employees.grid.update_docfield_property("erp_employee", "options", people);
		frm.set_query("employee", "employees", () => ({ filters: { company: frm.doc.company, status: "Active" } }));
	},
	show_check(frm) {
		frappe.xcall("indian_hrms_compliance.erp_sync.doctype.erp_company_link.erp_company_link.check_page", { name: frm.doc.name }).then((page) => {
			frm.events.show_names(frm, page.names);
			frm.events.show_payrolls(frm, page);
		});
	},
	show_names(frm, names) {
		frm.get_field("names_check").$wrapper.empty();
		for (const [flow, rows] of Object.entries(names)) frm.events.show_names_of(frm, flow, rows);
	},
	show_names_of(frm, flow, rows) {
		const esc = (text) => frappe.utils.escape_html(text || "");
		const box = $(`<div><h5>${__(flow)}</h5></div>`).appendTo(frm.get_field("names_check").$wrapper);
		const missing = rows.filter((row) => row.problem).length;
		box.append(`<p><span class="indicator-pill ${missing ? "red" : "green"}">${missing ? __("{0} without a match", [missing]) : __("Everything has a match")}</span></p>`);
		const table = $(`<table class="table table-bordered"><thead><tr><th>${__("Used For")}</th><th>${__("Here")}</th><th>${__("In the ERP")}</th><th></th></tr></thead><tbody></tbody></table>`).appendTo(box);
		for (const row of rows) {
			const line = $(`<tr><td>${esc(row.used_for)}</td><td>${esc(row.hrms_name)}</td><td></td><td></td></tr>`).appendTo(table.find("tbody"));
			const [there, action] = line.find("td").slice(2).toArray().map($);
			if (row.problem) there.append(`<span class="text-danger">${esc(row.problem)}</span>`);
			else there.append(`${esc(row.erp_name)} <span class="text-muted">(${esc(__(row.how))})</span>`);
			if (!row.hrms_name || !frappe.user.has_role("System Manager")) continue;
			const use = (erp_name) =>
				frm.call("confirm_name", { kind: row.kind, hrms_name: row.hrms_name, erp_name }).then(() => frm.reload_doc());
			if (row.offer) {
				$(`<button class="btn btn-xs btn-primary">${__("Use {0}?", [esc(row.offer)])}</button>`).appendTo(action).on("click", () => use(row.offer));
				action.append(" ");
			}
			$(`<button class="btn btn-xs btn-default">${__("Choose")}</button>`).appendTo(action).on("click", () => {
				const erp = frm.erp || {};
				const options = {
					Account: (erp.accounts || []).filter((a) => !a.is_group && !a.disabled).map((a) => a.name),
					"Cost Center": (erp.cost_centers || []).filter((c) => !c.is_group && !c.disabled).map((c) => c.name),
					Dimension: ((erp.dimensions || []).find((d) => d.name === row.hrms_name) || {}).values || [],
				}[row.kind];
				frappe.prompt(
					{ fieldname: "erp_name", fieldtype: "Autocomplete", reqd: 1, options, label: __("Name in the ERP") },
					({ erp_name }) => use(erp_name),
					row.hrms_name,
					__("Confirm")
				);
			});
		}
	},
	show_payrolls(frm, page) {
		const esc = (text) => frappe.utils.escape_html(text || "");
		const box = frm.get_field("payrolls").$wrapper.empty();
		for (const note of page.notes) box.append(`<p class="text-warning">${esc(note)}</p>`);
		if (!page.payrolls.length) {
			box.append(`<p class="text-muted">${__("No payroll since the start date.")}</p>`);
			return;
		}
		const lines = page.payrolls.map((row) => `<tr>
			<td><a href="/app/payroll-entry/${encodeURIComponent(row.payroll)}">${esc(row.payroll)}</a><br><span class="text-muted">${frappe.datetime.str_to_user(row.start_date)} – ${frappe.datetime.str_to_user(row.end_date)}</span></td>
			<td class="text-right">${esc(row.total)}</td><td class="text-right">${esc(row.erp_total)}</td>
			<td class="text-right">${esc(row.net)}</td><td class="text-right">${esc(row.erp_net)}</td>
			<td>${row.erp_document ? `<span class="indicator-pill ${row.same ? "green" : "red"}">${row.same ? __("Same") : __("Different")}</span> ` : ""}${row.message ? `<a href="/app/erp-sync-message/${row.message}">${esc(row.state)}</a>` : esc(row.state)}
			${row.reason ? `<br><span class="text-danger">${esc(row.reason)}</span>` : ""}</td></tr>`);
		box.append(`<table class="table table-bordered"><thead><tr><th>${__("Payroll")}</th><th>${__("Total Here")}</th><th>${__("Total in the ERP")}</th><th>${__("Net Payable Here")}</th><th>${__("Net Payable in the ERP")}</th><th></th></tr></thead><tbody>${lines.join("")}</tbody></table>`);
	},
});
