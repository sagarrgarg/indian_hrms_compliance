frappe.ui.form.on("ERP Sync Message", {
	refresh(frm) {
		frm.disable_save();
		const call = (method) => frm.call(method).then(() => frm.reload_doc());
		if (frm.doc.message) frm.set_intro(frappe.utils.escape_html(frm.doc.message), frm.doc.status === "Done" ? "blue" : "orange");
		if (frm.doc.direction === "Out" && ["Refused", "Failed"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Retry"), () => call("retry")).addClass("btn-primary");
		}
		if (frm.doc.status === "On Hold" && frm.doc.may_be_released) {
			frm.add_custom_button(__("Send Anyway"), () => frappe.confirm(frappe.utils.escape_html(frm.doc.message), () => call("send_anyway")));
		}
	},
});
