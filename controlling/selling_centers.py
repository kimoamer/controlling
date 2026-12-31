"""Keep the product's selling center consistent with the company's Brand Defaults."""

import frappe
from frappe import _
from frappe.utils import cint

BUDGET = "Customer Revenue Budget"
RETURN_LINE = {
	"Sales Invoice": "sales_invoice_item",
	"Delivery Note": "dn_detail",
	"POS Invoice": "pos_invoice_item",
}


def restore_delivery_centers(doc, method=None):
	"""v15 may populate the company default on a mapped return before validation."""
	if doc.doctype != "Delivery Note" or not doc.get("is_return") or not doc.get("return_against"):
		return
	if not doc.company or not cint(frappe.get_cached_value("Company", doc.company, "controlling_restore_delivery_center")):
		return
	sources = original_rows(doc)
	default = frappe.get_cached_value("Company", doc.company, "cost_center")
	for row in doc.items:
		source = sources.get(row.get("dn_detail"))
		if not source or source.item_code != row.item_code:
			frappe.throw(_("Row {0}: select the matching line of the original Delivery Note.").format(row.idx))
		if source.cost_center and (not row.get("cost_center") or row.cost_center == default):
			row.cost_center = source.cost_center


def validate(doc, method=None):
	"""Read the item master, never the editable brand label or a fallback on the invoice."""
	if not doc.company or not doc.items:
		return
	planned = doc.doctype == BUDGET
	# The budget controller has now calculated its dimensions. Check them on
	# submission, before before_submit changes the active version in the series.
	if planned and doc.docstatus != 1:
		return
	field = "product_cost_center" if planned else "cost_center"
	originals = original_rows(doc)
	reference = "previous_row" if planned else RETURN_LINE.get(doc.doctype)
	check = []
	for row in doc.items:
		original = originals.get(row.get(reference)) if reference else None
		if original and original.item_code == row.item_code:
			# A linked return reverses its sale. Price/quantity revisions retain the
			# approved dimensions. An added or replaced item uses today's mapping.
			if original.get(field) != row.get(field):
				frappe.throw(_("Row {0} must keep the cost center of its original line.").format(row.idx))
			continue
		check.append(row)
	if not check:
		return

	strict = cint(frappe.get_cached_value("Company", doc.company, "controlling_require_brand_center"))
	codes = {row.item_code for row in check if row.item_code}
	items = (
		frappe.get_all("Item", filters={"name": ("in", sorted(codes))}, fields=["name", "brand"])
		if codes else []
	)
	brands = {item.name.casefold(): item.brand for item in items}
	mappings = brand_centers(doc.company, {brand for brand in brands.values() if brand})
	for row in check:
		code = row.item_code or ""
		brand = brands.get(code.casefold())
		centers = mappings.get((brand or "").casefold(), set())
		if len(centers) > 1:
			frappe.throw(
				_("Row {0}: review conflicting selling cost centers for brand {1} in {2}.").format(
					row.idx, brand, doc.company
				)
			)
		if not centers:
			if strict:
				frappe.throw(
					_("Row {0}: set a brand and its selling cost center for item {1} in {2}.").format(
						row.idx, code, doc.company
					)
				)
			continue
		expected = next(iter(centers))
		if row.get(field) != expected:
			frappe.throw(
				_("Row {0}: item {1} belongs to brand {2}. Use selling cost center {3} instead of {4}.").format(
					row.idx, code, brand, expected, row.get(field) or _("a blank center")
				),
				title=_("Check the selling cost center"),
			)


def brand_centers(company, brands):
	if not brands:
		return {}
	result = {}
	for row in frappe.get_all(
		"Item Default",
		filters={
			"company": company,
			"parenttype": "Brand",
			"parentfield": "brand_defaults",
			"parent": ("in", sorted(brands)),
		},
		fields=["parent", "selling_cost_center"],
	):
		if row.selling_cost_center:
			result.setdefault(row.parent.casefold(), set()).add(row.selling_cost_center)
	return result


def original_rows(doc):
	"""Only a stored line of this company's actual source can preserve its historical center."""
	if doc.doctype == BUDGET:
		if not (doc.flags.revision_application and doc.get("supersedes")):
			return {}
		parent, table, field = doc.supersedes, "Revenue Budget Item", "product_cost_center"
	elif doc.get("is_return") and doc.get("return_against") and doc.doctype in RETURN_LINE:
		parent, table, field = doc.return_against, f"{doc.doctype} Item", "cost_center"
	else:
		return {}
	if not frappe.db.exists(
		doc.doctype, {"name": parent, "company": doc.company, "customer": doc.customer, "docstatus": 1}
	):
		frappe.throw(_("Check the original document, company and customer before continuing."))
	rows = frappe.get_all(
		table,
		filters={"parenttype": doc.doctype, "parentfield": "items", "parent": parent},
		fields=["name", "item_code", field],
	)
	return {row.name: row for row in rows}
