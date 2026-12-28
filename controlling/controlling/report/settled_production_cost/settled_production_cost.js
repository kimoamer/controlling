// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

(() => {
	const choices = (values) => values.map((value) => ({ value, label: value.split(", ").map((part) => __(part)).join(__(", ")) }));
	const goods = "eval:doc.view == 'Goods'";

	frappe.query_reports["Settled Production Cost"] = {
		filters: [
			{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
				default: frappe.defaults.get_user_default("Company") },
			{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
				default: frappe.datetime.month_start(frappe.datetime.add_months(frappe.datetime.get_today(), -1)) },
			{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
				default: frappe.datetime.month_end(frappe.datetime.add_months(frappe.datetime.get_today(), -1)) },
			{ fieldname: "view", label: __("View"), fieldtype: "Select", reqd: 1, default: "Goods",
				options: choices(["Goods", "Bridge to the Ledger"]) },
			{ fieldname: "group_by", label: __("Group By"), fieldtype: "Select", default: "Item, Warehouse", depends_on: goods,
				options: choices(["Item, Warehouse", "Item, Customer", "Item", "Warehouse", "Customer", "Settlement",
					"Item, Warehouse, Customer, Voucher"]) },
			{ fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item", depends_on: goods },
			{ fieldname: "warehouse", label: __("Warehouse"), fieldtype: "Link", options: "Warehouse", depends_on: goods,
				get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company") } }) },
			{ fieldname: "customer", label: __("Customer"), fieldtype: "Link", options: "Customer", depends_on: goods },
		],
		formatter(value, row, column, data, default_formatter) {
			const html = default_formatter(value, row, column, data);
			if (data?.is_wrong) return `<span class="text-danger"${column.fieldname === "why" ? ` title="${frappe.utils.escape_html(value ?? "")}"` : ""}>${html}</span>`;
			return data?.is_total ? `<b>${html}</b>` : html;
		},
	};
})();
