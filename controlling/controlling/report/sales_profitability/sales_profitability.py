# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""Net sales, cost of goods sold, cost to serve and profit, by the dimensions the user chooses."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt, getdate

from controlling import capabilities, permissions, profitability
from controlling.controlling.report.cost_center_and_statement_coverage.cost_center_and_statement_coverage import (
	ROW_LIMIT,
	column,
	money,
)
from controlling.profitability import COGS, COMMISSION, FREIGHT, OTHER, SALE, SALES, SERVICE, SETTLED

# choice: field of the part
GROUPS = {
	"Item": "item_code",
	"Item Group": "item_group",
	"Customer": "customer",
	"Customer Group": "customer_group",
	"Territory": "territory",
	"Cost Center": "cost_center",
	"Month": "month",
	"Sales Document": "document",
}
NAMES = {"item_code": "item_name", "customer": "customer_name"}
COLUMN_OF = {
	COGS: "cogs",
	SETTLED: "settled",
	FREIGHT: "freight",
	COMMISSION: "commission",
	SERVICE: "service",
	OTHER: "overhead",
}


def execute(filters=None):
	permissions.refuse_unnamed()
	filters = frappe._dict(filters or {})
	data = profitability.read(filters)
	for part in data.parts:
		part.month = str(getdate(part.posting_date))[:7]
	parts = [part for part in data.parts if matches(part, filters)]
	by_sale = filters.basis == SALE
	total = measure(parts)
	if filters.view == "Details":
		columns, rows = details(parts, data)
	else:
		columns, rows = summary(parts, data, filters, by_sale)
		rows.append({"key_1": _("Total"), "is_total": 1, "currency": data.currency, **total})
	return (
		columns,
		rows,
		message(data, len(parts) if filters.view == "Details" else 0, by_sale),
		None,
		cards(total, data, by_sale),
	)


def matches(part, filters):
	return all(
		not filters.get(field) or part[field] == filters[field]
		for field in ("customer", "item_code", "cost_center")
	)


def summary(parts, data, filters, by_sale):
	fields = [GROUPS[filters.group_by or "Item"]]
	if filters.then_by and GROUPS[filters.then_by] not in fields:
		fields.append(GROUPS[filters.then_by])
	groups = defaultdict(list)
	for part in parts:
		groups[tuple(part[field] or "" for field in fields)].append(part)
	columns, rows = [], []
	for i, (field, choice) in enumerate(
		zip(fields, (filters.group_by or "Item", filters.then_by), strict=False), 1
	):
		columns.append(column(f"key_{i}", _(choice), width=190))
		# only when a name says more than the code
		if field in NAMES and any(part[NAMES[field]] not in (None, part[field]) for part in parts):
			columns.append(column(f"name_{i}", _("Name"), width=190))
	# what belongs to no sale comes last
	for key, members in sorted(groups.items(), key=lambda g: tuple((not value, value) for value in g[0])):
		row = {"currency": data.currency, **measure(members)}
		for i, (field, value) in enumerate(zip(fields, key, strict=True), 1):
			row[f"key_{i}"] = value or _("Not Attributed")
			if field in NAMES:
				row[f"name_{i}"] = next((p[NAMES[field]] for p in members if p[NAMES[field]]), None)
		rows.append(row)
	columns += [
		column("qty", _("Net Quantity"), "Float", 110),
		column("uom", _("Unit"), width=80),
		money("gross", _("Sales Before Discount")),
		money("discount", _("Discounts")),
		money("returns", _("Returned Sales")),
		money("net", _("Net Sales")),
		money("cogs", _("Cost of Goods Sold")),
		*([money("settled", _("Settled Production Cost"))] if with_settled(data) else []),
		money("gross_profit", _("Gross Profit")),
		column("gross_percent", _("Gross Profit %"), "Percent", 120),
		money("freight", _("Freight")),
		money("commission", _("Commission")),
		money("service", _("Other Cost to Serve")),
	]
	if by_sale:
		columns.append(money("estimate", _("Estimated, Not Posted Yet")))
	columns += [
		money("after_service", _("Profit After Service")),
		column("after_service_percent", _("After Service %"), "Percent", 120),
	]
	if not by_sale:  # overheads belong to a period, not to a sale
		columns += [
			money("overhead", _("Overhead and Other")),
			money("profit", _("Operating Profit")),
			column("profit_percent", _("Operating Margin %"), "Percent", 130),
		]
	return [*columns, column("currency", _("Currency"), width=90)], rows


def with_settled(data):
	"""Only where there is a settlement: the report of any other company is as it was."""
	return any(part.component == SETTLED for part in data.parts)


def measure(parts):
	"""Ratios come from the totals of the group, never from an average of ratios."""
	out = defaultdict(float)
	units = set()
	for part in parts:
		if part.estimate:
			out["estimate"] += part.amount
		elif part.component == SALES:
			out["returns" if part.is_return else "sold"] -= part.amount
			out["qty"] += part.qty
			if part.qty:
				units.add(part.stock_uom)
			if not part.is_return:
				out["discount"] += part.discount
		else:
			out[COLUMN_OF[part.component]] += part.amount
	values = {
		name: flt(out[name], 9)
		for name in (
			"discount",
			"cogs",
			"settled",
			"freight",
			"commission",
			"service",
			"estimate",
			"overhead",
		)
	}
	net = out["sold"] + out["returns"]
	gross_profit = net - out["cogs"] - out["settled"]
	after = gross_profit - out["freight"] - out["commission"] - out["service"] - out["estimate"]
	profit = after - out["overhead"]

	def percent(amount):
		return amount / net * 100 if abs(net) > 0.004 else None  # no sales: not available, never 0%

	return {
		**values,
		# kilos and pieces have no sum
		"qty": out["qty"] if len(units) == 1 else None,
		"uom": units.pop() if len(units) == 1 else None,
		"gross": out["sold"] + out["discount"],
		"returns": -out["returns"] or 0.0,
		"net": net,
		"gross_profit": gross_profit,
		"gross_percent": percent(gross_profit),
		"after_service": after,
		"after_service_percent": percent(after),
		"profit": profit,
		"profit_percent": percent(profit),
	}


def details(parts, data):
	columns = [
		column("posting_date", _("Date"), "Date", 110),
		column("component", _("Component"), width=150),
		money("amount", _("Amount, Cost Positive")),
		column("method", _("How It Was Attributed"), width=200),
		column("customer", _("Customer"), width=150),
		column("item_code", _("Item"), width=150),
		column("document", _("Sales Document"), width=170),
		column("voucher_type", _("Voucher Type"), width=130),
		column("voucher_no", _("Voucher No"), width=170),
		column("account", _("Account"), "Link", 220, "Account"),
		column("cost_center", _("Cost Center"), "Link", 170, "Cost Center"),
		column("run", _("Allocation Run"), width=150),
		column("gl_entry", _("GL Entry"), "Link", 130, "GL Entry"),
		column("currency", _("Currency"), width=90),
	]
	names = [c["fieldname"] for c in columns]
	rows = []
	for part in sorted(parts, key=lambda p: str(p.posting_date))[:ROW_LIMIT]:
		row = {name: part.get(name) for name in names}
		row.update(
			component=_(part.component),
			method=_(part.method),
			voucher_type=_(part.voucher_type) if part.voucher_type else None,
			currency=data.currency,
		)
		rows.append(row)
	return columns, rows


def cards(total, data, by_sale):
	def card(label, field):
		return {
			"label": label,
			"value": total[field],
			"datatype": "Currency",
			"currency": data.currency,
			"indicator": "Red" if flt(total[field], 2) < 0 else "Blue",
		}

	return [
		card(_("Net Sales"), "net"),
		card(_("Gross Profit"), "gross_profit"),
		card(_("Profit After Service"), "after_service"),
		*([] if by_sale else [card(_("Operating Profit"), "profit")]),
	]


def message(data, shown, by_sale):
	notes = [
		_(
			"Sales invoiced in the period with all that was posted for them up to the chosen date. Do not add it to the result by posting period."
		)
		if by_sale
		else _("The ledger of the period: the operating profit is that of the Profit and Loss statement.")
	]
	if with_settled(data):
		notes.append(
			_(
				"Settled Production Cost is the part of the month's cost that a Production Cost Settlement found to belong to the goods sold, beside what the ledger has as their cost of goods sold. The financial statement shows it where it was posted. {0}"
			).format(", ".join(sorted({part.settlement for part in data.parts if part.settlement})))
		)
	if data.at_nothing:
		notes.append(data.at_nothing)
	if flt(data.uninvoiced, 2):
		notes.append(
			_("Delivered with these sales and not invoiced yet, so not included: {0}.").format(
				frappe.format_value(data.uninvoiced, {"fieldtype": "Currency", "options": "currency"}, data)
			)
		)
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
	if data.restricted:
		notes.append(_("Your user permissions limit this result; it is not the whole company."))
	if shown > ROW_LIMIT:
		notes.append(
			_("The first {0} of {1} lines are shown. Use the filters to see the rest.").format(
				ROW_LIMIT, shown
			)
		)
	versions = ", ".join(f"{app} {version}" for app, version in capabilities.versions().items())
	notes.append(_("Versions: {0}; data contract {1}.").format(versions, capabilities.CONTRACT_VERSION))
	return "<br>".join(notes)
