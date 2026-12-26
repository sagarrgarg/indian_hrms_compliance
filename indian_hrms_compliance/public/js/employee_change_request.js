// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

// An employee's record is changed only by a request that someone else approves
// (hr/employee_lock.py refuses every other save). The form opens read-only. "Request Change"
// unlocks it, "Send for Approval" sends what is different and the stored record stays as it
// is until the request is approved. HR's review of the documents table is saved as before, and
// so are the papers HR puts in the fields of the Documents tab (hr/employee_papers.py).

const CHANGE_REQUEST =
	"indian_hrms_compliance.hr.doctype.employee_profile_change_request.employee_profile_change_request.";

frappe.ui.form.on("Employee", {
	refresh(frm) {
		if (frm.is_new()) {
			release(frm); // the form may still be locked from the employee shown before
			return;
		}
		if (frm.ihc_changing === frm.doc.name) {
			unlock(frm);
		} else {
			lock(frm);
		}
		show_open_requests(frm);
		show_papers_due(frm);
	},

	before_save(frm) {
		// Ctrl+S while changing: there is nothing to save, only a request to send
		if (frm.is_new() || frm.ihc_changing !== frm.doc.name) return;
		frappe.validated = false;
		send_for_approval(frm);
	},
});

const papers_of = (frm) => (frm.doc.__onload && frm.doc.__onload.papers) || { fields: [], due: [] };

function each_field(frm, change) {
	const papers = papers_of(frm).fields;
	frm.fields.forEach((field) => {
		const name = field.df && field.df.fieldname;
		if (name && name !== "documents" && !papers.includes(name)) change(field.df);
	});
}

// A paper is put on the record by HR as it is, never asked for with other changes. A copy that is
// there is replaced with a new upload: the server refuses to take one off.
function papers_editable(frm, on) {
	papers_of(frm).fields.forEach((name) => {
		const field = frm.get_field(name);
		if (field) field.df.read_only = on ? 0 : 1;
	});
}

function show_papers_due(frm) {
	const field = frm.get_field("papers_due");
	if (!field) return;
	const { due, may_file } = papers_of(frm);
	if (!may_file || frm.doc.is_virtual_employee) return field.$wrapper.empty();
	const label = (name) => frappe.utils.escape_html(__(frappe.meta.get_label("Employee", name)));
	const forms = {
		signed_pf_form_11: "PF Form 11",
		signed_pf_form_2: "PF Form 2",
		signed_esic_form_1: "ESIC Form 1",
	};
	const lines = due.map((name) => {
		if (!forms[name]) return label(name);
		const url = `/printview?${new URLSearchParams({
			doctype: "Employee",
			name: frm.doc.name,
			format: forms[name],
			trigger_print: 1,
		})}`;
		return `${label(name)} · <a href="${url}" target="_blank">${__("Print to sign")}</a>`;
	});
	field.$wrapper.html(
		lines.length
			? `<div class="alert alert-warning" style="margin:0 0 8px">
				<b>${__("Still missing")}</b><ul class="mb-0">${lines.map((l) => `<li>${l}</li>`).join("")}</ul></div>`
			: ""
	);
}

function lock(frm) {
	frm.ihc_locked = true;
	each_field(frm, (df) => {
		if (df.ihc_was === undefined) df.ihc_was = df.read_only || 0;
		df.read_only = 1;
	});
	papers_editable(frm, papers_of(frm).may_file);
	frm.refresh_fields();
	photo_editable(frm, false);
	// only the documents can be edited, so Save shows once something in them is
	frm.disable_save(true);
	$(frm.wrapper)
		.off("dirty.ihc_lock")
		.on("dirty.ihc_lock", () => {
			if (frm.ihc_locked && frm.save_disabled && !frm.is_new()) frm.enable_save();
		});
	if (frm.perm[0] && frm.perm[0].write) {
		frm.add_custom_button(__("Request Change"), () => {
			frm.ihc_changing = frm.doc.name;
			frm.refresh();
		}).addClass("btn-primary-light");
	}
}

function release(frm) {
	if (!frm.ihc_locked) return;
	frm.ihc_locked = false;
	each_field(frm, (df) => {
		if (df.ihc_was === undefined) return;
		df.read_only = df.ihc_was;
		delete df.ihc_was;
	});
	frm.refresh_fields();
	photo_editable(frm, true);
}

function unlock(frm) {
	papers_editable(frm, false);
	release(frm);
	frm.trigger("setup_address_copy");
	frm.disable_save(true);
	frm.page.set_primary_action(__("Send for Approval"), () => send_for_approval(frm));
	frm.add_custom_button(__("Stop Changing"), () => stop_changing(frm));
	frm.dashboard.add_comment(
		__("Make the changes, then Send for Approval. The record stays as it is until they are approved."),
		"blue",
		true
	);
}

function photo_editable(frm, on) {
	if (frm.sidebar && frm.sidebar.image_wrapper) {
		frm.sidebar.image_wrapper.css("pointer-events", on ? "" : "none");
	}
}

function stop_changing(frm) {
	frm.ihc_changing = null;
	return frm.reload_doc();
}

function show_open_requests(frm) {
	const name = frm.doc.name;
	frappe.call({ method: CHANGE_REQUEST + "get_open_changes", args: { employee: name } }).then((r) => {
		if (frm.doc.name !== name || !(r.message || []).length) return;
		const lines = r.message.map((request) => {
			const link = `<a href="${frappe.utils.get_form_link(
				"Employee Profile Change Request",
				request.name
			)}">${frappe.utils.escape_html(request.name)}</a>`;
			return __("{0}: {1} waits for {2}.", [
				link,
				frappe.utils.escape_html(request.fields.join(", ")),
				frappe.utils.escape_html(request.waits_for),
			]);
		});
		frm.dashboard.add_comment(lines.join("<br>"), "orange", true);
	});
}

function send_for_approval(frm) {
	frappe.ui.form.close_grid_form();
	return frappe
		.call({ method: CHANGE_REQUEST + "preview_change", args: { doc: frm.doc }, freeze: true })
		.then((r) => {
			const parts = r.message || [];
			if (!parts.length) {
				frappe.msgprint(__("Nothing is different from what is on the record."));
				return;
			}
			ask(frm, parts);
		});
}

function changes_table(changes) {
	const cell = (v, fieldname) =>
		`<td style="white-space:pre-line;word-break:break-word">${
			indian_hrms_compliance.covered_text(v, fieldname) || `<span class="text-muted">${__("empty")}</span>`
		}</td>`;
	return `<table class="table table-bordered" style="font-size:12px;table-layout:fixed">
		<thead><tr><th style="width:26%">${__("Field")}</th><th>${__("Now")}</th><th>${__("Change to")}</th></tr></thead>
		<tbody>${changes
			.map(
				(c) =>
					`<tr><td>${frappe.utils.escape_html(c.label)}</td>${cell(c.current, c.fieldname)}${cell(
						c.new,
						c.fieldname
					)}</tr>`
			)
			.join("")}</tbody></table>`;
}

function ask(frm, parts) {
	const letter = parts.find((p) => p.needs_letter);
	const fields = [
		{
			fieldtype: "HTML",
			options: parts
				.map(
					(p) => `<div style="margin-bottom:12px">
					<div style="margin-bottom:6px"><b>${frappe.utils.escape_html(p.group)}</b> · ${__(
						"approved by: {0}",
						[frappe.utils.escape_html(p.waits_for)]
					)}</div>
					${changes_table(p.changes)}
					${
						p.nobody
							? `<div class="text-danger small">${__(
									"Nobody else holds the role {0} for this company, so nobody can approve this yet.",
									[frappe.utils.escape_html(p.nobody)]
							  )}</div>`
							: ""
					}</div>`
				)
				.join(""),
		},
		{
			fieldname: "reason",
			fieldtype: "Small Text",
			label: __("Reason"),
			reqd: parts.some((p) => p.needs_reason) ? 1 : 0,
			description: __("The approver and the employee read this."),
		},
	];
	if (parts.some((p) => p.needs_proof)) {
		fields.push({
			fieldname: "proof",
			fieldtype: "Attach",
			label: __("Cancelled Cheque or Passbook"),
			reqd: 1,
			description: __("Of the new bank account."),
		});
	}
	if (letter) {
		fields.push({
			fieldname: "signed_letter",
			fieldtype: "Attach",
			label: __("Letter Signed by the Employee"),
			reqd: 1,
			description: __("The employee cannot approve this in the app: {0}.", [
				frappe.utils.escape_html(letter.needs_letter),
			]),
		});
	}
	const dialog = new frappe.ui.Dialog({
		title: __("Ask for these changes"),
		size: "large",
		fields,
		primary_action_label: __("Send for Approval"),
		primary_action(values) {
			frappe
				.call({
					method: CHANGE_REQUEST + "request_change",
					args: { doc: frm.doc, ...values },
					freeze: true,
				})
				.then((r) => {
					if (!r.message) return;
					dialog.hide();
					frappe.show_alert({
						message: r.message
							.map((q) => __("{0} waits for {1}.", [q.name, q.waits_for]))
							.join("<br>"),
						indicator: "green",
					});
					stop_changing(frm);
				});
		},
	});
	dialog.show();
}
