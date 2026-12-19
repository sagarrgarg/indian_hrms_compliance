// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

const APP_DOCTYPE = "Employee Onboarding Application";
const APP_MODULE = "indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application";

frappe.ui.form.on(APP_DOCTYPE, {
	setup(frm) {
		const company = () => ({ filters: { company: frm.doc.target_company } });
		const active_in_company = () => ({ filters: { company: frm.doc.target_company, status: "Active" } });
		const approver = () => ({
			filters: { company: frm.doc.target_company, status: "Active", user_id: ["is", "set"] },
		});
		frm.set_query("target_department", company);
		frm.set_query("reports_to", active_in_company);
		["leave_approver", "expense_approver", "shift_request_approver"].forEach((f) => frm.set_query(f, approver));
		// Leave periods follow the fiscal year; they carry no company.
		frm.set_query("leave_period", () => ({ filters: { is_active: 1 } }));
		frm.set_query("salary_structure", () => ({
			// Same search as Salary Structure Assignment: active, this company's,
			// and allowed for the chosen branch.
			query: "indian_hrms_compliance.payroll.doctype.salary_structure.salary_structure.salary_structure_query",
			filters: { company: frm.doc.target_company, branch: frm.doc.target_branch },
		}));
	},

	refresh(frm) {
		render_status_indicator(frm);
		if (frm.is_new()) return;

		// An invite belongs to a Draft: the candidate has not filled the form yet.
		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Invite Link"), () => make_invite(frm));
		}

		if (frm.doc.status === "Pending Verification") {
			frm.add_custom_button(__("Mark Verified"), () => mark_verified(frm)).addClass("btn-primary").each(indian_hrms_compliance.es_button_style);
			frm.add_custom_button(__("Reject"), () => reject(frm)).addClass("btn-danger").each(indian_hrms_compliance.es_button_style);
		}

		if (["Pending Verification", "Verified"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Create Employee"), () => create_employee(frm)).addClass("btn-primary").each(indian_hrms_compliance.es_button_style);
		}

		if (frm.doc.status === "Converted" && frm.doc.linked_employee) {
			frm.add_custom_button(__("Open Employee"), () =>
				frappe.set_route("Form", "Employee", frm.doc.linked_employee)
			);
		}

		render_consent_panel(frm);
		render_checklist_progress(frm);
		render_setup_checks(frm);
	},

	target_company(frm) {
		load_company_defaults(frm);
	},

	status(frm) {
		// Clear rejection_reason if user toggles away from Rejected.
		if (frm.doc.status !== "Rejected" && frm.doc.rejection_reason) {
			frm.set_value("rejection_reason", "");
		}
	},

	same_as_current_address(frm) {
		// Mirror current -> permanent when ticked (server also enforces on save).
		if (frm.doc.same_as_current_address) {
			frm.set_value("permanent_address", frm.doc.current_address || "");
		}
	},

	current_address(frm) {
		if (frm.doc.same_as_current_address) {
			frm.set_value("permanent_address", frm.doc.current_address || "");
		}
	},
});

// The company's leave policy and period, and the probation length from HR
// Settings, filled in where HR has not chosen yet.
function load_company_defaults(frm) {
	if (!frm.doc.target_company || ["Converted", "Rejected"].includes(frm.doc.status)) return;
	frappe
		.call({ method: "indian_hrms_compliance.hr.employee_setup.get_setup_defaults", args: { company: frm.doc.target_company } })
		.then((r) => {
			const m = r.message || {};
			if (m.leave_policy && !frm.doc.leave_policy) frm.set_value("leave_policy", m.leave_policy);
			if (m.leave_period && !frm.doc.leave_period) frm.set_value("leave_period", m.leave_period);
			if (m.probation_months && !frm.doc.probation_months) frm.set_value("probation_months", m.probation_months);
		});
}

// The checklist at the top of the Employee Setup tab: what Create Employee needs.
function render_setup_checks(frm) {
	const field = frm.get_field("setup_checks");
	if (!field) return;
	if (["Converted", "Rejected", "Draft"].includes(frm.doc.status)) {
		const note =
			frm.doc.status === "Converted"
				? __("Employee {0} was created from this application.", [frappe.utils.escape_html(frm.doc.linked_employee || "")])
				: frm.doc.status === "Rejected"
				? __("This application was rejected.")
				: __("The candidate has not sent the form yet.");
		field.$wrapper.html(`<div class="text-muted" style="margin-bottom:12px;">${note}</div>`);
		return;
	}
	frappe.call({ method: `${APP_MODULE}.get_setup_checks`, args: { name: frm.doc.name } }).then((r) => {
		const m = r.message;
		if (!m) return;
		const rows = m.checks
			.map(
				(c) => `<tr>
					<td style="width:28px;font-size:15px;color:${c.ok ? "#0d6e3f" : "#c0392b"};">${c.ok ? "&#10003;" : "&#10007;"}</td>
					<td>${frappe.utils.escape_html(c.label)}</td>
					<td class="text-muted">${frappe.utils.escape_html(c.fix || "")}</td>
				</tr>`
			)
			.join("");
		const head = m.ready
			? `<div style="color:#0d6e3f;font-weight:600;margin-bottom:6px;">${__("All checks pass. Click Create Employee.")}</div>`
			: `<div style="color:#c0392b;font-weight:600;margin-bottom:6px;">${__("Create Employee works when every check passes.")}</div>`;
		field.$wrapper.html(`${head}<table class="table table-sm" style="margin-bottom:12px;">${rows}</table>`);
	});
}

function create_employee(frm) {
	const run = () =>
		frappe.call({ method: `${APP_MODULE}.get_setup_checks`, args: { name: frm.doc.name } }).then((r) => {
			const m = r.message;
			if (!m) return;
			if (!m.ready) {
				const items = m.checks
					.filter((c) => !c.ok)
					.map((c) => `<li><b>${frappe.utils.escape_html(c.label)}</b>: ${frappe.utils.escape_html(c.fix)}</li>`)
					.join("");
				frappe.msgprint({ title: __("Not Ready"), message: `<ul>${items}</ul>`, indicator: "red" });
				frm.scroll_to_field("setup_checks");
				return;
			}
			frappe.confirm(__("Create the employee, the login, salary, shift and leave now?"), () => {
				frappe.dom.freeze(__("Creating the employee…"));
				frappe
					.call({ method: `${APP_MODULE}.create_employee`, args: { name: frm.doc.name } })
					.then((res) => {
						frappe.dom.unfreeze();
						const out = res.message;
						if (!out) return;
						const items = (out.log || []).map((l) => `<li>${frappe.utils.escape_html(l)}</li>`).join("");
						frappe.msgprint({
							title: __("Employee {0} Created", [frappe.utils.escape_html(out.employee)]),
							message: `<ul>${items}</ul>`,
							indicator: "green",
						});
						frm.reload_doc();
					})
					.catch(() => frappe.dom.unfreeze());
			});
		});
	// Unsaved edits on the Employee Setup tab are saved first, so the checks
	// and the employee use what HR sees.
	if (frm.is_dirty()) frm.save().then(run);
	else run();
}

function render_status_indicator(frm) {
	const map = {
		Draft: "gray",
		"Pending Verification": "orange",
		Verified: "blue",
		Converted: "green",
		Rejected: "red",
	};
	if (frm.doc.status && map[frm.doc.status]) {
		frm.page.set_indicator(__(frm.doc.status), map[frm.doc.status]);
	}
}

function render_consent_panel(frm) {
	if (!frm.doc.dpdp_consent) return;
	const ts = frm.doc.consent_timestamp ? frappe.datetime.str_to_user(frm.doc.consent_timestamp) : __("not captured");
	const ip = frappe.utils.escape_html(frm.doc.consent_ip || __("not captured"));
	const ver = frappe.utils.escape_html(frm.doc.consent_text_version || "1.0");
	frm.dashboard.add_comment(
		`<span style="color:#0d6e3f;">${__("DPDP consent captured")} — v${ver}, ${ts}, IP ${ip}</span>`,
		"green",
		true
	);
}

function render_checklist_progress(frm) {
	if (["Converted", "Rejected"].includes(frm.doc.status)) return;
	const items = [
		["pan_verified", __("PAN")],
		["aadhaar_verified", __("Aadhaar")],
		["bank_verified", __("Bank")],
		["photo_verified", __("Photo")],
	];
	const done = items.filter(([f]) => frm.doc[f]).length;
	const total = items.length;
	if (done === total) {
		frm.dashboard.add_comment(__("All verification checks ticked — ready to mark Verified."), "green", true);
	} else if (done > 0) {
		frm.dashboard.add_comment(
			__("Verification checklist: {0}/{1} ticked.", [done, total]),
			"orange",
			true
		);
	}
}

function mark_verified(frm) {
	frappe.confirm(__("Mark this application as Verified?"), () => {
		frm.set_value("status", "Verified");
		frm.set_value("verified_by", frappe.session.user);
		frm.set_value("verified_on", frappe.datetime.now_datetime());
		frm.save();
	});
}

function reject(frm) {
	frappe.prompt(
		[
			{
				fieldname: "rejection_reason",
				fieldtype: "Small Text",
				label: __("Rejection Reason"),
				reqd: 1,
				description: __("This is shared with the candidate in the rejection email — be specific but courteous."),
			},
		],
		({ rejection_reason }) => {
			frm.set_value("rejection_reason", rejection_reason);
			frm.set_value("status", "Rejected");
			frm.save();
		},
		__("Reject Application"),
		__("Reject")
	);
}

// The invite for this Draft: a fresh private link (the old one stops working)
// with the details HR set here. Copy it, or email that same link.
function make_invite(frm) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the application first."));
		return;
	}
	frappe
		.call({
			method: `${APP_MODULE}.generate_invite_link_full`,
			args: {
				first_name: frm.doc.first_name,
				middle_name: frm.doc.middle_name,
				last_name: frm.doc.last_name,
				personal_email: frm.doc.personal_email,
				target_company: frm.doc.target_company,
				target_designation: frm.doc.target_designation,
				employment_type: frm.doc.employment_type,
				offer_letter: frm.doc.offer_letter,
				job_applicant: frm.doc.job_applicant,
			},
		})
		.then((r) => {
			if (!r.message) return;
			show_link_dialog(r.message);
			frm.reload_doc();
		});
}

function show_link_dialog(payload) {
	const safe_url = frappe.utils.escape_html(payload.url);
	const expiry = frappe.utils.escape_html(payload.expires_on || __("never"));
	const d = new frappe.ui.Dialog({
		title: __("Invite Link"),
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "html",
				options: `
					<div style="margin-bottom:8px;">${__("Share this link with the candidate. It is valid through")} <b>${expiry}</b>.</div>
					<div style="word-break:break-all;padding:10px;background:#f4f5f6;border-radius:6px;font-family:monospace;font-size:12px;">${safe_url}</div>
				`,
			},
		],
		primary_action_label: __("Copy Link"),
		primary_action() {
			navigator.clipboard
				.writeText(payload.url)
				.then(() => frappe.show_alert({ message: __("Link copied to clipboard."), indicator: "green" }))
				.catch(() =>
					frappe.show_alert({ message: __("Copy failed — select the link manually."), indicator: "orange" })
				);
		},
		secondary_action_label: __("Email it Now"),
		secondary_action() {
			frappe
				.call({
					method: `${APP_MODULE}.email_invite_link`,
					args: { email: payload.email, url: payload.url, expires_on: payload.expires_on },
				})
				.then((r) => {
					if (!r.message) return;
					frappe.show_alert({ message: __("Email queued to {0}.", [r.message.email]), indicator: "green" });
					d.hide();
				});
		},
	});
	d.show();
}

// NOTE: List-view button + its dialog live in employee_onboarding_application_list.js
// — Frappe loads `<doctype>_list.js` separately from the form JS, so the list
// view never sees code declared here.
