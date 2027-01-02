import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

# The settings of coverage and allocation. Names are prefixed: no clash with another app's fields.
CUSTOM_FIELDS = {
	"Account": [
		{
			"fieldname": "controlling_cost_center_policy",
			"label": "Cost Center Policy",
			"fieldtype": "Select",
			"options": "\nRequired\nOptional",
			"insert_after": "account_type",
			"description": "Blank: taken from the parent account. With no parent setting, Profit and Loss accounts require a cost center and Balance Sheet accounts do not.",
		},
		{
			"fieldname": "controlling_margin_component",
			"label": "Profitability Component",
			"fieldtype": "Select",
			"options": "\nSales\nCost of Goods Sold\nFreight\nCommission\nOther Cost to Serve\nOverhead and Other",
			"insert_after": "controlling_cost_center_policy",
			"depends_on": "eval:doc.report_type == 'Profit and Loss' || doc.is_group",
			"description": "Where the profitability report shows it. Administration is Overhead and Other. Blank: taken from the parent account, else from the account's type.",
		},
		{
			"fieldname": "controlling_cost_behavior",
			"label": "Cost Behavior",
			"fieldtype": "Select",
			"options": "\nFixed\nVariable",
			"insert_after": "controlling_margin_component",
			"depends_on": "eval:doc.root_type == 'Expense'",
			"description": "Whether the cost changes with the hours worked. Used to compare a department's cost with its Activity Price. Blank: taken from the parent account, else shown as not classified.",
		},
		{
			"fieldname": "controlling_loading_component",
			"label": "Loaded Through Operation Rates As",
			"fieldtype": "Select",
			"options": "\nLabour\nElectricity\nConsumable\nRent\nDepreciation\nOther Conversion",
			"insert_after": "controlling_cost_behavior",
			"depends_on": "eval:doc.root_type == 'Expense'",
			"description": "The workstation hour rate that charges this cost to goods, or its component when it is put on goods by hand: Depreciation and Other Conversion have no hour rate. An allocation to products leaves out what goods already carry of it. Blank: taken from the parent account.",
		},
		{
			"fieldname": "controlling_classification_section",
			"label": "Cost Classification by Cost Center",
			"fieldtype": "Section Break",
			"insert_after": "include_in_gross",
			"collapsible": 1,
			"depends_on": "eval:doc.report_type == 'Profit and Loss'",
		},
		{
			"fieldname": "controlling_classification_rules",
			"label": "Classification Rules",
			"fieldtype": "Table",
			"options": "Controlling Classification Rule",
			"insert_after": "controlling_classification_section",
			"no_copy": 1,
			"print_hide": 1,
			"description": "What this cost is on a cost center or a group of them, when that is not what the account says for all of them. A rule counts for nothing until a Controlling Classification Version is approved and the company's Cost Classification is Active.",
		},
	],
	**{
		doctype: [
			{
				"fieldname": "controlling_sales_channel",
				"label": "Sales Channel",
				"fieldtype": "Link",
				"options": "Sales Channel",
				"insert_after": "cost_center",
				"print_hide": 1,
				"description": "How this sale reached the market. A cost of one channel is divided among the sales that name it here.",
			}
		]
		for doctype in ("Sales Order Item", "Delivery Note Item", "Sales Invoice Item")
	},
	"Workstation": [
		{
			"fieldname": "controlling_cost_center",
			"label": "Cost Center",
			"fieldtype": "Link",
			"options": "Cost Center",
			"insert_after": "hour_rate",
			"description": "The department that runs it. Its hours are compared with the Activity Price and the cost of this center; stock entries keep their own cost center.",
		}
	],
	"Item Group": [
		{
			"fieldname": "controlling_material_component",
			"label": "Material Component",
			"fieldtype": "Select",
			"options": "\nRaw Material\nPackaging\nConsumable",
			"insert_after": "is_group",
			"description": "What a material of this group is called inside the cost of the goods made of it. Blank: taken from the parent group, else Raw Material.",
		}
	],
	"Cost Center": [
		{
			"fieldname": "controlling_coverage_treatment",
			"label": "Coverage Treatment",
			"fieldtype": "Select",
			"options": "\nResponsible Center\nUnassigned",
			"insert_after": "disabled",
			"description": "Blank: the company's default cost center counts as unassigned, every other one as a responsible center.",
		}
	],
	"Landed Cost Taxes and Charges": [
		{
			"fieldname": "controlling_cost_component",
			"label": "Cost Component",
			"fieldtype": "Link",
			"options": "Controlling Cost Component",
			"insert_after": "base_amount",
			"depends_on": "eval:doc.parenttype == 'Stock Entry'",
			"no_copy": 1,
			"description": "Optional approved source rule for manual loading. Does not change the account credited.",
		},
		{
			"fieldname": "controlling_source_account",
			"label": "Source Expense Account",
			"fieldtype": "Link",
			"options": "Account",
			"insert_after": "controlling_cost_component",
			"depends_on": "eval:doc.parenttype == 'Stock Entry'",
			"no_copy": 1,
		},
		{
			"fieldname": "controlling_source_center",
			"label": "Source Cost Center",
			"fieldtype": "Link",
			"options": "Cost Center",
			"insert_after": "controlling_source_account",
			"depends_on": "eval:doc.parenttype == 'Stock Entry'",
			"no_copy": 1,
			"description": "Center of the original expense. The default center of the loading credit is not evidence.",
		},
	],
	"Stock Entry": [
		{
			"fieldname": "controlling_use_consumption",
			"label": "Include Earlier Consumption",
			"fieldtype": "Check",
			"insert_after": "work_order",
			"read_only": 1,
			"hidden": 1,
			"no_copy": 1,
			"default": "0",
			"description": "This receipt takes prior material issues into account, including on repost.",
		},
	],
	"Company": [
		{
			"fieldname": "controlling_guard_batch_issues",
			"label": "Check Pooled Batch Sales",
			"fieldtype": "Check",
			"default": "0",
			"no_copy": 1,
			"insert_after": "controlling_require_brand_center",
			"description": "Stop submission if the pooled moving-average batch issue has zero cost, changes the average or disagrees with the stock ledger. Does not choose batches.",
		},
		{
			"fieldname": "controlling_batch_picking",
			"label": "Pooled Batch Picking",
			"fieldtype": "Select",
			"options": "ERPNext\nAuto Only\nEnforce Picking Order",
			"default": "ERPNext",
			"no_copy": 1,
			"insert_after": "controlling_guard_batch_issues",
			"description": "ERPNext leaves selection unchanged. Auto Only prepares empty, unassigned lines. Enforce Picking Order also checks manual choices against Stock Settings. Enable Check Pooled Batch Sales separately to check cost.",
		},
		{
			"fieldname": "controlling_restore_delivery_center",
			"label": "Restore Delivery Return Cost Center",
			"fieldtype": "Check",
			"default": "0",
			"no_copy": 1,
			"insert_after": "controlling_batch_picking",
			"description": "On a linked Delivery Note return, fill a blank or company-default cost center from the original item row. Other selections are still checked.",
		},
		{
			"fieldname": "controlling_cost_prior_issues",
			"label": "Include Earlier Consumption in Final Manufacture",
			"fieldtype": "Check",
			"default": "0",
			"no_copy": 1,
			"insert_after": "controlling_restore_delivery_center",
			"description": "For separate WIP consumption followed by one full Manufacture receipt only. Partial receipts after separate consumption will be blocked. Turning this off preserves receipts already valued this way.",
		},
		{
			"fieldname": "controlling_separate_approver",
			"label": "Separate Allocation Approver",
			"fieldtype": "Check",
			"default": "1",
			"insert_after": "cost_center",
			"description": "Require a different approver for Controlling documents, including classification, loading, allocation and production settlement policies. Also applies to settlement review, release, posting and reversal. Submit and Cancel rights are always required for their respective actions.",
		},
		{
			"fieldname": "controlling_require_sales_channel",
			"label": "Every Sale Names Its Channel",
			"fieldtype": "Check",
			"insert_after": "controlling_separate_approver",
			"description": "A sales order, delivery note or sales invoice is not submitted while a row has no Sales Channel.",
		},
		{
			"fieldname": "controlling_require_brand_center",
			"label": "Require a Selling Cost Center for Every Brand",
			"fieldtype": "Check",
			"default": "0",
			"insert_after": "controlling_require_sales_channel",
			"description": "A mapped brand always requires its selling cost center for this company. Also reject items without a brand or without its mapping.",
		},
		{
			"fieldname": "controlling_classification_mode",
			"label": "Cost Classification",
			"fieldtype": "Select",
			"options": "Legacy\nCompare\nActive",
			"default": "Legacy",
			"insert_after": "controlling_service_basis",
			"no_copy": 1,
			"description": "Legacy: an account means the same on every cost center. Compare: still so, and the report Cost Classification shows what the approved rules would change. Active: the approved rules are read.",
		},
		{
			"fieldname": "controlling_service_basis",
			"label": "Cost to Serve Divided By",
			"fieldtype": "Select",
			"options": "Weight\nNet Amount\nQuantity",
			"default": "Weight",
			"insert_after": "controlling_require_sales_channel",
			"description": "How a freight or other selling cost linked to a whole document is divided over its rows; a commission always follows the net amount. A row without a weight or with another unit stops the division: the customer is known then, the item is not.",
		},
	],
}


def sync_custom_fields():
	"""Add what is missing. A field of ours that is there already keeps what the site set on it, and its values: only its
	help text and options of ours it lacks are brought up to date. A field of the same name that is something else is not
	ours, and stays as it is."""
	known = {
		(field.dt, field.fieldname): field
		for field in frappe.get_all(
			"Custom Field",
			filters={"dt": ("in", list(CUSTOM_FIELDS))},
			fields=["name", "dt", "fieldname", "fieldtype", "options", "description"],
		)
	}
	missing = {}
	for doctype, fields in CUSTOM_FIELDS.items():
		for field in fields:
			have = known.get((doctype, field["fieldname"]))
			if not have:
				missing.setdefault(doctype, []).append(field)
			elif not same_kind(have, field):
				not_ours(have, field)
			else:
				update(have, field)
	create_custom_fields(missing)


def same_kind(have, field):
	options = field.get("options") or ""
	return have.fieldtype == field["fieldtype"] and (
		field["fieldtype"] == "Select" or (have.options or "") == options
	)


def update(have, field):
	changed = {}
	if (have.description or "") != field.get("description", ""):
		changed["description"] = field.get("description", "")
	if field["fieldtype"] == "Select":
		own = (have.options or "").split("\n")
		lacking = [option for option in field["options"].split("\n") if option not in own]
		if lacking:
			changed["options"] = "\n".join([*own, *lacking])
	if changed:
		frappe.get_doc("Custom Field", have.name).update(changed).save()


def not_ours(have, field):
	frappe.log_error(
		title=f"Controlling: {have.name} is another field",
		message=f"{have.name} is a {have.fieldtype} ({have.options}), not the {field['fieldtype']} ({field.get('options')}) that Controlling needs. It was left as it is, and what reads this field in Controlling does not work until it has another name.",
	)
	print(
		f"Controlling: {have.name} exists as another kind of field and was left as it is, see the Error Log."
	)


def remove_custom_fields():
	for doctype, fields in CUSTOM_FIELDS.items():
		for field in fields:
			name = f"{doctype}-{field['fieldname']}"
			have = frappe.db.get_value("Custom Field", name, ["fieldtype", "options"], as_dict=True)
			if have and same_kind(have, field):
				frappe.delete_doc_if_exists("Custom Field", name)
