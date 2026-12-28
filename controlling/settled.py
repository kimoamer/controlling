"""What approved settlements of production cost say to the rest of the app: which cost of the ledger is not free any more,
which credits put cost on goods that a settlement valued already, and where the difference went, to the sale and to the
balance of stock. It reads the lines kept with the settlement; the calculation itself is in settlement.py.

A settlement counts from its approval until it is reversed, whatever came of its documents meanwhile: a cost that waits
for them is not given to anybody else."""

from collections import defaultdict
from fractions import Fraction

import frappe
from frappe.utils import flt, getdate

from controlling import coverage, settlement, variance
from controlling.settlement import (
	CLAIM,
	DOCUMENT,
	EXPENSE,
	JOURNAL,
	LINE,
	LOADING,
	MOVEMENT,
	POLICY,
	RECONCILIATION,
	SALE,
	SETTLEMENT,
	SOURCE,
	STOCK,
)

PART = " Settlement"  # at the end of the name of a part of a cost
DONE = ("Completed", "Needs Review")  # all its documents are posted, whatever was found since
FIELDS = (
	"kind",
	"posting_date",
	"expense_account",
	"cost_center",
	"component",
	"amount",
	"settled",
	"released",
	"qty",
	"voucher_type",
	"voucher_no",
	"voucher_detail_no",
	"ledger_entry",
	"item_code",
	"warehouse",
	"customer",
	"sales_channel",
)


def part_of(component):
	"""The part of the cost of goods that came with a settlement: of the gas, say, what the rate did not put on them."""
	return f"{component}{PART}"


def insert(doc, figures):
	"""Keep the figures by the keys of what they rest on, from the entry of the expense to the row of the sale."""
	money = figures.money
	rows = []
	for key, source in sorted(figures.sources.items()):
		common = {"expense_account": key[0], "cost_center": key[1], "component": source.component}
		for line in source.lines:
			rows.append(
				{
					**common,
					"kind": EXPENSE,
					"posting_date": line.posting_date,
					"amount": money(figures.units(line.amount)),
					"voucher_type": line.voucher_type,
					"voucher_no": line.voucher_no,
					"voucher_detail_no": line.voucher_detail_no,
					"ledger_entry": line.name,
				}
			)
	component = {key: source.component for key, source in figures.sources.items()}

	def of(key):
		return {"expense_account": key[0], "cost_center": key[1], "component": component[key]}

	for name, receipt in figures.receipts.items():
		for key in sorted({*receipt.loaded, *receipt.difference}):
			rows.append(
				{
					**of(key),
					"kind": LOADING,
					"posting_date": receipt.posting_date,
					"amount": money(receipt.loaded.get(key, 0)),
					"settled": money(receipt.difference.get(key, 0)),
					"qty": receipt.qty,
					"voucher_type": "Stock Entry",
					"voucher_no": receipt.stock_entry,
					"voucher_detail_no": name,
					"item_code": receipt.item_code,
					"warehouse": receipt.warehouse,
				}
			)
	for step, moved in figures.route.steps:
		for key, units in sorted(moved.items()):
			rows.append(
				{
					**of(key),
					"kind": MOVEMENT,
					"posting_date": step.entry.posting_date,
					"settled": figures.fine(units),
					"qty": step.entry.actual_qty,
					"voucher_type": step.entry.voucher_type,
					"voucher_no": step.entry.voucher_no,
					"voucher_detail_no": step.entry.voucher_detail_no,
					"ledger_entry": step.entry.name,
					"item_code": step.place[0],
					"warehouse": step.place[1],
				}
			)
	for sale in figures.sales:
		for key, units in sorted(sale.parts.items()):
			rows.append(
				{
					**of(key),
					"kind": SALE,
					"posting_date": sale.posting_date,
					"settled": money(units),
					"qty": sale.qty,
					"voucher_type": sale.voucher_type,
					"voucher_no": sale.voucher_no,
					"voucher_detail_no": sale.row,
					"item_code": sale.item_code,
					"warehouse": sale.warehouse,
					"customer": sale.customer,
					"sales_channel": sale.channel,
				}
			)
	for place, parts in sorted(figures.left.items()):
		for key, units in sorted(parts.items()):
			if units:
				rows.append(
					{
						**of(key),
						"kind": STOCK,
						"posting_date": figures.closing.date(),
						"settled": money(units),
						"qty": float(figures.held[place][0]),
						"item_code": place[0],
						"warehouse": place[1],
					}
				)
	user, now = frappe.session.user, frappe.utils.now()
	frappe.db.bulk_insert(
		LINE,
		[
			"name",
			"owner",
			"creation",
			"modified",
			"modified_by",
			"idx",
			"settlement",
			"company",
			"currency",
			*FIELDS,
		],
		(
			(
				f"{doc.name}-{number:05d}",
				user,
				now,
				now,
				user,
				number,
				doc.name,
				doc.company,
				doc.currency,
				*(
					flt(row.get(f)) if f in ("amount", "settled", "released", "qty") else row.get(f)
					for f in FIELDS
				),
			)
			for number, row in enumerate(rows, 1)
		),
	)


def posted(doc, step, made):
	"""The balances of this step were valued by the document."""
	places = {(row.item_code, row.warehouse) for row in doc.balances if row.step == step}
	for name, item, warehouse in frappe.get_all(
		LINE, {"settlement": doc.name, "kind": STOCK}, ["name", "item_code", "warehouse"], as_list=True
	):
		if (item, warehouse) in places:
			frappe.db.set_value(
				LINE, name, {"voucher_type": made.doctype, "voucher_no": made.name}, update_modified=False
			)


def release(doc, source):
	"""Put what was released on the entries of the cost, by their amounts, so that an allocation finds it there. The credits
	among them are for the part that stays."""
	digits = coverage.currency_precision(doc.currency)
	units = round(flt(source.released, digits) * 10**digits)
	entries = frappe.get_all(
		LINE,
		{
			"settlement": doc.name,
			"kind": EXPENSE,
			"expense_account": source.expense_account,
			"cost_center": source.cost_center,
		},
		["name", "ledger_entry", "amount"],
		order_by="posting_date, ledger_entry",
	)
	weights = {
		row.name: Fraction(str(flt(row.amount, digits))) for row in entries if flt(row.amount, digits) > 0
	}
	shares = variance.share(units, weights) if units else {}
	for row in entries:
		frappe.db.set_value(
			LINE,
			row.name,
			"released",
			flt(shares.get(row.name, 0) / 10**digits, digits),
			update_modified=False,
		)


def in_effect(company, from_date, to_date, lock=False):
	"""{name: (from date, to date)} of the settlements whose month touches the period."""
	# found by the claims they hold: a locking search of the documents would wait for the drafts of other sessions
	return {
		name: (getdate(start), getdate(end))
		for name, start, end in frappe.db.sql(
			f"""select name, from_date, to_date from `tab{SETTLEMENT}` where name in (
					select distinct parent from `tab{CLAIM}` where active_key is not null)
				and company = %s and docstatus = 1 and from_date <= %s and to_date >= %s
			order by name{" lock in share mode" if lock else ""}""",
			(company, to_date, from_date),
		)
	}


def held(company, from_date, to_date, lines, lock=False):
	"""{GL Entry: (settlement, amount that is not free)} of these lines of the ledger.

	Of a cost that was settled, all but what was released of the cost of the period: an entry that came after the approval
	as well, until somebody looked at it. Of the entries of the settlement's own documents and of the credits for the loading
	it valued, all: neither is a cost anybody could still give away."""
	names = in_effect(company, from_date, to_date, lock)
	if not names:
		return {}
	from controlling import production

	share = " lock in share mode" if lock else ""
	sources, entries, loaded = {}, {}, {}
	for name, account, center in frappe.db.sql(
		f"""select parent, first_name, second_name from `tab{CLAIM}` where parent in %s and kind = %s
			and active_key is not null order by name{share}""",
		(list(names), SOURCE),
	):
		sources[account, center, coverage.month(names[name][0])] = name
	for name, kind, entry, voucher, released in frappe.db.sql(
		f"""select settlement, kind, ledger_entry, voucher_no, released from `tab{LINE}`
		where settlement in %s and kind in %s order by name{share}""",
		(list(names), (EXPENSE, LOADING)),
	):
		if kind == EXPENSE:
			entries[entry] = flt(released)
		else:
			loaded[voucher] = name
	own = settlement.vouchers_of(company)
	credits = production.loading_credits(
		[line for line in lines if line.voucher_type == "Stock Entry" and line.voucher_no in loaded]
	)
	out = {}
	for line in lines:
		if line.name in credits:
			out[line.name] = loaded[line.voucher_no], line.amount
		elif found := own.get((line.voucher_type, line.voucher_no)):
			out[line.name] = found, line.amount
		elif found := sources.get((line.account, line.cost_center, coverage.month(line.posting_date))):
			out[line.name] = found, line.amount - entries.get(line.name, 0)
	return out


def settled_by(company, account, cost_center, date, lock=False):
	"""The settlement in effect that holds this cost in this month, or None."""
	month = frappe._dict(company=company, from_date=getdate(date))
	found = frappe.db.sql(
		f"select parent from `tab{CLAIM}` where active_key = %s{' lock in share mode' if lock else ''}",
		(settlement.source_key(month, account, cost_center),),
	)
	return found[0][0] if found else None


def of_entries(company, entries, lock=False):
	"""The settlements in effect that valued what these stock entries made."""
	if not entries:
		return []
	# whoever approves a settlement holds the company, so neither is decided while the other is
	if lock:
		frappe.db.get_value("Company", company, "name", for_update=True)
	return frappe.db.sql_list(
		f"""select distinct l.settlement from `tab{LINE}` l where l.company = %s and l.kind = %s and l.voucher_no in %s
			and l.settlement in (select parent from `tab{CLAIM}` where active_key is not null)
		order by l.settlement{" lock in share mode" if lock else ""}""",
		(company, LOADING, tuple(entries)),
	)


def own_accounts(company):
	"""{(voucher type, voucher): the account its share of the goods sold was reclassified to, or None}, of every document a
	settlement posted."""
	policies = dict(
		frappe.db.sql(
			f"""select s.name, p.sold_account from `tab{SETTLEMENT}` s join `tab{POLICY}` p on p.name = s.policy
			where s.company = %s and p.reclassify_sold = 1""",
			company,
		)
	)
	return {
		voucher: policies.get(name) if voucher[0] == JOURNAL else None
		for voucher, name in settlement.vouchers_of(company).items()
	}


def sold(company, from_date, to_date, lines):
	"""{GL Entry: [{settlement, component, voucher_type, voucher_no, row, amount}]}: which sale the difference on these
	entries belongs to. The financial statement keeps it where it was posted: on the account the difference of the goods
	sold was reclassified to, else on the cost itself, less what was put on goods.

	Of the settlements whose documents are posted and whose month is wholly in the period."""
	names = [
		name
		for name, (start, end) in in_effect(company, from_date, to_date).items()
		if getdate(from_date) <= start and end <= getdate(to_date)
	]
	done = names and frappe.get_all(
		SETTLEMENT, {"name": ("in", names), "status": ("in", DONE)}, ["name", "policy"], order_by="name"
	)
	if not done:
		return {}
	names = [row.name for row in done]
	by_voucher, by_name = defaultdict(list), {line.name: line for line in lines}
	for line in lines:
		by_voucher[line.voucher_type, line.voucher_no].append(line)
	journals = dict(
		frappe.get_all(
			DOCUMENT,
			{"parent": ("in", names), "document_type": JOURNAL, "document": ("is", "set")},
			["parent", "document"],
			as_list=True,
		)
	)
	taken, sales = defaultdict(list), defaultdict(list)
	for row in frappe.db.sql(
		f"""select settlement, kind, expense_account, cost_center, component, ledger_entry, released, settled amount,
			voucher_type, voucher_no, voucher_detail_no from `tab{LINE}`
		where settlement in %s and kind in %s order by posting_date, voucher_no, name""",
		(names, (EXPENSE, SALE)),
		as_dict=True,
	):
		key = row.settlement, row.expense_account, row.cost_center
		(sales if row.kind == SALE else taken)[key].append(row)
	out = defaultdict(list)
	for name, policy in ((row.name, row.policy) for row in done):
		keys = sorted(key for key in sales if key[0] == name)
		if journal := journals.get(name):
			account = frappe.db.get_value(POLICY, policy, "sold_account")
			entries = [line for line in by_voucher[JOURNAL, journal] if line.account == account]
			groups = [
				([row for key in keys for row in sales[key]], [(line, line.amount) for line in entries])
			]
		else:
			groups = [
				(
					sales[key],
					[
						(by_name[row.ledger_entry], by_name[row.ledger_entry].amount - flt(row.released))
						for row in taken[key]
						if row.ledger_entry in by_name
					],
				)
				for key in keys
			]
		for rows, entries in groups:
			for entry, row, amount in filled(rows, entries):
				out[entry.name].append(
					frappe._dict(
						settlement=name,
						component=row.component,
						voucher_type=row.voucher_type,
						voucher_no=row.voucher_no,
						row=row.voucher_detail_no,
						amount=amount,
					)
				)
	return out


def filled(rows, entries):
	"""[(entry, row, amount)]: the amounts of the rows, placed on the entries one after another as far as each goes."""
	room = [[entry, amount] for entry, amount in entries if amount > 0] or [[e, a] for e, a in entries[:1]]
	out = []
	for row in rows if room else ():
		left = flt(row.amount, 9)
		while abs(left) > 1e-9:
			entry, free = room[0]
			part = left if left < 0 or len(room) == 1 else min(left, free)
			if part:
				out.append((entry, row, part))
			room[0][1] = free - part
			left = flt(left - part, 9)
			if len(room) > 1 and room[0][1] <= 1e-9:
				room.pop(0)
	return out


def behind(company, documents):
	"""{voucher type: names} of all that holds the difference of the goods these documents sold."""
	if not documents:
		return {}
	names = frappe.db.sql_list(
		f"""select distinct l.settlement from `tab{LINE}` l join `tab{SETTLEMENT}` s on s.name = l.settlement
		where l.company = %s and l.kind = %s and l.voucher_no in %s and s.docstatus = 1 and s.status in %s""",
		(company, SALE, tuple(documents), DONE),
	)
	out = defaultdict(set)
	if not names:
		return out
	for kind, name in frappe.db.sql(
		f"""select voucher_type, voucher_no from `tab{LINE}` where settlement in %s and kind = %s
		union select document_type, document from `tab{DOCUMENT}` where parent in %s and document_type = %s
			and ifnull(document, '') != ''""",
		(names, EXPENSE, names, JOURNAL),
	):
		out[kind].add(name)
	return out


def on_stock(reconciliations):
	"""{(reconciliation, item, warehouse): {component: amount}} of those a settlement posted."""
	if not reconciliations:
		return {}
	out = defaultdict(lambda: defaultdict(float))
	for voucher, item, warehouse, component, amount in frappe.db.sql(
		f"""select voucher_no, item_code, warehouse, component, sum(settled) from `tab{LINE}`
		where kind = %s and voucher_type = %s and voucher_no in %s
		group by voucher_no, item_code, warehouse, component""",
		(STOCK, RECONCILIATION, tuple(reconciliations)),
	):
		out[voucher, item, warehouse][component] += flt(amount)
	return {key: dict(parts) for key, parts in out.items()}


def by_day(company, from_date, to_date, centers=None, lock=False):
	"""[{document, account, cost_center, posting_date, amount}]: the cost settlements hold, by the day it was posted on."""
	names = in_effect(company, from_date, to_date, lock)
	if not names:
		return []
	return frappe.db.sql(
		f"""select settlement document, expense_account account, cost_center, posting_date, sum(amount - released) amount
		from `tab{LINE}` where settlement in %(names)s and kind = %(kind)s and posting_date between %(from)s and %(to)s
			{"and cost_center in %(centers)s" if centers else ""}
		group by settlement, expense_account, cost_center, posting_date{" lock in share mode" if lock else ""}""",
		{"names": list(names), "kind": EXPENSE, "from": from_date, "to": to_date, "centers": centers},
		as_dict=True,
	)


def available(doc):
	"""What an allocation finds free of each cost of the settlement now: the ledger's own figures, read as it would."""
	data = coverage.read(
		{
			"company": doc.company,
			"from_date": doc.from_date,
			"to_date": doc.to_date,
			"statement": coverage.PL,
			"mapping": 0,
		}
	)
	out = []
	for row in doc.sources:
		lines = [
			line
			for line in data.lines
			if (line.account, line.cost_center) == (row.expense_account, row.cost_center)
		]
		out.append(
			{
				"expense_account": row.expense_account,
				"cost_center": row.cost_center,
				"actual": flt(row.actual),
				"settled": flt(flt(row.actual) - flt(row.period_cost), 9),
				"period_cost": flt(row.period_cost),
				"released": flt(row.released),
				"moved": flt(sum(line.consumed for line in lines), 9),
				"open": flt(sum(line.open for line in lines), 9),
			}
		)
	return out


def sales(doc):
	"""The rows of sale of an approved settlement, all the costs of a row together."""
	return frappe.db.sql(
		f"""select posting_date, voucher_type, voucher_no, item_code, warehouse, customer, max(qty) qty, sum(settled) settled
		from `tab{LINE}` where settlement = %s and kind = %s
		group by voucher_type, voucher_no, voucher_detail_no, item_code order by posting_date, voucher_no""",
		(doc.name, SALE),
		as_dict=True,
	)
