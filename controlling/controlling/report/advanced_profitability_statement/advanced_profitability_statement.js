// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

(() => {
	const name = "Advanced Profitability Statement";
	const choices = (values) => values.map((value) => ({ value, label: __(value) }));
	const dimensions = [{ value: "", label: "" }, ...choices(["Cost Center", "Cost Center Group", "Product Line",
		"Item", "Item Group", "Brand", "Customer", "Customer Group", "Territory", "Sales Channel"])];
	const has = (doctype) => frappe.model.can_read(doctype);
	const check = (fieldname, label, value, more = {}) =>
		({ fieldname, label: __(label), fieldtype: "Check", default: value, ...more });
	const company = () => frappe.query_report.get_filter_value("company");

	frappe.query_reports[name] = {
		filters: [
			{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company", reqd: 1,
				default: frappe.defaults.get_user_default("Company"),
				on_change(report) {
					const opening = report._no_refresh; // a link fills the filters one by one: no run before the last
					report.set_filter_value({ release: "", center: "" });
					report._no_refresh = opening;
				} },
			{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1,
				default: frappe.datetime.month_start() },
			{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
				default: frappe.datetime.month_end() },
			{ fieldname: "view", label: __("Reporting View"), fieldtype: "Select", reqd: 1, default: "After Allocation",
				options: choices(["Original Cost Centers", "After Allocation", "Detailed Cost Breakdown"]) },
			{ fieldname: "columns_by", label: __("Columns By"), fieldtype: "Select", options: dimensions,
				default: "Cost Center" },
			{ fieldname: "then_by", label: __("Then By"), fieldtype: "Select", options: dimensions,
				depends_on: "eval:doc.columns_by" },
			{ fieldname: "periodicity", label: __("Periodicity"), fieldtype: "Select", default: "Whole Period",
				options: choices(["Whole Period", "Monthly", "Quarterly"]) },
			...(has("Plan Release") ? [{ fieldname: "release", label: __("Plan Release"), fieldtype: "Link",
				options: "Plan Release", get_query: () => ({ filters: { company: company(), docstatus: ["!=", 0] } }) }] : []),
			{ fieldname: "lines", label: __("Lines"), fieldtype: "Select", default: "Profitability Lines",
				options: choices(["Profitability Lines", "Financial Statement Template"]) },
			...(has("Financial Statement Template") ? [{ fieldname: "template", label: __("Statement Template"),
				fieldtype: "Link", options: "Financial Statement Template",
				depends_on: "eval:doc.lines == 'Financial Statement Template'",
				get_query: () => ({ filters: { statement_type: "Profit and Loss" } }) }] : []),
			// the lines of the template a plan was published with, or those the company has today
			{ fieldname: "classification", label: __("Classification"), fieldtype: "Select", default: "As Published",
				options: choices(["As Published", "Current"]),
				depends_on: "eval:doc.lines == 'Financial Statement Template' && doc.show_plan" },
			{ fieldname: "customer", label: __("Customer"), fieldtype: "Link", options: "Customer" },
			{ fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item" },
			{ fieldname: "center", label: __("Cost Center"), fieldtype: "Link", options: "Cost Center",
				get_query: () => ({ filters: { company: company(), is_group: 0 } }) },
			{ fieldname: "sales_channel", label: __("Sales Channel"), fieldtype: "Link", options: "Sales Channel" },
			{ fieldname: "finance_book", label: __("Finance Book"), fieldtype: "Link", options: "Finance Book" },
			check("include_default_book_entries", "Include Default FB Entries", 1),
			check("show_plan", "Plan", 1),
			check("show_actual", "Actual", 1),
			check("show_variance", "Variance", 1),
			check("show_variance_percent", "Variance %", 1),
			check("show_last_year", "Last Year", 0),
			check("show_stock", "Stock of the Items", 0, { depends_on: "eval:doc.lines != 'Financial Statement Template'" }),
			check("show_details", "Entries Behind the Figures", 0, {
				on_change() {
					if (!frappe.query_report.get_filter_value("show_details")) {
						frappe.query_report.set_filter_value({ line: "", member: "" });
					}
					frappe.query_report.refresh();
				},
			}),
			// set by a click on an amount
			{ fieldname: "line", label: __("Statement Line"), fieldtype: "Data", hidden: 1 },
			{ fieldname: "member", label: __("Member"), fieldtype: "Data", hidden: 1 },
		],
		formatter(value, row, column, data, default_formatter) {
			if (!data) return default_formatter(value, row, column, data);
			if (data.document_type) {
				return column.fieldname === "source_name" && value && has(data.document_type)
					? frappe.utils.get_form_link(data.document_type, value, true, frappe.utils.escape_html(value))
					: default_formatter(value, row, column, data);
			}
			const measure = column.member && column.fieldname.replace(/^m\d+_/, "");
			let html;
			if (!measure) {
				html = default_formatter(value, row, column, data);
				if (column.fieldname === "label" && data.depth && !data.indent) {
					html = `<span style="padding-inline-start: ${data.depth * 14}px">${html}</span>`;
				}
			} else if (data.kind === "heading") {
				return "";
			} else if (value === null || value === undefined) {
				// a ratio has no difference, and is empty with nothing to divide by: neither is a missing plan
				const empty = data.kind === "ratio"
					? !(measure === "plan" && data[column.fieldname.replace(/_plan$/, "_unplanned")])
					: measure === "percent";
				return empty ? "" : `<div class="text-muted" style="text-align: right">${__("N/A")}</div>`;
			} else if (!value) {
				return `<div class="text-muted" style="text-align: right">–</div>`;
			} else if (data.kind === "ratio" || measure === "percent") {
				html = `<div style="text-align: right">${format_number(value, null, data.kind === "ratio" ? 2 : 1)}%</div>`;
			} else if (["quantity", "stock_quantity"].includes(data.kind)) {
				html = `<div style="text-align: right">${format_number(value)}</div>`;
			} else {
				html = default_formatter(value, row, column, data);
				if (["plan", "actual", "last_year"].includes(measure) && !data.bridge && !data.stock) {
					html = `<a class="cost-entries" data-line="${frappe.utils.escape_html(data.line)}"
						data-member="${frappe.utils.escape_html(JSON.stringify(column.member))}">${html}</a>`;
				}
			}
			// better or worse for the profit is what the server says; the sign of the amount shown does not say it
			const better = data[column.fieldname.replace(/_(variance|percent)$/, "_favourable")];
			if (["variance", "percent"].includes(measure) && Math.abs(value) > 0.004 && [0, 1].includes(better)) {
				html = `<span class="${better ? "text-success" : "text-danger"}">${html}</span>`;
			}
			return data.bold ? `<b>${html}</b>` : html;
		},
		onload(report) {
			report.page.wrapper.on("click", "a.cost-entries", (event) => {
				const { line, member } = event.currentTarget.dataset;
				report.set_filter_value({ show_details: 1, line, member });
			});
		},
	};
})();
