frappe.listview_settings["Allocation Run"] = {
	has_indicator_for_draft: true,
	has_indicator_for_cancelled: true,
	get_indicator(doc) {
		const color = { Preview: "blue", Blocked: "orange", "In Effect": "green", Reversed: "gray" }[doc.status];
		return [__(doc.status), color, `status,=,${doc.status}`];
	},
};
