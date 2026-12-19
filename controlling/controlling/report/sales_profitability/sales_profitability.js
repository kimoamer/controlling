// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

(() => {
	const choices = (values) => values.map((value) => ({ value, label: __(value) }));
	const groups = ["Item", "Item Group", "Customer", "Customer Group", "Territory", "Cost Center", "Month",
		"Sales Document"];
	const summary = "eval:doc.view != 'Details'";

	frappe.query_reports["Sales Profitability"] = {
		filters: [
			{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
				default: frappe.defaults.get_user_default("Company") },
			{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
				default: frappe.defaults.get_user_default("year_start_date") || frappe.datetime.year_start() },
			{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
				default: frappe.datetime.get_today() },
			{ fieldname: "basis", label: __("Period Of"), fieldtype: "Select", reqd: 1, default: "Posting Period",
				options: choices(["Posting Period", "Sales of the Period"]) },
			{ fieldname: "as_of", label: __("Costs Posted Until"), fieldtype: "Date",
				default: frappe.datetime.get_today(), depends_on: "eval:doc.basis == 'Sales of the Period'" },
			{ fieldname: "view", label: __("View"), fieldtype: "Select", reqd: 1, default: "Summary",
				options: choices(["Summary", "Details"]) },
			{ fieldname: "group_by", label: __("Group By"), fieldtype: "Select", default: "Item",
				options: choices(groups), depends_on: summary },
			{ fieldname: "then_by", label: __("Then By"), fieldtype: "Select", depends_on: summary,
				options: [{ value: "", label: "" }, ...choices(groups)] },
			{ fieldname: "customer", label: __("Customer"), fieldtype: "Link", options: "Customer" },
			{ fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item" },
			{ fieldname: "cost_center", label: __("Cost Center"), fieldtype: "Link", options: "Cost Center",
				get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company"), is_group: 0 } }) },
		],
		formatter(value, row, column, data, default_formatter) {
			const html = default_formatter(value, row, column, data);
			return data?.is_total ? `<b>${html}</b>` : html;
		},
	};
})();
