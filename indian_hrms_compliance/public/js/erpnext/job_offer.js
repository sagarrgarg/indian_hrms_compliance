// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

// The offer's part in hiring (hr/offer_flow.py): the HR Head approves pay above the band,
// the candidate answers on a private link (or in person, signing the offer), and an
// accepted offer leads to the joining form. The employee is made from the joining form,
// never from the offer.
const OFFER_FLOW = "indian_hrms_compliance.hr.offer_flow";
const HR_ROLES = ["HR Manager", "HR User", "System Manager"];

frappe.ui.form.on("Job Offer", {
	refresh(frm) {
		// cancelling an accepted offer ends its onboarding too: nothing to cancel first
		frm.ignore_doctypes_on_cancel_all = ["Employee Onboarding"];
		if (frm.is_new()) return;
		band_actions(frm);
		if (frm.doc.docstatus !== 1 || !frappe.user.has_role(HR_ROLES)) return;
		const employee = frm.doc.__onload && frm.doc.__onload.employee;
		const awaiting = ["Ready to Send", "Awaiting Response"].includes(frm.doc.status);

		if (awaiting) {
			frm.add_custom_button(__("Candidate Link"), () => show_link(frm), __("Candidate"));
			frm.add_custom_button(__("Accepted in Person"), () => accept_in_person(frm), __("Candidate"));
		}
		if (frm.doc.status === "Accepted" && !employee) {
			frm.add_custom_button(__("Joining Form"), () => open_joining_form(frm), __("Candidate"));
			frm.add_custom_button(__("Did Not Join"), () => did_not_join(frm), __("Candidate"));
		}
		show_answer(frm);
	},
});

function band_actions(frm) {
	if (frm.doc.docstatus !== 0 || !frm.doc.above_band) return;
	const esc = frappe.utils.escape_html;
	const who = (user) => esc(frappe.user.full_name(user));
	const hr = frm.doc.band_approved_by;
	const md = frm.doc.band_md_approved_by;
	if (hr && md) {
		frm.dashboard.add_comment(
			__("Pay above the band: approved by the HR Head ({0}) and the MD ({1}). It can be sent.", [who(hr), who(md)]),
			"blue",
			true,
		);
		return;
	}
	frm.dashboard.add_comment(
		hr
			? __("Pay above the band ({0} a month): the HR Head ({1}) approved, waiting for the MD.", [
					format_currency(frm.doc.band_ceiling, frm.doc.currency),
					who(hr),
			  ])
			: __("Pay above the band ({0} a month): the HR Head and then the MD approve it before it is sent.", [
					format_currency(frm.doc.band_ceiling, frm.doc.currency),
			  ]),
		"orange",
		true,
	);
	const may = hr ? frappe.user.has_role("Hiring Approver") : frappe.user.has_role("HR Manager");
	if (may && !frm.is_dirty()) {
		frm.add_custom_button(__("Approve Above Band"), () =>
			frappe
				.call({ method: `${OFFER_FLOW}.approve_above_band`, args: { job_offer: frm.doc.name }, freeze: true })
				.then(() => frm.reload_doc()),
		);
	}
}

function show_answer(frm) {
	const notes = {
		Accepted: [__("Accepted {0}.", [(frm.doc.response_via || "").toLowerCase()]), "green"],
		Rejected: [__("The candidate declined."), "red"],
		Lapsed: [__("No answer by the valid-till date: the offer lapsed and the position is free."), "orange"],
		"Did Not Join": [
			__(
				"Accepted, but the candidate did not join. The position is free. To offer the job again, mark the applicant Shortlisted.",
			),
			"orange",
		],
	};
	const note = notes[frm.doc.status];
	if (note) frm.dashboard.add_comment(note[0], note[1], true);
}

function show_link(frm) {
	frappe.call({ method: `${OFFER_FLOW}.candidate_link`, args: { job_offer: frm.doc.name } }).then((r) => {
		const url = r.message && r.message.url;
		if (!url) return;
		const d = new frappe.ui.Dialog({
			title: __("Candidate Link"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p>${__(
						"The candidate opens this private link to see the offer and accept or decline it. Accepting opens the joining form. It works until {0}.",
						[frappe.datetime.str_to_user(frm.doc.offer_valid_till)],
					)}</p>`,
				},
				{ fieldtype: "Data", fieldname: "url", label: __("Link"), read_only: 1, default: url },
			],
			primary_action_label: __("Copy Link"),
			primary_action() {
				frappe.utils.copy_to_clipboard(url);
				d.hide();
				// copied to send by hand: the offer is out
				frappe
					.call({ method: `${OFFER_FLOW}.mark_sent`, args: { job_offer: frm.doc.name } })
					.then(() => frm.reload_doc());
			},
			secondary_action_label: __("Email Offer"),
			secondary_action() {
				d.hide();
				email_offer(frm, url);
			},
		});
		d.show();
	});
}

function email_offer(frm, url) {
	const esc = frappe.utils.escape_html;
	const lines = [
		__("Dear {0},", [esc(frm.doc.applicant_name)]),
		__("We are delighted to offer you the position of {0} at {1}.", [
			esc(frm.doc.designation),
			esc(frm.doc.company),
		]),
		__("Open your offer here, see the pay in full and accept or decline it: {0}", [
			`<a href="${esc(url)}">${esc(url)}</a>`,
		]),
		__("The link works until {0}.", [frappe.datetime.global_date_format(frm.doc.offer_valid_till)]),
		__("Regards,"),
	];
	indian_hrms_compliance.print_utils.email_with_print(frm, {
		print_format: frm.doc.offer_letter_print_format || "Job Offer Classic",
		subject: __("Offer of Employment - {0}", [frm.doc.designation]),
		recipients: frm.doc.applicant_email,
		message: lines.map((line) => `<p>${line}</p>`).join(""),
	});
}

function accept_in_person(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Accepted in Person"),
		fields: [
			{
				fieldtype: "HTML",
				options: `<p>${__(
					"For a candidate at the desk: attach the offer they signed. The joining form opens next, to fill in with them.",
				)}</p>`,
			},
			{ fieldtype: "Attach", fieldname: "signed_offer", label: __("Signed Offer"), reqd: 1 },
		],
		primary_action_label: __("Accept"),
		primary_action(values) {
			frappe
				.call({
					method: `${OFFER_FLOW}.accept_in_person`,
					args: { job_offer: frm.doc.name, signed_offer: values.signed_offer },
					freeze: true,
				})
				.then((r) => {
					d.hide();
					frm.reload_doc();
					if (r.message && r.message.url) window.open(r.message.url, "_blank");
				});
		},
	});
	d.show();
}

function did_not_join(frm) {
	frappe.prompt(
		{ fieldtype: "Small Text", fieldname: "reason", label: __("Why"), reqd: 1 },
		(values) =>
			frappe
				.call({
					method: `${OFFER_FLOW}.mark_did_not_join`,
					args: { job_offer: frm.doc.name, reason: values.reason },
					freeze: true,
				})
				.then(() => frm.reload_doc()),
		__("Did Not Join"),
		__("Mark"),
	);
}

function open_joining_form(frm) {
	frappe
		.call({
			method: "indian_hrms_compliance.hr.doctype.employee_onboarding_application.employee_onboarding_application.start_onboarding_from_offer",
			args: { job_offer: frm.doc.name },
			freeze: true,
		})
		.then((r) => r.message && frappe.set_route("Form", "Employee Onboarding Application", r.message));
}
