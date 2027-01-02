app_name = "controlling"
app_title = "Controlling"
app_publisher = "kimoamer"
app_description = "Cost center coverage, allocation and management accounting on top of the ERPNext ledger"
app_email = "farisamer2040@gmail.com"
app_license = "mit"

# with its owner: for a name alone Frappe asks api.github.com whose it is, and an install without that address stops
required_apps = ["frappe/erpnext"]

after_install = "controlling.install.sync_custom_fields"
after_migrate = "controlling.install.sync_custom_fields"
before_uninstall = "controlling.install.remove_custom_fields"

# Documents that name a customer or an item where a User Permission is not looked for
_NAMING = (
	"Allocation Cycle",
	"Allocation Run",
	"Key Figure Reading",
	"Loading Evidence",
	"Monthly Cost Allocation",
	"Management Accounting Line Item",
	"Sales Cost Link",
	"Production Cost Settlement",
	"Production Settlement Policy",
	"Production Settlement Line",
)
# and tables, whose rows can be asked for without their document
_TABLES = (
	"Allocation Segment",
	"Allocation Segment Target",
	"Allocation Run Segment",
	"Allocation Run Share",
	"Allocation Run Customer Share",
	"Key Figure Reading Value",
	"Loading Evidence Row",
	"Controlling Component Source",
	"Monthly Allocation Source",
	"Monthly Allocation Detail",
	"Monthly Allocation Retention",
	"Monthly Allocation Document",
	"Monthly Allocation Check",
	"Controlling Classification Rule",
	"Production Settlement Policy Source",
	"Production Settlement Source",
	"Production Settlement Basis",
	"Production Settlement Receipt",
	"Production Settlement Balance",
	"Production Settlement Document",
	"Production Settlement Claim",
)
permission_query_conditions = dict.fromkeys(_NAMING + _TABLES, "controlling.permissions.query_conditions")
has_permission = {
	**dict.fromkeys(_NAMING, "controlling.permissions.has_permission"),
	"Prepared Report": "controlling.permissions.prepared_report_permission",
}
override_whitelisted_methods = {
	"frappe.desk.query_report.run": "controlling.query_report.run",
	"frappe.desk.query_report.export_query": "controlling.query_report.export_query",
}

# Keep existing site overrides in charge. Frappe resolves this once per site.
override_doctype_class = {"Stock Entry": "controlling.stock_entry_controller.StockEntry"}


doc_events = {
	"Stock Entry": {
		"before_validate": "controlling.production_cost.prepare",
		"validate": "controlling.loading_sources.validate_stock",
		"before_submit": "controlling.production_cost.verify",
		"before_cancel": "controlling.production_cost.protect_consumption",
	},
	"Account": {
		"before_validate": "controlling.classification.before_account",
		"validate": "controlling.classification.check_account",
		"after_rename": "controlling.classification.renamed",
	},
	"Company": {
		"validate": [
			"controlling.classification.check_company",
			"controlling.production_cost.validate_company",
		],
	},
	"Cost Center": {"after_rename": "controlling.classification.renamed"},
	"Customer Group": {"after_rename": "controlling.management_lines.group_renamed"},
	"Cost Center Allocation": {"before_submit": "controlling.monthly.before_split_rule"},
	"Sales Order": {
		"validate": "controlling.selling_centers.validate",
		"before_submit": "controlling.channels.require",
	},
	"POS Invoice": {"validate": "controlling.selling_centers.validate"},
	"Customer Revenue Budget": {"validate": "controlling.selling_centers.validate"},
	"User Permission": dict.fromkeys(
		("after_insert", "on_update", "on_trash"), "controlling.permissions.limits_changed"
	),
	# what a settlement of production cost rests on, and the documents it posted
	"GL Entry": {"on_submit": "controlling.settlement_posting.ledger_changed"},
	"Stock Ledger Entry": {"on_submit": "controlling.settlement_posting.ledger_changed"},
	**{
		doctype: {
			"before_cancel": "controlling.settlement_posting.before_cancel_document",
			"on_cancel": "controlling.settlement_posting.on_cancel_document",
		}
		for doctype in ("Stock Reconciliation", "Journal Entry")
	},
	**{
		doctype: {
			**(
				{"before_validate": "controlling.selling_centers.restore_delivery_centers"}
				if doctype == "Delivery Note"
				else {}
			),
			"validate": ["controlling.channels.fill_returns", "controlling.selling_centers.validate"],
			"before_submit": "controlling.channels.require",
			"on_update": "controlling.batch_issues.prepare",
			"on_submit": "controlling.batch_issues.check_posting",
		}
		for doctype in ("Delivery Note", "Sales Invoice")
	},
}

# goes on only where a settlement waits for ERPNext's own work on the value of stock
scheduler_events = {"hourly": ["controlling.settlement_posting.follow_up"]}

# Where a ledger line's document rows are. Any app adds its own vouchers with the same hook.
# `doctype` is the child table, or the voucher itself when the account is on its header.
# `cost_center` is left out when the row has none; `debit` is the row's debit minus credit in company
# currency, left out when the row does not hold the posted amount (stock valuation).
controlling_voucher_sources = {
	"Sales Invoice": [
		{
			"doctype": "Sales Invoice Item",
			"account": "income_account",
			"cost_center": "cost_center",
			"debit": "-base_net_amount",
		},
		{"doctype": "Sales Invoice Item", "account": "expense_account", "cost_center": "cost_center"},
		{
			"doctype": "Sales Taxes and Charges",
			"account": "account_head",
			"cost_center": "cost_center",
			"debit": "-base_tax_amount_after_discount_amount",
		},
		{
			"doctype": "Sales Invoice",
			"account": "write_off_account",
			"cost_center": "write_off_cost_center",
			"debit": "base_write_off_amount",
		},
	],
	"Purchase Invoice": [
		{
			"doctype": "Purchase Invoice Item",
			"account": "expense_account",
			"cost_center": "cost_center",
			"debit": "base_net_amount",
		},
		{
			"doctype": "Purchase Taxes and Charges",
			"account": "account_head",
			"cost_center": "cost_center",
			"debit": "if(add_deduct_tax = 'Deduct', -1, 1) * base_tax_amount_after_discount_amount",
		},
		{
			"doctype": "Purchase Invoice",
			"account": "write_off_account",
			"cost_center": "write_off_cost_center",
			"debit": "-base_write_off_amount",
		},
	],
	"Journal Entry": [
		{
			"doctype": "Journal Entry Account",
			"account": "account",
			"cost_center": "cost_center",
			"debit": "debit - credit",
		}
	],
	"Payment Entry": [
		{
			"doctype": "Payment Entry Deduction",
			"account": "account",
			"cost_center": "cost_center",
			"debit": "amount",
		}
	],
	"Delivery Note": [
		{"doctype": "Delivery Note Item", "account": "expense_account", "cost_center": "cost_center"}
	],
	"Purchase Receipt": [
		{"doctype": "Purchase Receipt Item", "account": "expense_account", "cost_center": "cost_center"},
		{"doctype": "Purchase Taxes and Charges", "account": "account_head", "cost_center": "cost_center"},
	],
	"Stock Entry": [
		{"doctype": "Stock Entry Detail", "account": "expense_account", "cost_center": "cost_center"},
		{"doctype": "Landed Cost Taxes and Charges", "account": "expense_account"},
	],
	"Stock Reconciliation": [
		{"doctype": "Stock Reconciliation", "account": "expense_account", "cost_center": "cost_center"}
	],
	"Expense Claim": [
		{
			"doctype": "Expense Claim Detail",
			"account": "default_account",
			"cost_center": "cost_center",
			"debit": "sanctioned_amount",
		}
	],
}

# Offers the link on the documents that carry the cost
doctype_js = {
	"Stock Entry": "public/js/stock_loading.js",
	"Account": "public/js/account.js",
	"Purchase Invoice": "public/js/sales_cost_source.js",
	"Journal Entry": "public/js/sales_cost_source.js",
}
# An analysis must not keep a document from being deleted; a link to a missing one counts for nothing
# nor must an old version of the rules keep an account from being deleted
ignore_links_on_delete = ["Sales Cost Link", "Controlling Classification Version"]
