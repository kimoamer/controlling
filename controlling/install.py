import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

# The settings the coverage report reads. Names are prefixed: no clash with another app's fields.
CUSTOM_FIELDS = {
	"Account": [
		{
			"fieldname": "controlling_cost_center_policy",
			"label": "Cost Center Policy",
			"fieldtype": "Select",
			"options": "\nRequired\nOptional",
			"insert_after": "account_type",
			"description": "Blank: taken from the parent account. With no parent setting, Profit and Loss accounts require a cost center and Balance Sheet accounts do not.",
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
}


def sync_custom_fields():
	create_custom_fields(CUSTOM_FIELDS)


def remove_custom_fields():
	for doctype, fields in CUSTOM_FIELDS.items():
		for field in fields:
			frappe.delete_doc_if_exists("Custom Field", f"{doctype}-{field['fieldname']}")
