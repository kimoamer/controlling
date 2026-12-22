// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.query_reports["Allocation Runs Over Several Months"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
			default: frappe.defaults.get_user_default("Company") },
	],
};
