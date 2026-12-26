// HR Command Centre: the employee lifecycle on one page.
// Every figure opens the list it was counted from; the payload comes from
// indian_hrms_compliance.api.command_centre and is cached on the server for ten minutes.

frappe.pages["hr-command-centre"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("HR Command Centre"),
		single_column: true,
	});
	wrapper.command_centre = new HRCommandCentre(page);
};

frappe.pages["hr-command-centre"].on_page_show = function (wrapper) {
	wrapper.command_centre && wrapper.command_centre.load();
};

class HRCommandCentre {
	constructor(page) {
		this.page = page;
		this.storage_key = "ihc_hr_command_centre_filters";
		this.filters = this.stored_filters();
		this.make_styles();
		this.$body = $(`
			<div class="hcc">
				<div class="hcc-bar">
					<div class="hcc-filters"></div>
					<div class="hcc-fresh"></div>
				</div>
				<div class="hcc-waiting"></div>
				<div class="hcc-sections"></div>
			</div>
		`).appendTo(page.body);
		// The page is open to every desk user so it can be the app's landing page;
		// the figures are for the HR team, and the server checks that again.
		this.for_hr = frappe.user.has_role(["HR Manager", "HR User", "System Manager"]);
		if (!this.for_hr) {
			this.$body.html(`
				<div class="hcc-card">
					<h3>${__("For the HR team")}</h3>
					<p>${__("This page shows HR's work across all employees. Your own leave, attendance, claims and payslips are in the employee app.")}</p>
					<a class="btn btn-primary btn-sm" href="/indian_hrms_compliance">${__("Open the employee app")}</a>
				</div>
			`);
			return;
		}
		this.make_filters();
		page.set_secondary_action(__("Refresh"), () => this.load(true), "refresh");
	}

	stored_filters() {
		try {
			return JSON.parse(localStorage.getItem(this.storage_key)) || {};
		} catch (e) {
			return {};
		}
	}

	month_options() {
		const options = [];
		const first = frappe.datetime.str_to_obj(frappe.datetime.month_start());
		for (let i = 0; i < 13; i++) {
			const d = new Date(first.getFullYear(), first.getMonth() - i, 1);
			options.push({
				value: frappe.datetime.obj_to_str(d),
				label: d.toLocaleString("en-IN", { month: "short", year: "numeric" }),
			});
		}
		return options;
	}

	make_filters() {
		const months = this.month_options();
		if (!months.some((m) => m.value === this.filters.month)) this.filters.month = months[0].value;
		const changed = (fieldname) => () => {
			const value = this.fields.get_value(fieldname) || null;
			if (value === (this.filters[fieldname] || null)) return;
			this.filters[fieldname] = value;
			localStorage.setItem(this.storage_key, JSON.stringify(this.filters));
			this.load();
		};
		this.fields = new frappe.ui.FieldGroup({
			body: this.$body.find(".hcc-filters")[0],
			fields: [
				{
					fieldname: "company",
					fieldtype: "Link",
					options: "Company",
					label: __("Company"),
					placeholder: __("All companies"),
					onchange: changed("company"),
				},
				{ fieldtype: "Column Break" },
				{
					fieldname: "branch",
					fieldtype: "Link",
					options: "Branch",
					label: __("Branch"),
					placeholder: __("All branches"),
					onchange: changed("branch"),
				},
				{ fieldtype: "Column Break" },
				{
					fieldname: "month",
					fieldtype: "Select",
					label: __("Month"),
					options: months,
					onchange: changed("month"),
				},
			],
		});
		this.fields.make();
		this.fields.set_values(this.filters);
	}

	load(refresh) {
		if (!this.for_hr) return;
		if (!this.payload) this.$body.find(".hcc-sections").html(`<div class="hcc-empty">${__("Loading…")}</div>`);
		const asked = JSON.stringify(this.filters);
		return frappe
			.call({
				method: "indian_hrms_compliance.api.command_centre.get_command_centre",
				args: Object.assign({ refresh: refresh ? 1 : 0 }, this.filters),
			})
			.then((r) => {
				// a slower answer for filters that have since changed is dropped
				if (!r.message || asked !== JSON.stringify(this.filters)) return;
				this.payload = r.message;
				this.render();
			});
	}

	// ---------------------------------------------------------------- drawing

	render() {
		const p = this.payload;
		const built = frappe.datetime.str_to_user(p.as_of);
		this.$body
			.find(".hcc-fresh")
			.html(
				`${__("As of {0}", [frappe.utils.escape_html(built)])} · <a class="hcc-refresh">${__("Refresh")}</a>`
			)
			.find(".hcc-refresh")
			.on("click", () => this.load(true));

		this.routes = [];
		const waiting = p.actions.length
			? p.actions.map((a) => this.action_html(a)).join("")
			: p.failed.length
			? ""
			: `<div class="hcc-empty">${__("Nothing is waiting on anyone.")}</div>`;
		this.$body.find(".hcc-waiting").html(`
			${this.failed_html(p)}
			<div class="hcc-card">
				<h3>${__("Waiting on someone")} <span class="hcc-count">${p.actions.length || ""}</span></h3>
				<div class="hcc-actions">${waiting}</div>
			</div>
		`);
		this.$body.find(".hcc-sections").html(p.sections.map((s) => this.section_html(s)).join(""));
		this.$body.find("[data-route]").on("click keydown", (e) => {
			if (e.type === "keydown" && e.key !== "Enter") return;
			const target = this.routes[$(e.currentTarget).data("route")];
			this.open(target.route, target.label);
		});
	}

	failed_html(p) {
		if (!(p.failed || []).length) return "";
		return `<div class="hcc-failed">${__("Could not be worked out: {0}. The reason is in the Error Log.", [
			frappe.utils.escape_html(p.failed.join(", ")),
		])}</div>`;
	}

	link(route, label) {
		if (!route) return "";
		this.routes.push({ route, label });
		return `data-route="${this.routes.length - 1}" role="link" tabindex="0"`;
	}

	value_html(item) {
		if (item.fmt === "text") return frappe.utils.escape_html(item.text || "");
		if (item.fmt === "currency") {
			return format_currency(item.value || 0, frappe.boot.sysdefaults.currency, 0);
		}
		return frappe.utils.escape_html(String(item.value == null ? "" : item.value));
	}

	action_html(a) {
		const e = frappe.utils.escape_html;
		const age = a.oldest_days ? `<span class="hcc-age">${__("oldest {0} days", [a.oldest_days])}</span>` : "";
		const amount = a.amount
			? `<span class="hcc-amount">${format_currency(a.amount, frappe.boot.sysdefaults.currency, 0)}</span>`
			: "";
		return `
			<div class="hcc-action hcc-${e(a.tone)}" ${this.link(a.route, a.label)}>
				<span class="hcc-dot"></span>
				<span class="hcc-what">${e(a.label)}${a.hint ? `<small>${e(a.hint)}</small>` : ""}</span>
				${age}${amount}
				<span class="hcc-badge">${e(String(a.count))}</span>
			</div>`;
	}

	section_html(s) {
		const e = frappe.utils.escape_html;
		const tiles = s.tiles
			.map(
				(t) => `
				<div class="hcc-tile hcc-${e(t.tone || "grey")}" ${this.link(t.route, t.label)}>
					<div class="hcc-value">${this.value_html(t)}</div>
					<div class="hcc-label">${e(t.label)}</div>
					${t.sub ? `<div class="hcc-sub">${e(t.sub)}</div>` : ""}
				</div>`
			)
			.join("");
		const rows = (s.rows || [])
			.map(
				(r) => `
				<div class="hcc-row hcc-${e(r.tone || "grey")}" ${this.link(r.route)}>
					<span class="hcc-what">${e(r.label)}${r.sub ? `<small>${e(r.sub)}</small>` : ""}</span>
					${r.note ? `<span class="hcc-age">${e(r.note)}</span>` : ""}
					<span class="hcc-amount">${this.value_html(r)}</span>
				</div>`
			)
			.join("");
		const unused = (s.unused || [])
			.map((u) => `<a ${this.link(u.route)}>${e(u.label)}</a>`)
			.join(", ");
		return `
			<div class="hcc-card" data-section="${e(s.key)}">
				<h3>${e(s.title)}
					${s.link ? `<a class="hcc-more" ${this.link(s.link.route)}>${e(s.link.label)}</a>` : ""}
				</h3>
				${tiles ? `<div class="hcc-tiles">${tiles}</div>` : ""}
				${rows ? `<div class="hcc-rows"><h4>${e(s.rows_title || "")}</h4>${rows}</div>` : ""}
				${unused ? `<div class="hcc-unused">${__("Not in use yet:")} ${unused}</div>` : ""}
			</div>`;
	}

	// ------------------------------------------------------------- drill-down

	open(route, label) {
		if (!route) return;
		if (route.type === "Names") {
			this.show_names(route, label);
		} else if (route.type === "List") {
			frappe.route_options = Object.assign({}, route.filters);
			frappe.set_route("List", route.doctype, "List");
		} else if (route.type === "Report") {
			frappe.set_route("query-report", route.report, route.filters || {});
		} else if (route.type === "Form") {
			frappe.set_route("Form", route.doctype, route.name);
		} else if (route.type === "Page") {
			// A page of the other module brings its own sidebar along (Frappe 16.65 and later).
			const sidebar = frappe.app && frappe.app.sidebar;
			const shells = frappe.boot.module_sidebars || {};
			if (route.shell && shells[route.shell] && sidebar && sidebar.setup) {
				try {
					sidebar.setup(route.shell);
				} catch (e) {
					// the page still opens, in the sidebar on screen
				}
			}
			frappe.set_route(route.page);
		}
	}

	// A figure that is a set worked out on the server: list its documents here. Sent to the list
	// view as a filter, the names would stay behind as that list's saved filter.
	show_names(route, label) {
		const e = frappe.utils.escape_html;
		const columns = {
			Employee: [
				["name", __("ID")],
				["employee_name", __("Name")],
				["company", __("Company")],
				["branch", __("Branch")],
				["department", __("Department")],
				["date_of_joining", __("Joined"), "date"],
				["relieving_date", __("Left"), "date"],
			],
			"Salary Structure Assignment": [
				["name", __("ID")],
				["employee", __("Employee")],
				["employee_name", __("Name")],
				["company", __("Company")],
				["from_date", __("From"), "date"],
				["annual_gross_earning", __("Gross a year"), "money"],
				["ctc", __("Cost to company a year"), "money"],
			],
			"Employee Advance": [
				["name", __("ID")],
				["employee", __("Employee")],
				["employee_name", __("Name")],
				["company", __("Company")],
				["posting_date", __("Date"), "date"],
				["paid_amount", __("Paid"), "money"],
				["claimed_amount", __("Claimed"), "money"],
				["return_amount", __("Returned"), "money"],
			],
		}[route.doctype] || [["name", __("ID")]];
		const money = (value) => format_currency(value || 0, frappe.boot.sysdefaults.currency, 0);
		frappe.db
			.get_list(route.doctype, {
				filters: { name: ["in", route.names.length ? route.names : ["__none__"]] },
				fields: columns.map((c) => c[0]),
				order_by: "name asc",
				limit: 2000,
			})
			.then((rows) => {
				const shown = columns.filter((c) => rows.some((r) => r[c[0]]));
				const cell = (row, [field, , kind]) => {
					if (field === "name") {
						return `<td><a href="${frappe.utils.get_form_link(route.doctype, row.name)}">${e(row.name)}</a></td>`;
					}
					if (kind === "money") return `<td class="text-right">${money(row[field])}</td>`;
					const value = row[field] || "";
					return `<td>${e(kind === "date" && value ? frappe.datetime.str_to_user(value) : value)}</td>`;
				};
				const totals = shown.some((c) => c[2] === "money")
					? `<tfoot><tr>${shown
							.map((c, i) =>
								c[2] === "money"
									? `<th class="text-right">${money(rows.reduce((sum, r) => sum + (r[c[0]] || 0), 0))}</th>`
									: `<th>${i ? "" : __("Total")}</th>`
							)
							.join("")}</tr></tfoot>`
					: "";
				const dialog = new frappe.ui.Dialog({
					title: `${label || __(route.doctype)} (${rows.length})`,
					size: "extra-large",
				});
				dialog.$body.html(`
					<div class="hcc-names">
						<table class="table table-bordered">
							<thead><tr>${shown
								.map((c) => `<th class="${c[2] === "money" ? "text-right" : ""}">${c[1]}</th>`)
								.join("")}</tr></thead>
							<tbody>${rows.map((row) => `<tr>${shown.map((c) => cell(row, c)).join("")}</tr>`).join("")}</tbody>
							${totals}
						</table>
						${rows.length ? "" : `<div class="hcc-empty">${__("Nothing to show.")}</div>`}
					</div>`);
				dialog.show();
			});
	}

	make_styles() {
		frappe.dom.set_style(`
			.hcc{max-width:1240px;margin:0 auto;padding-bottom:40px}
			.hcc-bar{display:flex;gap:16px;align-items:flex-end;justify-content:space-between;flex-wrap:wrap;margin:4px 0 12px}
			.hcc-filters{flex:1;min-width:320px;max-width:760px}
			.hcc-filters .form-section,.hcc-filters .section-body{padding:0;margin:0;border:0}
			.hcc-filters .frappe-control{margin-bottom:0}
			.hcc-fresh{font-size:12px;color:var(--text-muted);padding-bottom:6px;white-space:nowrap}
			.hcc-fresh a{cursor:pointer}
			.hcc-card{background:var(--card-bg);border:1px solid var(--border-color);border-radius:10px;padding:14px 16px;margin-bottom:14px}
			.hcc-card h3{font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--text-muted);margin:0 0 10px;display:flex;align-items:center;gap:8px}
			.hcc-card h4{font-size:11px;font-weight:600;color:var(--text-muted);margin:12px 0 4px}
			.hcc-more{margin-left:auto;font-size:12px;font-weight:500;text-transform:none;letter-spacing:0;cursor:pointer}
			.hcc-count{background:var(--bg-gray,var(--control-bg));border-radius:9px;padding:0 7px;font-size:11px}
			.hcc-count:empty{display:none}
			.hcc-sections{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:14px;align-items:start}
			.hcc-sections .hcc-card{margin-bottom:0}
			.hcc-tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
			.hcc-tile{border:1px solid var(--border-color);border-left:3px solid var(--hcc-tone,var(--border-color));border-radius:8px;padding:9px 11px;cursor:pointer;min-height:74px}
			.hcc-tile:hover,.hcc-action:hover,.hcc-row:hover{background:var(--control-bg)}
			.hcc-tile:focus-visible,.hcc-action:focus-visible,.hcc-row:focus-visible{outline:2px solid var(--primary);outline-offset:1px}
			.hcc-value{font-size:20px;font-weight:700;line-height:1.15;color:var(--text-color)}
			.hcc-label{font-size:12px;color:var(--text-color);margin-top:3px}
			.hcc-sub{font-size:11px;color:var(--text-muted);margin-top:2px}
			.hcc-action,.hcc-row{display:flex;align-items:center;gap:10px;padding:7px 6px;border-bottom:1px solid var(--border-color);cursor:pointer;font-size:13px;border-radius:4px}
			.hcc-action:last-child,.hcc-row:last-child{border-bottom:0}
			.hcc-failed{margin-bottom:16px;color:var(--red-600);font-weight:500}
			.hcc-actions{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));column-gap:24px}
			.hcc-dot{height:8px;width:8px;border-radius:50%;background:var(--hcc-tone,var(--gray-400));flex-shrink:0}
			.hcc-what{flex:1;min-width:0}
			.hcc-what small{display:block;color:var(--text-muted);font-size:11px}
			.hcc-age{font-size:11px;color:var(--text-muted);white-space:nowrap}
			.hcc-amount{font-size:12px;font-weight:600;white-space:nowrap}
			.hcc-badge{min-width:26px;text-align:center;font-size:12px;font-weight:700;border-radius:10px;padding:1px 8px;color:#fff;background:var(--hcc-tone,var(--gray-500))}
			.hcc-empty{color:var(--text-muted);font-size:13px;padding:8px 0}
			.hcc-unused{color:var(--text-muted);font-size:11px;margin-top:10px}
			.hcc-unused a{cursor:pointer}
			.hcc-names{max-height:65vh;overflow:auto;padding:var(--padding-md)}
			.hcc-names table{font-size:12px;margin:0}
			.hcc-red{--hcc-tone:var(--red-500,#e03636)}
			.hcc-amber{--hcc-tone:var(--orange-500,#e86c13)}
			.hcc-green{--hcc-tone:var(--green-500,#30a66d)}
			.hcc-blue{--hcc-tone:var(--blue-500,#0289f7)}
			.hcc-brand{--hcc-tone:var(--primary)}
			@media (max-width:520px){.hcc-sections,.hcc-actions{grid-template-columns:1fr}}
		`);
	}
}
