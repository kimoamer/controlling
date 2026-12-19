// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

(() => {
	const choices = (values) => values.map((value) => ({ value, label: __(value) }));
	const orders = "eval:doc.view != 'Department Capacity'";

	frappe.query_reports["Production Cost"] = {
		filters: [
			{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
				default: frappe.defaults.get_user_default("Company") },
			{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
				default: frappe.defaults.get_user_default("year_start_date") || frappe.datetime.year_start() },
			{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
				default: frappe.datetime.get_today() },
			{ fieldname: "view", label: __("View"), fieldtype: "Select", reqd: 1, default: "Orders",
				options: choices(["Orders", "Operations", "Differences", "Department Capacity"]) },
			{ fieldname: "orders", label: __("Orders"), fieldtype: "Select", default: "Produced in the Period",
				options: choices(["Produced in the Period", "Open at Period End"]), depends_on: orders },
			{ fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item", depends_on: orders },
			{ fieldname: "work_order", label: __("Work Order"), fieldtype: "Data", depends_on: orders },
		],
		formatter(value, row, column, data, default_formatter) {
			const html = default_formatter(value, row, column, data);
			return data?.is_total ? `<b>${html}</b>` : html;
		},
	};
})();
