frappe.listview_settings["Monthly Score"] = {
	add_fields: ["score"],
	get_indicator(doc) {
		const colour = doc.score >= 90 ? "green" : doc.score >= 70 ? "orange" : "red";
		return [`${doc.score}%`, colour, `score,=,${doc.score}`];
	},
};
