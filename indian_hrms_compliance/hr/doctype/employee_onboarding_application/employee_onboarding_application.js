// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

const APP_DOCTYPE = "Employee Onboarding Application";
const APP_MODULE = "indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application";

// What an accepted Job Offer fixes (offer_flow.offer_fixed_values): changed on the offer,
// not here. The server keeps them anyway (offer_flow.keep_offer_values).
const OFFER_FIXED = [
	"target_company",
	"target_designation",
	"target_department",
	"target_branch",
	"reports_to",
	"date_of_joining",
	"salary_structure",
	"base",
];

function lock_offer_values(frm) {
	if (!frm.doc.job_offer) return;
	OFFER_FIXED.forEach((field) => {
		frm.set_df_property(field, "read_only", 1);
		frm.set_df_property(
			field,
			"description",
			__("From Job Offer {0}: change it on the offer.", [frm.doc.job_offer]),
		);
	});
}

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

	onload(frm) {
		// HR's own application starts as a Draft: HR sends the invite link from it,
		// or fills it with a walk-in candidate and sends it for verification.
		if (frm.is_new() && frm.doc.status !== "Draft") frm.doc.status = "Draft";
	},

	refresh(frm) {
		render_status_indicator(frm);
		// Only the candidate ticks the consent box, on the web form. A walk-in
		// signs the printed consent page instead (Consent taken in person).
		frm.set_df_property("dpdp_consent", "read_only", 1);
		setup_photo_check(frm);
		lock_offer_values(frm);
		if (frm.doc.legacy_no_offer) {
			frm.set_intro(__("Started before job offers were required: it joins without one."), "yellow");
		} else if (frm.is_new() && !frm.doc.job_offer) {
			frm.set_intro(
				__("A joining form comes from an accepted Job Offer: open the offer and use Joining Form."),
				"orange",
			);
		}
		if (frm.is_new()) return;

		if (frm.doc.employee_onboarding) {
			frm.add_custom_button(__("Onboarding Tasks"), () =>
				frappe.set_route("Form", "Employee Onboarding", frm.doc.employee_onboarding),
			);
		}

		// A Draft: send the candidate the invite link, or, for a walk-in, fill it
		// here with them and send it for verification.
		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Send for Verification"), () => send_for_verification(frm))
				.addClass("btn-primary")
				.each(indian_hrms_compliance.es_button_style);
			frm.add_custom_button(__("Consent Page"), () => print_consent_page(frm));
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

	target_branch(frm) {
		// the state of the branch may have a leave policy of its own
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

// The leave policy of the branch's state or the company, the leave period, and the
// probation length from HR Settings, filled in where HR has not chosen yet.
function load_company_defaults(frm) {
	if (!frm.doc.target_company || ["Converted", "Rejected"].includes(frm.doc.status)) return;
	frappe
		.call({ method: "indian_hrms_compliance.hr.employee_setup.get_setup_defaults", args: { company: frm.doc.target_company, branch: frm.doc.target_branch } })
		.then((r) => {
			const m = r.message || {};
			// one filled in here before gives way to the one of the branch chosen since
			if (m.leave_policy && (!frm.doc.leave_policy || frm.doc.leave_policy === frm.filled_leave_policy)) {
				frm.set_value("leave_policy", m.leave_policy);
				frm.filled_leave_policy = m.leave_policy;
			}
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

// Walk-in: the Draft HR filled with the candidate goes to verification, with the
// candidate's signed consent page attached.
function send_for_verification(frm) {
	const send = () =>
		frappe
			.call({ method: `${APP_MODULE}.send_for_verification`, args: { name: frm.doc.name }, freeze: true })
			.then((r) => {
				if (!r.message) return;
				frappe.show_alert({ message: __("Sent for verification."), indicator: "green" });
				frm.reload_doc();
			});
	if (frm.is_dirty()) {
		frm.save().then(send);
		return;
	}
	send();
}

// The page a walk-in candidate signs (print format Onboarding Consent).
function print_consent_page(frm) {
	const params = new URLSearchParams({
		doctype: frm.doctype,
		name: frm.doc.name,
		format: "Onboarding Consent",
		trigger_print: 1,
	});
	window.open(`/printview?${params.toString()}`, "_blank");
}

// The photo must show exactly one face: the same check the employee app and the
// candidate's web form run (public/face/face_check.js, loaded from the URL the
// server gives: its ?v= changes with the files, so the browser does not keep an
// old copy). The plain attach button is hidden so a photo cannot skip the check.
let face_check_loading = null;
function load_face_check() {
	if (!face_check_loading) {
		face_check_loading = frappe
			.xcall("indian_hrms_compliance.hr.self_photo.get_face_check_url", {}, "GET")
			.then((url) => import(url))
			.catch((error) => {
				face_check_loading = null;
				throw error;
			});
	}
	return face_check_loading;
}

function setup_photo_check(frm) {
	const field = frm.get_field("photo");
	if (!field || !field.$wrapper) return;
	const $w = field.$wrapper;
	$w.find(".ihc-photo").remove();
	if (["Converted", "Rejected"].includes(frm.doc.status) || !frm.perm[0]?.write) {
		$w.find(".control-input-wrapper").show();
		return;
	}
	$w.find(".control-input-wrapper").hide();
	const $box = $(`
		<div class="ihc-photo" style="margin-top:6px;">
			<img class="ihc-photo-preview" alt="" style="display:none;width:120px;height:120px;border-radius:50%;object-fit:cover;margin-bottom:8px;">
			<div class="ihc-photo-msg" style="font-size:13px;margin:4px 0 8px;"></div>
			<button type="button" class="btn btn-sm btn-primary ihc-photo-camera">${__("Take Photo")}</button>
			<button type="button" class="btn btn-sm btn-default ihc-photo-upload" style="margin-left:6px;">${__("Upload Photo")}</button>
			<input type="file" accept="image/*" capture="user" class="ihc-photo-cam-input" style="display:none;">
			<input type="file" accept="image/*" class="ihc-photo-file-input" style="display:none;">
		</div>`);
	$w.append($box);
	if (frm.doc.photo) $box.find(".ihc-photo-preview").attr("src", frm.doc.photo).show();

	const say = (text, colour) => $box.find(".ihc-photo-msg").css("color", colour || "#555").text(text);
	const face_check = load_face_check;
	face_check()
		.then((m) => {
			if (!m.isSupported()) say(__(m.MESSAGES.unsupported), "#c0392b");
			else return m.warmUp();
		})
		.catch(() => {});

	const on_file = async (file) => {
		if (!file) return;
		say(__("Checking the photo…"));
		$box.find("button").prop("disabled", true);
		try {
			let checked;
			try {
				checked = await (await face_check()).checkFace(file);
			} catch (e) {
				say(__("The face check could not start in this browser. Update the browser, or use another device."), "#c0392b");
				return;
			}
			if (!checked.ok) {
				say(__(checked.message, checked.args), "#c0392b");
				return;
			}
			const form = new FormData();
			form.append("file", new File([checked.photo], "photo.jpg", { type: "image/jpeg" }));
			form.append("is_private", 1);
			form.append("folder", "Home");
			form.append("doctype", frm.doctype);
			if (!frm.is_new()) form.append("docname", frm.doc.name);
			form.append("fieldname", "photo");
			const response = await fetch("/api/method/upload_file", {
				method: "POST",
				body: form,
				headers: { "X-Frappe-CSRF-Token": frappe.csrf_token, Accept: "application/json" },
			});
			const out = response.ok ? await response.json() : null;
			const url = out && out.message && out.message.file_url;
			if (!url) {
				say(__("The photo could not be uploaded. Try again."), "#c0392b");
				return;
			}
			await frm.set_value("photo", url);
			$box.find(".ihc-photo-preview").attr("src", URL.createObjectURL(checked.photo)).show();
			say(__("One face found. Photo added; save the application."), "#0d6e3f");
		} finally {
			$box.find("button").prop("disabled", false);
		}
	};
	$box.find(".ihc-photo-camera").on("click", () => $box.find(".ihc-photo-cam-input").val("").trigger("click"));
	$box.find(".ihc-photo-upload").on("click", () => $box.find(".ihc-photo-file-input").val("").trigger("click"));
	$box.find("input[type=file]").on("change", (e) => on_file(e.target.files && e.target.files[0]));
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
					frappe.show_alert({ message: __("The link is on its way to the candidate."), indicator: "green" });
					d.hide();
				});
		},
	});
	d.show();
}

// NOTE: List-view button + its dialog live in employee_onboarding_application_list.js
// — Frappe loads `<doctype>_list.js` separately from the form JS, so the list
// view never sees code declared here.
