// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("KRA", {
	setup(frm) {
		["dri", "acting_dri"].forEach((field) =>
			frm.set_query(field, () => ({ filters: { status: "Active", company: frm.doc.company || "" } })),
		);
	},

	// the returns and documents are those of the KRA's own company, unless HR writes another
	company(frm) {
		(frm.doc.compliance_types || []).forEach((row) => (row.for_company = frm.doc.company));
		frm.refresh_field("compliance_types");
	},

	refresh(frm) {
		if (frm.is_new()) return;
		frm.trigger("show_work");
		if (frm.doc.status !== "Active") return;
		if (frappe.model.can_create("HRMS Task")) {
			frm.add_custom_button(__("New Job"), () => frappe.new_doc("HRMS Task", { kra: frm.doc.name }));
		}
		if (frappe.model.can_create("HRMS Policy")) {
			frm.add_custom_button(__("New SOP"), () =>
				frappe.new_doc("HRMS Policy", { kind: "SOP", kra: frm.doc.name, company: frm.doc.company }),
			);
		}
		if (frappe.model.can_create("KRA Assignment")) {
			frm.add_custom_button(__("Give to Somebody"), () => frm.trigger("give"));
		}
	},

	show_work(frm) {
		const work = frm.doc.__onload?.work;
		if (!work) return;
		const esc = frappe.utils.escape_html;
		const link = (doctype, name, label) =>
			`<a href="${frappe.utils.get_form_link(doctype, name)}">${esc(label || name)}</a>`;
		const table = (title, heads, rows, empty) =>
			`<h6 class="mt-3">${title}</h6>` +
			(rows.length
				? `<table class="table table-bordered table-sm mb-2"><thead><tr>${heads
						.map((head) => `<th>${head}</th>`)
						.join("")}</tr></thead><tbody>${rows
						.map((row) => `<tr>${row.map((cell) => `<td>${cell}</td>`).join("")}</tr>`)
						.join("")}</tbody></table>`
				: `<p class="text-muted small">${empty}</p>`);

		const html = [
			table(
				__("Who Does It"),
				[__("Employee"), __("Designation"), __("Weight"), __("From"), __("Backup")],
				work.holders.map((row) => [
					link("KRA Assignment", row.name, row.employee_name || row.employee),
					esc(row.designation || ""),
					`${flt(row.weight)}%`,
					frappe.datetime.str_to_user(row.from_date),
					esc(row.backup_name || ""),
				]),
				__("Nobody yet. What falls due goes to the accountable person."),
			),
			table(
				__("Jobs"),
				[__("Job"), __("How Often"), __("Proof"), __("Target"), __("Status")],
				work.jobs.map((row) => [
					link("HRMS Task", row.name, row.task_name),
					__(row.frequency || ""),
					__(row.completion_type),
					row.completion_type === "Numeric Entry"
						? `${flt(row.target_value)} ${esc(row.measurement_unit || "")}`
						: "",
					__(row.status),
				]),
				__("No jobs yet."),
			),
			table(
				__("SOPs"),
				[__("SOP"), __("Version"), __("Status"), __("Still to Sign")],
				(work.sops || []).map((row) => [
					link("HRMS Policy", row.name, row.policy_name),
					esc(row.version),
					__(row.status),
					row.waiting || "",
				]),
				__("None yet. An SOP says how the work is done, step by step."),
			),
		];
		if ((work.kinds || []).length) {
			html.push(
				table(
					__("Returns and Documents"),
					[__("What"), __("Company"), __("Open"), __("Next")],
					work.kinds.map((row) => [
						esc(row.kind),
						esc(row.company),
						row.no_dates
							? `<a data-dates="${esc(row.kind)}" data-company="${esc(row.company)}">${__("Enter its due dates")}</a>`
							: row.count,
						row.next
							? `${link(row.doctype, row.next.name, row.next.label)}${
									row.next.day ? ` · ${frappe.datetime.str_to_user(row.next.day)}` : ""
								}`
							: "",
					]),
				),
			);
		}
		frm.get_field("work_html")
			.$wrapper.html(html.join(""))
			.find("[data-dates]")
			.on("click", (e) =>
				frappe.new_doc("Compliance Return Definition", {
					return_type: e.currentTarget.dataset.dates,
					company: e.currentTarget.dataset.company,
				}),
			);
	},

	give(frm) {
		const holders = frm.doc.__onload?.work?.holders || [];
		const fields = [
			{
				fieldname: "to_employee",
				fieldtype: "Link",
				options: "Employee",
				label: __("Give To"),
				reqd: 1,
				get_query: () => ({ filters: { status: "Active", company: frm.doc.company } }),
			},
			{
				fieldname: "weight",
				fieldtype: "Percent",
				label: __("Weight % for Them"),
				default: 20,
				reqd: 1,
				description: __("Their other KRAs shrink in proportion, so that it all adds up to 100."),
			},
			{ fieldname: "from_date", fieldtype: "Date", label: __("From Date"), default: frappe.datetime.get_today(), reqd: 1 },
		];
		if (holders.length) {
			fields.splice(1, 0, {
				fieldname: "from_employee",
				fieldtype: "Select",
				label: __("Take From"),
				options: [
					{ value: "", label: __("Nobody, both do it") },
					...holders.map((row) => ({ value: row.employee, label: row.employee_name || row.employee })),
				],
				default: holders.length === 1 ? holders[0].employee : "",
			});
		}
		frappe.prompt(
			fields,
			(values) =>
				frappe
					.xcall("indian_hrms_compliance.hr.work.hand_over", { kra: frm.doc.name, ...values })
					.then(({ made }) => {
						frappe.show_alert({
							message: __("Drafts made. They count once approved."),
							indicator: "green",
						});
						if (made.length === 1) frappe.set_route("Form", "KRA Assignment", made[0]);
						else frappe.set_route("List", "KRA Assignment", { name: ["in", made] });
					})
					.catch(() => {}),
			__("Give {0} to Somebody", [frm.doc.title]),
			__("Make Drafts"),
		);
	},
});

frappe.ui.form.on("KRA Compliance Type", {
	compliance_types_add(frm, cdt, cdn) {
		frappe.model.set_value(cdt, cdn, "for_company", frm.doc.company);
	},
});
