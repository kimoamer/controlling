"""One row that takes goods of more than one batch: a Serial and Batch Bundle of A and B behind one entry of the stock
ledger. The value is the entry's; the batches only say where its goods were, and never what each of them cost.

The goods are 70 of materials and 30 of electricity in every 100, 10 each, unless a test says otherwise."""

from collections import defaultdict
from itertools import count

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt

from controlling import cogs
from controlling.api import epm_v1
from controlling.tests import sales
from controlling.tests import test_loading_compatibility as hand

COMPANY, ABBR = "_Test Batch Trace", "TBTR"
JAN = hand.JAN
SETTINGS = {  # of the sample of the company that asked
	"do_not_use_batchwise_valuation": 1,
	"pick_serial_and_batch_based_on": "FIFO",
	"auto_create_serial_and_batch_bundle_for_outward": 1,
	"use_serial_batch_fields": 1,
	"allow_negative_stock": 0,
}
NUMBERS = count(1)


class Batches(hand.HandLoading):
	company, abbr = COMPANY, ABBR

	@classmethod
	def setUpClass(cls):
		FrappeTestCase.setUpClass.__func__(cls)
		hand.build(COMPANY, ABBR)

	def setUp(self):
		super().setUp()
		for field, value in SETTINGS.items():
			frappe.db.set_single_value("Stock Settings", field, value)
		self.finished = self.name("Finished Goods")

	def item(self, own_value=False, method="Moving Average", **fields):
		"""own_value: each batch keeps a value of its own. ERPNext writes it on the batch, once."""
		self.own_value = own_value
		frappe.db.set_single_value("Stock Settings", "do_not_use_batchwise_valuation", int(not own_value))
		code = f"_TBT Item {next(NUMBERS)}"
		fields = fields or {"has_batch_no": 1}
		frappe.get_doc(
			doctype="Item",
			item_code=code,
			item_group="All Item Groups",
			stock_uom="Nos",
			valuation_method=method,
			**fields,
		).insert()
		return code

	def batch(self, item, title):
		name = f"{item} {title}"
		if not frappe.db.exists("Batch", name):
			frappe.get_doc(doctype="Batch", batch_id=name, item=item).insert()
			self.assertEqual(
				frappe.db.get_value("Batch", name, "use_batchwise_valuation"), int(self.own_value), name
			)
		return name

	def make(self, item, title, qty=100, raw=700, power=300, date="2027-01-05", **row):
		"""A batch of `qty` with its own entry, its power proven by a paper."""
		sales.receive(self.company, add_days(date, -1), "_THL Leaves", qty, raw / qty)
		entry = sales.document(
			"Stock Entry",
			self.company,
			date,
			stock_entry_type="Manufacture",
			items=[
				{"item_code": "_THL Leaves", "qty": qty, "s_warehouse": self.name("Stores")},
				{
					"item_code": item,
					"qty": qty,
					"t_warehouse": self.finished,
					"is_finished_item": 1,
					"cost_center": self.name(hand.MAKING),
					"use_serial_batch_fields": 1,
					**({"batch_no": self.batch(item, title)} if title else {}),
					**row,
				},
			],
			additional_costs=[
				{"expense_account": self.name(hand.LOADED), "description": "Power", "amount": power}
			]
			if power
			else [],
		)
		if power:
			self.prove((entry, 0, power))
		return entry

	def two(self, first=("A", 100, 700, 300), second=("B", 100, 700, 300), **fields):
		"""An item of two batches: (name, quantity, materials, power) of each."""
		item = self.item(**fields)
		self.made = [
			self.make(item, *first, date="2027-01-05"),
			self.make(item, *second, date="2027-01-07"),  # its materials come after those of the first left
		]
		return item

	def bundle(self, item, amounts, warehouse=None, kind="Sales Invoice", way=-1, **fields):
		"""amounts: [(batch, quantity)] in the order they are to be stored in."""
		return (
			frappe.get_doc(
				doctype="Serial and Batch Bundle",
				company=self.company,
				item_code=item,
				warehouse=warehouse or self.finished,
				type_of_transaction="Outward" if way < 0 else "Inward",
				voucher_type=kind,
				posting_date="2027-01-20",
				posting_time="12:00:00",
				has_batch_no=1,
				entries=[
					{
						"batch_no": self.batch(item, title),
						"qty": way * qty,
						"warehouse": warehouse or self.finished,
					}
					for title, qty in amounts
				],
				**fields,
			)
			.insert()
			.name
		)

	def sell(self, item, amounts, date="2027-01-20", kind="Sales Invoice", warehouse=None):
		"""One row, whose bundle has the batches in the order given."""
		return sales.document(
			kind,
			self.company,
			date,
			customer="_THL Buyer",
			**({"update_stock": 1} if kind == "Sales Invoice" else {}),
			items=[
				{
					"item_code": item,
					"qty": sum(qty for _title, qty in amounts),
					"rate": 30,
					"warehouse": warehouse or self.finished,
					"cost_center": self.name(hand.SELLING),
					"serial_and_batch_bundle": self.bundle(item, amounts, warehouse, kind),
				}
			],
		)

	def give_back(self, doc, amounts, date="2027-01-22"):
		from erpnext.controllers.sales_and_purchase_return import make_return_doc

		back = make_return_doc(doc.doctype, doc.name)
		back.update({"posting_date": date, "set_posting_time": 1})
		(row,) = back.items
		row.qty = -sum(qty for _title, qty in amounts)
		row.serial_and_batch_bundle = self.bundle(
			doc.items[0].item_code,
			amounts,
			row.warehouse,
			doc.doctype,
			way=1,
			returned_against=doc.items[0].name,
		)
		return back.insert().submit()

	def move(self, item, amounts):
		doc = sales.document(
			"Stock Entry",
			self.company,
			"2027-01-08",
			stock_entry_type="Material Transfer",
			items=[
				{
					"item_code": item,
					"qty": sum(qty for _title, qty in amounts),
					"s_warehouse": self.finished,
					"t_warehouse": self.name("Stores"),
					"serial_and_batch_bundle": self.bundle(item, amounts, kind="Stock Entry"),
				}
			],
		)
		return frappe.get_all("Stock Ledger Entry", {"voucher_no": doc.name, "is_cancelled": 0})

	def entry(self, doc):
		"""The one entry of the stock ledger behind the row of the document."""
		found = frappe.get_all(
			"Stock Ledger Entry",
			{"voucher_no": doc.name, "voucher_detail_no": doc.items[0].name, "is_cancelled": 0},
			["name", "actual_qty", "stock_value_difference", "serial_and_batch_bundle"],
		)
		self.assertEqual(len(found), 1)
		return found[0]

	def stored(self, doc):
		"""[(batch, quantity)] of the row's bundle, in the order ERPNext keeps."""
		return [
			(row.batch_no.rsplit(" ", 1)[1], abs(row.qty))
			for row in frappe.get_all(
				"Serial and Batch Entry",
				{"parent": self.entry(doc).serial_and_batch_bundle},
				["batch_no", "qty"],
				order_by="idx",
			)
		]

	def trace(self, item):
		"""The goods sold and the stock, whose value in each warehouse must be the ledger's."""
		found = cogs.trace(self.company, JAN[1], {item})
		for row in frappe.get_all("Bin", {"item_code": item}, ["warehouse", "stock_value", "actual_qty"]):
			held = sum(found.stock.get((item, row.warehouse), {}).values())
			self.assertAlmostEqual(held, row.stock_value, places=2, msg=row.warehouse)
		return found

	def goods(self, doc):
		return self.trace(doc.items[0].item_code).sold[doc.items[0].name]

	def titles(self, goods):
		return {name.rsplit(" ", 1)[1] for name in goods.batch}

	def rounded(self, parts):
		return {name: flt(amount, 2) for name, amount in parts.items() if flt(amount, 2)}

	def children(self, doc):
		"""The COMPONENT rows below the cost of the document's row; they add up to it and name each entry once."""
		answer = self.read()
		self.assertFalse({"NOT_TRACED", "UNEXPLAINED", "RESTRICTED"} & {i["code"] for i in answer["issues"]})
		(parent,) = [
			row
			for row in answer["rows"]
			if row["layer"] == epm_v1.POSTING
			and row["event"] == "COGS"
			and row["sales_row_id"] == doc.items[0].name
		]
		out = [row for row in answer["rows"] if row["parent_key"] == parent["source_key"]]
		self.assertEqual(flt(sum(row["signed_base_amount"] for row in out), 2), parent["signed_base_amount"])
		for row in out:
			names = row["stock_ledger_entry"].split(", ")
			self.assertEqual(len(names), len(set(names)))
			self.assertEqual(row["layer"], epm_v1.COMPONENT)
		return out

	def amounts(self, rows):
		return {row["component"]: row["signed_base_amount"] for row in rows}


class TestSharedValue(Batches):
	"""Every batch has the average of the item, as the stock settings of the sample ask."""

	def check_mix(self, order):
		item = self.two()
		doc = self.sell(item, order)
		entry = self.entry(doc)
		self.assertEqual((entry.actual_qty, entry.stock_value_difference), (-10, -100))
		goods = self.goods(doc)
		self.assertEqual(self.titles(goods), {"A", "B"})
		self.assertEqual(self.rounded(goods.parts), {"Raw Material": 70, "Electricity": 30})
		self.assertEqual(goods.entries, [entry.name])
		self.assertEqual(goods.made_by, {made.name for made in self.made})
		rows = self.children(doc)
		self.assertEqual(self.amounts(rows), {"RAW": -70, "POWER": -30})
		self.assertEqual({row["batch_no"] for row in rows}, {None})
		self.assertEqual({row["stock_ledger_entry"] for row in rows}, {entry.name})
		after = self.read(view=epm_v1.AFTER)["rows"]
		self.assertFalse([row for row in after if row["layer"] == epm_v1.COMPONENT])
		return doc, {row["coverage"] for row in rows}

	def test_b01_two_batches_in_one_row(self):
		doc, covered = self.check_mix([("A", 6), ("B", 4)])
		self.assertEqual(self.stored(doc), [("A", 6), ("B", 4)])
		self.assertEqual(covered, {"COMPLETE"})

	def test_b02_the_other_way_round(self):
		doc, covered = self.check_mix([("B", 4), ("A", 6)])
		self.assertEqual(self.stored(doc), [("B", 4), ("A", 6)])
		self.assertEqual(covered, {"COMPLETE"})

	def test_b01_the_batches_erpnext_picks(self):
		"""No batch chosen: with the settings of the sample ERPNext takes the 6 left of A, then 4 of B. What they cost
		is what its ledger says: v15.62.0 writes nothing for such a row (later versions 100), and so do we."""
		item = self.two(first=("A", 6, 42, 18))
		doc = sales.invoice(
			self.company,
			"2027-01-20",
			"_THL Buyer",
			[(item, 10, 30)],
			hand.SELLING,
			update_stock=1,
			set_warehouse=self.finished,
		)
		self.assertEqual(self.stored(doc), [("A", 6), ("B", 4)])
		goods = self.goods(doc)
		self.assertEqual(self.titles(goods), {"A", "B"})
		self.assertAlmostEqual(sum(goods.parts.values()), -self.entry(doc).stock_value_difference)
		# what comes back has the ledger's value too, with what was sold unknown where that was written as nothing
		back = self.give_back(doc, [("A", 2)])
		goods = self.goods(back)
		self.assertEqual(self.titles(goods), {"A"})
		self.assertAlmostEqual(sum(goods.parts.values()), -self.entry(back).stock_value_difference)

	def test_b03_one_batch(self):
		item = self.two()
		doc = self.sell(item, [("A", 10)])
		self.assertEqual(self.titles(self.goods(doc)), {"A"})
		# A left, at the average of A and B: the cost is not A's alone
		self.assertEqual(
			{(row["batch_no"], row["issued_batch_no"]) for row in self.children(doc)}, {(None, f"{item} A")}
		)

	def test_b03_no_batch(self):
		item = self.item(is_stock_item=1)
		self.make(item, None)
		doc = sales.invoice(
			self.company,
			"2027-01-20",
			"_THL Buyer",
			[(item, 10, 30)],
			hand.SELLING,
			update_stock=1,
			set_warehouse=self.finished,
		)
		self.assertEqual(self.goods(doc).batch, set())
		rows = self.children(doc)
		self.assertEqual(self.amounts(rows), {"RAW": -70, "POWER": -30})
		self.assertEqual({row["batch_no"] for row in rows}, {None})

	def test_b04_part_comes_back(self):
		"""Two of A return at 10 each: the net cost is 80, and the two are known to be of A."""
		item = self.two()
		doc = self.sell(item, [("A", 6), ("B", 4)])
		back = self.give_back(doc, [("A", 2)])
		entry = self.entry(back)
		self.assertEqual((entry.actual_qty, entry.stock_value_difference), (2, 20))
		goods = self.goods(back)
		self.assertEqual(self.titles(goods), {"A"})
		self.assertEqual(self.rounded(goods.parts), {"Raw Material": -14, "Electricity": -6})
		rows = self.children(back)
		self.assertEqual(self.amounts(rows), {"RAW": 14, "POWER": 6})
		self.assertEqual({(row["batch_no"], row["issued_batch_no"]) for row in rows}, {(None, f"{item} A")})
		self.assertEqual(self.postings()["COGS"], -80)

	def test_b06_moved_then_sold(self):
		"""Through another warehouse in one row of two batches, then sold from there."""
		item = self.two()
		moved = self.move(item, [("A", 30), ("B", 20)])
		self.assertEqual(len(moved), 2)  # one entry out, one in
		doc = self.sell(item, [("B", 5), ("A", 5)], warehouse=self.name("Stores"))
		found = self.trace(item)
		self.assertEqual(self.titles(found.sold[doc.items[0].name]), {"A", "B"})
		self.assertEqual(self.amounts(self.children(doc)), {"RAW": -70, "POWER": -30})
		for warehouse, left in ((self.finished, 1500), (self.name("Stores"), 400)):
			self.assertEqual(
				self.rounded(found.stock[item, warehouse]),
				{"Raw Material": left * 0.7, "Electricity": left * 0.3},
			)

	def test_b06_an_invoice_of_a_delivery(self):
		"""The stock leaves with the delivery alone; the invoice has a cost of goods sold of neither."""
		item = self.two()
		delivery = self.sell(item, [("A", 6), ("B", 4)], kind="Delivery Note")
		self.assertEqual(self.entry(delivery).stock_value_difference, -100)
		invoice = sales.invoice(
			self.company,
			"2027-01-21",
			"_THL Buyer",
			[(item, 10, 30, delivery.items[0])],
			hand.SELLING,
		)
		self.assertFalse(frappe.db.count("Stock Ledger Entry", {"voucher_no": invoice.name}))
		rows = self.children(delivery)
		self.assertEqual(self.amounts(rows), {"RAW": -70, "POWER": -30})
		self.assertEqual({row["batch_no"] for row in rows}, {None})
		self.assertEqual(self.postings()["COGS"], -100)

	def test_b06_amounts_that_do_not_divide(self):
		"""233.33 of 7 pieces, two of them sold: the parts are those of the entry to the coin, whatever the rows of the bundle add up to."""
		item = self.two(first=("A", 3, 70, 30), second=("B", 4, 90.01, 43.32))
		doc = self.sell(item, [("A", 1), ("B", 1)])
		goods = self.goods(doc)
		self.assertAlmostEqual(sum(goods.parts.values()), -self.entry(doc).stock_value_difference, places=6)
		self.assertEqual(self.titles(goods), {"A", "B"})
		self.children(doc)

	def test_the_books_are_only_read(self):
		item = self.two()
		doc = self.sell(item, [("A", 6), ("B", 4)])
		self.give_back(doc, [("A", 2)])
		before = self.books()
		self.children(doc)
		self.trace(item)
		self.read(view=epm_v1.AFTER)
		self.assertEqual(self.books(), before)
		self.assertEqual(sum(self.postings().values()), self.ledger())


class TestOwnValue(Batches):
	"""B05: each batch, or serial number, has a value of its own."""

	def test_b05_each_batch_at_its_own_cost(self):
		"""6 at 8 and 4 at 12: 48 and 48. A is all materials and B is half power, and neither lends to the other."""
		item = self.two(first=("A", 100, 800, 0), second=("B", 100, 600, 600), own_value=True)
		doc = self.sell(item, [("A", 6), ("B", 4)])
		entry = self.entry(doc)
		self.assertEqual((entry.actual_qty, entry.stock_value_difference), (-10, -96))
		values = frappe.get_all(
			"Serial and Batch Entry",
			{"parent": entry.serial_and_batch_bundle},
			["stock_value_difference"],
			order_by="idx",
			pluck="stock_value_difference",
		)
		self.assertEqual([abs(value) for value in values], [48, 48])
		goods = self.goods(doc)
		self.assertEqual(self.rounded(goods.parts), {"Raw Material": 72, "Electricity": 24})
		self.assertEqual((self.titles(goods), goods.entries), ({"A", "B"}, [entry.name]))
		rows = self.children(doc)
		self.assertEqual(self.amounts(rows), {"RAW": -72, "POWER": -24})
		self.assertEqual({row["batch_no"] for row in rows}, {None})
		self.assertEqual({row["stock_ledger_entry"] for row in rows}, {entry.name})

	def test_b05_what_returns_is_its_own_batch(self):
		"""Two of B come back: 24, half of it power, and nothing of A."""
		item = self.two(first=("A", 100, 800, 0), second=("B", 100, 600, 600), own_value=True)
		doc = self.sell(item, [("A", 6), ("B", 4)])
		back = self.give_back(doc, [("B", 2)])
		self.assertEqual(self.entry(back).stock_value_difference, 24)
		goods = self.goods(back)
		self.assertEqual(self.titles(goods), {"B"})
		self.assertEqual(self.rounded(goods.parts), {"Raw Material": -12, "Electricity": -12})
		self.assertEqual(goods.made_by, {self.made[1].name})

	def test_b05_a_batch_moves_with_its_own_cost(self):
		"""A row of the transfer for each batch: in the other warehouse A is still materials alone."""
		item = self.two(first=("A", 100, 800, 0), second=("B", 100, 600, 600), own_value=True)
		self.move(item, [("A", 30)])
		self.move(item, [("B", 20)])
		stores = self.name("Stores")
		self.assertEqual(
			self.rounded(self.trace(item).stock[item, stores]), {"Raw Material": 360, "Electricity": 120}
		)
		for title, parts, made in (
			("A", {"Raw Material": 80}, self.made[0]),
			("B", {"Raw Material": 60, "Electricity": 60}, self.made[1]),
		):
			goods = self.goods(self.sell(item, [(title, 10)], warehouse=stores))
			self.assertEqual((self.rounded(goods.parts), goods.made_by), (parts, {made.name}), title)

	def test_b05_two_batches_move_in_one_row(self):
		"""240 of A and 240 of B leave in one row. ERPNext 15.62 brings the 50 in at 9.60 each, 15.129 each batch at its
		own 8 and 12. The ledger decides: a piece has the mix of the row, or its own, and nothing of the 480 becomes unknown."""
		item = self.two(first=("A", 100, 800, 0), second=("B", 100, 600, 600), own_value=True)
		self.move(item, [("A", 30), ("B", 20)])
		stores = self.name("Stores")
		found = self.trace(item).stock
		self.assertEqual(self.rounded(found[item, stores]), {"Raw Material": 360, "Electricity": 120})
		self.assertEqual(self.rounded(found[item, self.finished]), {"Raw Material": 1040, "Electricity": 480})
		doc = self.sell(item, [("A", 10)], warehouse=stores)
		by_ledger = {
			-96: ({"Raw Material": 72, "Electricity": 24}, {made.name for made in self.made}),
			-80: ({"Raw Material": 80}, {self.made[0].name}),
		}
		value = self.entry(doc).stock_value_difference
		self.assertIn(value, by_ledger)
		goods = self.goods(doc)
		self.assertEqual((self.rounded(goods.parts), goods.made_by), by_ledger[value])
		self.assertEqual(self.titles(goods), {"A"})

	def test_b05_serial_numbers(self):
		item = self.item(own_value=True, has_serial_no=1, serial_no_series=f"TBT{next(NUMBERS)}.####")
		numbers = []
		for raw, power, date in ((800, 0, "2027-01-05"), (600, 600, "2027-01-07")):
			made = self.make(item, None, 100, raw, power, date)
			numbers.append(
				frappe.get_all(
					"Serial and Batch Entry",
					{
						"parent": made.items[1].serial_and_batch_bundle
						or frappe.db.get_value(
							"Stock Ledger Entry",
							{"voucher_detail_no": made.items[1].name},
							"serial_and_batch_bundle",
						)
					},
					pluck="serial_no",
					order_by="idx",
				)
			)
		doc = sales.document(
			"Sales Invoice",
			self.company,
			"2027-01-20",
			customer="_THL Buyer",
			update_stock=1,
			items=[
				{
					"item_code": item,
					"qty": 10,
					"rate": 30,
					"warehouse": self.finished,
					"cost_center": self.name(hand.SELLING),
					"use_serial_batch_fields": 1,
					"serial_no": "\n".join(numbers[0][:6] + numbers[1][:4]),
				}
			],
		)
		self.assertEqual(self.entry(doc).stock_value_difference, -96)
		goods = self.goods(doc)
		self.assertEqual(self.rounded(goods.parts), {"Raw Material": 72, "Electricity": 24})
		self.assertEqual(goods.entries, [self.entry(doc).name])
		rows = self.children(doc)
		self.assertEqual({row["batch_no"] for row in rows}, {None})


class TestTheStep(FrappeTestCase):
	"""The same through Trace.step alone, with rows ERPNext would order, merge or refuse."""

	SALE = "row"

	def tell(self, *rows, own=(), entry=None, qty=-10, value=-100, stock=None):
		"""The goods and the reader's rows of one sale, whose bundle has these rows: (batch, serial, qty, value). The stock
		has those batches and no other."""
		trace = cogs.Trace(COMPANY, JAN[1], {"X"})
		trace.returns, trace.entries, trace.rows, trace.own_value = {}, {}, {}, set(own)
		trace.method, trace.material = {"X": "Moving Average"}, {}
		trace.loaded = defaultdict(dict)
		trace.bundles = {
			"BUNDLE": [
				frappe._dict(batch_no=batch, serial_no=serial, qty=q, value=v) for batch, serial, q, v in rows
			]
		}
		keys = {row[1] or (row[0] if row[0] in trace.own_value else None) for row in rows} or {None}
		for key in stock or keys:
			pool = trace.pools["X", "W", key] = cogs.Pool()
			lying = (
				{key}
				if key in trace.own_value
				else {row[0] for row in rows} or {(entry or {}).get("batch_no")}
			)
			pool.put(100, {"Raw Material": 700.0, "Electricity": 300.0}, {"MADE"}, lying)
		step = frappe._dict(
			name="SLE",
			item_code="X",
			warehouse="W",
			voucher_type="Sales Invoice",
			voucher_no="SI",
			voucher_detail_no=self.SALE,
			actual_qty=qty,
			stock_value_difference=value,
			bundle="BUNDLE" if rows else None,
			**(entry or {"batch_no": None}),
		)
		trace.step(step)
		reader = epm_v1.Actual.__new__(epm_v1.Actual)
		reader.components, reader.goods, reader.rows, reader.digits = True, trace.sold, [], 2
		reader.add_components(
			{"source_key": "P", "coverage": "COMPLETE"},
			frappe._dict(component="Cost of Goods Sold", amount=-value, row=frappe._dict(name=self.SALE)),
		)
		self.pools = trace.pools
		return trace.sold[self.SALE], reader.rows

	def test_b02_both_orders(self):
		a, b = ("A", None, -6, -60), ("B", None, -4, -40)
		found = []
		for rows in ((a, b), (b, a)):
			goods, told = self.tell(*rows)
			self.assertEqual(goods.batch, {"A", "B"})
			self.assertAlmostEqual(sum(goods.parts.values()), 100)
			self.assertEqual({row["batch_no"] for row in told}, {None})
			found.append(({row["component"]: row["signed_base_amount"] for row in told}, dict(goods.parts)))
			self.assertAlmostEqual(self.pools["X", "W", None].layers[0][0], 90)
		self.assertEqual(found[0], found[1])
		self.assertEqual(found[0][0], {"RAW": -70, "POWER": -30})

	def test_b03_one_name_however_often(self):
		goods, told = self.tell(("A", None, -6, -60), ("A", None, -4, -40))
		self.assertEqual((goods.batch, {row["batch_no"] for row in told}), ({"A"}, {"A"}))

	def test_b03_a_row_of_before_the_bundles(self):
		goods, told = self.tell(entry={"batch_no": "A"})
		self.assertEqual((goods.batch, {row["batch_no"] for row in told}), ({"A"}, {"A"}))
		goods, told = self.tell()
		self.assertEqual((goods.batch, {row["batch_no"] for row in told}), (set(), {None}))

	def test_b05_a_reference_once(self):
		"""Two values of their own behind one entry of the ledger: it is named once."""
		goods, told = self.tell(("A", None, -6, -60), ("B", None, -4, -40), own=("A", "B"))
		self.assertEqual((goods.batch, goods.entries), ({"A", "B"}, ["SLE"]))
		self.assertEqual({row["stock_ledger_entry"] for row in told}, {"SLE"})
		self.assertEqual({row["batch_no"] for row in told}, {None})
		goods, told = self.tell(("A", "S1", -5, -50), ("A", "S2", -5, -50))
		self.assertEqual((goods.batch, goods.entries), ({"A"}, ["SLE"]))
		self.assertEqual({row["batch_no"] for row in told}, {"A"})

	def test_b06_a_row_of_no_value(self):
		goods, told = self.tell(("A", None, -10, -100), ("B", None, 0, 0))
		self.assertAlmostEqual(sum(goods.parts.values()), 100)
		self.assertEqual(
			{row["component"]: row["signed_base_amount"] for row in told}, {"RAW": -70, "POWER": -30}
		)
		goods, told = self.tell(("A", None, -6, 0), ("B", None, -4, 0), value=0)
		self.assertAlmostEqual(sum(goods.parts.values()), 0)
		self.assertEqual((goods.batch, told), ({"A", "B"}, []))

	def test_b06_the_ledger_decides_the_value(self):
		"""The bundle says 99.90: the entry's 100 stands, and nothing of it is lost between two values."""
		for own in ((), ("A", "B")):
			goods, _told = self.tell(("A", None, -6, -59.94), ("B", None, -4, -39.96), own=own)
			self.assertAlmostEqual(sum(goods.parts.values()), 100)

	def test_goods_without_a_batch_beside_a_batch(self):
		"""Two items of one packed row, one of them in batches: the batch is not that of the whole row."""
		trace = cogs.Trace(COMPANY, JAN[1], {"X"})
		for batch in ("A", None):
			trace.sell(
				frappe._dict(name=f"SLE {batch}", voucher_detail_no=self.SALE),
				{"Raw Material": 50.0},
				{"MADE"},
				{batch} - {None},
			)
		reader = epm_v1.Actual.__new__(epm_v1.Actual)
		reader.components, reader.goods, reader.rows, reader.digits = True, trace.sold, [], 2
		reader.add_components(
			{"source_key": "P", "coverage": "COMPLETE"},
			frappe._dict(component="Cost of Goods Sold", amount=100, row=frappe._dict(name=self.SALE)),
		)
		self.assertEqual({row["batch_no"] for row in reader.rows}, {None})
