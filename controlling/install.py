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
	"Company": [
		{
			"fieldname": "controlling_separate_approver",
			"label": "Separate Allocation Approver",
			"fieldtype": "Check",
			"default": "1",
			"insert_after": "cost_center",
			"description": "Whoever prepares an allocation sheet, an allocation cycle, a key figure reading, a loading evidence, an activity price or an allocation run cannot approve it.",
		},
		{
			"fieldname": "controlling_require_sales_channel",
			"label": "Every Sale Names Its Channel",
			"fieldtype": "Check",
			"insert_after": "controlling_separate_approver",
			"description": "A sales order, delivery note or sales invoice is not submitted while a row has no Sales Channel.",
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
	create_custom_fields(CUSTOM_FIELDS)


def remove_custom_fields():
	for doctype, fields in CUSTOM_FIELDS.items():
		for field in fields:
			frappe.delete_doc_if_exists("Custom Field", f"{doctype}-{field['fieldname']}")
