// the approved rows that wait for their employee, as the server says (hr/work.py: not_accepted)
let not_accepted = new Set();

frappe.listview_settings["KRA Assignment"] = {
	add_fields: ["approval_status", "accepted_on", "from_date"],
	get_indicator(doc) {
		if (cint(doc.docstatus) === 1) {
			if (doc.accepted_on) return [__("Accepted"), "green", "accepted_on,is,set|docstatus,=,1"];
			return not_accepted.has(doc.name)
				? [__("Not Accepted Yet"), "yellow", "accepted_on,is,not set|needs_acceptance,=,1|docstatus,=,1"]
				: [__("Assigned"), "green", "accepted_on,is,not set|docstatus,=,1"];
		}
		return indian_hrms_compliance.salary_approval.indicator(doc);
	},
	onload: (listview) => indian_hrms_compliance.salary_approval.list(listview),
	refresh(listview) {
		const names = (listview.data || [])
			.filter((doc) => cint(doc.docstatus) === 1 && !doc.accepted_on)
			.map((doc) => doc.name);
		if (!names.length) return;
		frappe.xcall("indian_hrms_compliance.hr.work.names_not_accepted", { names }).then((waiting) => {
			const same = names.every((name) => not_accepted.has(name) === waiting.includes(name));
			not_accepted = new Set(waiting);
			if (!same) listview.render_list();
		});
	},
};
