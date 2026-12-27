"""What the stock of the items sold and made held, month by month, to stand beside the opening stock, the production
and the closing stock of a plan. Read from the stock ledger; nothing is posted."""

from collections import defaultdict
from datetime import timedelta

import frappe
from frappe.utils import flt, get_first_day, get_last_day, getdate

from controlling import settlement

BATCH = 1000
MAKING = ("Manufacture", "Repack")
OPENING, PRODUCTION, CLOSING, SETTLED = EVENTS = (
	"OPENING_STOCK",
	"PRODUCTION",
	"CLOSING_STOCK",
	"STOCK_SETTLEMENT",
)


def movements(company, start, end, items):
	"""{(item, first day of the month): {event: (quantity, value)}} of `items` and of all the company made in the period.

	The balances are those of the ledger's last entry before each day, for a stock reconciliation sets a quantity
	that no sum of movements shows. The last event is there only where a Production Cost Settlement changed the value."""
	start, end = getdate(start), getdate(end)
	made = production(company, start, end)
	items = sorted({*items, *(item for item, _month in made)})
	months, first = [], start
	while first <= end:
		months.append((getdate(get_first_day(first)), first, min(getdate(get_last_day(first)), end)))
		first = months[-1][2] + timedelta(days=1)
	valued = settled(company, start, end, items)
	held = balance(company, start - timedelta(days=1), items)
	out = {}
	for month, _first, last in months:
		closing = balance(company, last, items)
		for item in items:
			row = {
				OPENING: held[item],
				PRODUCTION: made.get((item, month), (0.0, 0.0)),
				CLOSING: closing[item],
			}
			if (item, month) in valued:
				row[SETTLED] = (0.0, valued[item, month])
			if any(any(pair) for pair in row.values()):
				out[item, month] = row
		held = closing
	return out


def balance(company, day, items):
	"""{item: (quantity, value)} at the end of a day, over the warehouses of the company."""
	out = defaultdict(lambda: (0.0, 0.0))
	for row in _batches(
		"""select item_code, sum(qty_after_transaction) qty, sum(stock_value) value from (
			select item_code, qty_after_transaction, stock_value, row_number() over (
				partition by item_code, warehouse order by posting_datetime desc, creation desc, name desc) place
			from `tabStock Ledger Entry` where company = %(company)s and is_cancelled = 0
				and posting_date <= %(day)s and item_code in %(names)s) last
		where place = 1 group by item_code""",
		items,
		company=company,
		day=day,
	):
		out[row.item_code] = (flt(row.qty, 6), flt(row.value, 6))
	return out


def production(company, start, end):
	"""{(item, first day of the month): (quantity, value)} of what stock entries and subcontractors made."""
	rows = frappe.db.sql(
		"""select l.item_code, last_day(l.posting_date) month, sum(l.actual_qty) qty,
			sum(l.stock_value_difference) value
		from `tabStock Ledger Entry` l
		left join `tabStock Entry` s on l.voucher_type = 'Stock Entry' and s.name = l.voucher_no
		where l.company = %(company)s and l.is_cancelled = 0 and l.actual_qty > 0
			and l.posting_date between %(start)s and %(end)s
			and (s.purpose in %(making)s or l.voucher_type = 'Subcontracting Receipt')
		group by l.item_code, last_day(l.posting_date)""",
		{"company": company, "start": start, "end": end, "making": MAKING},
		as_dict=True,
	)
	return {
		(row.item_code, getdate(get_first_day(row.month))): (flt(row.qty, 6), flt(row.value, 6))
		for row in rows
	}


def settled(company, start, end, items):
	"""{(item, first day of the month): value} that the documents of settlements added to the stock, or took off it."""
	names = [name for kind, name in settlement.vouchers_of(company) if kind == settlement.RECONCILIATION]
	if not names or not items:
		return {}
	rows = frappe.db.sql(
		"""select item_code, last_day(posting_date) month, sum(stock_value_difference) value
		from `tabStock Ledger Entry` where voucher_type = %s and voucher_no in %s and is_cancelled = 0
			and company = %s and posting_date between %s and %s and item_code in %s
		group by item_code, last_day(posting_date)""",
		(settlement.RECONCILIATION, names, company, start, end, items),
		as_dict=True,
	)
	return {
		(row.item_code, getdate(get_first_day(row.month))): flt(row.value, 6)
		for row in rows
		if flt(row.value, 6)
	}


def _batches(sql, names, **values):
	names = sorted(names)
	for start in range(0, len(names), BATCH):
		yield from frappe.db.sql(sql, {**values, "names": names[start : start + BATCH]}, as_dict=True)
