// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.query_reports["Cost After Allocation"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
			default: frappe.defaults.get_user_default("Company") },
		{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
			default: frappe.defaults.get_user_default("year_start_date") || frappe.datetime.year_start() },
		{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
			default: frappe.datetime.get_today() },
		{ fieldname: "view", label: __("View"), fieldtype: "Select", reqd: 1, default: "Cost Centers",
			options: ["Cost Centers", "Cost Centers and Accounts", "Beneficiaries"]
				.map((value) => ({ value, label: __(value) })) },
		{ fieldname: "statement", label: __("Statement"), fieldtype: "Select", default: "Profit and Loss",
			options: [{ value: "", label: "" }, { value: "Profit and Loss", label: __("Profit and Loss") },
				{ value: "Balance Sheet", label: __("Balance Sheet") }] },
		{ fieldname: "finance_book", label: __("Finance Book"), fieldtype: "Link", options: "Finance Book" },
		{ fieldname: "include_default_book_entries", label: __("Include Default FB Entries"), fieldtype: "Check", default: 1 },
	],
};
