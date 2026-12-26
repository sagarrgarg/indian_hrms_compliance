// Hiring and Onboarding: the hiring chain step by step, from the job requisition to the new
// employee, with the figures and charts of the period chosen. Every figure opens the list it was
// counted from; the payload comes from indian_hrms_compliance.api.hiring_dashboard and is cached
// on the server for ten minutes.

frappe.pages["hiring-and-onboarding"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Hiring and Onboarding"),
		single_column: true,
	});
	wrapper.hiring_and_onboarding = new HiringAndOnboardingPage(page);
};

frappe.pages["hiring-and-onboarding"].on_page_show = function (wrapper) {
	wrapper.hiring_and_onboarding && wrapper.hiring_and_onboarding.load();
};

class HiringAndOnboardingPage {
	constructor(page) {
		this.page = page;
		this.storage_key = "ihc_hiring_and_onboarding_filters";
		this.filters = this.stored_filters();
		this.charts = [];
		this.make_styles();
		this.$body = $(`
			<div class="hob">
				<div class="hob-bar">
					<div class="hob-filters"></div>
					<div class="hob-fresh"></div>
				</div>
				<div class="hob-guide"></div>
				<div class="hob-tiles-card"></div>
				<div class="hob-charts"></div>
				<div class="hob-waiting"></div>
			</div>
		`).appendTo(page.body);
		// the page is for the HR team; the server checks the role again
		this.for_hr = frappe.user.has_role(["HR Manager", "HR User", "System Manager"]);
		if (!this.for_hr) {
			this.$body.html(`
				<div class="hob-card">
					<h3>${__("For the HR team")}</h3>
					<p>${__("This page shows HR's hiring and joining work. Ask HR if you are waiting on a hire.")}</p>
				</div>
			`);
			return;
		}
		this.make_filters();
		page.set_primary_action(
			__("New Job Requisition"),
			() => frappe.new_doc("Job Requisition"),
			"add"
		);
		page.set_secondary_action(__("Refresh"), () => this.load(true), "refresh");
		page.add_menu_item(__("Organisation chart"), () =>
			frappe.set_route("organizational-chart")
		);
		page.add_menu_item(__("HR Command Centre"), () => frappe.set_route("hr-command-centre"));
	}

	stored_filters() {
		try {
			return JSON.parse(localStorage.getItem(this.storage_key)) || {};
		} catch (e) {
			return {};
		}
	}

	period_options() {
		// the keys are the server's (PERIODS in api/hiring_dashboard.py)
		return [
			{ value: "this_month", label: __("This month") },
			{ value: "last_3_months", label: __("Last 3 months") },
			{ value: "last_6_months", label: __("Last 6 months") },
			{ value: "last_12_months", label: __("Last 12 months") },
		];
	}

	make_filters() {
		const periods = this.period_options();
		if (!periods.some((p) => p.value === this.filters.period))
			this.filters.period = "last_3_months";
		const changed = (fieldname) => () => {
			const value = this.fields.get_value(fieldname) || null;
			if (value === (this.filters[fieldname] || null)) return;
			this.filters[fieldname] = value;
			localStorage.setItem(this.storage_key, JSON.stringify(this.filters));
			this.load();
		};
		this.fields = new frappe.ui.FieldGroup({
			body: this.$body.find(".hob-filters")[0],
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
					fieldname: "period",
					fieldtype: "Select",
					label: __("Period"),
					options: periods,
					onchange: changed("period"),
				},
			],
		});
		this.fields.make();
		this.fields.set_values(this.filters);
	}

	load(refresh) {
		if (!this.for_hr) return;
		if (!this.payload)
			this.$body.find(".hob-guide").html(`<div class="hob-empty">${__("Loading…")}</div>`);
		const asked = JSON.stringify(this.filters);
		return frappe
			.call({
				method: "indian_hrms_compliance.api.hiring_dashboard.get_hiring_dashboard",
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
		const e = frappe.utils.escape_html;
		const built = frappe.datetime.str_to_user(p.as_of);
		this.$body
			.find(".hob-fresh")
			.html(
				`${e(p.filters.period_label || "")} · ${__("As of {0}", [
					e(built),
				])} · <a class="hob-refresh">${__("Refresh")}</a>`
			)
			.find(".hob-refresh")
			.on("click", () => this.load(true));

		this.routes = [];
		this.$body.find(".hob-guide").html(this.guide_html(p));
		this.$body.find(".hob-tiles-card").html(`
			<div class="hob-card">
				<h3>${__("Figures")}</h3>
				<div class="hob-tiles">${p.tiles.map((t) => this.tile_html(t)).join("")}</div>
			</div>`);
		this.$body
			.find(".hob-charts")
			.html(p.charts.map((c, i) => this.chart_card_html(c, i)).join(""));
		this.$body.find(".hob-waiting").html(this.waiting_html(p));
		this.$body.find("[data-route]").on("click keydown", (ev) => {
			if (ev.type === "keydown" && ev.key !== "Enter") return;
			const target = this.routes[$(ev.currentTarget).data("route")];
			this.open(target.route, target.label);
		});
		this.draw_charts(p.charts);
	}

	link(route, label) {
		if (!route) return "";
		this.routes.push({ route, label });
		return `data-route="${this.routes.length - 1}" role="link" tabindex="0"`;
	}

	guide_html(p) {
		const e = frappe.utils.escape_html;
		const steps = p.steps
			.map(
				(s, i) => `
				<li class="hob-step hob-${e(s.tone || "grey")}" ${this.link(s.route, s.title)}>
					<span class="hob-num">${i + 1}</span>
					<div class="hob-step-main">
						<div class="hob-step-title">${e(s.title)}
							${(s.who || []).map((w) => `<span class="hob-who">${e(w)}</span>`).join("")}
						</div>
						<div class="hob-next">${e(s.next || "")}</div>
					</div>
					<div class="hob-step-figs">
						${
							s.age_text
								? `<span class="hob-age ${
										s.oldest_days > p.stale_days ? "hob-late" : ""
								  }">${e(s.age_text)}</span>`
								: ""
						}
						<span class="hob-badge" title="${e(__("Waiting at this step"))}">${e(String(s.count))}</span>
					</div>
				</li>`
			)
			.join("");
		return `
			<div class="hob-card">
				<h3>${__("Step by step")}</h3>
				<p class="hob-intro">${__(
					"Hiring runs in this order. Each step shows how many are waiting there, who acts on them, and how long the oldest has waited. It turns red after {0} days. Click a step to open its list.",
					[p.stale_days]
				)}</p>
				<ol class="hob-steps">${steps}</ol>
			</div>`;
	}

	value_html(item) {
		const e = frappe.utils.escape_html;
		if (item.fmt === "text") return e(item.text || "");
		if (item.fmt === "percent") return e(`${item.value}%`);
		if (item.fmt === "days") return e(__("{0} days", [item.value]));
		return e(String(item.value == null ? "" : item.value));
	}

	tile_html(t) {
		const e = frappe.utils.escape_html;
		return `
			<div class="hob-tile hob-${e(t.tone || "grey")}" ${this.link(t.route, t.label)}>
				<div class="hob-value">${this.value_html(t)}</div>
				<div class="hob-label">${e(t.label)}</div>
				${t.sub ? `<div class="hob-sub">${e(t.sub)}</div>` : ""}
			</div>`;
	}

	chart_card_html(c, i) {
		const e = frappe.utils.escape_html;
		const empty = !c.values.some((v) => v);
		const legend = c.points
			.map(
				(pt) => `
				<div class="hob-row" ${this.link(pt.route, `${c.title}: ${pt.label}`)}>
					<span class="hob-what">${e(pt.label)}</span>
					<span class="hob-amount">${e(String(pt.value))}</span>
				</div>`
			)
			.join("");
		return `
			<div class="hob-card" data-chart="${e(c.key)}">
				<h3>${e(c.title)}</h3>
				${c.sub ? `<div class="hob-sub hob-chart-sub">${e(c.sub)}</div>` : ""}
				${
					empty
						? `<div class="hob-empty">${__(
								"Nothing to show for these filters."
						  )}</div>`
						: `<div class="hob-chart" data-index="${i}"></div>`
				}
				<details class="hob-legend" ${c.points.length <= 4 ? "open" : ""}>
					<summary>${__("Figures behind the chart")}</summary>
					${legend || `<div class="hob-empty">${__("None")}</div>`}
				</details>
			</div>`;
	}

	draw_charts(charts) {
		this.charts.forEach((chart) => chart && chart.destroy && chart.destroy());
		this.charts = [];
		this.$body.find(".hob-chart").each((i, el) => {
			const c = charts[$(el).data("index")];
			const config = {
				type: "bar",
				height: 220,
				data: { labels: c.labels, datasets: [{ name: c.title, values: c.values }] },
				colors: [c.color || "blue"],
				axisOptions: { xIsSeries: c.key === "joiners" ? 1 : 0, shortenYAxisNumbers: 1 },
				barOptions: { spaceRatio: 0.4 },
			};
			try {
				// Frappe 16 draws charts with frappe.ui.chart; earlier versions with frappe.Chart
				this.charts.push(
					frappe.ui && typeof frappe.ui.chart === "function"
						? frappe.ui.chart(el, config)
						: new frappe.Chart(el, config)
				);
			} catch (err) {
				console.error(err);
				$(el).html(
					`<div class="hob-empty">${__(
						"The chart could not be drawn. The figures are below."
					)}</div>`
				);
			}
		});
	}

	failed_html(p) {
		if (!(p.failed || []).length) return "";
		return `<div class="hob-failed">${__("Could not be worked out: {0}. The reason is in the Error Log.", [
			frappe.utils.escape_html(p.failed.join(", ")),
		])}</div>`;
	}

	waiting_html(p) {
		const e = frappe.utils.escape_html;
		const rows = p.actions
			.map(
				(a) => `
				<div class="hob-action hob-${e(a.tone)}" ${this.link(a.route, a.label)}>
					<span class="hob-dot"></span>
					<span class="hob-what">${e(a.label)}${a.who ? `<span class="hob-who">${e(a.who)}</span>` : ""}
						${a.hint ? `<small>${e(a.hint)}</small>` : ""}</span>
					${a.age_text ? `<span class="hob-age">${e(a.age_text)}</span>` : ""}
					<span class="hob-badge">${e(String(a.count))}</span>
				</div>`
			)
			.join("");
		const none = p.failed.length ? "" : __("Nothing is waiting on anyone.");
		return `
			${this.failed_html(p)}
			<div class="hob-card">
				<h3>${__("Waiting on someone")} <span class="hob-count">${p.actions.length || ""}</span></h3>
				<div class="hob-actions">${
					rows || `<div class="hob-empty">${none}</div>`
				}</div>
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
		} else if (route.type === "Form") {
			frappe.set_route("Form", route.doctype, route.name);
		} else if (route.type === "Page") {
			frappe.set_route(route.page);
		}
	}

	// A figure that is a set worked out on the server: list its documents here. Sent to the list
	// view as a filter, the names would stay behind as that list's saved filter.
	show_names(route, label) {
		const e = frappe.utils.escape_html;
		const columns = {
			"Job Offer": [
				["name", __("ID")],
				["applicant_name", __("Candidate")],
				["company", __("Company")],
				["designation", __("Designation")],
				["offer_date", __("Offer date"), "date"],
				["date_of_joining", __("Joining date"), "date"],
				["status", __("Status")],
			],
			Employee: [
				["name", __("ID")],
				["employee_name", __("Name")],
				["company", __("Company")],
				["branch", __("Branch")],
				["department", __("Department")],
				["designation", __("Designation")],
				["relieving_date", __("Leaving on"), "date"],
			],
		}[route.doctype] || [["name", __("ID")]];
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
						return `<td><a href="${frappe.utils.get_form_link(
							route.doctype,
							row.name
						)}">${e(row.name)}</a></td>`;
					}
					const value = row[field] || "";
					return `<td>${e(
						kind === "date" && value ? frappe.datetime.str_to_user(value) : value
					)}</td>`;
				};
				const dialog = new frappe.ui.Dialog({
					title: `${e(label || __(route.doctype))} (${rows.length})`,
					size: "extra-large",
				});
				dialog.$body.html(`
					<div class="hob-names">
						<table class="table table-bordered">
							<thead><tr>${shown.map((c) => `<th>${c[1]}</th>`).join("")}</tr></thead>
							<tbody>${rows.map((row) => `<tr>${shown.map((c) => cell(row, c)).join("")}</tr>`).join("")}</tbody>
						</table>
						${rows.length ? "" : `<div class="hob-empty">${__("Nothing to show.")}</div>`}
					</div>`);
				dialog.show();
			});
	}

	make_styles() {
		frappe.dom.set_style(`
			.hob{max-width:1240px;margin:0 auto;padding-bottom:40px}
			.hob-bar{display:flex;gap:16px;align-items:flex-end;justify-content:space-between;flex-wrap:wrap;margin:4px 0 12px}
			.hob-filters{flex:1;min-width:320px;max-width:760px}
			.hob-filters .form-section,.hob-filters .section-body{padding:0;margin:0;border:0}
			.hob-filters .frappe-control{margin-bottom:0}
			.hob-fresh{font-size:12px;color:var(--text-muted);padding-bottom:6px;white-space:nowrap}
			.hob-fresh a{cursor:pointer}
			.hob-card{background:var(--card-bg);border:1px solid var(--border-color);border-radius:10px;padding:14px 16px;margin-bottom:14px}
			.hob-card h3{font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--text-muted);margin:0 0 10px;display:flex;align-items:center;gap:8px}
			.hob-intro{font-size:13px;color:var(--text-muted);margin:0 0 10px}
			.hob-count{background:var(--bg-gray,var(--control-bg));border-radius:9px;padding:0 7px;font-size:11px}
			.hob-count:empty{display:none}
			.hob-steps{list-style:none;margin:0;padding:0;counter-reset:none}
			.hob-step{position:relative;display:flex;align-items:center;gap:12px;padding:9px 8px;border-radius:6px;cursor:pointer}
			.hob-step:not(:last-child)::after{content:"";position:absolute;left:21px;top:38px;bottom:-8px;width:2px;background:var(--border-color)}
			.hob-num{position:relative;z-index:1;flex-shrink:0;width:28px;height:28px;border-radius:50%;display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:700;color:#fff;background:var(--hob-tone,var(--gray-500))}
			.hob-step-main{flex:1;min-width:0}
			.hob-step-title{font-size:13px;font-weight:600;color:var(--text-color);display:flex;flex-wrap:wrap;align-items:center;gap:6px}
			.hob-next{font-size:12px;color:var(--text-muted);margin-top:2px}
			.hob-step-figs{display:flex;align-items:center;gap:10px;flex-shrink:0}
			.hob-who{display:inline-block;font-size:10px;font-weight:600;color:var(--text-muted);background:var(--control-bg);border-radius:8px;padding:1px 7px;margin-left:6px;white-space:nowrap}
			.hob-step-title .hob-who{margin-left:0}
			.hob-late{color:var(--red-600,#c92a2a);font-weight:600}
			.hob-tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:8px}
			.hob-tile{border:1px solid var(--border-color);border-left:3px solid var(--hob-tone,var(--border-color));border-radius:8px;padding:9px 11px;cursor:pointer;min-height:74px}
			.hob-tile:hover,.hob-action:hover,.hob-row:hover,.hob-step:hover{background:var(--control-bg)}
			.hob-tile:focus-visible,.hob-action:focus-visible,.hob-row:focus-visible,.hob-step:focus-visible{outline:2px solid var(--primary);outline-offset:1px}
			.hob-value{font-size:20px;font-weight:700;line-height:1.15;color:var(--text-color)}
			.hob-label{font-size:12px;color:var(--text-color);margin-top:3px}
			.hob-sub{font-size:11px;color:var(--text-muted);margin-top:2px}
			.hob-chart-sub{margin:-6px 0 6px}
			.hob-charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:14px;align-items:start;margin-bottom:14px}
			.hob-charts .hob-card{margin-bottom:0}
			.hob-chart{min-height:220px}
			.hob-legend summary{font-size:11px;color:var(--text-muted);cursor:pointer;margin:6px 0}
			.hob-action,.hob-row{display:flex;align-items:center;gap:10px;padding:7px 6px;border-bottom:1px solid var(--border-color);cursor:pointer;font-size:13px;border-radius:4px}
			.hob-action:last-child,.hob-row:last-child{border-bottom:0}
			.hob-row{padding:4px 6px;font-size:12px}
			.hob-failed{margin-bottom:16px;color:var(--red-600);font-weight:500}
			.hob-actions{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));column-gap:24px}
			.hob-dot{height:8px;width:8px;border-radius:50%;background:var(--hob-tone,var(--gray-400));flex-shrink:0}
			.hob-what{flex:1;min-width:0}
			.hob-what small{display:block;color:var(--text-muted);font-size:11px}
			.hob-age{font-size:11px;color:var(--text-muted);white-space:nowrap}
			.hob-amount{font-size:12px;font-weight:600;white-space:nowrap}
			.hob-badge{min-width:26px;text-align:center;font-size:12px;font-weight:700;border-radius:10px;padding:1px 8px;color:#fff;background:var(--hob-tone,var(--gray-500))}
			.hob-empty{color:var(--text-muted);font-size:13px;padding:8px 0}
			.hob-names{max-height:65vh;overflow:auto;padding:var(--padding-md)}
			.hob-names table{font-size:12px;margin:0}
			.hob-grey{--hob-tone:var(--gray-400,#c0c6cc)}
			.hob-red{--hob-tone:var(--red-500,#e03636)}
			.hob-amber{--hob-tone:var(--orange-500,#e86c13)}
			.hob-green{--hob-tone:var(--green-500,#30a66d)}
			.hob-blue{--hob-tone:var(--blue-500,#0289f7)}
			@media (max-width:520px){.hob-charts,.hob-actions{grid-template-columns:1fr}.hob-step{flex-wrap:wrap}.hob-step-figs{margin-left:40px}}
		`);
	}
}
