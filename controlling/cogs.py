"""What the cost of goods sold is made of. Reads only: every amount is the stock ledger's own.

Each item's stock is followed from its first entry, in the ledger's order, together with what its value is made of:
the materials used by the entry that made it, the cost loaded on it, or its purchase. Goods that leave take the
parts of what they left from: of the average, of the first or last layers, or of their own batch, as the item is
valued. A month's production is never applied to goods made before it.

A Production Cost Settlement changes what goods are worth, not what they are: they keep their parts and their maker, and
the difference is a part of its own beside the cost it completes, see settled.part_of.

What the documents do not prove, such as an opening balance, a count or a loading without evidence, stays under
Unidentified with its value. The parts always add up to the ledger."""

from collections import defaultdict, deque

import frappe
from frappe.utils import flt

from controlling import coverage, production, settled

RAW, PURCHASED, UNIDENTIFIED = "Raw Material", "Purchased Goods", "Unidentified COGS"
MAKING = ("Manufacture", "Repack")
USING = "Material Consumption for Manufacture"
BATCH = 1000
LIMIT = 300000  # ledger entries one reading follows; more would hold the site for minutes
CENT = 0.0051
LEAVING = ("Delivery Note", "Sales Invoice", "Stock Entry")


class TooMany(Exception):
	pass


def trace(company, to_date, items):
	"""{sold: {document row: Sold}, stock: {(item, warehouse): {part: amount}}} of the items until the date.

	A Sold has `parts`, {part: amount}, positive for goods that left and negative for goods that came back, `entries`
	of the stock ledger, each once, `batch`, the batches that physically left, and `unbatched` when some are of none.
	What the amount came from is told apart: `made_by`, the stock entries that made the goods whose value it is, `of`,
	their batches, None standing for goods of no batch, and `unproven` when part of it came from no stock that is known.
	See source_of. `at_nothing` are the entries that left at no value a stock that had one. Raises TooMany."""
	return Trace(company, to_date, items).run()


ONE, MIXED, UNPROVEN = "SINGLE", "MIXED", "UNPROVEN"


def source_of(goods):
	"""(what the cost of the goods came from, its batch, the entry that made it). Goods that share one value have a cost
	of them all: the batch on the delivery says which of them left, not whose cost it is. A batch or an entry is named
	only when it is the only one whose value this can be."""
	if goods.unproven or not goods.made_by:
		return UNPROVEN, None, None
	batch = next(iter(goods.of)) if len(goods.of) == 1 else None
	maker = next(iter(goods.made_by)) if len(goods.made_by) == 1 else None
	return ONE if batch or maker else MIXED, batch, maker


def left_at_nothing(company, from_date, to_date):
	"""(entries of the period that took goods at no value out of a stock that had one, whether that could be checked).

	The cost of such goods is missing from the ledger, whatever agrees with it. ERPNext v15.62.0 does so when it picks the
	batches itself: it values the entry before their bundle is made. Goods whose stock is worth nothing are none of them."""
	found = frappe.db.sql(
		"""select name, item_code, warehouse, voucher_type, voucher_no, voucher_detail_no, posting_date
		from `tabStock Ledger Entry` where company = %s and posting_date between %s and %s and is_cancelled = 0
			and actual_qty < 0 and abs(stock_value_difference) < %s and voucher_type in %s
		order by posting_date, voucher_no, name""",
		(company, from_date, to_date, CENT, LEAVING),
		as_dict=True,
	)
	if not found:
		return [], True
	try:
		wrong = set(trace(company, to_date, {row.item_code for row in found}).at_nothing)
	except TooMany:
		return found, False
	return [row for row in found if row.name in wrong], True


class Trace:
	def __init__(self, company, to_date, items):
		self.company, self.to_date = company, to_date
		self.followed = set(items)
		self.pools = {}
		self.sold = defaultdict(
			lambda: frappe._dict(parts=defaultdict(float), entries=[], made_by=set(), batch=set(), of=set())
		)
		# document row: {(item, batch or serial number with a value of its own): what its goods were made of when they
		# left, and who made them}, for the other side of a transfer and for a return
		self.at_nothing = []  # entries that took goods of some value out of a stock at none
		self.moved = defaultdict(dict)
		self.used = defaultdict(lambda: defaultdict(float))  # stock entry or work order: materials used
		self.valued = {}  # what settlements added to a stock, see difference()

	def run(self):
		if self.followed:
			self.find_makers()
			for entry in self.read_ledger():
				self.step(entry)
		stock = defaultdict(lambda: defaultdict(float))
		for (item, warehouse, _batch), pool in self.pools.items():
			for part, amount in pool.total().items():
				stock[item, warehouse][part] += amount
		return frappe._dict(sold=self.sold, stock=stock, at_nothing=self.at_nothing)

	# what made the goods

	def find_makers(self):
		"""The entries that made the items, and the same for the materials that were made themselves."""
		self.entries = {}  # stock entry: purpose, work order
		waiting = set(self.followed)
		while waiting:
			made = self.query(
				"""select distinct s.name, s.purpose, s.work_order from `tabStock Entry Detail` d
				join `tabStock Entry` s on s.name = d.parent
				where s.docstatus = 1 and s.company = %(company)s and s.posting_date <= %(to_date)s
					and s.purpose in %(making)s and ifnull(d.t_warehouse, '') != '' and d.item_code in %(names)s""",
				waiting,
				making=MAKING,
			)
			new = {row.name: row for row in made if row.name not in self.entries}
			orders = {row.work_order for row in new.values() if row.work_order}
			for row in self.query(
				"""select name, purpose, work_order from `tabStock Entry` where docstatus = 1
				and purpose = %(using)s and work_order in %(names)s and posting_date <= %(to_date)s""",
				orders,
				using=USING,
			):
				new.setdefault(row.name, row)
			self.entries.update(new)
			taken = self.query(
				"""select distinct item_code from `tabStock Entry Detail`
				where parent in %(names)s and ifnull(s_warehouse, '') != ''""",
				new,
			)
			waiting = {row.item_code for row in taken} - self.followed
			if waiting:  # only those that were made here; the others are what they were bought as
				waiting = {
					row.item_code
					for row in self.query(
						"""select distinct d.item_code from `tabStock Entry Detail` d
						join `tabStock Entry` s on s.name = d.parent and s.docstatus = 1 and s.purpose in %(making)s
						where d.item_code in %(names)s and ifnull(d.t_warehouse, '') != ''
							and s.company = %(company)s and s.posting_date <= %(to_date)s""",
						waiting,
						making=MAKING,
					)
				}
			self.followed |= waiting
		self.rows = {
			row.name: row
			for row in self.query(
				"""select name, parent, basic_amount, additional_cost from `tabStock Entry Detail`
				where parent in %(names)s and ifnull(t_warehouse, '') != ''""",
				self.entries,
			)
		}
		self.read_loading()

	def read_loading(self):
		"""{stock entry: {part: amount}} of its additional costs."""
		self.loaded = defaultdict(lambda: defaultdict(float))
		if not self.entries:
			return
		totals = {
			row.name: flt(row.amount)
			for row in self.query(
				"""select parent name, sum(base_amount) amount from `tabLanded Cost Taxes and Charges`
				where parenttype = 'Stock Entry' and parent in %(names)s group by parent""",
				self.entries,
			)
		}
		cells, _rates = production.loading_cells(set(totals), self.company)
		unit = 10 ** coverage.currency_precision(
			frappe.get_cached_value("Company", self.company, "default_currency")
		)
		for name, total in totals.items():
			parts = self.loaded[name]
			for (_center, component), amount in cells.get(name, {}).items():
				parts[component or UNIDENTIFIED] += float(amount) / unit
			left = total - sum(parts.values())
			if abs(left) > CENT:
				parts[UNIDENTIFIED] += left

	# the ledger

	def query(self, sql, names, **values):
		names, out = sorted(names), []
		values = {"company": self.company, "to_date": self.to_date, **values}
		for start in range(0, len(names), BATCH):
			out += frappe.db.sql(sql, {**values, "names": names[start : start + BATCH]}, as_dict=True)
		return out

	def read_ledger(self):
		"""The entries of the items followed, and those of the materials their makers used, in the ledger's order."""
		fields = """name, item_code, warehouse, voucher_type, voucher_no, voucher_detail_no, actual_qty, batch_no,
			stock_value_difference, posting_datetime, creation, serial_and_batch_bundle bundle"""
		where = "is_cancelled = 0 and company = %(company)s and posting_date <= %(to_date)s"
		count = self.query(
			f"select count(*) n from `tabStock Ledger Entry` where {where} and item_code in %(names)s",
			self.followed,
		)
		if sum(row.n for row in count) > LIMIT:
			raise TooMany
		found = {
			row.name: row
			for sql, names in (
				("item_code in %(names)s", self.followed),
				("voucher_type = 'Stock Entry' and voucher_no in %(names)s", self.entries),
			)
			for row in self.query(
				f"select {fields} from `tabStock Ledger Entry` where {where} and {sql}", names
			)
		}
		self.valued = {
			key: {settled.part_of(component): amount for component, amount in parts.items()}
			for key, parts in settled.on_stock(
				{row.voucher_no for row in found.values() if row.voucher_type == "Stock Reconciliation"}
			).items()
		}
		self.read_items({row.item_code for row in found.values()})
		self.read_returns(found.values())
		self.read_batches(found.values())
		return sorted(found.values(), key=lambda row: (row.posting_datetime, row.creation, row.name))

	def read_items(self, items):
		default = frappe.db.get_single_value("Stock Settings", "valuation_method") or "FIFO"
		groups = {}
		for group in frappe.get_all(
			"Item Group",
			fields=["name", "parent_item_group", "controlling_material_component"],
			order_by="lft",  # a parent before its children
			limit=0,
		):
			groups[group.name] = group.controlling_material_component or groups.get(group.parent_item_group)
		self.method, self.material = {}, {}
		for row in self.query(
			"select name, valuation_method, item_group from `tabItem` where name in %(names)s", items
		):
			self.method[row.name] = row.valuation_method or default
			self.material[row.name] = groups.get(row.item_group) or RAW

	def read_returns(self, entries):
		"""{row of a return: the row it returns}"""
		self.returns = {}
		for kind, field in (("Delivery Note", "dn_detail"), ("Sales Invoice", "sales_invoice_item")):
			names = {e.voucher_detail_no for e in entries if e.voucher_type == kind and e.actual_qty > 0}
			for row in self.query(
				f"select name, {field} sold from `tab{kind} Item` where name in %(names)s", names
			):
				self.returns[row.name] = row.sold

	def read_batches(self, entries):
		self.bundles = defaultdict(list)
		for row in self.query(
			"""select parent, batch_no, serial_no, qty, stock_value_difference value
			from `tabSerial and Batch Entry` where parent in %(names)s order by parent, idx""",
			{e.bundle for e in entries if e.bundle},
		):
			self.bundles[row.parent].append(row)
		names = {row.batch_no for rows in self.bundles.values() for row in rows} | {
			e.batch_no for e in entries
		}
		self.own_value = {
			row.name
			for row in self.query(
				"select name from `tabBatch` where use_batchwise_valuation = 1 and name in %(names)s",
				names - {None, ""},
			)
		}

	def split(self, entry):
		"""[(batch or serial number that has a value of its own, quantity, value, batches)] of an entry. Batches that share
		one value are one part of it: how much of each left is known, what each of them cost is not."""
		value, qty = flt(entry.stock_value_difference), flt(entry.actual_qty)
		rows = self.bundles.get(entry.bundle) if entry.bundle else None
		if not rows:
			own = entry.batch_no if entry.batch_no in self.own_value else None
			return [(own, qty, value, {entry.batch_no} - {None, ""})]
		parts = defaultdict(lambda: [0.0, 0.0, set()])
		sign = 1 if qty >= 0 else -1
		for row in rows:
			own = row.serial_no or (row.batch_no if row.batch_no in self.own_value else None)
			parts[own][0] += sign * abs(flt(row.qty))
			parts[own][1] += flt(row.value)
			parts[own][2] |= {row.batch_no} - {None, ""}
		total = sum(part[1] for part in parts.values())
		if total != value:  # the value is the entry's; the bundle only says of which batches
			whole = sum(abs(part[0]) for part in parts.values())
			for part in parts.values():
				part[1] = value * (part[1] / total if total else abs(part[0]) / whole if whole else 0)
		return [(own, *part) for own, part in parts.items()]

	def step(self, entry):
		if entry.item_code not in self.followed:
			if entry.actual_qty < 0:  # a material as it was bought
				self.use(entry, {self.material.get(entry.item_code, RAW): -flt(entry.stock_value_difference)})
			return
		for own, qty, value, batches in self.split(entry):
			key = (entry.item_code, entry.warehouse, own)
			pool = self.pools.get(key)
			if not pool:
				layered = own is None and self.method.get(entry.item_code) != "Moving Average"
				pool = self.pools[key] = Pool(self.method[entry.item_code] if layered else None)
			if qty > 0:
				parts, made_by, of = self.origin(entry, value, own, batches)
				pool.put(qty, parts, made_by, of)
				if entry.voucher_detail_no in self.returns:
					self.sell(entry, {part: -amount for part, amount in parts.items()}, made_by, batches, of)
			elif qty < 0:
				parts, made_by, of = pool.take(-qty, -value)
				if abs(value) <= CENT < pool.worth:
					self.at_nothing.append(entry.name)
				gone, makers, theirs = self.moved[entry.voucher_detail_no].setdefault(
					(entry.item_code, own), (defaultdict(float), set(), set())
				)
				add(gone, parts)
				makers |= made_by
				theirs |= of
				self.use(entry, parts)
				if entry.voucher_type in ("Sales Invoice", "Delivery Note"):
					self.sell(entry, parts, made_by, batches, of)
			elif value:
				pool.revalue(value, self.difference(entry, value))

	def difference(self, entry, value):
		"""{part: amount} of what a settlement added to the stock with this document of its own; {} for any other."""
		found = self.valued.get((entry.voucher_no, entry.item_code, entry.warehouse))
		if not found or abs(value) <= CENT:
			return {}
		left = value - sum(found.values())
		if abs(left) > CENT:
			return complete(found, value)
		largest = max(found, key=lambda part: (abs(found[part]), part))
		return {**found, largest: found[largest] + left}

	def use(self, entry, parts):
		maker = entry.voucher_type == "Stock Entry" and self.entries.get(entry.voucher_no)
		if maker:
			whole = maker.work_order if maker.purpose == USING and maker.work_order else entry.voucher_no
			add(self.used[whole], parts)

	def sell(self, entry, parts, made_by, batches, of=()):
		sale = self.sold[entry.voucher_detail_no]
		add(sale.parts, parts)
		if entry.name not in sale.entries:
			sale.entries.append(entry.name)
		sale.made_by |= made_by
		sale.of |= set(of) or {None}
		if not made_by:
			sale.unproven = True
		sale.batch |= batches
		if not batches:
			sale.unbatched = True

	def left(self, row, item, own=None):
		"""What the goods of a document row were made of when they left, who made them, and the batches of those: of the
		same batch or serial number when it has a value of its own and left there, else all of the item."""
		gone = {key: found for key, found in self.moved[row].items() if key[0] == item}
		parts, made_by, of = defaultdict(float), set(), set()
		for found, makers, theirs in [gone[item, own]] if (item, own) in gone else gone.values():
			add(parts, found)
			made_by |= makers
			of |= theirs
		return parts, made_by, of

	def origin(self, entry, value, own, batches):
		"""({part: amount}, the stock entries that made them, their batches) of goods that came in, adding up to the
		value. batches: those of this entry, which are the goods' own but for what came from elsewhere."""
		new = batches or {None}
		if entry.voucher_type == "Stock Entry":
			maker, row = self.entries.get(entry.voucher_no), self.rows.get(entry.voucher_detail_no)
			if maker and row and maker.purpose in MAKING:
				materials = defaultdict(float, self.used.get(entry.voucher_no, {}))
				for part, amount in self.used.get(maker.work_order, {}).items() if maker.work_order else ():
					materials[part] += amount
				share = value / (flt(row.basic_amount) + flt(row.additional_cost) or 1)
				if abs(share - 1) * abs(value) <= CENT:
					share = 1
				parts = scaled(materials, flt(row.basic_amount) * min(share, 1))
				for part, amount in scaled(
					self.loaded[entry.voucher_no], flt(row.additional_cost) * min(share, 1)
				).items():
					parts[part] += amount
				return complete(parts, value), {entry.voucher_no}, new
			if entry.voucher_detail_no in self.moved:  # the other side of a transfer
				parts, made_by, of = self.left(entry.voucher_detail_no, entry.item_code, own)
				if own and abs(sum(parts.values()) - value) > CENT:
					# several batches in one row: ERPNext brings them in at one rate, so each has the mix of the row
					parts, made_by, of = self.left(entry.voucher_detail_no, entry.item_code)
					whole = flt(entry.stock_value_difference)
					parts = scaled(complete(limited(parts, whole), whole), value)
				return complete(limited(parts, value), value), made_by, of
		elif entry.voucher_type in ("Purchase Receipt", "Purchase Invoice"):
			return {PURCHASED: value}, {entry.voucher_no}, new
		elif (entry.voucher_no, entry.item_code, entry.warehouse) in self.valued:
			# ERPNext takes goods in batches out and brings the same ones in at their new value
			parts, made_by, of = self.left(entry.voucher_detail_no, entry.item_code, own)
			for part, amount in self.difference(entry, value - sum(parts.values())).items():
				parts[part] += amount
			return complete(parts, value), made_by, of
		elif self.returns.get(entry.voucher_detail_no) in self.moved:
			parts, made_by, of = self.left(self.returns[entry.voucher_detail_no], entry.item_code, own)
			return complete(scaled(parts, value), value), made_by, of
		return {UNIDENTIFIED: value}, {entry.voucher_no}, new


class Pool:
	"""The stock of an item in a warehouse, or of one batch of it. method: None for an average of all, else FIFO or
	LIFO. A layer is [quantity, {part: value}, entries that made it, their batches]."""

	def __init__(self, method=None):
		self.method = method
		self.layers = deque()
		self.worth = 0  # what the goods last taken were worth here, whatever the ledger took for them

	def total(self):
		out = defaultdict(float)
		for _qty, parts, *_whose in self.layers:
			for part, amount in parts.items():
				out[part] += amount
		return out

	def put(self, qty, parts, made_by, of=()):
		if self.layers and not self.method:
			layer = self.layers[0]
			if layer[0] <= 1e-9 and not any(abs(amount) > CENT for amount in layer[1].values()):
				layer[2], layer[3] = set(), set()  # empty: what comes now has nothing of what was before
				layer[1].clear()
			layer[0] += qty
			layer[2] |= made_by
			layer[3] |= set(of)
			for part, amount in parts.items():
				layer[1][part] += amount
		else:
			self.layers.append([qty, defaultdict(float, parts), set(made_by), set(of)])

	def revalue(self, value, parts=None):
		"""parts: what the value is for, where a document says it."""
		if not self.layers:
			self.put(0, {}, set())
		for part, amount in (parts or {UNIDENTIFIED: value}).items():
			self.layers[-1][1][part] += amount

	def take(self, qty, value):
		"""({part: amount} adding up to the value, the entries that made them, their batches). The stock keeps the rest."""
		out, made_by, of = defaultdict(float), set(), set()
		left = qty
		while left > 1e-9 and self.layers:
			layer = self.layers[-1 if self.method == "LIFO" else 0]
			if layer[0] <= 1e-9:
				if len(self.layers) == 1:
					break
				self.carry(layer)
				continue
			share = min(left / layer[0], 1)
			for part in list(layer[1]):
				amount = layer[1][part] * share
				out[part] += amount
				layer[1][part] -= amount
			made_by |= layer[2]
			of |= layer[3]
			left -= layer[0] * share
			layer[0] *= 1 - share
			if share == 1 and len(self.layers) > 1:
				self.carry(layer)
		self.worth = known = sum(out.values())
		proven = left <= 1e-9 and all(amount >= -CENT for amount in completed(out).values())
		parts = limited(out, value) if proven else {}
		parts = complete(parts, value)
		# the ledger says what the stock is worth, so what it took above or below goes back to what is left
		back = {part: out.get(part, 0) - parts.get(part, 0) for part in {*out, *parts}}
		if any(abs(amount) > 1e-9 for amount in back.values()):
			if not self.layers:
				self.put(0, {}, set())
			rest = self.layers[-1 if self.method == "LIFO" else 0]
			if left > 1e-9:
				rest[0] -= left  # sold before it came in
			for part, amount in back.items():
				rest[1][part] += amount
		elif left > 1e-9:
			if not self.layers:
				self.put(0, {}, set())
			self.layers[0][0] -= left
		return (parts, made_by, of) if known and proven else (parts, set(), set())

	def carry(self, layer):
		"""Drop an empty layer; cents left in it stay in the stock."""
		self.layers.pop() if layer is self.layers[-1] else self.layers.popleft()
		for part, amount in layer[1].items():
			if abs(amount) > 1e-9:
				self.layers[0][1][part] += amount


def add(whole, parts):
	for part, amount in parts.items():
		whole[part] += amount


def completed(parts):
	"""Each cost with what a settlement added to it or, where the rate had put too much on the goods, took off it."""
	out = defaultdict(float)
	for part, amount in parts.items():
		out[part.removesuffix(settled.PART)] += amount
	return out


def scaled(parts, value):
	"""The same proportions adding up to the value; nothing when there are none."""
	whole = sum(parts.values())
	out = defaultdict(float)
	if whole and all(amount * whole >= 0 for amount in completed(parts).values() if abs(amount) > CENT):
		for part, amount in parts.items():
			if amount:
				out[part] = amount / whole * value
	return out


def limited(parts, value):
	"""The parts as they are when they fit in the value, or are off by the rounding of an entry; in proportion when
	the ledger took less."""
	whole = sum(parts.values())
	if whole > value or abs(whole - value) <= max(CENT, abs(value) * 1e-6):
		return scaled(parts, value)
	return defaultdict(float, parts)


def complete(parts, value):
	"""With the part of the value that nothing explains."""
	left = value - sum(parts.values())
	if abs(left) > 1e-7:
		parts = defaultdict(float, parts)
		parts[UNIDENTIFIED] += left
	return parts
