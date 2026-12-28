"""Profitability of sales. Reads only: it posts nothing and stores nothing.

Every Profit and Loss amount of the ledger goes to the sales row it belongs to, or stays "Not Attributed".
Nothing is valued again: the amounts come from coverage.read, so the total is always the ledger's own.

Two bases that are never added together:
- POSTING: the ledger of the period. It reconciles with the Profit and Loss statement.
- SALE: the sales invoiced in the period with all that was posted for them up to a date, whenever that was,
  and the part of their freight and commission estimates that no document covers yet.
"""

from collections import defaultdict
from fractions import Fraction

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today

from controlling import channels, classification, coverage, management_lines
from controlling.allocation import COST_CENTER, apportion
from controlling.permissions import permitted

SALES, COGS, FREIGHT, COMMISSION, SERVICE, OTHER = (
	"Sales",
	"Cost of Goods Sold",
	"Freight",
	"Commission",
	"Other Cost to Serve",
	"Overhead and Other",
)
POSTING, SALE = "Posting Period", "Sales of the Period"
# what a Production Cost Settlement found the goods sold to have cost beside the ledger's cost of goods sold. A component
# of its own: it is of the cost of production alone, it has no quantity, and the ledger holds it on another account
SETTLED = "Production Cost Settlement"
SHOWN = 20  # documents a note names
INVOICE, DELIVERY, SHIPMENT = "Sales Invoice", "Delivery Note", "Shipment"
LINK = "Sales Cost Link"
# how an amount found its sale
ROW, VALUE, LINKED, CUSTOMER_ONLY, RUN, ESTIMATE, NONE = (
	"Document Row",
	"By Net Amount",
	"Linked Sale",
	"Linked Customer, No Basis for the Item",
	"Allocation Run",
	"Estimate, Not Posted",
	"Not Attributed",
)
DIMENSIONS = (
	"customer",
	"customer_name",
	"customer_group",
	"territory",
	"item_code",
	"item_name",
	"item_group",
	"brand",
	"sales_channel",
)
WHOSE = {
	"customer_group": "customer",
	"territory": "customer",
	"item_group": "item_code",
	"brand": "item_code",
}
OF_ROW = DIMENSIONS[4:]  # of the sale's row; the others are of its customer
EVER = "1900-01-01"


def read(filters):
	"""{parts, currency, restricted, uninvoiced, changed_runs}. The amount of a part is debit minus credit."""
	filters = frappe._dict(filters)
	coverage.check_filters(filters)
	out = SalesOfPeriod(filters).run() if filters.basis == SALE else posted(filters)
	allowed = permitted()
	if allowed:
		seen = [part for part in out.parts if visible(part, allowed)]
		out.restricted = out.restricted or len(seen) != len(out.parts)
		out.parts = seen
	out.at_nothing = goods_at_nothing(filters)
	return out


def goods_at_nothing(filters):
	"""Says which documents of the period took goods of some value out of the stock at none, or None. Their cost of goods
	sold is in no ledger, so nothing that agrees with the ledger proves it."""
	from controlling import cogs  # it reads production, which reads this module

	found, checked = cogs.left_at_nothing(filters.company, filters.from_date, filters.to_date)
	if not found:
		return None
	names = list(dict.fromkeys(f"{row.voucher_no} ({row.item_code})" for row in found))
	if len(names) > SHOWN:
		names[SHOWN:] = [_("{0} more").format(len(names) - SHOWN)]
	if permitted():  # the names would tell of documents of others
		return _(
			"Goods left the stock at no value in the period. The cost of goods sold and the profit are not proven."
		)
	if not checked:
		return _(
			"Goods left the stock at no value and their stock ledger is too long to say whether that is right, so the cost of goods sold is not proven: {0}."
		).format(", ".join(names))
	return _(
		"Goods left at no value a stock that had one, so their cost is missing from the ledger and the profit is not proven: {0}. Cancel these documents and submit them again with the batch or the bundle named on the row."
	).format(", ".join(names))


def posted(filters, data=None):
	"""data: the lines coverage.read already gave for the account and cost centers of these filters. Without it,
	the whole company: this report's own filters choose among the parts, not among the lines.

	runs: names of the applied runs to count, None for all of them. An empty list is none of them."""
	period = (filters.company, filters.from_date, filters.to_date)
	scope = filters if data else frappe._dict(company=filters.company)
	data = data or coverage.read(
		{
			"company": filters.company,
			"from_date": filters.from_date,
			"to_date": filters.to_date,
			"statement": coverage.PL,
			"mapping": 0,
		}
	)
	engine = Attribution(filters.company, data.currency, period[1:])
	accounts = set(coverage.selected_accounts(scope, engine.accounts))
	centers = coverage.selected_centers(scope, coverage.get_cost_centers(filters.company))
	moves, cut = management_lines.applied(*period, by_entry=True)
	# The ledger side is restricted to P&L. Apply the same scope to BOTH sides of the run.
	invalid = set(data.changed_runs or ())
	moves = [
		m
		for m in moves
		if m.allocation_run not in invalid
		and engine.accounts[m.account].report_type == coverage.PL
		and m.account in accounts
		and (centers is None or m.cost_center in centers)
		and (filters.get("runs") is None or m.allocation_run in filters.runs)
	]
	other_book = runs_of_another_book(filters, moves, data.lines)
	moves = [m for m in moves if m.allocation_run not in other_book]
	engine.load(data.lines)
	reserved = linked_amounts(data.lines, engine.units, engine.links, engine.references)
	moves, conflicts = reconcile_moves(data.lines, moves, reserved, engine.units)
	moved = defaultdict(int)
	for move in moves:
		if move.gl_entry:
			moved[move.gl_entry] += engine.units(move.amount)
	engine.add_lines(data.lines, moved, loaded=True)
	engine.add_moves([move for move in moves if not move.gl_entry])
	return frappe._dict(
		parts=engine.parts,
		currency=data.currency,
		restricted=data.restricted or management_lines.hides_shares(*period),
		changed_runs=data.changed_runs,
		conflicts=conflicts,
		cut_runs=cut,
		other_book=sorted(other_book),
		uninvoiced=0,
		taken={entry: engine.money(-units) for entry, units in moved.items()},
		moves=moves,
		sales=[row for rows in engine.rows.values() for row in rows],
	)


def runs_of_another_book(filters, moves, lines):
	"""A run reads the default book. Beside another choice of books it counts only if all it took is shown here,
	and as a whole: its shares do not say which entry they came from."""
	if not filters.get("finance_book") and cint(filters.get("include_default_book_entries", 1)):
		return set()
	shown = {line.name for line in lines}
	return {move.allocation_run for move in moves if move.gl_entry and move.gl_entry not in shown}


def beneficiary_measures(filters, data):
	"""How much of the Profit and Loss lines read has a known item, customer, or both, after the runs in effect: rows
	of coverage.measures, by amount only, for a run's share is of no single ledger line."""
	labels = {
		("item_code",): _("Attributed to an item"),
		("customer",): _("Attributed to a customer"),
		("item_code", "customer"): _("Attributed to an item and its customer"),
	}
	partial = (
		"voucher_type",
		"voucher_no",
		"finance_book",
		"include_closing",
		"project",
		"transaction_currency",
	)
	totals = defaultdict(int)
	# a run is of the period's whole ledger: beside part of the vouchers its shares would give a wrong percentage
	if not any(filters.get(f) for f in partial) and cint(filters.get("include_default_book_entries", 1)):
		lines = [line for line in data.lines if line.report_type == coverage.PL]
		result = posted(filters, frappe._dict(data, lines=lines))
		data.update(cut_runs=result.cut_runs, conflicts=result.conflicts)
		for i, part in enumerate(result.parts):
			# what a run gave to a center and took from it again counts once, where it ended
			where = (part.run, part.account, part.cost_center) if part.run else i
			totals[where, part.item_code, part.customer] += part.units
	unit = 10 ** coverage.currency_precision(data.currency)
	out = []
	for fields, label in labels.items():
		value = covered = 0
		for (_where, item_code, customer), units in totals.items():
			known = {"item_code": item_code, "customer": customer}
			value += abs(units)
			covered += abs(units) if all(known[f] for f in fields) else 0
		out.append(
			frappe._dict(
				label=label,
				lines=None,
				vouchers=None,
				value=value / unit if value else None,
				covered_value=covered / unit if value else None,
				value_percent=covered / value * 100 if value else None,
				line_percent=None,
			)
		)
	return out


def reconcile_moves(lines, moves, reserved, units):
	"""A sale linked after approval may overlap a run. Keep both sides together in the report."""
	taken = defaultdict(int)
	for move in moves:
		if move.gl_entry:
			taken[move.gl_entry] -= units(move.amount)
	overlap = set()
	for line in lines:
		direct = reserved.get(line.name, 0)
		if not direct or not taken[line.name]:
			continue
		open_cost = units(line.amount) - direct
		if open_cost * taken[line.name] < 0 or abs(taken[line.name]) > abs(open_cost):
			overlap.add(line.name)
	conflicts = {m.allocation_run for m in moves if m.gl_entry in overlap}
	return [m for m in moves if m.allocation_run not in conflicts], sorted(conflicts, key=str)


def cost_sources(lines):
	"""Batch-read the same evidence for an allocation preview and the profitability report."""
	rows, journals = set(), set()
	for line in lines:
		if line.voucher_type in ("Purchase Invoice", "Journal Entry"):
			rows.update(r.name for r, _pct in line.rows)
		if line.voucher_type == "Journal Entry":
			journals.add(line.voucher_no)
	links = defaultdict(list)
	for link in in_batches(rows, read_links):
		links[link.source_row].append(link)
	references = {r.name: r for r in in_batches(journals, read_journal_references)}
	return links, references


def reserved_costs(lines, units):
	return linked_amounts(lines, units, *cost_sources(lines))


def reviewed_moves(data, period):
	"""Keep the same conflict policy in the cost center and capacity views."""
	moves, cut = management_lines.applied(*period, by_entry=True)
	data.restricted = data.restricted or management_lines.hides_shares(*period)
	invalid = set(data.changed_runs or ())
	moves = [m for m in moves if m.allocation_run not in invalid]
	if not moves:
		return moves, cut, []
	precision = frappe.get_precision("GL Entry", "debit", currency=data.currency)
	if precision is None:
		precision = 2

	def units(amount):
		return round(flt(amount, precision) * 10**precision)

	reserved = reserved_costs(data.lines, units)
	moves, conflicts = reconcile_moves(data.lines, moves, reserved, units)
	return moves, cut, conflicts


def conflict_note(conflicts):
	return _(
		"Runs omitted because they overlap direct sales costs. Review and reverse if needed: {0}."
	).format(", ".join(conflicts))


def linked_amounts(lines, units, links, references):
	out = {}
	for line in lines:
		if line.voucher_type in ("Purchase Invoice", "Journal Entry"):
			parts = cost_parts(line, units, links, references)
			if parts:
				out[line.name] = sum(amount for _link, _reference, amount in parts)
	return out


def cost_parts(line, units, links, references):
	"""Return direct portions in minor units of the ORIGINAL line, before any shared costs move."""
	if line.voucher_type not in ("Purchase Invoice", "Journal Entry"):
		return []
	if line.proof in (coverage.AMOUNT, coverage.UNCERTAIN):
		return []
	weights = defaultdict(Fraction)
	for row, percentage in line.rows:
		weights[row.name] += Fraction(units(row.debit)) * Fraction(str(percentage))
	if line.voucher_detail_no and line.voucher_detail_no in weights:
		weights = {line.voucher_detail_no: Fraction(1)}
	if not sum(weights.values()) or not any(k in links or k in references for k in weights):
		return []
	out = []
	for name, amount in apportion(units(line.amount), weights).items():
		matches = {
			link.name: link
			for link in links.get(name, ())
			if (not link.get("source") or link.source == line.voucher_no)
			and (not link.get("source_type") or link.source_type == line.voucher_type)
		}
		if matches:
			shares = {key: Fraction(str(link.share)) for key, link in matches.items()}
			unlinked = 100 - sum(shares.values())
			if unlinked > 0:
				shares[None] = unlinked
			for key, part in apportion(amount, shares).items():
				if key is not None and part:
					out.append((matches[key], None, part))
		elif name in references and references[name].parent == line.voucher_no:
			out.append((None, references[name], amount))
	return out


def visible(row, allowed):
	"""A row that names an item without a brand is not of the brands the user is limited to; one that names no item is
	of none."""
	return all(
		row[field] in names or not (row[field] or (field in WHOSE and row[WHOSE[field]]))
		for field, names in allowed.items()
	)


class Attribution:
	"""Turns ledger lines into parts: an amount with its component and, when known, its sales row."""

	def __init__(self, company, currency, period=None):
		"""period: the dates the lines were read for, to find what settlements say of them."""
		self.company, self.period = company, period
		self.policy = classification.Policy(company)
		self.accounts = self.policy.accounts
		precision = frappe.get_precision("GL Entry", "debit", currency=currency)
		self.precision = 2 if precision is None else precision
		self.basis = frappe.get_cached_value("Company", company, "controlling_service_basis") or "Weight"
		self.parts = []
		self.links = {}
		self.references = {}
		self.rows = {}  # (doctype, document): its item rows
		self.counted = set()  # rows whose quantity and discount are already on a part
		self.settled = {}  # GL Entry: what of it a settlement gave to sales, see settled.sold

	def units(self, amount):
		return round(flt(amount, self.precision) * 10**self.precision)

	def money(self, units):
		return flt(units / 10**self.precision, self.precision)

	def add_lines(self, lines, moved=None, loaded=False):
		from controlling import settled  # it reads settlement, which reads this module

		if not loaded:
			self.load(lines)
		for line in lines:
			units = self.units(line.amount) + (moved or {}).get(line.name, 0)
			for row, part, given in self.settled_of(line):
				units -= part
				self.add(
					line,
					SETTLED,
					part,
					SETTLED,
					row,
					settlement=given.settlement,
					detail=given.component and settled.part_of(given.component),
				)
			if units:
				for row, part, method in self.find(line, units):
					if part:
						self.add(line, self.component(line, method), part, method, row)

	def settled_of(self, line):
		"""[(sales row, units, what the settlement says)]. A row that cannot be read leaves its part where it was posted."""
		for given in self.settled.get(line.name, ()):
			rows = self.rows.get((given.voucher_type, given.voucher_no), [])
			row = next((row for row in rows if row.name == given.row), None)
			if row and self.units(given.amount):
				yield row, self.units(given.amount), given

	def load(self, lines):
		"""Read together what find() needs for each line."""
		from controlling import settled  # it reads settlement, which reads this module

		vouchers = defaultdict(set)
		for line in lines:
			vouchers[line.voucher_type].add(line.voucher_no)
		self.values = stock_values(vouchers)
		self.links, self.references = cost_sources(lines)
		wanted = {kind: set(vouchers.get(kind, ())) for kind in (INVOICE, DELIVERY, SHIPMENT)}
		self.settled = settled.sold(self.company, *self.period, lines) if self.period else {}
		for group in self.settled.values():
			for given in group:
				wanted[given.voucher_type].add(given.voucher_no)
		for group in self.links.values():
			for link in group:
				wanted[link.target_type].add(link.target)
		for reference in self.references.values():
			wanted[INVOICE].add(reference.reference_name)
		self.shipments = read_shipments(shipments=wanted[SHIPMENT])
		for names in self.shipments.values():
			wanted[DELIVERY].update(names)
		self.load_rows(wanted)

	def load_rows(self, wanted):
		for kind in (INVOICE, DELIVERY):
			for row in sales_rows(kind, "p.name", wanted.get(kind, ())):
				if row.company == self.company:
					self.rows.setdefault((kind, row.parent), []).append(row)

	def find(self, line, units):
		"""[(sales row or None, units, method)] that add up to `units`."""
		if line.voucher_type in (INVOICE, DELIVERY):
			rows = self.rows.get((line.voucher_type, line.voucher_no), [])
			exact = [row for row in rows if row.name == line.voucher_detail_no]
			if exact:
				return [(exact[0], units, ROW)]
			by_name = {row.name: row for row in rows}
			weights = defaultdict(Fraction)
			for row, percentage in line.rows:
				if row.name not in by_name:  # a tax or a write off: not of one row
					weights = {}
					break
				value = row.debit if row.debit is not None else self.values.get(row.name)
				weights[row.name] += Fraction(self.units(value)) * Fraction(str(percentage))
			if weights and sum(weights.values()):
				return [(by_name[name], part, ROW) for name, part in apportion(units, weights).items()]
			return [(row, part, VALUE) for row, part in by_amount(rows, units)] or [(None, units, NONE)]

		# Only the remainder can be consumed by a run. Never scale a direct cost twice.
		out = []
		for link, reference, part in cost_parts(line, self.units, self.links, self.references):
			if link:
				out += self.divide(link.target_type, link.target, part, self.policy.of_line(line).component)
			else:
				rows = self.rows.get((INVOICE, reference.reference_name), [])
				exact = [r for r in rows if r.name == reference.reference_detail_no]
				if exact:
					out.append((exact[0], part, ROW))
				else:
					out += [(r, u, VALUE) for r, u in by_amount(rows, part)] or [(None, part, NONE)]
		rest = units - sum(part for _row, part, _method in out)
		if rest:
			out.append((None, rest, NONE))
		return out

	def divide(self, target_type, target, units, component):
		"""Divide a cost of a whole document over its rows: a commission by what it is earned on, the net amount;
		any other by the basis the company approved."""
		rows = self.target_rows(target_type, target)
		field, unit = {"Weight": ("total_weight", "weight_uom"), "Quantity": ("stock_qty", "stock_uom")}.get(
			None if component == COMMISSION else self.basis, ("base_net_amount", None)
		)
		weights = {i: Fraction(str(abs(flt(row[field])))) for i, row in enumerate(rows)}
		if len(rows) == 1:
			return [(rows[0], units, LINKED)]
		if rows and all(weights.values()) and (not unit or len({row[unit] for row in rows}) == 1):
			return [(rows[i], part, LINKED) for i, part in apportion(units, weights).items()]
		if len({row.customer for row in rows}) == 1:
			if len({row.sales_channel for row in rows}) > 1:
				rows = [frappe._dict(row, sales_channel=None) for row in rows]
			return [(row, part, CUSTOMER_ONLY) for row, part in by_amount(rows, units)]
		return [(None, units, NONE)]

	def target_rows(self, target_type, target):
		documents = self.shipments.get(target, ()) if target_type == SHIPMENT else (target,)
		kind = DELIVERY if target_type == SHIPMENT else target_type
		return [row for name in sorted(documents) for row in self.rows.get((kind, name), [])]

	def component(self, line, method=None):
		account = self.policy.of_line(line)
		if account.component:
			return account.component
		rows = self.rows.get((line.voucher_type, line.voucher_no), [])
		if account.root_type == "Income" or any(
			line.account in (row.discount_account, row.additional_discount_account) for row in rows
		):
			return SALES
		if account.account_type == COGS or any(row.debit is None for row, _percentage in line.rows):
			return COGS if rows or account.account_type == COGS else OTHER
		return SERVICE if method in (LINKED, CUSTOMER_ONLY) else OTHER

	def add(self, line, component, units, method, row=None, **values):
		part = frappe._dict(
			component=component,
			amount=self.money(units),
			units=units,
			method=method,
			gl_entry=line.name,
			posting_date=line.posting_date,
			voucher_type=line.voucher_type,
			voucher_no=line.voucher_no,
			account=line.account,
			cost_center=line.cost_center,
			run=None,
			qty=0,
			discount=0,
			is_return=0,
			document_type=None,
			document=None,
			row=row,
			**{field: row[field] if row else None for field in DIMENSIONS},
		)
		if row:
			part.update(document_type=row.doctype, document=row.parent, is_return=row.is_return)
			if method == CUSTOMER_ONLY:
				part.update(item_code=None, item_name=None, item_group=None, brand=None)
			if component == SALES and method == ROW and row.name not in self.counted:
				self.counted.add(row.name)
				part.update(qty=flt(row.stock_qty), stock_uom=row.stock_uom, discount=row.discount)
		part.update(values)
		self.parts.append(part)

	def add_moves(self, moves):
		"""What allocation runs gave: to a customer or an item when that was their beneficiary, or to an item and
		the customer who bought it."""
		names = defaultdict(set)
		for move in moves:
			names[move.holder_type].add(move.holder)
			if move.get("customer"):
				names["Customer"].add(move.customer)
		masters = {}
		for kind, fields in (
			("Customer", ["customer_name", "customer_group", "territory"]),
			("Item", ["item_name", "item_group", "brand"]),
		):
			for d in frappe.get_all(
				kind, filters={"name": ("in", list(names[kind]) or [""])}, fields=["name", *fields]
			):
				key = d.pop("name")
				masters[kind, key] = {"customer" if kind == "Customer" else "item_code": key, **d}
		for move in moves:
			holder = masters.get((move.holder_type, move.holder), {})
			if move.holder_type == "Item Group":
				holder = {"item_group": move.holder}
			if move.get("customer"):
				holder = {**holder, **masters.get(("Customer", move.customer), {})}
			# as they were at the approval; a run approved before 0.11.0 kept none, and takes them of today
			kept = {f: move.get(f) for f in management_lines.CLASSES if move.get(f)}
			holder = {**holder, **kept, "sales_channel": move.get("sales_channel")}
			detail = move.holder_type != COST_CENTER
			line = frappe._dict(move, name=None, posting_date=move.posting_date, rows=[])
			self.add(
				line,
				self.component(line),
				self.units(move.amount),
				RUN if detail else NONE,
				run=move.allocation_run,
				origin_cost_center=move.origin_cost_center,
				holder_type=move.holder_type,
				holder=move.holder,
				**holder,
			)


class SalesOfPeriod:
	"""The sales invoiced in the period, with everything posted for them until `as_of`."""

	def __init__(self, filters):
		self.filters = filters
		self.company = filters.company
		self.as_of = getdate(filters.as_of or today())
		self.allowed = permitted()

	def run(self):
		self.read_invoices()
		self.read_deliveries()
		engine = self.engine = Attribution(
			self.company,
			frappe.get_cached_value("Company", self.company, "default_currency"),
			(EVER, self.as_of),
		)
		vouchers = self.vouchers()
		self.uninvoiced = 0
		out = frappe._dict(
			parts=[], currency=frappe.get_cached_value("Company", self.company, "default_currency")
		)
		if vouchers:
			data = coverage.read(
				{
					"company": self.company,
					"from_date": EVER,
					"to_date": self.as_of,
					"statement": coverage.PL,
					"mapping": 0,
					"vouchers": vouchers,
				}
			)
			engine.add_lines(data.lines)
			out.update(restricted=data.restricted)
			found, engine.parts = engine.parts, []
			for part in found:
				self.assign(part)
			self.add_estimates()
		out.update(parts=engine.parts, uninvoiced=engine.money(self.uninvoiced), changed_runs=[], cut_runs=[])
		return out

	def read_invoices(self):
		where = "p.company = %(company)s and p.posting_date between %(from)s and %(to)s and (p.is_return = 0 or ifnull(p.return_against, '') = '')"
		period = {"company": self.company, "from": self.filters.from_date, "to": self.filters.to_date}
		names = frappe.db.sql_list(
			f"select p.name from `tabSales Invoice` p where p.docstatus = 1 and p.is_opening != 'Yes' and {where}",
			period,
		)
		self.sales = {row.name: row for row in sales_rows(INVOICE, "p.name", names)}
		self.returns = [
			row for row in sales_rows(INVOICE, "p.return_against", names) if row.posting_date <= self.as_of
		]
		by_invoice = defaultdict(list)
		for row in self.sales.values():
			by_invoice[row.parent].append(row)
		self.original = {name: name for name in self.sales}
		for row in self.returns:
			rows = by_invoice[row.return_against]
			self.original[row.name] = next(
				(r.name for r in rows if r.name == row.original_row),
				next((r.name for r in rows if r.item_code == row.item_code), rows[0].name),
			)

	def read_deliveries(self):
		"""Which part of each delivered row was invoiced, and by which invoice rows.

		The link is the delivery's row on the invoice, the invoice's row on the delivery, or else the sales
		order row both came from."""
		invoice_rows = [row for row in self.sales.values() if not row.is_return]
		unlinked = [r for r in invoice_rows if r.so_detail and not r.dn_detail and not r.update_stock]
		order_rows, orders = {r.so_detail for r in unlinked}, {r.sales_order for r in unlinked}

		def standing(row):
			return not row.is_return and row.posting_date <= self.as_of

		# looked up by whole documents, whose columns ERPNext indexes, then by row
		deliveries = {
			row.name: row
			for row in [
				*sales_rows(DELIVERY, "i.name", {r.dn_detail for r in invoice_rows if r.dn_detail}),
				*(
					r
					for r in sales_rows(DELIVERY, "i.against_sales_invoice", {r.parent for r in invoice_rows})
					if r.si_detail in self.sales
				),
				*(
					r
					for r in sales_rows(DELIVERY, "i.against_sales_order", orders)
					if r.so_detail in order_rows
				),
			]
			if standing(row)
		}
		linked = {
			r.name: r
			for r in [
				*sales_rows(INVOICE, "i.dn_detail", set(deliveries)),
				*(r for r in sales_rows(INVOICE, "i.sales_order", orders) if r.so_detail in order_rows),
			]
			if standing(r)
		}
		linked.update({row.name: row for row in invoice_rows})
		invoiced_directly = {r.dn_detail for r in linked.values() if r.dn_detail}
		from_invoice = {d.si_detail for d in deliveries.values() if d.si_detail}

		pools = defaultdict(
			lambda: frappe._dict(
				delivered=Fraction(0), returned=0, credited=0, invoiced=defaultdict(Fraction)
			)
		)
		self.pool_of = {}
		for d in deliveries.values():
			if d.si_detail:
				key = (INVOICE, d.si_detail)
			elif d.name in invoiced_directly:
				key = (DELIVERY, d.name)
			else:
				key = ("Sales Order", d.so_detail)
			self.pool_of[d.name] = pools[key]
			pools[key].delivered += quantity(d)
		pool_of_invoice_row = {}
		for s in linked.values():
			if s.dn_detail:
				key = (DELIVERY, s.dn_detail)
			elif s.name in from_invoice:
				key = (INVOICE, s.name)
			elif s.so_detail and not s.update_stock:
				key = ("Sales Order", s.so_detail)
			else:
				continue
			if key in pools:
				pools[key].invoiced[s.name] += quantity(s)
				pool_of_invoice_row[s.name] = pools[key]
		self.delivery_returns = [
			r for r in sales_rows(DELIVERY, "i.dn_detail", set(deliveries)) if r.posting_date <= self.as_of
		]
		for r in self.delivery_returns:
			self.pool_of[r.name] = self.pool_of[r.dn_detail]
			self.pool_of[r.name].returned += quantity(r)
		invoices = {linked[name].parent for name in pool_of_invoice_row}
		for r in sales_rows(INVOICE, "p.return_against", invoices):
			if r.original_row in pool_of_invoice_row and r.posting_date <= self.as_of:
				pool_of_invoice_row[r.original_row].credited += quantity(r)
		self.deliveries = {
			row.parent
			for row in [*deliveries.values(), *self.delivery_returns]
			if any(name in self.sales for name in self.pool_of[row.name].invoiced)
		}

	def vouchers(self):
		"""{voucher type: names} of all that can hold a Profit and Loss amount of these sales."""
		from controlling import settled  # as in Attribution

		out = defaultdict(set)
		out[INVOICE] = {row.parent for row in [*self.sales.values(), *self.returns]}
		out[DELIVERY] = set(self.deliveries)
		self.shipments = read_shipments(deliveries=self.deliveries)
		self.source_links = []
		for kind, names in (
			(INVOICE, out[INVOICE]),
			(DELIVERY, out[DELIVERY]),
			(SHIPMENT, set(self.shipments)),
		):
			self.source_links += in_batches(names, lambda batch, kind=kind: read_links(batch, kind))
		for link in self.source_links:
			out[link.source_type].add(link.source)
		for reference in in_batches(
			out[INVOICE], lambda batch: read_journal_references(batch, "a.reference_name")
		):
			out["Journal Entry"].add(reference.parent)
		for kind, names in settled.behind(self.company, out[INVOICE] | out[DELIVERY]).items():
			out[kind] |= names
		return {kind: names for kind, names in out.items() if names}

	def assign(self, part):
		"""Give a part to the invoice rows of these sales; drop what belongs to other sales."""
		row = part.row
		if not row:
			return
		if row.doctype == INVOICE:
			if row.name in self.original:
				self.keep(part, self.original[row.name], part.units)
			return
		pool = self.pool_of.get(row.name)
		if not pool:
			return
		invoiced = sum(pool.invoiced.values())
		if part.component in (COGS, SETTLED):
			# goods that came back without a credit note were not on an invoice yet
			open_quantity = pool.delivered - invoiced - max(0, pool.returned - pool.credited)
			whole = pool.delivered - pool.returned
		else:  # the service was used for all that left, whatever came back
			open_quantity, whole = pool.delivered - invoiced, pool.delivered
		left = min(Fraction(1), max(0, open_quantity) / whole) if whole > 0 else Fraction(0)
		weights = {name: quantity / invoiced * (1 - left) for name, quantity in pool.invoiced.items()}
		weights[""] = left
		for name, units in apportion(part.units, weights).items():
			if not name:
				self.uninvoiced += units if visible(row, self.allowed) else 0
			elif name in self.sales:
				self.keep(part, name, units)

	def keep(self, part, name, units):
		sale = self.sales[name]
		if units:
			copy = frappe._dict(part, units=units, amount=self.engine.money(units))
			copy.update(posting_date=sale.posting_date, document_type=INVOICE, document=sale.parent, row=sale)
			copy.update({f: sale[f] for f in DIMENSIONS if part[f] or f not in OF_ROW})
			self.engine.parts.append(copy)

	def add_estimates(self):
		"""Freight on the shipment and commission on the invoice, less what documents already cover."""
		engine = self.engine
		covered = defaultdict(Fraction)
		for link in self.source_links:
			if getdate(link.posting_date) > self.as_of or link.account not in engine.accounts:
				continue
			kind = engine.policy.of_line(link).component
			if kind not in (COMMISSION, FREIGHT):
				continue
			# a credit note or a reversal releases what it takes back
			covered[kind, link.target_type, link.target] += Fraction(str(link.covers or 0)) * (
				-1 if link.amount < 0 else 1
			)
		engine.shipments = self.shipments
		missing = {d for names in self.shipments.values() for d in names} - {
			name for kind, name in engine.rows if kind == DELIVERY
		}
		engine.load_rows({DELIVERY: missing})
		line = frappe._dict(rows=[])
		for name, deliveries in self.shipments.items():
			for row, units, method in engine.divide(SHIPMENT, name, engine.units(deliveries.amount), FREIGHT):
				if not row:
					continue
				left = 100 - covered[FREIGHT, SHIPMENT, name] - covered[FREIGHT, DELIVERY, row.parent]
				if left > 0:
					engine.add(line, FREIGHT, round(units * min(left, 100) / 100), method, row)
		found, engine.parts = engine.parts, []
		before = [part for part in found if part.gl_entry]
		for part in found:
			if not part.gl_entry:
				self.assign(part)
		for part in engine.parts:
			left = 100 - covered[FREIGHT, INVOICE, part.document]
			part.units = round(part.units * min(max(left, 0), 100) / 100)
			part.amount = engine.money(part.units)
		engine.parts = before + [part for part in engine.parts if part.units]

		commission, rows = defaultdict(int), defaultdict(list)
		seen = set()
		for row in [*self.sales.values(), *self.returns]:
			sale = self.sales[self.original[row.name]]
			if row.parent not in seen:
				seen.add(row.parent)
				commission[sale.parent] += engine.units(row.total_commission)
			if row.name in self.sales:
				rows[row.parent].append(row)
		for name, units in commission.items():
			left = 100 - covered[COMMISSION, INVOICE, name]
			if units > 0 and left > 0:
				payable = [row for row in rows[name] if row.grant_commission] or rows[name]
				for row, part in by_amount(payable, round(units * min(left, 100) / 100)):
					engine.add(line, COMMISSION, part, VALUE, row, posting_date=row.posting_date)
		for part in engine.parts:
			if not part.gl_entry:
				part.method, part.estimate = ESTIMATE, 1


def quantity(row):
	return Fraction(str(abs(flt(row.stock_qty))))


def by_amount(rows, units):
	"""Divide by net amount; by quantity when the rows are free of charge."""
	for field in ("base_net_amount", "stock_qty"):
		weights = {i: Fraction(str(abs(flt(row[field])))) for i, row in enumerate(rows)}
		if sum(weights.values()):
			return [(rows[i], part) for i, part in apportion(units, weights).items()]
	return []


def in_batches(names, reader):
	names = sorted({name for name in names if name})
	out = []
	for start in range(0, len(names), coverage.BATCH):
		out += reader(names[start : start + coverage.BATCH])
	return out


def sales_rows(kind, field, names):
	"""Item rows of submitted invoices or deliveries, with what the analysis needs of their document."""
	item = frappe.get_meta(f"{kind} Item")
	original = ""
	if kind == INVOICE:
		# older ERPNext 15 does not keep the row's share of the document discount
		shared = "i.distributed_discount_amount" if item.has_field("distributed_discount_amount") else "0"
		original = f"left join `tab{kind} Item` o on o.name = i.sales_invoice_item"
		extra = f"""i.sales_invoice_item original_row, i.cost_center sales_cost_center,
			o.cost_center original_cost_center, i.sales_order, p.update_stock, p.total_commission, i.grant_commission,
			i.discount_account, p.additional_discount_account, p.conversion_rate, i.base_amount,
			i.discount_amount * i.qty row_discount, {shared} shared_discount"""
	else:
		extra = "i.si_detail, i.cost_center sales_cost_center, null original_cost_center"
	channel, sold = channels.columns(kind)
	rows = in_batches(
		names,
		lambda batch: frappe.db.sql(
			f"""select i.name, i.parent, p.company, p.posting_date, p.is_return, p.return_against, p.customer,
				p.customer_name, p.customer_group, p.territory, i.item_code, i.item_name, i.item_group,
				i.stock_qty, i.stock_uom, i.base_net_amount, i.total_weight, i.weight_uom, i.dn_detail,
				i.so_detail, i.brand, {channel}, {extra}
			from `tab{kind} Item` i join `tab{kind}` p on p.name = i.parent {original} {sold}
			where p.docstatus = 1 and {field} in %s order by i.parent, i.idx""",
			(batch,),
			as_dict=True,
		),
	)
	for row in rows:
		row.doctype = kind
		row.discount = row_discount(row) if kind == INVOICE else 0
	return rows


def row_discount(row):
	"""The row's own discount and its share of the document's, in company currency and without tax."""
	shared = flt(row.shared_discount) * flt(row.conversion_rate)
	taxed = flt(row.base_amount) - shared
	without_tax = flt(row.base_net_amount) / taxed if taxed else 1
	return (flt(row.row_discount) * flt(row.conversion_rate) + shared) * without_tax


def stock_values(vouchers):
	"""{document row: cost of the goods that left}, from the stock ledger."""
	out = {}
	for kind in (INVOICE, DELIVERY):
		for row in in_batches(
			vouchers.get(kind, ()),
			lambda batch, kind=kind: frappe.db.sql(
				"""select voucher_detail_no name, -sum(stock_value_difference) value from `tabStock Ledger Entry`
				where voucher_type = %s and voucher_no in %s and is_cancelled = 0 group by voucher_detail_no""",
				(kind, batch),
				as_dict=True,
			),
		):
			out[row.name] = row.value
	return out


def read_links(names, target_type=None):
	"""Sales Cost Links by their source row, or by their target, whose source is still submitted."""
	where = "l.target_type = %(type)s and l.target" if target_type else "l.source_row"
	return frappe.db.sql(
		f"""select l.name, l.source_type, l.source, l.source_row, l.target_type, l.target, l.share, l.covers,
			l.account, l.amount, coalesce(pi.posting_date, je.posting_date) posting_date,
			coalesce(pii.cost_center, ptc.cost_center, jea.cost_center) cost_center
		from `tab{LINK}` l
		left join `tabPurchase Invoice` pi on l.source_type = 'Purchase Invoice' and pi.name = l.source
		left join `tabJournal Entry` je on l.source_type = 'Journal Entry' and je.name = l.source
		left join `tabPurchase Invoice Item` pii on pii.name = l.source_row and pii.parent = pi.name
		left join `tabPurchase Taxes and Charges` ptc on ptc.name = l.source_row and ptc.parent = pi.name
		left join `tabJournal Entry Account` jea on jea.name = l.source_row and jea.parent = je.name
		where coalesce(pi.docstatus, je.docstatus) = 1 and {where} in %(names)s order by l.name""",
		{"type": target_type, "names": names},
		as_dict=True,
	)


def read_journal_references(names, field="a.parent"):
	"""Journal rows ERPNext itself ties to an invoice, such as deferred revenue."""
	return frappe.db.sql(
		f"""select a.name, a.parent, a.reference_name, a.reference_detail_no
		from `tabJournal Entry Account` a join `tabAccount` c on c.name = a.account
		where a.docstatus = 1 and a.reference_type = 'Sales Invoice' and c.report_type = %s and {field} in %s""",
		(coverage.PL, names),
		as_dict=True,
	)


class Deliveries(set):
	"""Delivery notes of one shipment, with the freight agreed for it."""

	amount = 0


def read_shipments(shipments=None, deliveries=None):
	"""{shipment: Deliveries}. From deliveries: the whole of every shipment they are in."""
	if deliveries is not None:
		shipments = {
			row.parent
			for row in in_batches(
				deliveries,
				lambda batch: frappe.db.sql(
					"select parent from `tabShipment Delivery Note` where delivery_note in %s and docstatus = 1",
					(batch,),
					as_dict=True,
				),
			)
		}
	out = {}
	for row in in_batches(
		shipments,
		lambda batch: frappe.db.sql(
			"""select p.name, p.shipment_amount, d.delivery_note
			from `tabShipment` p join `tabShipment Delivery Note` d on d.parent = p.name
			where p.docstatus = 1 and p.name in %s""",
			(batch,),
			as_dict=True,
		),
	):
		out.setdefault(row.name, Deliveries()).add(row.delivery_note)
		out[row.name].amount = flt(row.shipment_amount)
	return out
