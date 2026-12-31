"""Resolve the v15 Stock Entry controller per site without shadowing an installed app."""

import frappe


def __getattr__(name):
	# Frappe v15 asks getattr(module, classname) for the last registered override.
	# A module-level alias would leak the first site's choice to other sites.
	if name != "StockEntry":
		raise AttributeError(name)
	overrides = frappe.get_hooks("override_doctype_class", {}).get("Stock Entry", [])
	for path in reversed(overrides):
		if path != f"{__name__}.StockEntry":
			return frappe.get_attr(path)

	from controlling.production_cost import ProductionStockEntry

	# This subclass delegates unmarked entries to ERPNext. It must stay available
	# for reposting marked receipts even after their company's switch is off.
	return ProductionStockEntry
