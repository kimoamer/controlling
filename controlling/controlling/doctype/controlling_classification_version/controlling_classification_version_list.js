frappe.listview_settings["Controlling Classification Version"] = {
	has_indicator_for_draft: true,
	has_indicator_for_cancelled: true,
	get_indicator(doc) {
		const color = { Preview: "blue", Blocked: "orange", "In Force": "green", Replaced: "gray",
			Cancelled: "gray" }[doc.status];
		return [__(doc.status), color, `status,=,${doc.status}`];
	},
};
