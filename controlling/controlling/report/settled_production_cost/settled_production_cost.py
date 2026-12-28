# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""What goods cost as they were first posted and as settlements left them, and where the ledger has the difference.

The difference of goods already sold is no part of the ledger's cost of goods sold: the financial statement has it on the
cost itself or on the account it was moved to. This report leads from one figure to the other, document by document."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt, getdate

from controlling import coverage, settled, settlement
from controlling.controlling.report.cost_center_and_statement_coverage.cost_center_and_statement_coverage import (
	column,
	money,
)
from controlling.settlement import LINE, SALE, SETTLEMENT

GOODS, LEDGER = VIEWS = ("Goods", "Bridge to the Ledger")
SOLD, LEFT = "Sold in the Month", "In the Closing Stock"
GROUPS = {  # label: (field, type, options). No link to what a role of the report may not read, see column()
	"Item": ("item_code", "Data", None),
	"Warehouse": ("warehouse", "Data", None),
	"Customer": ("customer", "Data", None),
	"Settlement": ("settlement", "Link", SETTLEMENT),
	"Voucher": ("voucher_no", "Dynamic Link", "voucher_type"),
}
AMOUNTS = ("original", "settled", "cost")


def execute(filters=None):
	filters = frappe._dict(filters or {})
	for name in ("company", "from_date", "to_date"):
		if not filters.get(name):
			frappe.throw(_("Select a company and a period"))
	settlement.refuse_limited(filters.company)
	found = documents(filters)
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")
	digits = coverage.currency_precision(currency)
	if filters.view == LEDGER:
		columns, rows = bridge(found, filters, digits)
	else:
		columns, rows = goods(found, filters, digits)
	for row in rows:
		row["currency"] = currency
	return columns, rows, note(found, filters), None, []


def documents(filters):
	"""{name: settlement} of the settlements whose documents are posted and whose month is wholly in the period."""
	names = [
		name
		for name, (start, end) in settled.in_effect(
			filters.company, filters.from_date, filters.to_date
		).items()
		if getdate(filters.from_date) <= start and end <= getdate(filters.to_date)
	]
	rows = names and frappe.get_all(
		SETTLEMENT,
		{"name": ("in", names), "status": ("in", settled.DONE)},
		["name", "from_date", "to_date"],
		order_by="from_date, name",
	)
	return {row.name: row for row in rows or ()}


def goods(found, filters, digits):
	names = [name for name in GROUPS if name in (filters.get("group_by") or "Item, Warehouse").split(", ")]
	fields = [GROUPS[name][0] for name in names]
	groups = defaultdict(lambda: defaultdict(float))
	for row in [*sold(found, digits), *left(found)]:
		if any(
			filters.get(name) not in (None, "", row.get(name))
			for name in ("item_code", "warehouse", "customer")
		):
			continue
		key = (
			row.month,
			row.kind,
			*(row.get(field) for field in fields),
			row.get("voucher_type"),
			row.stock_uom,
		)
		if "voucher_no" not in fields:
			key = (*key[:-2], None, row.stock_uom)
		for name in ("qty", *AMOUNTS):
			groups[key][name] += flt(row[name])
	order = {SOLD: 0, LEFT: 1}
	out = []
	for key in sorted(
		groups, key=lambda key: (key[0], order[key[1]], *(str(part or "") for part in key[2:]))
	):
		month, kind, *values = key
		sums = {name: flt(amount, 6 if name == "qty" else digits) for name, amount in groups[key].items()}
		row = {
			"month": month,
			"kind": _(kind),
			**dict(zip(fields, values, strict=False)),
			"voucher_type": values[-2],
			"stock_uom": values[-1],
			**sums,
		}
		if sums["qty"]:
			row["rate_before"] = sums["original"] / sums["qty"]
			row["rate_after"] = sums["cost"] / sums["qty"]
		out.append(row)
	if out:
		out.append(
			{
				**{column["fieldname"]: None for column in goods_columns(names)},
				"kind": _("Total"),
				"is_total": 1,
				**{name: flt(sum(row[name] for row in out), digits) for name in AMOUNTS},
			}
		)
	return goods_columns(names), out


def goods_columns(names):
	return [
		column("month", _("Month"), "Date", 100),
		column("kind", _("Where the Goods Are"), width=160),
		*(
			dict(
				fieldname=GROUPS[name][0],
				label=_(name),
				fieldtype=GROUPS[name][1],
				options=GROUPS[name][2],
				width=170,
			)
			for name in names
		),
		column("qty", _("Quantity"), "Float", 100),
		column("stock_uom", _("Unit"), width=70),
		money("original", _("Cost Before the Settlement")),
		money("settled", _("Settled Difference")),
		money("cost", _("Cost After the Settlement")),
		column("rate_before", _("Cost of a Unit Before"), "Float", 130),
		column("rate_after", _("Cost of a Unit After"), "Float", 130),
	]


def sold(found, digits):
	"""A row for each row of sale: what ERPNext issued the goods at, and what the settlement added."""
	if not found:
		return []
	rows = frappe.db.sql(
		f"""select settlement, voucher_type, voucher_no, voucher_detail_no, item_code, warehouse, customer, max(qty) qty,
			sum(settled) settled from `tab{LINE}` where settlement in %s and kind = %s
		group by settlement, voucher_type, voucher_no, voucher_detail_no, item_code, warehouse, customer""",
		(tuple(found), SALE),
		as_dict=True,
	)
	issued = defaultdict(float)
	for start in range(0, len(rows), 1000):
		for voucher, detail, item, warehouse, value in frappe.db.sql(
			"""select voucher_no, voucher_detail_no, item_code, warehouse, sum(stock_value_difference)
			from `tabStock Ledger Entry` where voucher_no in %s and is_cancelled = 0
			group by voucher_no, voucher_detail_no, item_code, warehouse""",
			({row.voucher_no for row in rows[start : start + 1000]},),
		):
			issued[voucher, detail, item, warehouse] = -flt(value)
	units = uoms(rows)
	for row in rows:
		row.kind, row.month = SOLD, found[row.settlement].from_date
		row.original = flt(
			issued[row.voucher_no, row.voucher_detail_no, row.item_code, row.warehouse], digits
		)
		row.cost = row.original + flt(row.settled)
		row.stock_uom = units.get(row.item_code)
	return rows


def left(found):
	"""A row for each balance the settlement gave a new value."""
	if not found:
		return []
	rows = frappe.get_all(
		"Production Settlement Balance",
		{"parent": ("in", list(found)), "parenttype": SETTLEMENT},
		[
			"parent as settlement",
			"item_code",
			"warehouse",
			"qty",
			"value_before as original",
			"difference as settled",
			"value_after as cost",
		],
		order_by="parent, idx",
	)
	units = uoms(rows)
	for row in rows:
		row.kind, row.month = LEFT, found[row.settlement].from_date
		row.stock_uom = units.get(row.item_code)
	return rows


def uoms(rows):
	names = list({row.item_code for row in rows})
	return dict(frappe.get_all("Item", {"name": ("in", names)}, ["name", "stock_uom"], as_list=True))


def bridge(found, filters, digits):
	"""From the cost of the goods sold as it was issued to all they cost: every entry of the ledger in between."""
	out = []
	unit = 10**digits
	lines = defaultdict(list)
	if found:
		for line in coverage.read(
			{
				"company": filters.company,
				"from_date": filters.from_date,
				"to_date": filters.to_date,
				"statement": coverage.PL,
				"mapping": 0,
			}
		).lines:
			if line.settlement in found:
				lines[line.settlement].append(line)
	of_sale = defaultdict(lambda: defaultdict(float))
	for row in sold(found, digits):
		of_sale[row.settlement]["original"] += row.original
		of_sale[row.settlement]["settled"] += flt(row.settled)
	own = settlement.vouchers_of(filters.company)
	for name, doc in found.items():

		def add(text, amount, line=None, name=name, doc=doc, **more):
			out.append(
				{
					"month": doc.from_date,
					"settlement": name,
					"line": text,
					"amount": flt(amount, digits),
					**{
						field: line and line[field]
						for field in ("account", "cost_center", "voucher_type", "voucher_no", "posting_date")
					},
					**more,
				}
			)

		issued, difference = of_sale[name]["original"], of_sale[name]["settled"]
		add(_("Cost of these goods as they were sold"), issued, is_total=1)
		total = 0
		for line in sorted(
			lines[name], key=lambda line: (kind_of(line, own), str(line.posting_date), line.name)
		):
			total += round(line.amount * unit)
			add(
				{
					0: _("Cost of the month"),
					1: _("Loaded on goods when they were made"),
					2: _("Posted by the settlement"),
				}[kind_of(line, own)],
				line.amount,
				line,
				indent=1,
			)
		kept = flt(
			frappe.db.sql(
				"select sum(period_cost) from `tabProduction Settlement Source` where parent = %s", name
			)[0][0]
		)
		if kept:
			add(_("Kept as a cost of the period, not of these goods"), -kept, indent=1)
		add(_("Difference of the goods sold"), difference, is_total=1)
		unexplained = total / unit - kept - difference
		if round(unexplained * unit):
			add(_("Not explained: entries came or changed after the approval"), unexplained, is_wrong=1)
		add(_("All that the goods sold cost"), issued + difference, is_total=1)
	return [
		column("month", _("Month"), "Date", 100),
		dict(
			fieldname="settlement",
			label=_("Settlement"),
			fieldtype="Link",
			options=SETTLEMENT,
			width=140,
		),
		column("line", _("Line"), width=320),
		money("amount", _("Amount")),
		column("account", _("Account"), "Link", 200, "Account"),
		column("cost_center", _("Cost Center"), "Link", 170, "Cost Center"),
		column("posting_date", _("Posting Date"), "Date", 100),
		column("voucher_type", _("Voucher Type"), width=130),
		dict(
			fieldname="voucher_no",
			label=_("Voucher"),
			fieldtype="Dynamic Link",
			options="voucher_type",
			width=170,
		),
	], out


def kind_of(line, own):
	if (line.voucher_type, line.voucher_no) in own:
		return 2
	return 1 if line.voucher_type == "Stock Entry" else 0


def note(found, filters):
	waiting = [
		name
		for name in settled.in_effect(filters.company, filters.from_date, filters.to_date)
		if name not in found
	]
	if not waiting:
		return None
	return _(
		"Not shown, their documents are not all posted or their month is only partly in this period: {0}"
	).format(", ".join(waiting))
