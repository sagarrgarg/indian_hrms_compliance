// Copyright (c) 2022, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

const JR_METHOD = "indian_hrms_compliance.hr.doctype.job_requisition.job_requisition";

// the buttons of the approval, in the order a person reads them
const JR_ACTIONS = {
	approve: { label: __("Approve"), primary: true },
	send_back: { label: __("Send back"), note: __("What should the requester change?") },
	reject: { label: __("Reject"), note: __("Why is it rejected?") },
	resubmit: { label: __("Send again for approval"), primary: true },
	hold: { label: __("Put on hold"), note: __("Why is it on hold?") },
	resume: { label: __("Resume") },
	cancel: { label: __("Cancel requisition"), note: __("Why is it cancelled?") },
};

frappe.ui.form.on("Job Requisition", {
	setup(frm) {
		const team = () => ({
			query: `${JR_METHOD}.team_query`,
			filters: { company: frm.doc.company },
		});
		frm.set_query("reports_to", team);
		frm.set_query("replaces", team);
	},

	refresh(frm) {
		frm.trigger("show_where_it_is");
		frm.trigger("add_approval_buttons");

		if (frm.doc.job_opening) {
			frm.add_custom_button(__("Job Opening"), () =>
				frappe.set_route("Form", "Job Opening", frm.doc.job_opening),
			);
			frm.add_custom_button(__("Applicants"), () =>
				frappe.set_route("List", "Job Applicant", { job_title: frm.doc.job_opening }),
			);
		}

		if (!frm.is_new() && !["Filled", "On Hold", "Cancelled", "Rejected"].includes(frm.doc.status)) {
			frm.trigger("show_referrals");
		}
	},

	show_where_it_is(frm) {
		if (frm.is_new()) {
			frm.set_intro(
				__(
					"Say which post, how many, and whom the person reports to. After saving, it goes to the HR Head and then to the MD.",
				),
				"blue",
			);
			return;
		}
		const note = frm.doc.decision_note
			? ` ${__("Note")}: ${frappe.utils.escape_html(frm.doc.decision_note)}`
			: "";
		const where = {
			Pending: [__("Waiting for the HR Head."), "orange"],
			"Waiting for MD": [__("The HR Head approved. Waiting for the MD."), "orange"],
			"Sent Back": [
				__("Sent back to the requester. Change what was asked and send it again.") + note,
				"red",
			],
			"Open & Approved":
				frm.doc.__onload && frm.doc.__onload.opening_status === "Closed"
					? [
							__(
								"Approved by the HR Head and the MD. The job opening is closed to new applicants. The requisition is filled when its people have joined.",
							),
							"green",
					  ]
					: [__("Approved by the HR Head and the MD. The job opening is open."), "green"],
			"On Hold": [__("On hold.") + note, "orange"],
			Rejected: [__("Rejected.") + note, "red"],
			Cancelled: [__("Cancelled.") + note, "grey"],
			Filled: [__("Filled. Everyone asked for has joined."), "green"],
		}[frm.doc.status];
		if (where) frm.set_intro(where[0], where[1]);

		if (["Pending", "Waiting for MD", "Sent Back"].includes(frm.doc.status) && frm.doc.plan_note) {
			frm.dashboard.set_headline_alert(
				`<div class="${frm.doc.in_plan ? "text-success" : "text-danger"}">${frappe.utils.escape_html(
					frm.doc.plan_note,
				)}</div>`,
			);
		}
	},

	add_approval_buttons(frm) {
		const allowed = (frm.doc.__onload && frm.doc.__onload.actions) || [];
		allowed.forEach((action) => {
			const spec = JR_ACTIONS[action];
			if (!spec) return;
			const run = (note) =>
				frappe
					.call({
						method: `${JR_METHOD}.decide`,
						args: { name: frm.doc.name, action, note },
						freeze: true,
					})
					.then(() => frm.reload_doc());
			const click = () => {
				if (!spec.note) {
					if (action === "approve") {
						frappe.confirm(__("Approve this requisition?"), () => run());
					} else {
						run();
					}
					return;
				}
				frappe.prompt(
					{ fieldname: "note", fieldtype: "Small Text", label: spec.note, reqd: 1 },
					(values) => run(values.note),
					spec.label,
					spec.label,
				);
			};
			if (spec.primary) {
				frm.page.set_primary_action(spec.label, click);
			} else {
				frm.add_custom_button(spec.label, click, __("Decide"));
			}
		});
		if (frm.doc.status !== "Open & Approved" || frm.doc.job_opening) return;
		if (!frappe.user.has_role(["HR Manager", "HR User"])) return;
		frm.add_custom_button(
			__("Link an existing Job Opening"),
			() => {
				frappe.prompt(
					{
						label: __("Job Opening"),
						fieldname: "job_opening",
						fieldtype: "Link",
						options: "Job Opening",
						reqd: 1,
						get_query: () => ({
							filters: {
								company: frm.doc.company,
								status: "Open",
								designation: frm.doc.designation,
								...(frm.doc.department ? { department: frm.doc.department } : {}),
							},
						}),
					},
					(values) =>
						frm
							.call("associate_job_opening", { job_opening: values.job_opening })
							.then(() => frm.reload_doc()),
					__("Link an existing Job Opening"),
					__("Link"),
				);
			},
			__("Decide"),
		);
	},

	show_referrals(frm) {
		frappe.db
			.get_list("Employee Referral", {
				filters: { for_designation: frm.doc.designation, status: "Pending" },
			})
			.then((data) => {
				if (!data || !data.length) return;
				const link = `<a id="referral_links" style="text-decoration: underline;">${
					data.length > 1 ? __("Employee Referrals") : __("Employee Referral")
				}</a>`;
				frm.dashboard.clear_headline();
				frm.dashboard.set_headline(__("{} {} open for this position.", [data.length, link]), "yellow");
				$("#referral_links").on("click", (e) => {
					e.preventDefault();
					frappe.set_route("List", "Employee Referral", {
						for_designation: frm.doc.designation,
						status: "Pending",
					});
				});
			});
	},

	request_type(frm) {
		if (frm.doc.request_type !== "Replacement") frm.set_value("replaces", null);
	},

	before_save(frm) {
		frm.trigger("handle_duplicate_check");
	},

	// the form is one for all requisitions: the answer was about this one
	after_save(frm) {
		frm.duplicate_confirmed = false;
	},

	onload(frm) {
		frm.duplicate_confirmed = false;
	},

	handle_duplicate_check(frm) {
		if (!frm.is_new() || frm.duplicate_confirmed) return;
		frappe.validated = false;

		frm.call("check_duplicate_job_requisition").then((r) => {
			if (!r.message) {
				frm.duplicate_confirmed = true;
				frm.save();
				return;
			}

			frappe.confirm(
				__(
					"A Job Requisition already exists for {0} requested by {1} for the same department.<br> Do you want to continue?",
					[frm.doc.designation.bold(), (frm.doc.requested_by_name || frm.doc.requested_by || "").bold()],
				),
				() => {
					frm.duplicate_confirmed = true;
					frm.save();
				},
			);
		});
	},
});
