# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""What goods cost as they were first posted and as settlements left them, and where the ledger has the difference.

The difference of goods already sold is no part of the ledger's cost of goods sold: the financial statement has it on the
cost itself or on the account it was moved to. This report leads from one figure to the other, document by document.

What a sale cost before is read from the stock ledger as it is now, and the difference from the settlement as it was
approved. The two are added only while the books are those of the approval. A settlement whose books changed has no figure
here: a line names it and says why, in a file of the report as well, and no total is given without it."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import escape_html, flt, getdate

from controlling import channels, coverage, settled, settlement
from controlling import settlement_posting as posting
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
	found, changed = documents(filters)
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")
	digits = coverage.currency_precision(currency)
	columns, rows = (bridge if filters.view == LEDGER else goods)(found, filters, digits)
	if changed:
		columns, rows = without(columns, rows, changed)
	for row in rows:
		row["currency"] = currency
	return columns, rows, note(filters, found, changed), None, []


def documents(filters):
	"""({name: settlement}, [settlement]) of the settlements whose documents are posted and whose month is wholly in the
	period: those whose figures go with the books as they are now, and those the books changed under, with `why`."""
	names = [
		name
		for name, (start, end) in settled.in_effect(
			filters.company, filters.from_date, filters.to_date
		).items()
		if getdate(filters.from_date) <= start and end <= getdate(filters.to_date)
	]
	found, changed = {}, []
	for name in names and frappe.get_all(
		SETTLEMENT,
		{"name": ("in", names), "status": ("in", settled.DONE)},
		pluck="name",
		order_by="from_date, name",
	):
		doc = frappe.get_doc(SETTLEMENT, name)
		if why := posting.since_approval(doc):
			changed.append(frappe._dict(name=name, from_date=doc.from_date, why=why))
		else:
			found[name] = doc
	return found, changed


def without(columns, rows, changed):
	"""The settlements that are left out, each in lines of its own that no file of the report loses, and no total: what is
	left is not all there is."""
	first = next(place for place, column in enumerate(columns) if column["fieldname"] in ("kind", "line"))
	text, empty = columns[first]["fieldname"], {column["fieldname"]: None for column in columns}
	columns.insert(first + 1, column("why", _("Why It Is Not Shown"), width=600))
	out = [
		{
			**empty,
			"month": doc.from_date,
			text: _("{0} is not shown").format(doc.name),
			"why": why,
			"is_wrong": 1,
		}
		for doc in changed
		for why in doc.why
	]
	rows = [row for row in rows if not (row.get("is_total") and text == "kind")]
	out.append({**empty, text: _("No total: this is not all of it"), "is_total": 1, "is_wrong": 1})
	return columns, [*rows, *out]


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
	"""A row for each row of sale: what ERPNext issued the goods at, less what it took back of them in the month, and what the
	settlement added. The quantity and the difference are of the goods that stayed sold as well."""
	if not found:
		return []
	rows = frappe.db.sql(
		f"""select settlement, voucher_type, voucher_no, voucher_detail_no, item_code, warehouse, customer, max(qty) qty,
			sum(settled) settled from `tab{LINE}` where settlement in %s and kind = %s
		group by settlement, voucher_type, voucher_no, voucher_detail_no, item_code, warehouse, customer""",
		(tuple(found), SALE),
		as_dict=True,
	)
	cost = ledger_cost(rows, found)
	units = uoms(rows)
	for row in rows:
		row.kind, row.month = SOLD, found[row.settlement].from_date
		row.original = flt(
			cost[row.voucher_type, row.voucher_no, row.voucher_detail_no, row.item_code], digits
		)
		row.cost = row.original + flt(row.settled)
		row.stock_uom = units.get(row.item_code)
	return rows


def ledger_cost(rows, found):
	"""{(type, voucher, row, item): cost} of rows of sale, from the entries of the stock ledger themselves: what the sale took,
	less what its returns of the same month brought back, wherever they put it. A return of a later month belongs there."""
	month = {
		(row.voucher_type, row.voucher_no, row.voucher_detail_no, row.item_code): row.settlement
		for row in rows
	}
	out = defaultdict(float)
	for kind, original in channels.ORIGINAL.items():
		names = sorted({key[1] for key in month if key[0] == kind})
		for start in range(0, len(names), 1000):
			for *key, company, moved_on, value in frappe.db.sql(
				f"""select voucher_no, voucher_detail_no, item_code, company, posting_datetime, stock_value_difference
				from `tabStock Ledger Entry` where voucher_type = %(kind)s and voucher_no in %(names)s and is_cancelled = 0
				union all
				select s.return_against, d.`{original}`, l.item_code, l.company, l.posting_datetime, l.stock_value_difference
				from `tab{kind}` s join `tab{kind} Item` d on d.parent = s.name
				join `tabStock Ledger Entry` l on l.voucher_type = %(kind)s and l.voucher_no = s.name
					and l.voucher_detail_no = d.name and l.is_cancelled = 0
				where s.return_against in %(names)s and s.is_return = 1 and s.docstatus = 1""",
				{"kind": kind, "names": names[start : start + 1000]},
			):
				doc = found.get(month.get((kind, *key)))
				# what moved after the closing time is not in the quantity of the settlement either
				if (
					doc
					and company == doc.company
					and doc.from_date <= getdate(moved_on)
					and moved_on <= doc.closing_on
				):
					out[(kind, *key)] -= flt(value)
	return out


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


def note(filters, found, changed):
	"""What stands above the table: what is not in it, and why."""
	out = []
	if changed:
		out.append(
			_(
				"The books changed after the approval of these settlements, so their figures are not shown and the rest is not complete. Compare With the Books on the settlement shows every change:"
			)
		)
		for doc in changed:
			out += [f"<b>{doc.name}</b>: {escape_html(why)}" for why in doc.why]
	if marked := [name for name, doc in found.items() if doc.status == posting.CHANGED]:
		out.append(
			_(
				"Marked as Needs Review, and the figures still go with the books. See there what changed, and confirm the review: {0}"
			).format(", ".join(marked))
		)
	left_out = {doc.name for doc in changed}
	waiting = [
		name
		for name in settled.in_effect(filters.company, filters.from_date, filters.to_date)
		if name not in found and name not in left_out
	]
	if waiting:
		out.append(
			_(
				"Not shown, their documents are not all posted or their month is only partly in this period: {0}"
			).format(", ".join(waiting))
		)
	return "<br>".join(out) or None
