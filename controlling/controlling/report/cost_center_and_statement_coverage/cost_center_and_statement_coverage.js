// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

const cc_coverage_options = (doctype) => (txt) =>
	frappe.db.get_link_options(doctype, txt, { company: frappe.query_report.get_filter_value("company") });

frappe.query_reports["Cost Center and Statement Coverage"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
			default: frappe.defaults.get_user_default("Company"),
			on_change(report) {
				const opening = report._no_refresh; // a link fills the filters one by one: no run before the last
				report.set_filter_value({ cost_center: [], account: "" });
				report._no_refresh = opening;
			} },
		{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
			default: frappe.defaults.get_user_default("year_start_date") || frappe.datetime.year_start() },
		{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
			default: frappe.datetime.get_today() },
		{ fieldname: "view", label: __("View"), fieldtype: "Select", reqd: 1, default: "Summary",
			options: [{ value: "Summary", label: __("Summary") }, { value: "Accounts", label: __("Accounts") },
				{ value: "Lines", label: __("Lines") }] },
		{ fieldname: "statement", label: __("Statement"), fieldtype: "Select", default: "Profit and Loss",
			options: [{ value: "", label: "" }, { value: "Profit and Loss", label: __("Profit and Loss") },
				{ value: "Balance Sheet", label: __("Balance Sheet") }] },
		{ fieldname: "account", label: __("Account"), fieldtype: "Link", options: "Account",
			get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company") } }) },
		{ fieldname: "cost_center", label: __("Cost Center"), fieldtype: "MultiSelectList",
			get_data: cc_coverage_options("Cost Center") },
		{ fieldname: "voucher_type", label: __("Voucher Type"), fieldtype: "Link", options: "DocType" },
		{ fieldname: "voucher_no", label: __("Voucher No"), fieldtype: "Data" },
		{ fieldname: "project", label: __("Project"), fieldtype: "Link", options: "Project",
			get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company") } }) },
		{ fieldname: "transaction_currency", label: __("Document Currency"), fieldtype: "Link", options: "Currency" },
		{ fieldname: "reason", label: __("Reason"), fieldtype: "Select",
			options: ["", "CC_MISSING", "CC_INVALID", "CC_DEFAULT", "MAP_MISSING", "MAP_CONFLICT", "REF_MISSING",
				"REF_AMOUNT", "SPLIT_UNCERTAIN", "FX_MISMATCH", "CC_DISABLED", "GL_SPLIT_CONFIRMED", "RUN_CONSUMED"] },
		{ fieldname: "proof", label: __("Proof"), fieldtype: "Select", depends_on: "eval:doc.view != 'Summary'",
			options: [{ value: "", label: "" }, ...["Single Row", "Several Rows", "Standard Allocation",
				"Amount Differs", "Uncertain Allocation", "Not Found"].map((value) => ({ value, label: __(value) }))] },
		{ fieldname: "only_exceptions", label: __("Only Exceptions"), fieldtype: "Check", default: 1,
			depends_on: "eval:doc.view != 'Summary'" },
		{ fieldname: "finance_book", label: __("Finance Book"), fieldtype: "Link", options: "Finance Book" },
		{ fieldname: "include_default_book_entries", label: __("Include Default FB Entries"), fieldtype: "Check", default: 1 },
		{ fieldname: "include_closing", label: __("Include Period Closing Vouchers"), fieldtype: "Check", default: 0 },
	],
	formatter(value, row, column, data, default_formatter) {
		const out = default_formatter(value, row, column, data);
		return data?.bold ? `<b>${out}</b>` : out;
	},
};
