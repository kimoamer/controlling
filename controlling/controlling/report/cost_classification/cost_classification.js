// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.query_reports["Cost Classification"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
			default: frappe.defaults.get_user_default("Company") },
		{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
			default: frappe.datetime.month_start() },
		{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
			default: frappe.datetime.month_end() },
		{ fieldname: "rules", label: __("Rules"), fieldtype: "Select", reqd: 1, default: "In Force",
			options: ["In Force", "Being Prepared"].map((value) => ({ value, label: __(value) })) },
		{ fieldname: "only_differences", label: __("Only What Changes"), fieldtype: "Check", default: 0 },
		{ fieldname: "finance_book", label: __("Finance Book"), fieldtype: "Link", options: "Finance Book" },
		{ fieldname: "include_default_book_entries", label: __("Include Default Book Entries"), fieldtype: "Check",
			default: 1 },
	],
	formatter(value, row, column, data, default_formatter) {
		const html = default_formatter(value, row, column, data);
		return data?.different && column.fieldname === "status" ? `<b>${html}</b>` : html;
	},
};
