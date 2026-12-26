// The org chart: the centre of hiring (SOP HR-01). Top-down; a wide, flat level does not mean
// long scrolling, because the people of a team who manage nobody are stacked in columns under
// their manager instead of being laid out side by side. Two views behind one switch: people
// (who reports to whom) and departments. Open seats (job requisitions) sit on the place they
// were raised for, and a person or department opens a side panel with "Ask for a person".
// With "Attendance" on, every card shows the person's day (SOP HR-03) and every manager,
// department and company the count of their people who are in.

const OC_METHOD = "indian_hrms_compliance.hr.page.organizational_chart.organizational_chart.get_org_chart";
const OC_TEAM_QUERY = "indian_hrms_compliance.hr.doctype.job_requisition.job_requisition.team_query";
const OC_ATT_METHOD = "indian_hrms_compliance.hr.page.organizational_chart.organizational_chart.get_chart_attendance";
const OC_DAYS_METHOD = "indian_hrms_compliance.hr.page.organizational_chart.organizational_chart.get_person_days";
const OC_HERE = ["in", "out", "present", "half"];
const OC_AWAY = ["leave", "off", "none", "untracked"];
const OC_STACK_ROWS = 8; // people per column in a stacked team
const OC_STACK_FROM = 4; // stack a team's non-managers once there are this many

const OC_SEAT_STATUS = {
	Pending: [__("Waiting for HR Head"), "orange"],
	"Waiting for MD": [__("Waiting for MD"), "orange"],
	"Sent Back": [__("Sent back"), "red"],
	"Open & Approved": [__("Hiring"), "blue"],
	"On Hold": [__("On hold"), "grey"],
};

frappe.pages["organizational-chart"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Org Chart"),
		single_column: true,
	});
	frappe.breadcrumbs.add("HR");
	wrapper.org_chart = new OrgChart(page);
};

frappe.pages["organizational-chart"].on_page_show = function (wrapper) {
	if (wrapper.org_chart && wrapper.org_chart.data) wrapper.org_chart.load();
};

class OrgChart {
	constructor(page) {
		this.page = page;
		this.view = localStorage.getItem("oc_view") || "people";
		this.zoom = parseFloat(localStorage.getItem("oc_zoom")) || 1;
		this.collapsed = new Set();
		// "Managers only": people who manage nobody wait behind a pill until it is opened
		this.leaves_hidden = false;
		this.leaves_shown = new Set();
		this.focus = null; // the node whose team alone is shown
		this.att_on = localStorage.getItem("oc_att") !== "0"; // attendance shows unless turned off
		this.att_date = null; // null: today
		this.att = null;
		this.broken = new Set(); // photos that did not load
		this.make_toolbar();
		this.make_body();
		this.load();
	}

	// ------------------------------------------------------------------ layout
	make_toolbar() {
		this.company_field = this.page.add_field({
			fieldtype: "Link",
			fieldname: "company",
			options: "Company",
			label: __("Company"),
			placeholder: __("All companies"),
			default: frappe.defaults.get_user_default("Company"),
			change: () => {
				this.focus = null;
				this.load();
			},
		});
		this.page.set_secondary_action(__("Refresh"), () => this.load(), "refresh");
		if (frappe.user.has_role(["HR Manager", "HR User", "System Manager"])) {
			this.page.add_inner_button(__("Hiring and Onboarding"), () =>
				frappe.set_route("hiring-and-onboarding"),
			);
		}
	}

	make_body() {
		this.$root = $(`
			<div class="oc">
				<div class="oc-bar">
					<div class="oc-switch" role="tablist" aria-label="${__("View")}">
						<button class="oc-switch-btn" data-view="people" role="tab">${__("People")}</button>
						<button class="oc-switch-btn" data-view="departments" role="tab">${__("Departments")}</button>
					</div>
					<div class="oc-search">
						<input type="search" class="form-control input-xs" placeholder="${__("Find a person or department")}" aria-label="${__("Find")}">
						<div class="oc-results"></div>
					</div>
					<div class="oc-tools">
						<button class="btn btn-xs btn-default oc-att-btn" data-act="attendance" aria-pressed="false">${__("Attendance")}</button>
						<input type="date" class="form-control input-xs oc-att-date" aria-label="${__("Attendance on")}" title="${__("Attendance on")}">
						<button class="btn btn-xs btn-default" data-act="expand">${__("Expand all")}</button>
						<button class="btn btn-xs btn-default" data-act="collapse">${__("Managers only")}</button>
						<span class="oc-zoom">
							<button class="btn btn-xs btn-default" data-act="out" aria-label="${__("Zoom out")}">&minus;</button>
							<button class="btn btn-xs btn-default oc-zoom-level" data-act="reset" title="${__("Actual size")}">100%</button>
							<button class="btn btn-xs btn-default" data-act="in" aria-label="${__("Zoom in")}">+</button>
							<button class="btn btn-xs btn-default" data-act="fit">${__("Fit")}</button>
						</span>
					</div>
				</div>
				<div class="oc-focus-bar hidden"></div>
				<div class="oc-stage"><div class="oc-canvas"></div></div>
				<div class="oc-legend">
					<span><i class="oc-dot oc-dot-blue"></i>${__("Hiring (approved)")}</span>
					<span><i class="oc-dot oc-dot-orange"></i>${__("Waiting for approval")}</span>
					<span><i class="oc-dot oc-dot-red"></i>${__("Leaving, sent back or outside plan")}</span>
					<span><i class="oc-seat-mini"></i>${__("Open seat")}</span>
					<span class="oc-att-legend"><span class="oc-ring-note">${__("Ring round the photo: today's attendance")}</span><span class="oc-badge oc-badge-green">${__("In")}</span><span class="oc-badge oc-badge-orange">${__("Late")}</span><span class="oc-badge oc-badge-blue">${__("Leave")}</span><span class="oc-badge oc-badge-red">${__("Not in, absent, no shift")}</span><span class="oc-badge oc-badge-grey">${__("Off or left")}</span></span>
				</div>
				<aside class="oc-panel hidden" aria-live="polite"></aside>
			</div>`).appendTo(this.page.main);

		this.$canvas = this.$root.find(".oc-canvas");
		this.$stage = this.$root.find(".oc-stage");
		this.$panel = this.$root.find(".oc-panel");
		this.$focus = this.$root.find(".oc-focus-bar");

		this.$root.on("click", ".oc-switch-btn", (e) => this.set_view($(e.currentTarget).data("view")));
		this.$root.on("click", "[data-act]", (e) => this.tool($(e.currentTarget).data("act")));
		this.$root.on("click", ".oc-toggle", (e) => {
			e.stopPropagation();
			const key = $(e.currentTarget).attr("data-key");
			const opening = this.collapsed.has(key);
			opening ? this.collapsed.delete(key) : this.collapsed.add(key);
			this.render(opening ? key : null);
		});
		this.$root.on("click", ".oc-more", (e) => {
			e.stopPropagation();
			const key = $(e.currentTarget).attr("data-key");
			this.leaves_shown.add(key);
			this.render(key);
		});
		this.$canvas.on("click", ".oc-card", (e) => {
			// the team's toggle sits on the card: it opens the team, not the panel
			if ($(e.target).closest(".oc-toggle").length) return;
			this.open_panel($(e.currentTarget).attr("data-key"));
		});
		this.$canvas.on("keydown", ".oc-card, .oc-seat", (e) => {
			if (e.key !== "Enter" && e.key !== " ") return;
			e.preventDefault();
			$(e.currentTarget).trigger("click");
		});
		this.$canvas.on("click", ".oc-seat", (e) => {
			e.stopPropagation();
			frappe.set_route("Form", "Job Requisition", $(e.currentTarget).attr("data-name"));
		});
		this.$panel.on("click", ".oc-panel-close", () => this.close_panel());
		this.$panel.on("click", "[data-ask]", (e) => this.ask($(e.currentTarget).attr("data-ask")));
		this.$panel.on("click", "[data-focus]", (e) => {
			this.focus = $(e.currentTarget).attr("data-focus");
			this.collapsed.delete(this.focus);
			// on a phone the panel covers the chart: get it out of the way of the team asked for
			if (window.matchMedia("(max-width: 768px)").matches) this.close_panel();
			this.render();
		});
		this.$panel.on("click", "[data-goto]", (e) => this.show_node($(e.currentTarget).attr("data-goto")));
		this.$root.on("change", ".oc-att-date", (e) => {
			const value = e.currentTarget.value;
			this.att_date = value && value !== frappe.datetime.get_today() ? value : null;
			this.reload_attendance();
		});
		this.$focus.on("click", ".oc-crumb[data-crumb]", (e) => {
			this.focus = $(e.currentTarget).attr("data-crumb") || null;
			if (this.focus) this.collapsed.delete(this.focus);
			this.render();
			this.center();
		});
		// a photo that does not load turns into the person's initials
		this.$root[0].addEventListener(
			"error",
			(e) => {
				const img = e.target;
				if (img.tagName !== "IMG" || !img.classList.contains("oc-avatar")) return;
				this.broken.add(img.getAttribute("src")); // drawn as initials from now on
				const span = document.createElement("span");
				span.className = `${img.className} oc-initials`;
				span.style.cssText = img.style.cssText;
				span.setAttribute("aria-hidden", "true");
				span.textContent = img.dataset.initials || "";
				img.replaceWith(span);
			},
			true,
		);
		$(document).on("keydown.oc", (e) => {
			if (e.key === "Escape" && !this.$panel.hasClass("hidden") && !$(".modal.show").length) this.close_panel();
		});
		this.make_search();
		this.make_pan();
	}

	make_search() {
		const $input = this.$root.find(".oc-search input");
		const $results = this.$root.find(".oc-results");
		const esc = frappe.utils.escape_html;
		$input.on(
			"input",
			frappe.utils.debounce(() => {
				const text = ($input.val() || "").trim().toLowerCase();
				if (!text || !this.data) return $results.empty().removeClass("open");
				const hits = [];
				this.data.people.forEach((p) => {
					if (`${p.name} ${p.designation || ""} ${p.id}`.toLowerCase().includes(text)) {
						hits.push({
							key: `p:${p.id}`,
							label: p.name,
							sub: p.designation || "",
							face: this.face(p.photo, p.name, "oc-result-face"),
						});
					}
				});
				this.data.departments.forEach((d) => {
					if ((d.department_name || d.name).toLowerCase().includes(text)) {
						hits.push({
							key: `d:${d.name}`,
							label: d.department_name || d.name,
							sub: __("Department"),
							face: `<span class="oc-avatar oc-icon oc-result-face">${frappe.utils.icon("folder-normal", "sm")}</span>`,
						});
					}
				});
				$results
					.html(
						hits
							.slice(0, 10)
							.map(
								(h) => `<button class="oc-result" data-key="${esc(h.key)}">${h.face}
									<span><b>${esc(h.label)}</b><small>${esc(h.sub)}</small></span></button>`,
							)
							.join("") || `<div class="oc-result-none">${__("Nothing found")}</div>`,
					)
					.addClass("open");
			}, 150),
		);
		$results.on("click", ".oc-result", (e) => {
			$results.empty().removeClass("open");
			$input.val("");
			this.show_node($(e.currentTarget).attr("data-key"));
		});
		$(document).on("click.oc", (e) => {
			if (!$(e.target).closest(".oc-search").length) $results.removeClass("open");
		});
	}

	make_pan() {
		// drag the empty canvas to move around a wide chart
		let start = null;
		this.$stage.on("mousedown", (e) => {
			if ($(e.target).closest(".oc-card, .oc-seat, button, a, input").length) return;
			start = { x: e.pageX, y: e.pageY, left: this.$stage.scrollLeft(), top: this.$stage.scrollTop() };
			this.$stage.addClass("dragging");
		});
		$(document).on("mousemove.oc", (e) => {
			if (!start) return;
			this.$stage.scrollLeft(start.left - (e.pageX - start.x));
			this.$stage.scrollTop(start.top - (e.pageY - start.y));
		});
		$(document).on("mouseup.oc", () => {
			start = null;
			this.$stage.removeClass("dragging");
		});
	}

	// -------------------------------------------------------------------- data
	load() {
		const company = this.company_field.get_value() || null;
		if (!this.data) this.$canvas.html(`<div class="oc-empty">${__("Loading the chart...")}</div>`);
		const chart = frappe.call({ method: OC_METHOD, args: { company } });
		const asked = (this.asked = (this.asked || 0) + 1);
		return Promise.all([chart, this.fetch_attendance(company)]).then(([r, att]) => {
			if (asked !== this.asked) return; // another company was chosen meanwhile
			const first = !this.data || this.data.company !== r.message.company;
			this.data = r.message;
			this.att = att;
			this.index();
			this.render();
			if (first) this.center();
		});
	}

	fetch_attendance(company) {
		const asked = (this.att_asked = (this.att_asked || 0) + 1);
		if (!this.att_on) return Promise.resolve(null);
		return frappe
			.call({ method: OC_ATT_METHOD, args: { company, for_date: this.att_date } })
			.then((r) => (asked === this.att_asked ? r.message : this.att)) // the last day asked for wins
			.catch(() => null); // Frappe has shown why; the chart itself does not need it
	}

	reload_attendance() {
		return this.fetch_attendance(this.company_field.get_value() || null).then((att) => {
			this.att = att;
			this.render();
		});
	}

	index() {
		const d = this.data;
		this.people = {};
		this.kids = {};
		d.people.forEach((p) => (this.people[p.id] = p));
		d.people.forEach((p) => {
			p.boss = p.reports_to && this.people[p.reports_to] ? p.reports_to : null;
			if (p.boss) (this.kids[p.boss] = this.kids[p.boss] || []).push(p.id);
		});
		const seen = new Set();
		const size = (id) => {
			if (seen.has(id)) return this.people[id].team || 0; // cycle guard
			seen.add(id);
			let n = 0;
			(this.kids[id] || []).forEach((k) => (n += 1 + size(k)));
			return (this.people[id].team = n);
		};
		d.people.forEach((p) => size(p.id));

		this.seats_by_person = {};
		this.seats_by_dept = {};
		d.seats.forEach((s) => {
			if (s.reports_to) (this.seats_by_person[s.reports_to] = this.seats_by_person[s.reports_to] || []).push(s);
			if (s.department) (this.seats_by_dept[s.department] = this.seats_by_dept[s.department] || []).push(s);
		});
		this.depts = {};
		d.departments.forEach((x) => (this.depts[x.name] = x));
		this.dept_people = {};
		d.people.forEach((p) => {
			if (p.department) (this.dept_people[p.department] = this.dept_people[p.department] || []).push(p);
		});
		this.can_ask = d.can_ask === "all" ? "all" : new Set(d.can_ask || []);
	}

	// ------------------------------------------------------------------ render
	set_view(view) {
		this.view = view;
		this.focus = null;
		localStorage.setItem("oc_view", view);
		this.close_panel();
		this.render();
		this.center();
	}

	center() {
		// a wide, flat tree starts with its top in the middle of the screen
		const card = this.$canvas.find(".oc-company > .oc-node > .oc-card")[0];
		const stage = this.$stage[0];
		if (!card) return;
		const at = card.getBoundingClientRect();
		const box = stage.getBoundingClientRect();
		stage.scrollLeft += at.left + at.width / 2 - (box.left + stage.clientWidth / 2);
		stage.scrollTop = 0;
	}

	render(opening = null) {
		this.opening = opening; // the team just opened, drawn sliding in
		this.$root.find(".oc-switch-btn").each((_i, b) => {
			const on = $(b).data("view") === this.view;
			$(b).toggleClass("active", on).attr("aria-selected", on);
		});
		this.$root.find(".oc-att-btn").toggleClass("active", this.att_on).attr("aria-pressed", this.att_on);
		this.$root
			.find(".oc-att-date")
			.toggleClass("hidden", !this.att_on)
			.val(this.att_date || frappe.datetime.get_today())
			.attr("max", frappe.datetime.get_today());
		this.$root.find(".oc-att-legend").toggleClass("hidden", !this.att_on);
		if (!this.data) return;
		const companies = this.data.company ? [this.data.company] : this.data.companies;
		const html = companies
			.map((c) => this.render_company(c))
			.filter(Boolean)
			.join("");
		this.$canvas.html(html || `<div class="oc-empty">${__("No active employees here.")}</div>`);
		this.apply_zoom();
		this.render_focus_bar();
	}

	render_company(company) {
		const people = this.data.people.filter((p) => p.company === company);
		if (!people.length && !this.data.departments.some((d) => d.company === company)) return "";
		let tree;
		if (this.focus) {
			tree = this.focus.startsWith("p:") ? this.person_node(this.focus.slice(2)) : this.dept_node(this.focus.slice(2));
			if (!tree || tree.company !== company) return "";
		} else if (this.view === "people") {
			tree = this.company_people_tree(company, people);
		} else {
			tree = this.company_dept_tree(company, people);
		}
		return `<section class="oc-company">${this.render_node(tree)}</section>`;
	}

	company_card(company, people) {
		const mine = this.data.seats.filter((s) => s.company === company);
		const open = mine.filter((s) => s.status === "Open & Approved").reduce((n, s) => n + (s.open || 0), 0);
		const waiting = mine.filter((s) => s.status !== "Open & Approved" && s.status !== "On Hold").length;
		const badges = [];
		if (open) badges.push([__("{0} open", [open]), "blue"]);
		if (waiting) badges.push([__("{0} waiting", [waiting]), "orange"]);
		const here = this.here_badge(people.map((p) => p.id));
		if (here) badges.unshift(here);
		return {
			key: `c:${company}`,
			kind: "company",
			company,
			title: company,
			lines: [__("{0} people", [people.length])],
			badges,
			children: [],
		};
	}

	company_people_tree(company, people) {
		const root = this.company_card(company, people);
		const tops = people.filter((p) => !p.boss);
		root.children = tops
			.filter((p) => p.team > 0)
			.sort((a, b) => b.team - a.team)
			.map((p) => this.person_node(p.id));
		const loose = tops.filter((p) => !p.team);
		if (loose.length) {
			root.children.push({
				key: `g:loose:${company}`,
				kind: "group",
				company,
				title: __("No manager set"),
				lines: [__("{0} people", [loose.length])],
				tone: "amber",
				children: loose.map((p) => this.person_node(p.id)),
			});
		}
		return root;
	}

	person_node(id) {
		const p = this.people[id];
		if (!p) return null;
		const seats = this.seats_by_person[id] || [];
		const badges = [];
		const hiring = seats.filter((s) => s.status === "Open & Approved").reduce((n, s) => n + s.open, 0);
		const waiting = seats.filter((s) => ["Pending", "Waiting for MD"].includes(s.status)).length;
		if (hiring) badges.push([__("{0} open", [hiring]), "blue"]);
		if (waiting) badges.push([__("{0} waiting", [waiting]), "orange"]);
		if (p.relieving_date) {
			badges.push([__("Leaving {0}", [frappe.datetime.str_to_user(p.relieving_date)]), "red"]);
		}
		const team = p.team ? this.here_badge(this.below(id)) : null;
		if (team) badges.unshift(team);
		const day = this.day_badge(id);
		if (day) badges.unshift(day);
		return {
			key: `p:${id}`,
			kind: "person",
			id,
			company: p.company,
			title: p.name,
			image: p.photo,
			ring: day ? day[1] : null,
			lines: [p.designation || __("No designation")],
			tag: p.department ? this.dept_label(p.department) : null,
			badges,
			team: p.team,
			children: (this.kids[id] || [])
				.map((k) => this.person_node(k))
				.sort((a, b) => b.team - a.team || a.title.localeCompare(b.title)),
			seats,
		};
	}

	company_dept_tree(company, people) {
		const root = this.company_card(company, people);
		root.children = this.data.departments
			.filter((d) => d.company === company && (!d.parent_department || !this.depts[d.parent_department]))
			.map((d) => this.dept_node(d.name))
			.sort((a, b) => b.headcount - a.headcount || a.title.localeCompare(b.title));
		const without = people.filter((p) => !p.department || !this.depts[p.department]);
		if (without.length) {
			root.children.push({
				key: `g:nodept:${company}`,
				kind: "group",
				company,
				title: __("No department"),
				lines: [__("{0} people", [without.length])],
				tone: "amber",
				children: [],
			});
		}
		return root;
	}

	dept_node(name) {
		const d = this.depts[name];
		if (!d) return null;
		const people = this.dept_people[name] || [];
		const seats = this.seats_by_dept[name] || [];
		const planned = this.data.plans
			.filter((x) => x.company === d.company && x.department === name)
			.reduce((n, x) => n + x.planned, 0);
		const hiring = seats.filter((s) => s.status === "Open & Approved").reduce((n, s) => n + s.open, 0);
		const waiting = seats.filter((s) => ["Pending", "Waiting for MD"].includes(s.status)).length;
		const badges = [];
		if (planned) badges.push([__("plan {0}", [planned]), people.length > planned ? "red" : "grey"]);
		if (hiring) badges.push([__("{0} open", [hiring]), "blue"]);
		if (waiting) badges.push([__("{0} waiting", [waiting]), "orange"]);
		const here = this.here_badge(people.map((p) => p.id));
		if (here) badges.unshift(here);
		const head = d.department_head && this.people[d.department_head];
		return {
			key: `d:${name}`,
			kind: "dept",
			id: name,
			company: d.company,
			title: d.department_name || name,
			head,
			faces: people,
			lines: [
				people.length === 1 ? __("1 person") : __("{0} people", [people.length]),
				head ? __("Head: {0}", [head.name]) : __("No head set"),
			],
			badges,
			headcount: people.length,
			team: people.length,
			children: this.data.departments
				.filter((x) => x.parent_department === name)
				.map((x) => this.dept_node(x.name))
				.sort((a, b) => b.headcount - a.headcount || a.title.localeCompare(b.title)),
			seats,
		};
	}

	// -------------------------------------------------------------- attendance
	below(id) {
		const out = [];
		const seen = new Set([id]);
		const todo = [...(this.kids[id] || [])];
		while (todo.length) {
			const k = todo.pop();
			if (seen.has(k)) continue;
			seen.add(k);
			out.push(k);
			todo.push(...(this.kids[k] || []));
		}
		return out;
	}

	day_label(s) {
		// [text, tone] for one person's day
		if (!s) return null;
		const late = s.late ? __("Late {0}", [s.in]) : null;
		switch (s.s) {
			case "in":
				return [late || __("In {0}", [s.in]), s.late ? "orange" : "green"];
			case "out":
				return [__("Left {0}", [s.out]), s.late ? "orange" : "grey"];
			case "present":
				return [late || (s.in ? __("Present {0}", [s.in]) : __("Present")), s.late ? "orange" : "green"];
			case "half":
				return [__("Half day"), "orange"];
			case "leave":
				return [__("On leave"), "blue"];
			case "off":
				return [s.weekly ? __("Weekly off") : __("Holiday"), "grey"];
			case "absent":
				return [__("Absent"), "red"];
			case "not_marked":
				return [__("Not marked"), "red"];
			case "no_shift":
				return [__("No shift"), "red"];
			case "untracked":
				return [__("Not tracked"), "grey"];
			case "not_in":
				if (s.starts && frappe.datetime.now_time().slice(0, 5) < s.starts) {
					return [__("Starts {0}", [s.starts]), "grey"];
				}
				return [__("Not in"), "red"];
		}
		return null;
	}

	day_badge(id) {
		return this.att && this.att_on ? this.day_label(this.att.people[id]) : null;
	}

	here_badge(ids) {
		// "8/12 in": of the people expected at work, how many came. Shown only to someone who
		// sees the day of every one of them, so a part is never read as the whole.
		if (!this.att || !this.att_on || !ids.length) return null;
		if (ids.some((id) => !this.att.people[id])) return null;
		let here = 0;
		let expected = 0;
		ids.forEach((id) => {
			const s = this.att.people[id];
			if (OC_AWAY.includes(s.s)) return;
			expected += 1;
			if (OC_HERE.includes(s.s)) here += 1;
		});
		if (!expected) return null;
		return [__("{0}/{1} in", [here, expected]), here === expected ? "green" : "orange"];
	}

	load_days(id) {
		const $box = this.$panel.find(`.oc-days[data-id="${CSS.escape(id)}"]`);
		if (!$box.length) return;
		frappe
			.call({ method: OC_DAYS_METHOD, args: { employee: id, days: 14 }, type: "GET" })
			.then((r) => {
				const esc = frappe.utils.escape_html;
				const letters = { in: "P", out: "P", present: "P", half: "H", leave: "L", off: "O", absent: "A", not_marked: "?", no_shift: "!", not_in: "-", untracked: "N" };
				$box.html(
					(r.message || [])
						.map((d) => {
							const [text, tone] = this.day_label(d) || [__("Not joined yet"), "grey"];
							const tip = `${frappe.datetime.str_to_user(d.date)}: ${text}${d.out && d.s !== "out" ? " - " + __("left {0}", [d.out]) : ""}`;
							return `<span class="oc-day oc-day-${tone}" title="${esc(tip)}" aria-label="${esc(tip)}">${letters[d.s] || ""}</span>`;
						})
						.join(""),
				);
			})
			.catch(() => $box.html(`<span class="text-muted small">${__("Not available")}</span>`));
	}

	dept_label(name) {
		const d = this.depts[name];
		return d ? d.department_name || name : name;
	}

	render_node(node) {
		if (!node) return "";
		const open = !this.collapsed.has(node.key);
		const kids = node.children || [];
		const seats = node.seats || [];
		const branches = kids.filter((k) => k.kind === "group" || (k.children || []).length);
		const leaves = kids.filter((k) => !(k.kind === "group" || (k.children || []).length));
		const below_count = kids.length + seats.length;
		const toggle = below_count
			? `<button class="oc-toggle" data-key="${frappe.utils.escape_html(node.key)}" aria-expanded="${open}"
				title="${open ? __("Hide the team") : __("Show the team")}">${open ? "&#9662;" : "&#9656;"} ${
					node.kind === "person" ? node.team + seats.length : below_count
				}</button>`
			: "";
		let below = "";
		if (open && below_count) {
			const parts = branches.map((k) => `<div class="oc-branch">${this.render_node(k)}</div>`);
			const flat = leaves.length + seats.length;
			if (flat && this.leaves_hidden && !this.leaves_shown.has(node.key)) {
				const what = [];
				if (leaves.length) what.push(leaves.length === 1 ? __("1 person") : __("{0} people", [leaves.length]));
				if (seats.length) what.push(seats.length === 1 ? __("1 open seat") : __("{0} open seats", [seats.length]));
				parts.push(`<div class="oc-branch"><button class="oc-more" data-key="${frappe.utils.escape_html(node.key)}"
					title="${__("Show them")}">&#9656; ${what.join(" &middot; ")}</button></div>`);
			} else if (flat >= OC_STACK_FROM || (flat && branches.length)) {
				parts.push(`<div class="oc-branch">${this.render_stack(leaves, seats)}</div>`);
			} else {
				leaves.forEach((k) => parts.push(`<div class="oc-branch">${this.render_node(k)}</div>`));
				seats.forEach((s) => parts.push(`<div class="oc-branch">${this.render_seat(s)}</div>`));
			}
			below = `<div class="oc-children${this.opening === node.key ? " oc-opening" : ""}">${parts.join("")}</div>`;
		}
		return `<div class="oc-node">${this.render_card(node, toggle)}${below}</div>`;
	}

	render_stack(leaves, seats) {
		const items = leaves.map((k) => this.render_card(k, "", true)).concat(seats.map((s) => this.render_seat(s)));
		const rows = Math.min(items.length, OC_STACK_ROWS);
		return `<div class="oc-stack" style="grid-template-rows: repeat(${rows}, auto)">${items.join("")}</div>`;
	}

	face(photo, name, cls = "") {
		// a person's photo, or their initials on a colour of their own; a photo that does not
		// load turns into the initials (the error listener in make_body)
		const esc = frappe.utils.escape_html;
		const initials = esc(frappe.get_abbr(name || "?"));
		const hue = `--oc-hue:${this.hue(name)}`;
		if (photo && !this.broken.has(photo)) {
			return `<img class="oc-avatar ${cls}" src="${esc(photo)}" alt="" loading="lazy" decoding="async" data-initials="${initials}" style="${hue}">`;
		}
		return `<span class="oc-avatar oc-initials ${cls}" style="${hue}" aria-hidden="true">${initials}</span>`;
	}

	faces(people, max = 5) {
		// a department's people as a row of overlapping faces, those with a photo first
		if (!people || !people.length) return "";
		const shown = [...people].sort((a, b) => (b.photo ? 1 : 0) - (a.photo ? 1 : 0)).slice(0, max);
		const more = people.length - shown.length;
		return `<div class="oc-faces" aria-hidden="true">${shown.map((p) => this.face(p.photo, p.name, "oc-face")).join("")}${
			more > 0 ? `<span class="oc-avatar oc-face oc-face-more">+${more}</span>` : ""
		}</div>`;
	}

	tag(label) {
		return label
			? `<span class="oc-tag" style="--oc-hue:${this.hue(label)}">${frappe.utils.escape_html(label)}</span>`
			: "";
	}

	badge_html(badges) {
		const esc = frappe.utils.escape_html;
		const html = (badges || []).map(([text, tone]) => `<span class="oc-badge oc-badge-${tone}">${esc(text)}</span>`).join("");
		return html ? `<div class="oc-badges">${html}</div>` : "";
	}

	render_card(node, toggle, compact) {
		const esc = frappe.utils.escape_html;
		let avatar;
		if (node.kind === "person") {
			// the ring around the photo: the person's day, when attendance is on
			const ring = node.ring ? ` oc-ring oc-ring-${node.ring}` : "";
			avatar = `<span class="oc-ava${ring}">${this.face(node.image, node.title)}</span>`;
		} else if (node.kind === "dept" && node.head) {
			avatar = `<span class="oc-ava" title="${esc(__("Head: {0}", [node.head.name]))}">${this.face(node.head.photo, node.head.name)}</span>`;
		} else {
			const icon = { company: "organization", dept: "folder-normal" }[node.kind] || "users";
			avatar = `<span class="oc-avatar oc-icon">${frappe.utils.icon(icon, "sm")}</span>`;
		}
		const lines = (node.lines || [])
			.filter(Boolean)
			.slice(0, compact ? 1 : 2)
			.map((line, i) => `<div class="${i ? "oc-meta" : "oc-role"}">${esc(line)}</div>`)
			.join("");
		const faces = node.kind === "dept" ? this.faces(node.faces, compact ? 4 : 5) : "";
		const extra = compact ? faces : this.tag(node.tag) + faces;
		const classes = ["oc-card", `oc-${node.kind}`];
		if (compact) classes.push("oc-compact");
		if (node.tone) classes.push(`oc-tone-${node.tone}`);
		return `<div class="${classes.join(" ")}" data-key="${esc(node.key)}" tabindex="0" role="button" aria-label="${esc(node.title)}">
			${avatar}
			<div class="oc-text"><div class="oc-name">${esc(node.title)}</div>${lines}${extra}${this.badge_html(node.badges)}</div>
			${toggle || ""}
		</div>`;
	}

	render_seat(s) {
		const esc = frappe.utils.escape_html;
		const [label, tone] = OC_SEAT_STATUS[s.status] || [s.status, "grey"];
		const many = s.open > 1 ? ` &times; ${s.open}` : "";
		const who = s.replaces_name ? `<div class="oc-meta">${esc(__("Replaces {0}", [s.replaces_name]))}</div>` : "";
		const outside = s.in_plan ? "" : `<span class="oc-badge oc-badge-red">${__("Outside plan")}</span>`;
		return `<div class="oc-seat" data-name="${esc(s.name)}" tabindex="0" role="link" title="${esc(s.name)}">
			<span class="oc-avatar oc-seat-icon">+</span>
			<div class="oc-text"><div class="oc-name">${esc(s.designation)}${many}</div>${who}
				<div class="oc-badges"><span class="oc-badge oc-badge-${tone}">${esc(label)}</span>${outside}</div>
			</div>
		</div>`;
	}

	tenure(date) {
		const months = Math.max(moment().diff(moment(date), "months"), 0);
		const years = Math.floor(months / 12);
		const rest = months % 12;
		if (!years) return rest === 1 ? __("1 month") : __("{0} months", [rest]);
		if (!rest) return years === 1 ? __("1 year") : __("{0} years", [years]);
		return __("{0} yr {1} mo", [years, rest]);
	}

	hue(text) {
		let h = 0;
		for (const ch of text || "") h = (h * 31 + ch.charCodeAt(0)) % 360;
		return h;
	}

	render_focus_bar() {
		// where the focused team sits: the whole chart, then each level down to it
		if (!this.focus) return this.$focus.addClass("hidden").empty();
		const esc = frappe.utils.escape_html;
		const crumbs = this.path_to(this.focus).map((key) => [key, this.label_of(key)]);
		const parts = [`<button class="oc-crumb" data-crumb="">${__("Whole chart")}</button>`].concat(
			crumbs.map(([key, label], i) =>
				i === crumbs.length - 1
					? `<span class="oc-crumb current" aria-current="location">${esc(label)}</span>`
					: `<button class="oc-crumb" data-crumb="${esc(key)}">${esc(label)}</button>`,
			),
		);
		this.$focus
			.html(
				`<nav class="oc-crumbs" aria-label="${__("Where this team sits")}">${parts.join(
					'<span class="oc-crumb-sep" aria-hidden="true">&rsaquo;</span>',
				)}</nav>`,
			)
			.removeClass("hidden");
	}

	path_to(key) {
		// the keys from the top of the tree down to this person or department, itself last
		const out = [];
		const seen = new Set();
		if (key.startsWith("p:")) {
			let p = this.people[key.slice(2)];
			while (p && !seen.has(p.id)) {
				seen.add(p.id);
				out.unshift(`p:${p.id}`);
				p = p.boss ? this.people[p.boss] : null;
			}
		} else if (key.startsWith("d:")) {
			let d = this.depts[key.slice(2)];
			while (d && !seen.has(d.name)) {
				seen.add(d.name);
				out.unshift(`d:${d.name}`);
				d = d.parent_department ? this.depts[d.parent_department] : null;
			}
		}
		return out;
	}

	label_of(key) {
		const id = key.slice(2);
		return key.startsWith("p:") ? (this.people[id] || {}).name || id : this.dept_label(id);
	}

	// ------------------------------------------------------------------- tools
	tool(act) {
		if (act === "attendance") {
			this.att_on = !this.att_on;
			localStorage.setItem("oc_att", this.att_on ? "1" : "0");
			if (this.att_on) return this.reload_attendance();
			this.att = null;
			this.render();
		} else if (act === "expand") {
			this.collapsed.clear();
			this.leaves_hidden = false;
			this.leaves_shown.clear();
			this.render();
		} else if (act === "collapse") {
			// managers stay in view; the people under them fold into a count
			this.collapsed.clear();
			this.leaves_hidden = true;
			this.leaves_shown.clear();
			this.render();
			this.center();
		} else if (act === "in" || act === "out") {
			this.set_zoom(this.zoom + (act === "in" ? 0.1 : -0.1));
		} else if (act === "reset") {
			this.set_zoom(1);
		} else if (act === "fit") {
			this.set_zoom(1);
			const wide = this.$canvas[0].scrollWidth;
			const room = this.$stage[0].clientWidth - 16;
			this.set_zoom(wide > room ? room / wide : 1);
		}
	}

	set_zoom(z) {
		this.zoom = Math.max(0.3, Math.min(1.5, Math.round(z * 100) / 100));
		localStorage.setItem("oc_zoom", this.zoom);
		this.apply_zoom();
	}

	apply_zoom() {
		this.$canvas.css("zoom", this.zoom);
		this.$root.find(".oc-zoom-level").text(`${Math.round(this.zoom * 100)}%`);
	}

	show_node(key) {
		const view = key.startsWith("d:") ? "departments" : "people";
		if (view !== this.view) this.set_view(view);
		this.focus = null;
		// open every team on the way down to it
		if (key.startsWith("p:")) {
			let p = this.people[key.slice(2)];
			if (p && !p.boss) {
				this.collapsed.delete(`g:loose:${p.company}`);
				this.leaves_shown.add(`g:loose:${p.company}`);
			}
			while (p && p.boss) {
				this.collapsed.delete(`p:${p.boss}`);
				this.leaves_shown.add(`p:${p.boss}`);
				p = this.people[p.boss];
			}
		} else if (key.startsWith("d:")) {
			let d = this.depts[key.slice(2)];
			while (d && d.parent_department) {
				this.collapsed.delete(`d:${d.parent_department}`);
				this.leaves_shown.add(`d:${d.parent_department}`);
				d = this.depts[d.parent_department];
			}
		}
		this.render();
		const $card = this.$canvas.find(`.oc-card[data-key="${CSS.escape(key)}"]`);
		if (!$card.length) return;
		$card[0].scrollIntoView({ behavior: "smooth", block: "center", inline: "center" });
		$card.addClass("oc-found");
		// and the managers above, so the way down to it shows
		const $path = $(
			this.path_to(key)
				.slice(0, -1)
				.map((k) => this.$canvas.find(`.oc-card[data-key="${CSS.escape(k)}"]`)[0])
				.filter(Boolean),
		);
		$path.addClass("oc-onpath");
		setTimeout(() => {
			$card.removeClass("oc-found");
			$path.removeClass("oc-onpath");
		}, 2400);
		this.open_panel(key);
	}

	// ------------------------------------------------------------------- panel
	close_panel() {
		this.$panel.addClass("hidden").empty();
		this.$canvas.find(".oc-card.selected").removeClass("selected");
	}

	open_panel(key) {
		if (!key) return;
		this.$canvas.find(".oc-card.selected").removeClass("selected");
		this.$canvas.find(`.oc-card[data-key="${CSS.escape(key)}"]`).addClass("selected");
		const id = key.slice(2);
		const body = {
			p: () => this.person_panel(id),
			d: () => this.dept_panel(id),
			c: () => this.company_panel(id),
			g: () => this.group_panel(key),
		}[key[0]]();
		this.$panel
			.html(`<button class="oc-panel-close" aria-label="${__("Close")}" title="${__("Close")}"><svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true"><path d="M3 3l8 8M11 3l-8 8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg></button>${body}`)
			.removeClass("hidden");
		if (key.startsWith("p:")) this.load_days(id);
	}

	seat_list(seats) {
		if (!seats.length) return "";
		const esc = frappe.utils.escape_html;
		return `<h6>${__("Open seats")}</h6><ul class="oc-list">${seats
			.map((s) => {
				const [label, tone] = OC_SEAT_STATUS[s.status] || [s.status, "grey"];
				const many = s.open > 1 ? ` &times; ${s.open}` : "";
				return `<li><a href="/desk/job-requisition/${encodeURIComponent(s.name)}">${esc(s.designation)}${many}</a>
					<span class="oc-badge oc-badge-${tone}">${esc(label)}</span></li>`;
			})
			.join("")}</ul>`;
	}

	may_ask(employee) {
		return this.can_ask === "all" || (!!employee && this.can_ask.has(employee));
	}

	person_panel(id) {
		const p = this.people[id];
		if (!p) return "";
		const esc = frappe.utils.escape_html;
		const boss = p.boss ? this.people[p.boss] : null;
		const direct = (this.kids[id] || []).length;
		const actions = [];
		if (this.may_ask(id)) {
			actions.push(`<button class="btn btn-sm btn-primary" data-ask="p:${esc(id)}">${__("Ask for a person")}</button>`);
		}
		if (direct) {
			actions.push(`<button class="btn btn-sm btn-default" data-focus="p:${esc(id)}">${__("Show only this team")}</button>`);
		}
		actions.push(`<a class="btn btn-sm btn-default" href="/desk/employee/${encodeURIComponent(id)}">${__("Open profile")}</a>`);
		const manager = boss
			? `<a data-goto="p:${esc(boss.id)}" class="oc-person-link">${this.face(boss.photo, boss.name, "oc-face")}${esc(boss.name)}</a>`
			: `<span class="text-warning">${__("Not set")}</span>`;
		const node = this.person_node(id);
		// contact details come only for the people the user may see (people_photos.circle)
		const contact = [];
		if (p.cell_number) {
			contact.push(`<dt>${__("Mobile")}</dt><dd><a href="tel:${esc(p.cell_number.replace(/[^\d+]/g, ""))}">${esc(p.cell_number)}</a></dd>`);
		}
		if (p.company_email) {
			contact.push(`<dt>${__("Email")}</dt><dd><a href="mailto:${esc(p.company_email)}">${__("Write an email")}</a></dd>`);
		}
		if (p.date_of_joining) {
			contact.push(
				`<dt>${__("Joined")}</dt><dd>${frappe.datetime.str_to_user(p.date_of_joining)} <small class="text-muted">(${this.tenure(p.date_of_joining)})</small></dd>`,
			);
		}
		return `
			<div class="oc-hero">
				<span class="oc-ava oc-ava-lg${node.ring ? ` oc-ring oc-ring-${node.ring}` : ""}">${this.face(p.photo, p.name)}</span>
				<div class="oc-text">
					<div class="oc-hero-name">${esc(p.name)}</div>
					<div class="oc-role">${esc(p.designation || __("No designation"))}</div>
					${this.tag(node.tag)}
					${this.badge_html(node.badges)}
				</div>
			</div>
			<dl class="oc-facts">
				<dt>${__("Reports to")}</dt><dd>${manager}</dd>
				<dt>${__("Location")}</dt><dd>${esc(p.branch || "-")}</dd>
				<dt>${__("Company")}</dt><dd>${esc(p.company)}</dd>
				<dt>${__("Team")}</dt><dd>${__("{0} direct, {1} in all", [direct, p.team])}</dd>
				${contact.join("")}
			</dl>
			${this.att_on ? this.person_days(id) : ""}
			${this.seat_list(this.seats_by_person[id] || [])}
			<div class="oc-actions">${actions.join("")}</div>`;
	}

	person_days(id) {
		const s = this.att && this.att.people[id];
		if (!s) return "";
		const esc = frappe.utils.escape_html;
		const [text] = this.day_label(s) || ["-"];
		const shift =
			s.untracked
				? __("Attendance not tracked: every unmarked day is paid")
				: s.shift
					? __("{0}, starts {1}", [s.shift, s.starts])
					: __("No shift: punches do not become attendance");
		return `<h6>${__("Attendance")}</h6>
			<dl class="oc-facts">
				<dt>${this.att.today ? __("Today") : frappe.datetime.str_to_user(this.att.date)}</dt><dd>${esc(text)}${s.punches ? ` <small class="text-muted">(${s.punches === 1 ? __("1 punch") : __("{0} punches", [s.punches])})</small>` : ""}</dd>
				${this.att.today ? `<dt>${__("Shift")}</dt><dd>${esc(shift)}</dd>` : ""}
			</dl>
			<div class="oc-days-caption">${__("Last 14 days, today last. Point at a day for details.")}</div>
			<div class="oc-days" data-id="${esc(id)}"><span class="text-muted small">${__("Loading...")}</span></div>
			<a class="small" href="/desk/attendance?employee=${encodeURIComponent(id)}">${__("All attendance of this person")}</a>`;
	}

	dept_panel(name) {
		const d = this.depts[name];
		if (!d) return "";
		const esc = frappe.utils.escape_html;
		const rows = {};
		const row = (k) => (rows[k] = rows[k] || { working: 0, planned: 0, hiring: 0, asked: 0 });
		(this.dept_people[name] || []).forEach((p) => (row(p.designation || __("No designation")).working += 1));
		this.data.plans
			.filter((x) => x.company === d.company && x.department === name)
			.forEach((x) => (row(x.designation).planned += x.planned));
		(this.seats_by_dept[name] || []).forEach((s) => {
			if (s.status === "Open & Approved") row(s.designation).hiring += s.open || 0;
			else if (s.status !== "On Hold") row(s.designation).asked += s.open || 0;
		});
		const table = Object.keys(rows)
			.sort()
			.map((k) => {
				const r = rows[k];
				const over = r.planned && r.working > r.planned ? ` class="text-danger"` : "";
				return `<tr${over}><td>${esc(k)}</td><td>${r.working}</td><td>${r.planned || "-"}</td><td>${r.hiring || "-"}</td><td>${r.asked || "-"}</td></tr>`;
			})
			.join("");
		const head = d.department_head && this.people[d.department_head];
		const actions = [];
		if (this.can_ask === "all" || (head && this.may_ask(head.id))) {
			actions.push(`<button class="btn btn-sm btn-primary" data-ask="d:${esc(name)}">${__("Ask for a person")}</button>`);
		}
		if (this.can_ask === "all") {
			actions.push(
				`<a class="btn btn-sm btn-default" href="/desk/staffing-plan?company=${encodeURIComponent(d.company)}">${__("Staffing plans")}</a>`,
			);
		}
		actions.push(
			`<a class="btn btn-sm btn-default" href="/desk/employee?status=Active&department=${encodeURIComponent(name)}">${__("People list")}</a>`,
		);
		const head_link = head
			? `<a data-goto="p:${esc(head.id)}">${esc(head.name)}</a>`
			: `<span class="text-warning">${__("Not set")}</span>`;
		return `
			<div class="oc-panel-head">${this.render_card(this.dept_node(name), "")}</div>
			<dl class="oc-facts">
				<dt>${__("Head")}</dt><dd>${head_link}</dd>
				<dt>${__("Company")}</dt><dd>${esc(d.company)}</dd>
			</dl>
			${this.dept_people_list(name)}
			<h6>${__("Seats by designation")}</h6>
			<table class="table table-condensed oc-table">
				<thead><tr><th>${__("Designation")}</th><th>${__("Working")}</th><th>${__("Plan")}</th><th title="${__("Approved, being hired")}">${__("Hiring")}</th><th title="${__("Waiting for approval")}">${__("Asked")}</th></tr></thead>
				<tbody>${table || `<tr><td colspan="5">${__("Nobody yet")}</td></tr>`}</tbody>
			</table>
			${this.seat_list(this.seats_by_dept[name] || [])}
			<div class="oc-actions">${actions.join("")}</div>`;
	}

	dept_people_list(name) {
		// the department's people as faces; a click goes to the person on the chart
		const esc = frappe.utils.escape_html;
		const people = this.dept_people[name] || [];
		if (!people.length) return "";
		const shown = people.slice(0, 24);
		const more = people.length - shown.length;
		return `<h6>${__("People")}</h6><div class="oc-people">${shown
			.map(
				(p) => `<button class="oc-person-chip" data-goto="p:${esc(p.id)}" title="${esc(p.designation || "")}">
					${this.face(p.photo, p.name, "oc-face")}<span>${esc(p.name)}</span></button>`,
			)
			.join("")}${more > 0 ? `<span class="oc-more-note">${__("and {0} more", [more])}</span>` : ""}</div>`;
	}

	company_panel(company) {
		const people = this.data.people.filter((p) => p.company === company);
		const loose = people.filter((p) => !p.boss && !p.team).length;
		const plans =
			this.can_ask === "all"
				? `<a class="btn btn-sm btn-default" href="/desk/staffing-plan?company=${encodeURIComponent(company)}">${__("Staffing plans")}</a>`
				: "";
		return `
			<div class="oc-panel-head">${this.render_card(this.company_card(company, people), "")}</div>
			<dl class="oc-facts">
				<dt>${__("People")}</dt><dd>${people.length}</dd>
				<dt>${__("Managers")}</dt><dd>${people.filter((p) => p.team).length}</dd>
				<dt>${__("No manager set")}</dt><dd>${loose}</dd>
				<dt>${__("No department")}</dt><dd>${people.filter((p) => !p.department).length}</dd>
			</dl>
			${this.seat_list(this.data.seats.filter((s) => s.company === company))}
			<div class="oc-actions">
				<a class="btn btn-sm btn-default" href="/desk/employee?status=Active&company=${encodeURIComponent(company)}">${__("People list")}</a>
				${plans}
			</div>
			<p class="text-muted small">${__("To ask for a person, click a person or a department in the chart.")}</p>`;
	}

	group_panel(key) {
		const [, which, ...rest] = key.split(":");
		const company = rest.join(":");
		const esc = frappe.utils.escape_html;
		const people = this.data.people.filter(
			(p) => p.company === company && (which === "loose" ? !p.boss && !p.team : !p.department),
		);
		const hint =
			which === "loose"
				? __("These people report to nobody in the chart. Set 'Reports To' on each employee record, or set the head of their department, and they move under their manager.")
				: __("These people have no department. Set it on the employee record.");
		return `
			<h5>${which === "loose" ? __("No manager set") : __("No department")}</h5>
			<p class="text-muted small">${hint}</p>
			<ul class="oc-list">${people
				.map(
					(p) => `<li><a href="/desk/employee/${encodeURIComponent(p.id)}">${esc(p.name)}</a>
						<small class="text-muted">${esc(p.designation || "")}</small></li>`,
				)
				.join("")}</ul>`;
	}

	// --------------------------------------------------------------------- ask
	ask(key) {
		const id = key.slice(2);
		let place;
		if (key.startsWith("p:")) {
			const p = this.people[id];
			place = {
				company: p.company,
				department: p.department,
				reports_to: id,
				label: p.designation ? `${p.name} (${p.designation})` : p.name,
			};
		} else {
			const d = this.depts[id];
			const head = d.department_head && this.people[d.department_head];
			place = {
				company: d.company,
				department: id,
				reports_to: head ? head.id : null,
				label: head ? __("{0}, head of {1}", [head.name, d.department_name]) : d.department_name,
			};
		}
		const esc = frappe.utils.escape_html;
		const where = `${esc(place.department ? this.dept_label(place.department) : __("no department"))} &middot; ${esc(place.company)}`;
		const dialog = new frappe.ui.Dialog({
			title: __("Ask for a person"),
			size: "large",
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "where",
					options: `<div class="oc-ask-where">${__("Reports to")}: <b>${esc(place.label)}</b> &middot; ${where}
						<br><small class="text-muted">${__("It goes to the HR Head, then to the MD. Once approved, the job opens.")}</small></div>`,
				},
				{ fieldtype: "Link", fieldname: "designation", label: __("Post (designation)"), options: "Designation", reqd: 1 },
				{ fieldtype: "Int", fieldname: "no_of_positions", label: __("How many people"), default: 1, reqd: 1 },
				{ fieldtype: "Column Break" },
				{
					fieldtype: "Select",
					fieldname: "request_type",
					label: __("New post or replacement"),
					options: "New Post\nReplacement",
					default: "New Post",
					reqd: 1,
				},
				{
					fieldtype: "Link",
					fieldname: "replaces",
					label: __("Replaces"),
					options: "Employee",
					depends_on: "eval:doc.request_type=='Replacement'",
					mandatory_depends_on: "eval:doc.request_type=='Replacement'",
					get_query: () => ({ query: OC_TEAM_QUERY, filters: { company: place.company } }),
				},
				{
					fieldtype: "Select",
					fieldname: "track",
					label: __("Staff or worker"),
					options: "Staff\nWorker",
					default: "Staff",
					reqd: 1,
				},
				{ fieldtype: "Section Break" },
				{ fieldtype: "Small Text", fieldname: "reason_for_requesting", label: __("Why it is needed"), reqd: 1 },
				{
					fieldtype: "Small Text",
					fieldname: "description",
					label: __("Job description and must-have requirements"),
					mandatory_depends_on: "eval:doc.request_type!='Replacement'",
				},
				{ fieldtype: "Column Break" },
				{ fieldtype: "Date", fieldname: "expected_by", label: __("Needed by") },
				{ fieldtype: "Currency", fieldname: "expected_compensation", label: __("Expected pay per month (if known)") },
			],
			primary_action_label: __("Send for approval"),
			primary_action: (values) => {
				const doc = {
					doctype: "Job Requisition",
					company: place.company,
					department: place.department,
					reports_to: place.reports_to,
					...values,
				};
				if (doc.description) doc.description = esc(doc.description).replace(/\n/g, "<br>");
				frappe.call({ method: "frappe.client.insert", args: { doc }, freeze: true }).then((r) => {
					dialog.hide();
					const name = r.message.name;
					frappe.show_alert(
						{
							message: __("Requisition {0} sent to the HR Head.", [
								`<a href="/desk/job-requisition/${encodeURIComponent(name)}">${esc(name)}</a>`,
							]),
							indicator: "green",
						},
						8,
					);
					this.load();
				});
			},
		});
		dialog.show();
	}
}
