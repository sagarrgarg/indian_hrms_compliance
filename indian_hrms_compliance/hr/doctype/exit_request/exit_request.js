// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// For license information, please see license.txt

const EXIT_REQUEST = "indian_hrms_compliance.hr.doctype.exit_request.exit_request";
const STEP_COLOURS = { done: "green", current: "blue", pending: "gray", blocked: "red" };

frappe.ui.form.on("Exit Request", {
	setup(frm) {
		frm.set_query("employee", () => ({ filters: { status: ["!=", "Left"] } }));
		frm.set_query("reassign_reportees_to", () => ({
			filters: { status: "Active", company: frm.doc.company, name: ["!=", frm.doc.employee] },
		}));
	},

	refresh(frm) {
		if (frm.is_new()) return;
		frm.trigger("render_progress");
		frm.trigger("add_actions");
	},

	// The whole exit on one strip: approval, clearance, last day, settlement, letters, PF exit.
	render_progress(frm) {
		frappe.call(`${EXIT_REQUEST}.get_exit_progress`, { name: frm.doc.name }).then((r) => {
			const progress = r.message;
			if (!progress || frm.doc.name !== progress.name) return;
			const steps = progress.steps
				.map(
					(s) => `
				<div class="exit-step" data-step="${s.key}" style="flex:1 1 0;min-width:112px;padding:10px;
					border:1px solid var(--border-color);border-radius:8px;cursor:pointer;">
					<span class="indicator-pill ${STEP_COLOURS[s.state] || "gray"}" style="white-space:nowrap;">${frappe.utils.escape_html(s.label)}</span>
					<div class="text-muted small" style="margin-top:6px;white-space:pre-line;">${frappe.utils.escape_html(
						s.detail || ""
					)}</div>
				</div>`
				)
				.join("");
			// A save refreshes twice in quick succession: keep one strip.
			$(frm.wrapper).find(".exit-progress").closest(".form-dashboard-section").remove();
			const section = frm.dashboard.add_section(
				`<div class="exit-progress" style="display:flex;gap:8px;flex-wrap:wrap;">${steps}</div>`,
				__("Exit Progress")
			);
			frm.dashboard.show();
			frm.events.last_steps(frm, progress);
			section.on("click", ".exit-step", (e) => {
				const key = $(e.currentTarget).data("step");
				if (key === "clearance") frm.scroll_to_field("no_dues_items");
				else if (key === "last_day") frappe.set_route("Form", "Employee", frm.doc.employee);
				else if (key === "settlement" && progress.full_and_final)
					frappe.set_route("Form", "Full and Final Statement", progress.full_and_final);
				else if (key === "letters" && progress.full_and_final)
					frappe.set_route("List", "Appointment Letter", {
						full_and_final_statement: progress.full_and_final,
					});
			});
		});
	},

	// what HR does by hand once the person has left (exit_request.open_items)
	last_steps(frm, progress) {
		if (!frappe.user.has_role(["HR Manager", "HR User"])) return;
		const button = (label, title, method, field, description) => {
			frm.remove_custom_button(label);
			frm.add_custom_button(label, () =>
				frappe.prompt(
					{
						fieldname: field,
						fieldtype: "Date",
						label: __("On"),
						default: frappe.datetime.get_today(),
						reqd: 1,
						description,
					},
					(values) =>
						frappe
							.call({
								method: `${EXIT_REQUEST}.${method}`,
								args: { name: frm.doc.name, ...values },
								freeze: true,
							})
							.then(() => frm.reload_doc()),
					title
				)
			);
		};
		if (progress.letters_to_give) {
			button(
				__("Letters Given"),
				__("Letters handed over or sent"),
				"letters_given",
				"given_on",
				__("Check and print them first: click Letters in the strip above.")
			);
		}
		if (progress.pf_exit_open) {
			button(
				__("PF Exit Entered"),
				__("Date of exit entered on the EPFO portal"),
				"pf_exit_entered",
				"entered_on",
				__("Employer portal, Member menu. The date of exit is {0}.", [
					frappe.datetime.str_to_user(frm.doc.intended_last_working_date),
				])
			);
		}
	},

	add_actions(frm) {
		const is_hr = frappe.user.has_role(["HR Manager", "HR User"]);
		const run = (method, args = {}) =>
			frappe
				.call({ method: `${EXIT_REQUEST}.${method}`, args: { name: frm.doc.name, ...args }, freeze: true })
				.then(() => frm.reload_doc());
		const with_comment = (title, method) =>
			frappe.prompt(
				{ fieldname: "comment", fieldtype: "Small Text", label: __("Comment"), reqd: 1 },
				(values) => run(method, values),
				title
			);
		const save_then = (action) => (frm.is_dirty() ? frm.save().then(action) : action());
		const status = frm.doc.status;

		// never the person who raised it, nor the leaver (exit_request.why_not)
		const may_decide = frm.doc.__onload?.may_decide;
		// an approver only reads a draft
		const may_send = is_hr || frm.doc.owner === frappe.session.user;

		if (status === "Draft" && may_send) {
			frm.page.set_primary_action(__("Send for Approval"), () =>
				save_then(() => run("request_approval"))
			);
		} else if (status === "Pending Approval" && may_decide) {
			frm.page.set_primary_action(__("Approve"), () => save_then(() => run("approve")));
			frm.add_custom_button(__("Reject"), () => with_comment(__("Reject Exit Request"), "reject"));
		}

		if (["Draft", "Pending Approval"].includes(status) && may_send) {
			frm.add_custom_button(__("Withdraw"), () => run("withdraw"));
		} else if (status === "Approved" && is_hr) {
			frm.add_custom_button(__("Call Off Exit"), () => with_comment(__("Call Off Exit"), "withdraw"));
			// the site's day, as the server counts it, not that of the user's time zone
			const today = frappe.datetime.system_datetime().slice(0, 10);
			if (frm.doc.intended_last_working_date < today) {
				frm.add_custom_button(__("Run Exit Steps"), () => run("settle"));
			}
		}
	},
});
