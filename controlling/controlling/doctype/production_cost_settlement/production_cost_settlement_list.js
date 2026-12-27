frappe.listview_settings["Production Cost Settlement"] = {
	has_indicator_for_draft: 1,
	has_indicator_for_cancelled: 1,
	get_indicator(doc) {
		const color = {
			Draft: "red", Blocked: "red", "Preview Only": "orange", Ready: "orange", "Under Review": "blue",
			Approved: "blue", Posting: "blue", "Waiting for Repost": "orange", "Not Posted": "red", "Partly Failed": "red",
			Completed: "green", "Needs Review": "orange", Reversing: "orange", "Reversal Failed": "red",
			Reversed: "grey", Cancelled: "grey",
		}[doc.status];
		return [__(doc.status, null, "Production Cost Settlement"), color, `status,=,${doc.status}`];
	},
};
