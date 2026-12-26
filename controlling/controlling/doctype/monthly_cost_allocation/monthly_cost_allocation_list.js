frappe.listview_settings["Monthly Cost Allocation"] = {
	has_indicator_for_draft: 1,
	has_indicator_for_cancelled: 1,
	get_indicator(doc) {
		const color = {
			Draft: "red", Ready: "orange", Prepared: "orange", Approved: "blue", Previewed: "blue",
			Applied: "green", Reversed: "grey", Cancelled: "grey",
		}[doc.status];
		return [__(doc.status), color, `status,=,${doc.status}`];
	},
};
