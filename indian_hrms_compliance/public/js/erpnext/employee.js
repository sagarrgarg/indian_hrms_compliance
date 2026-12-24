// Copyright (c) 2016, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

// what the form follows from HR Settings, which only a System Manager opens
const form_settings = (frm) =>
	(frm.ihc_form_settings ||= frappe.xcall(
		"indian_hrms_compliance.overrides.employee_master.get_form_settings"
	));

frappe.ui.form.on("Employee", {
	// Branch is mandatory for active, non-virtual employees (see
	// employee_master.validate_branch_required).
	toggle_branch_reqd(frm) {
		frm.toggle_reqd("branch", frm.doc.status === "Active" && !frm.doc.is_virtual_employee);
	},
	status(frm) {
		frm.trigger("toggle_branch_reqd");
	},
	is_virtual_employee(frm) {
		frm.trigger("toggle_branch_reqd");
	},
	// A virtual record: the person's standing in another company of the group, made from
	// their real record by an HR Manager (hr/virtual_employee.py). Its person is the real
	// record's and cannot be changed here.
	virtual_record_actions(frm) {
		if (frm.is_new()) return;
		const maker = frappe.user.has_role("HR Manager") || frappe.user.has_role("System Manager");
		if (frm.doc.is_virtual_employee && frm.doc.virtual_of) {
			frm.set_intro(
				__("Virtual record of {0}: no salary, attendance or leave here. Name, user, IDs and photo come from {0}.", [
					`<a href="/app/employee/${encodeURIComponent(frm.doc.virtual_of)}">${frappe.utils.escape_html(frm.doc.virtual_of)}</a>`,
				]),
				"blue"
			);
			const meta = frappe.get_meta("Employee");
			[
				"salutation", "first_name", "middle_name", "last_name", "gender", "date_of_birth", "user_id",
				"image", "cell_number", "personal_email", "marital_status", "blood_group", "pan_number",
				"uan_number", "esic_ip_number", "aadhaar_number", "aadhaar_last_4", "nps_pran",
				"differently_abled", "is_virtual_employee",
			]
				.filter((f) => meta.fields.some((d) => d.fieldname === f))
				.forEach((f) => frm.set_df_property(f, "read_only", 1));
			if (maker && frm.doc.status !== "Left") {
				frm.add_custom_button(__("Close Virtual Record"), () =>
					frappe.confirm(__("Close this virtual record? The person keeps their real employment."), () =>
						frappe
							.call({
								method: "indian_hrms_compliance.hr.virtual_employee.close_virtual_record",
								args: { employee: frm.doc.name },
								freeze: true,
							})
							.then(() => frm.reload_doc())
					)
				);
			}
			return;
		}
		if (!maker || frm.doc.is_virtual_employee || frm.doc.status !== "Active") return;
		frm.add_custom_button(
			__("Virtual Record"),
			() => {
				const d = new frappe.ui.Dialog({
					title: __("Virtual record of {0} in another company", [frm.doc.employee_name]),
					fields: [
						{
							fieldtype: "HTML",
							options: `<p class="text-muted small">${__(
								"For a person who manages or approves in another company of the group without being paid there. Name, user, IDs and photo come from this record."
							)}</p>`,
						},
						{
							fieldname: "company",
							fieldtype: "Link",
							options: "Company",
							label: __("Company"),
							reqd: 1,
							get_query: () => ({ filters: { name: ["!=", frm.doc.company] } }),
						},
						{ fieldname: "designation", fieldtype: "Link", options: "Designation", label: __("Designation"), reqd: 1 },
						{
							fieldname: "department",
							fieldtype: "Link",
							options: "Department",
							label: __("Department"),
							get_query: () => ({ filters: { company: d.get_value("company") } }),
						},
						{ fieldname: "branch", fieldtype: "Link", options: "Branch", label: __("Branch") },
						{
							fieldname: "reports_to",
							fieldtype: "Link",
							options: "Employee",
							label: __("Reports To"),
							get_query: () => ({ filters: { company: d.get_value("company"), status: "Active" } }),
						},
						{
							fieldname: "date_of_joining",
							fieldtype: "Date",
							label: __("From"),
							default: frappe.datetime.get_today(),
							reqd: 1,
						},
					],
					primary_action_label: __("Create"),
					primary_action(values) {
						frappe
							.call({
								method: "indian_hrms_compliance.hr.virtual_employee.create_virtual_record",
								args: { employee: frm.doc.name, ...values },
								freeze: true,
							})
							.then((r) => {
								d.hide();
								if (r.message) frappe.set_route("Form", "Employee", r.message);
							});
					},
				});
				d.show();
			},
			__("Create")
		);
	},
	refresh: function (frm) {
		if (!frm.is_new() && frm.doc.relieving_date && frappe.model.can_create("Full and Final Statement")) {
			frm.add_custom_button(__("Full and Final Statement"), () =>
				frappe
					.call({
						method: "indian_hrms_compliance.overrides.full_and_final_extension.make_full_and_final",
						args: { employee: frm.doc.name },
						freeze: true,
					})
					.then((r) => {
						if (!r.message) return;
						if (r.message.name) {
							frappe.set_route("Form", "Full and Final Statement", r.message.name);
						} else {
							const doclist = frappe.model.sync(r.message.doc);
							frappe.set_route("Form", doclist[0].doctype, doclist[0].name);
						}
					}),
				__("Create")
			);
		}
		frm.trigger("virtual_record_actions");
		// One place to start (or reopen) the exit: resignation, termination, retirement.
		if (
			!frm.is_new() &&
			frm.doc.status === "Active" &&
			!frm.doc.is_virtual_employee &&
			frappe.model.can_create("Exit Request")
		) {
			frm.add_custom_button(
				__("Exit Request"),
				() =>
					frappe.db
						.get_value(
							"Exit Request",
							{ employee: frm.doc.name, status: ["in", ["Draft", "Pending Approval", "Approved"]] },
							"name"
						)
						.then((r) => {
							if (r.message && r.message.name) {
								frappe.set_route("Form", "Exit Request", r.message.name);
							} else {
								frappe.new_doc("Exit Request", { employee: frm.doc.name });
							}
						}),
				__("Create")
			);
		}
		if (!frm.is_new()) frm.trigger("render_setup_status");
		if (!frm.is_new()) frm.trigger("render_warnings");
		frm.trigger("toggle_branch_reqd");

		frm.set_query("payroll_cost_center", function () {
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
				},
			};
		});

		// Reporting Manager must be an Active employee of the same company.
		frm.set_query("reports_to", function () {
			return {
				filters: {
					company: frm.doc.company,
					status: "Active",
				},
			};
		});

		// Approvers must be Active employees of the same company who also have a
		// linked User — the approval engine acts on the User, so a userless
		// Employee can never approve.
		["expense_approver", "leave_approver", "shift_request_approver"].forEach((field) => {
			frm.set_query(field, function () {
				return {
					filters: {
						company: frm.doc.company,
						status: "Active",
						user_id: ["is", "set"],
					},
				};
			});
		});

		// hide naming series field based on hr settings
		form_settings(frm).then(({ emp_created_by }) => {
			frm.toggle_display("naming_series", emp_created_by === "Naming Series");
		});

		frm.trigger("setup_biometric_id");
		frm.trigger("setup_address_copy");
	},

	setup_address_copy(frm) {
		// Lock Permanent Address while "same as current" is ticked; the server
		// (apply_address_copy_rules) re-applies the copy on save regardless.
		if (!frm.fields_dict.permanent_address_same_as_current) return;
		if (frm.ihc_locked) return; // employee_change_request.js: nothing is edited here
		const same = !!frm.doc.permanent_address_same_as_current;
		frm.set_df_property("permanent_address", "read_only", same ? 1 : 0);
	},

	permanent_address_same_as_current(frm) {
		const same = !!frm.doc.permanent_address_same_as_current;
		if (same) frm.set_value("permanent_address", frm.doc.current_address || "");
		frm.set_df_property("permanent_address", "read_only", same ? 1 : 0);
	},

	current_address(frm) {
		if (frm.doc.permanent_address_same_as_current) {
			frm.set_value("permanent_address", frm.doc.current_address || "");
		}
	},

	setup_biometric_id(frm) {
		// Drive the attendance_device_id (Biometric / RF tag ID) UX from
		// HR Settings.biometric_id_mode. The field is unique and, once set, is
		// locked to System Managers; server-side rules in apply_biometric_id_rules
		// enforce this — the form just mirrors it for a clean UX.
		const fieldname = "attendance_device_id";
		if (!frm.fields_dict[fieldname]) return;

		const is_sys_mgr = (frappe.user_roles || []).includes("System Manager");
		const has_value = !!(frm.doc[fieldname] && String(frm.doc[fieldname]).trim());
		const can_write = frm.perm && frm.perm[0] && frm.perm[0].write;

		form_settings(frm).then(({ biometric_id_mode: mode }) => {
			// the locked form edits nothing (employee_change_request.js)
			if (frm.ihc_locked) return;
			mode = mode || "Manual";

			// Read-only once a value exists (unless System Manager); always
			// read-only in compulsory-auto mode for non-System-Managers.
			let read_only = has_value && !is_sys_mgr;
			if (mode === "Auto (Compulsory)" && !is_sys_mgr) read_only = true;
			frm.set_df_property(fieldname, "read_only", read_only ? 1 : 0);

			// Offer Generate when the system may assign and the field is empty.
			if ((mode === "Auto (Compulsory)" || mode === "Hybrid") && !has_value && can_write) {
				frm.add_custom_button(__("Generate Biometric ID"), () => {
					frappe.call({
						method: "indian_hrms_compliance.overrides.employee_master.generate_biometric_id",
					}).then((r) => {
						if (r && r.message) frm.set_value(fieldname, r.message);
					});
				});
			}
		});
	},

	date_of_birth(frm) {
		frm.call({
			method: "indian_hrms_compliance.overrides.employee_master.get_retirement_date",
			args: {
				date_of_birth: frm.doc.date_of_birth,
			},
		}).then((r) => {
			if (r && r.message) frm.set_value("date_of_retirement", r.message);
		});
	},

	render_setup_status(frm) {
		const field = frm.fields_dict.employee_readiness_html;
		if (!field) return;
		frappe.call({
			method: "indian_hrms_compliance.overrides.employee_master.get_employee_readiness",
			args: { employee: frm.doc.name },
			callback: function (r) {
				const d = r.message;
				if (!d || !d.categories) return;
				const s = d.score || {};
				const barColor = s.ready ? "#1f8c4d" : s.pct >= 60 ? "#d97706" : "#c0392b";
				const pill = s.ready
					? `<span style="background:#e7f6ec;color:#1f8c4d;padding:2px 10px;border-radius:999px;font-weight:600;">${__("Ready")}</span>`
					: `<span style="background:#fdecec;color:#c0392b;padding:2px 10px;border-radius:999px;font-weight:600;">${s.critical_open} ${__("critical pending")}</span>`;

				let html = `<div style="max-width:720px;">
					<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;">
						<strong style="font-size:15px;">${__("Setup Readiness")}: ${s.done}/${s.total} (${s.pct}%)</strong>
						${pill}
					</div>
					<div style="height:8px;background:#eee;border-radius:999px;overflow:hidden;margin-bottom:16px;">
						<div style="height:100%;width:${s.pct}%;background:${barColor};"></div>
					</div>`;

				d.categories.forEach((cat) => {
					html += `<div style="margin-bottom:14px;">
						<div style="font-size:11px;text-transform:uppercase;letter-spacing:.04em;color:#888;margin-bottom:6px;">${frappe.utils.escape_html(cat.name)}</div>`;
					cat.items.forEach((it) => {
						const icon = it.done
							? '<span style="color:#1f8c4d;">&#10003;</span>'
							: '<span style="color:#c0392b;">&#10007;</span>';
						const star = it.critical ? ' <span style="color:#c0392b;" title="Critical">*</span>' : "";
						const link = it.route
							? `<a href="#" class="ihc-rd-link" data-route='${JSON.stringify(it.route)}'>${__("Open")}</a>`
							: "";
						const hint = it.hint ? `<div style="font-size:11px;color:#aaa;">${frappe.utils.escape_html(it.hint)}</div>` : "";
						html += `<div style="display:flex;align-items:center;gap:8px;padding:4px 0;border-bottom:1px solid #f4f4f4;">
							<span style="width:16px;text-align:center;">${icon}</span>
							<span style="flex:1;">${frappe.utils.escape_html(it.label)}${star}${hint}</span>
							${link}
						</div>`;
					});
					html += `</div>`;
				});
				html += `</div>`;

				field.$wrapper.html(html);
				field.$wrapper.find(".ihc-rd-link").on("click", function (e) {
					e.preventDefault();
					frappe.set_route(...JSON.parse($(this).attr("data-route")));
				});
			},
		});
	},

	// Warnings tab: this employee's warning letters + disciplinary actions.
	render_warnings(frm) {
		const field = frm.fields_dict.warnings_html;
		if (!field) return;
		const esc = (v) => frappe.utils.escape_html(v || "");
		frappe.call({
			method: "indian_hrms_compliance.hr.warning_letter.get_employee_warnings",
			args: { employee: frm.doc.name },
			callback: function (r) {
				const d = r.message || {};
				const letters = d.letters || [];
				const actions = d.actions || [];
				let html = `<div style="max-width:860px;">
					<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;">
						<strong style="font-size:15px;">${__("Warning Letters")} (${letters.length})</strong>
						${d.can_issue ? `<button class="btn btn-sm btn-primary ihc-issue-warning">${__("Issue Warning Letter")}</button>` : ""}
					</div>`;
				if (!letters.length) {
					html += `<div class="text-muted" style="margin-bottom:16px;">${__("No warning letters issued.")}</div>`;
				} else {
					html += `<table class="table table-bordered" style="font-size:12px;"><thead><tr>
						<th>${__("Date")}</th><th>${__("Level")}</th><th>${__("Reason")}</th>
						<th>${__("Incident")}</th><th></th></tr></thead><tbody>`;
					letters.forEach((l) => {
						const incident = [l.incident_date ? frappe.datetime.str_to_user(l.incident_date) : "", l.incident_details]
							.filter(Boolean)
							.join(" — ");
						html += `<tr>
							<td style="white-space:nowrap;">${frappe.datetime.str_to_user(l.appointment_date)}</td>
							<td>${esc(l.warning_level) || __("Warning")}</td>
							<td>${esc(l.warning_category)}</td>
							<td>${esc(incident)}</td>
							<td style="white-space:nowrap;">
								<a href="${indian_hrms_compliance.desk_prefix()}/appointment-letter/${encodeURIComponent(l.name)}">${__("Open")}</a> ·
								<a href="/printview?doctype=Appointment%20Letter&name=${encodeURIComponent(l.name)}&format=Warning%20Letter" target="_blank">${__("Print")}</a>
							</td></tr>`;
					});
					html += `</tbody></table>`;
				}
				if (actions.length) {
					html += `<strong style="display:block;margin:14px 0 8px;">${__("Disciplinary Actions")} (${actions.length})</strong>
						<table class="table table-bordered" style="font-size:12px;"><thead><tr>
						<th>${__("Date")}</th><th>${__("Nature")}</th><th>${__("Stage")}</th><th>${__("Outcome")}</th><th></th></tr></thead><tbody>`;
					actions.forEach((a) => {
						html += `<tr>
							<td style="white-space:nowrap;">${a.action_date ? frappe.datetime.str_to_user(a.action_date) : ""}</td>
							<td>${esc(a.nature_of_misconduct)}</td><td>${esc(a.workflow_state)}</td><td>${esc(a.outcome)}</td>
							<td><a href="${indian_hrms_compliance.desk_prefix()}/disciplinary-action/${encodeURIComponent(a.name)}">${__("Open")}</a></td></tr>`;
					});
					html += `</tbody></table>`;
				}
				html += `</div>`;
				field.$wrapper.html(html);
				field.$wrapper.find(".ihc-issue-warning").on("click", () => frm.trigger("issue_warning_letter"));
			},
		});
	},

	issue_warning_letter(frm) {
		const dialog = new frappe.ui.Dialog({
			title: __("Issue Warning Letter"),
			fields: [
				{ fieldname: "letter_date", fieldtype: "Date", label: __("Letter Date"), default: frappe.datetime.get_today(), reqd: 1 },
				{
					fieldname: "warning_level",
					fieldtype: "Select",
					label: __("Warning Level"),
					options: ["First Warning", "Second Warning", "Final Warning"],
					default: "First Warning",
					reqd: 1,
				},
				{
					fieldname: "warning_category",
					fieldtype: "Select",
					label: __("Reason"),
					options: ["Attendance", "Misconduct", "Performance", "Policy"],
					reqd: 1,
				},
				{ fieldname: "incident_date", fieldtype: "Date", label: __("Incident Date") },
				{
					fieldname: "incident_details",
					fieldtype: "Small Text",
					label: __("What happened"),
					reqd: 1,
					description: __("Printed in the letter as written."),
				},
			],
			primary_action_label: __("Create & Print"),
			primary_action(values) {
				frappe.call({
					method: "indian_hrms_compliance.hr.warning_letter.issue_warning_letter",
					args: Object.assign({ employee: frm.doc.name }, values),
					freeze: true,
					callback(r) {
						if (!r.message) return;
						dialog.hide();
						frm.trigger("render_warnings");
						window.open(
							`/printview?doctype=Appointment%20Letter&name=${encodeURIComponent(r.message)}&format=Warning%20Letter`,
							"_blank"
						);
					},
				});
			},
		});
		dialog.show();
	},
});
