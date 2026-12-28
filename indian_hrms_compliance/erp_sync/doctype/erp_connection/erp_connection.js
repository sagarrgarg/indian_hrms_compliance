frappe.ui.form.on("ERP Connection", {
	refresh(frm) {
		if (frm.is_new()) return;
		const call = (method, args) => frm.call(method, args).then(() => frm.reload_doc());
		if (frm.doc.status === "Not Connected") {
			frm.set_intro(__("Now open HRMS Client Settings on the ERP, enter the address of this HRMS and press Connect."));
		}
		if (frm.doc.status === "Waiting for Approval") {
			frm.set_intro(__("The ERP asks to be connected. Read the site code on its page and enter it here."), "orange");
			frm.add_custom_button(__("Approve"), () =>
				frappe.prompt(
					{ fieldname: "code", fieldtype: "Data", reqd: 1, label: __("Site code shown on the ERP") },
					({ code }) => call("approve", { code }),
					__("Approve This ERP"),
					__("Approve")
				)
			).addClass("btn-primary");
		}
		if (frm.doc.status === "Connected") {
			frm.add_custom_button(__("Block"), () =>
				frappe.confirm(__("Refuse every call of this ERP from now on?"), () => call("block"))
			);
		}
		if (["Connected", "Blocked"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Reset"), () =>
				frappe.confirm(__("Forget the key of this ERP? It has to connect and be approved again."), () => call("reset"))
			);
		}
	},
});
