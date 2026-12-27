# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""Production orders: what they cost, what is in process, why they differ, and the capacity of departments."""

import frappe
from frappe import _
from frappe.utils import flt

from controlling import capabilities, permissions, production, profitability
from controlling.controlling.report.cost_center_and_statement_coverage.cost_center_and_statement_coverage import (
	column,
	money,
)

# what only an approved price can tell
PRICED = (
	"normal_hours",
	"fixed_cost",
	"absorbed_fixed",
	"unused",
	"spending",
	"fixed_difference",
	"absorbed_variable",
	"variable_difference",
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	# an order names its item, the hours and cost of a department are of all items
	permissions.refuse_unnamed(ledger=filters.view == "Department Capacity")
	if filters.view == "Department Capacity":
		data = production.capacity(filters)
		columns, rows, sums = capacity_view(data)
		return columns, add_total(columns, rows, sums, data), message(data, filters), None, []
	data = production.read(filters)
	view = {"Operations": operations_view, "Differences": differences_view}.get(filters.view, orders_view)
	columns, rows, sums = view(data)
	return columns, add_total(columns, rows, sums, data), message(data, filters), None, cards(data)


def add_total(columns, rows, sums, data):
	"""Only what can be added: not rates, nor quantities of different units."""
	for row in rows:
		row["currency"] = data.currency
	total = {name: sum(flt(row.get(name)) for row in rows) for name in sums}
	if any(row.get("unidentified") for row in rows):
		for field in ("incurred", "standard", "variance"):
			total[field] = None
	# None, not a missing key: the grid would show a missing amount as zero
	first = {**{c["fieldname"]: None for c in columns}, columns[0]["fieldname"]: _("Total")}
	return [*rows, {**first, **total, "is_total": 1, "currency": data.currency}] if rows else rows


def orders_view(data):
	amounts = [
		("materials", _("Materials Used")),
		("operating", _("Operations")),
		("rework", _("Rework")),
		("other_costs", _("Other Costs")),
		("unidentified", _("Unclassified Additional Costs")),
		("incurred", _("Cost Incurred")),
		("into_stock", _("Finished Goods Value")),
		("scrap", _("Scrap Value")),
		("not_loaded", _("Operating Cost Less Identified Loading")),
		("left", _("Materials in Process")),
		("standard", _("Standard for Good Quantity")),
		("variance", _("Difference From Standard")),
	]
	columns = [
		*order_columns(),
		column("state", _("Order State"), width=100),
		column("qty", _("Planned Quantity"), "Float", 110),
		column("good", _("Good Quantity"), "Float", 110),
		column("stock_uom", _("Unit"), width=80),
		*(money(name, label) for name, label in amounts),
		money("unit_cost", _("Cost of a Good Unit")),
		column("review", _("To Review"), width=380),
		money("stock_difference", _("Stock Less Cost")),
		money("ledger_difference", _("Ledger Less Stock")),
		column("currency", _("Currency"), width=90),
	]
	names = [c["fieldname"] for c in columns]
	rows = [
		{**{name: order.get(name) for name in names}, "work_order": order.name, "state": state(order)}
		for order in data.orders
	]
	return columns, rows, [name for name, _label in amounts] + ["stock_difference", "ledger_difference"]


def order_columns():
	# not links: an accountant may have no right on work orders, and Frappe would refuse the whole report
	return [
		column("work_order", _("Work Order"), width=180),
		column("item_code", _("Item to Manufacture"), width=170),
	]


def state(order):
	return _("Order Finished") if order.finished else _("Order in Process")


def operations_view(data):
	columns = [
		*order_columns(),
		column("operation", _("Operation"), width=140),
		column("cost_center", _("Cost Center"), "Link", 170, "Cost Center"),
		column("workstation", _("Workstation"), width=140),
		column("allowed_hours", _("Hours Allowed"), "Float", 150),
		column("hours", _("Hours Worked"), "Float", 140),
		money("standard_rate", _("Approved Rate")),
		money("rate", _("Rate Charged")),
		money("cost", _("Cost of the Hours")),
		money("loaded", _("Loaded on Goods")),
		money("not_loaded", _("Operating Cost Less Identified Loading")),
		column("evidence", _("Proof of Loading"), width=220),
		column("price", _("Activity Price"), "Link", 150, "Activity Price"),
		column("currency", _("Currency"), width=90),
	]
	rows = []
	for order in data.orders:
		for op in order.operations:
			rows.append(
				{
					**op,
					"work_order": order.name,
					"item_code": order.item_code,
					"evidence": _(op.evidence),
					"operation": _("{0} (rework)").format(op.operation) if op.rework else op.operation,
					"standard_rate": op.standard_rate if op.price else None,
				}
			)
		if flt(order.loaded_total, 2):
			rows.append(
				{
					"work_order": order.name,
					"item_code": order.item_code,
					"loaded": order.loaded_total,
					"not_loaded": -order.loaded_total
					+ sum(op.cost - op.loaded for op in order.operations if op.not_loaded is None),
					"evidence": _(production.ORDER_TOTAL),
				}
			)
	return columns, rows, ["allowed_hours", "hours", "cost", "loaded", "not_loaded"]


def differences_view(data):
	columns = [
		*order_columns(),
		column("kind", _("Resource Type"), width=130),
		column("resource", _("Resource"), width=170),
		column("allowed", _("Allowed for Good Quantity"), "Float", 190),
		column("actual", _("Used"), "Float", 110),
		column("unit", _("Unit"), width=80),
		money("standard_rate", _("Standard Rate")),
		money("actual_rate", _("Actual Rate")),
		money("standard", _("Standard Cost")),
		money("cost", _("Actual Cost")),
		money("price", _("Price or Rate Difference")),
		money("usage", _("Usage or Efficiency Difference")),
		money("other", _("Not Compared")),
		money("total", _("Total Difference")),
		column("currency", _("Currency"), width=90),
	]
	codes = {d.resource for order in data.orders for d in order.differences if d.kind == "Material"}
	units = dict(
		frappe.get_all("Item", {"name": ("in", sorted(codes) or [""])}, ["name", "stock_uom"], as_list=True)
	)
	rows = [
		{
			**d,
			"work_order": order.name,
			"item_code": order.item_code,
			"kind": _(d.kind),
			"unit": _("Hour") if d.unit else units.get(d.resource) if d.kind == "Material" else None,
		}
		for order in data.orders
		for d in order.differences
	]
	return columns, rows, ["standard", "cost", "price", "usage", "other", "total"]


def capacity_view(data):
	hours = [("normal_hours", _("Normal Hours")), ("hours", _("Hours Worked"))]
	amounts = [
		("fixed_cost", _("Fixed Cost Planned")),
		("absorbed_fixed", _("Fixed Cost in the Rate")),
		("unused", _("Unused Capacity")),
		("actual_fixed", _("Fixed Cost in the Ledger")),
		("spending", _("Fixed Spending Difference")),
		("fixed_difference", _("Fixed Cost Not Covered")),
		("absorbed_variable", _("Variable Cost in the Rate")),
		("actual_variable", _("Variable Cost in the Ledger")),
		("variable_difference", _("Variable Cost Not Covered")),
		("unclassified", _("Ledger Cost Not Classified")),
		("charged", _("Charged to Orders")),
	]
	columns = [
		column("cost_center", _("Cost Center"), "Link", 200, "Cost Center"),
		*(column(name, label, "Float", 160) for name, label in hours),
		column("used_percent", _("Capacity Used %"), "Percent", 150),
		*(money(name, label) for name, label in amounts),
		column("currency", _("Currency"), width=90),
	]
	names = [c["fieldname"] for c in columns]
	rows = []
	for center, values in data.centers.items():
		row = {name: values[name] if name in values else None for name in names}
		row["cost_center"] = center or None
		if values["normal_hours"]:
			row["used_percent"] = values["hours"] / values["normal_hours"] * 100
		if not values["priced"]:  # without a price there is nothing to compare: not available, never zero
			for name in PRICED:
				row[name] = None
		rows.append(row)
	return columns, rows, [name for name, _label in [*hours, *amounts]]


def cards(data):
	def card(label, value, indicator="Blue"):
		return {
			"label": label,
			"value": value,
			"datatype": "Currency",
			"currency": data.currency,
			"indicator": indicator,
		}

	if not data.orders:
		return []
	if any(order.unidentified for order in data.orders):
		return [
			card(_("Finished Goods Value"), sum(order.into_stock for order in data.orders)),
			card(_("Unclassified Additional Costs"), sum(order.unidentified for order in data.orders)),
		]
	variance = sum(flt(order.variance) for order in data.orders)
	return [
		card(_("Cost Incurred"), sum(order.incurred for order in data.orders)),
		card(_("Finished Goods Value"), sum(order.into_stock for order in data.orders)),
		card(_("Cost in Process"), sum(order.in_process for order in data.orders if not order.finished)),
		card(_("Difference From Standard"), variance, "Red" if flt(variance, 2) > 0 else "Blue"),
	]


def message(data, filters):
	if filters.view == "Department Capacity":
		notes = [
			_(
				"Compare, do not add: the hourly rate already carried these costs to the goods. Unused capacity is a cost of the period; a negative one means more hours than normal, so review the rate."
			)
		]
		if data.partial:
			notes.append(
				_("Part of these price periods only, taken by days: {0}.").format(", ".join(data.partial))
			)
		if "" in data.centers:
			notes.append(_("Hours on workstations without a cost center are shown on a line with no name."))
		if data.cut_runs:
			notes.append(
				_("Not included, their period is only partly inside this one: {0}.").format(
					", ".join(data.cut_runs)
				)
			)
		if data.conflicts:
			notes.append(profitability.conflict_note(data.conflicts))
		if data.changed_runs:
			notes.append(
				_(
					"These runs were omitted because their ledger entries changed. Reverse and repeat them. {0}"
				).format(", ".join(data.changed_runs))
			)
	else:
		notes = [
			_(
				"Each order from its start until To Date. Differences are actual less standard, a higher cost is positive, and they appear once the order is finished. They are already in the goods' value: do not take them from the profit again."
			)
		]
		if any(order.unidentified for order in data.orders):
			notes.append(
				_(
					"Unclassified charges require review. Incurred costs and variances for these orders are pending."
				)
			)
		if any(not op.price for order in data.orders for op in order.operations):
			notes.append(
				_("Operations without an approved Activity Price are compared by hours only, not by rate.")
			)
	if data.restricted:
		notes.append(_("Your user permissions limit this result; it is not the whole company."))
	versions = ", ".join(f"{app} {version}" for app, version in capabilities.versions().items())
	notes.append(_("Versions: {0}; data contract {1}.").format(versions, capabilities.CONTRACT_VERSION))
	return "<br>".join(notes)
