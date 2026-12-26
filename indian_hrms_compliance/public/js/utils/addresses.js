// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

// A contact address of an HR document (applicant, employee, trainer) is covered. A click shows it
// on a form, and it is there to read while its field is being typed in. Lists and reports only say
// that there is one. Files, history and messages: hr/addresses.py.

import { is_ours } from "./people";

const COVERED = "••••••••";

const is_covered = (df, doctype) =>
	df?.fieldtype === "Data" && df.options === "Email" && is_ours(df.parent || doctype);

const covered = (escaped) =>
	`<a role="button" tabindex="0" class="ihc-address" title="${__("Click to show")}"
		data-address="${escaped}">${COVERED}</a>`;

// What a change request says of a field: each address in it is covered, but not the User ID.
indian_hrms_compliance.covered_text = (text, fieldname) => {
	const escaped = frappe.utils.escape_html(text || "");
	return fieldname === "user_id" ? escaped : escaped.replace(/[\w.+%-]+@[\w-]+(\.[\w-]+)+/g, covered);
};

const { Data, SmallText } = frappe.form.formatters;
frappe.form.formatters.Data = function (value, df, options, doc) {
	if (!value || !is_covered(df, doc?.doctype)) return Data.call(this, value, df, options, doc);
	if (options?.for_print || options?.only_value || value === COVERED) return COVERED;
	return covered(frappe.utils.escape_html(value));
};
frappe.form.formatters.SmallText = function (value, df, options, doc) {
	if (df?.parent === "Employee Profile Change Item" && String(value || "").includes("@")) {
		return indian_hrms_compliance.covered_text(value, doc?.fieldname);
	}
	return SmallText.call(this, value, df, options, doc);
};

$(document).on("click keydown", ".ihc-address", function (event) {
	if (event.type === "keydown" && event.key !== "Enter") return;
	event.preventDefault();
	event.stopPropagation();
	$(this).text($(this).text() === COVERED ? this.dataset.address : COVERED);
});

const Control = frappe.ui.form.ControlData.prototype;
const { make_input } = Control;
Control.make_input = function () {
	make_input.call(this);
	if (is_covered(this.df, this.doctype)) this.$input?.addClass("ihc-address-input");
};

// the list puts the bare value in the tooltip as well
const List = frappe.views.ListView?.prototype;
if (List) {
	const { get_column_html } = List;
	List.get_column_html = function (col, doc, ...rest) {
		if (is_covered(col.df, this.doctype) && doc[col.df.fieldname]) {
			doc = { ...doc, [col.df.fieldname]: COVERED };
		}
		return get_column_html.call(this, col, doc, ...rest);
	};
}

// a mail that is written from an HR document
const { CommunicationComposer } = frappe.views;
if (CommunicationComposer) {
	const { make } = CommunicationComposer.prototype;
	CommunicationComposer.prototype.make = function () {
		make.call(this);
		if (is_ours(this.frm?.doctype)) this.dialog.$wrapper.addClass("ihc-mail");
	};
}
