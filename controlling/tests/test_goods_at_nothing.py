"""CO-02: whose cost it is and which batch left are two things, and goods that left at no value are said.

T02-02, T02-04, T02-10 and T02-13 of the simulation."""

from unittest.mock import patch

import frappe
from frappe.utils import flt

from controlling import cogs, profitability
from controlling.api import epm_v1
from controlling.controlling.report.sales_profitability import sales_profitability
from controlling.tests import sales
from controlling.tests import test_loading_compatibility as hand
from controlling.tests.test_batch_trace import COMPANY, JAN, Batches

COMPONENT = ("batch_no", "issued_batch_no", "manufacturing_document", "cost_source")


class SourceCase(Batches):
	def told(self, doc):
		"""{component: (batch of the cost, batches that left, entry that made it, source)}, the batches by their title."""

		def title(names):
			return ", ".join(name.rsplit(" ", 1)[1] for name in names.split(", ")) if names else None

		return {
			row["component"]: (
				title(row["batch_no"]),
				title(row["issued_batch_no"]),
				row["manufacturing_document"],
				row["cost_source"],
			)
			for row in self.children(doc)
		}


class TestWhoseCost(SourceCase):
	def test_one_source(self):
		"""A alone was ever in the warehouse: the cost is A's, and so are the goods."""
		item = self.item()
		made = self.make(item, "A")
		doc = self.sell(item, [("A", 10)])
		self.assertEqual(self.told(doc), dict.fromkeys(("RAW", "POWER"), ("A", "A", made.name, "SINGLE")))

	def test_two_batches_of_one_value(self):
		"""T02-02 and T02-04: ten of A leave, at the average of A and B. The amounts are those of the average."""
		for order in (("A", "B"), ("B", "A")):
			item = self.item()
			for day, title in zip(("2027-01-05", "2027-01-07"), order, strict=True):
				self.make(item, title, 100, *{"A": (800, 200), "B": (600, 400)}[title], date=day)
			doc = self.sell(item, [("A", 10)])
			self.assertEqual(self.amounts(self.children(doc)), {"RAW": -70, "POWER": -30})
			self.assertEqual(self.told(doc), dict.fromkeys(("RAW", "POWER"), (None, "A", None, "MIXED")))

	def test_opening_goods_of_no_batch_known(self):
		"""T02-10: ten of an opening at 8 beside ten made at 12. The delivery has the batch of the run."""
		item = self.item()
		sales.document(
			"Stock Entry",
			self.company,
			"2027-01-02",
			stock_entry_type="Material Receipt",
			items=[
				{
					"item_code": item,
					"qty": 10,
					"basic_rate": 8,
					"t_warehouse": self.finished,
					"use_serial_batch_fields": 1,
					"batch_no": self.batch(item, "OPEN"),
				}
			],
		)
		self.make(item, "A", 10, 80, 40)
		doc = self.sell(item, [("A", 10)])
		self.assertEqual(self.amounts(self.children(doc)), {"RAW": -40, "POWER": -20, "UNIDENTIFIED": -40})
		self.assertEqual({v[0] for v in self.told(doc).values()}, {None})
		self.assertEqual({(v[1], v[3]) for v in self.told(doc).values()}, {("A", "MIXED")})

	def test_each_batch_with_its_own_value(self):
		"""Where ERPNext keeps the value of each batch, the cost of A is A's although B lies beside it."""
		item = self.two(first=("A", 100, 800, 0), second=("B", 100, 600, 600), own_value=True)
		doc = self.sell(item, [("A", 10)])
		self.assertEqual(self.told(doc), {"RAW": ("A", "A", self.made[0].name, "SINGLE")})
		both = self.sell(item, [("A", 5), ("B", 5)])
		self.assertEqual({v[0] for v in self.told(both).values()}, {None})
		self.assertEqual({(v[1], v[3]) for v in self.told(both).values()}, {("A, B", "MIXED")})

	def test_first_in_first_out(self):
		"""ERPNext gives each batch of such an item a value of its own: ten of B are B's, though A came first."""
		item = self.item(own_value=True, method="FIFO")
		self.make(item, "A", 100, 800, 200, date="2027-01-05")
		made = self.make(item, "B", 100, 600, 600, date="2027-01-07")
		doc = self.sell(item, [("B", 10)])
		self.assertEqual(-self.entry(doc).stock_value_difference, 120)
		self.assertEqual(set(self.told(doc).values()), {("B", "B", made.name, "SINGLE")})

	def test_first_in_first_out_of_batches_that_share_a_value(self):
		"""Batches of before that setting are layers of one queue: the value is of the first one, A, while B left."""
		trace = cogs.Trace(COMPANY, JAN[1], {"X"})
		trace.returns, trace.entries, trace.own_value = {}, {}, set()
		trace.method, trace.bundles = {"X": "FIFO"}, {}
		pool = trace.pools["X", "W", None] = cogs.Pool("FIFO")
		pool.put(100, {"Raw Material": 1000.0}, {"MADE A"}, {"A"})
		pool.put(100, {"Raw Material": 1200.0}, {"MADE B"}, {"B"})
		for row, qty, value, told in (
			("1", -90, -900, ("SINGLE", "A", "MADE A")),
			("2", -20, -220, ("MIXED", None, None)),
			("3", -10, -120, ("SINGLE", "B", "MADE B")),
		):
			trace.step(
				frappe._dict(
					name=row,
					item_code="X",
					warehouse="W",
					voucher_type="Delivery Note",
					voucher_no="DN",
					voucher_detail_no=row,
					actual_qty=qty,
					stock_value_difference=value,
					batch_no="B",
				)
			)
			self.assertEqual((cogs.source_of(trace.sold[row]), trace.sold[row].batch), (told, {"B"}))

	def test_moved_between_two_warehouses(self):
		"""A alone goes to the other store, at the average of A and B: there it is still a cost of both."""
		item = self.two(first=("A", 100, 800, 200), second=("B", 100, 600, 600))
		self.move(item, [("A", 30)])
		doc = self.sell(item, [("A", 10)], warehouse=self.name("Stores"))
		self.assertEqual({(v[0], v[1], v[3]) for v in self.told(doc).values()}, {(None, "A", "MIXED")})
		self.assertAlmostEqual(sum(self.amounts(self.children(doc)).values()), -110)

	def test_what_comes_back(self):
		"""A return has the cost its goods left at, and the source of it."""
		item = self.two()
		back = self.give_back(self.sell(item, [("A", 6), ("B", 4)]), [("A", 2)])
		self.assertEqual({(v[0], v[1], v[3]) for v in self.told(back).values()}, {(None, "A", "MIXED")})
		item = self.item()
		made = self.make(item, "A")
		back = self.give_back(self.sell(item, [("A", 10)]), [("A", 2)])
		self.assertEqual(set(self.told(back).values()), {("A", "A", made.name, "SINGLE")})

	def test_the_store_was_empty_between_two_batches(self):
		"""All of A is sold before B is made: what is sold later is of B alone."""
		item = self.item()
		self.make(item, "A", 10, 70, 30, date="2027-01-05")
		self.sell(item, [("A", 10)], date="2027-01-06")
		made = self.make(item, "B", 10, 60, 60, date="2027-01-08")
		doc = self.sell(item, [("B", 5)])
		self.assertEqual(set(self.told(doc).values()), {("B", "B", made.name, "SINGLE")})

	def test_an_answer_without_components_is_as_before(self):
		"""The two fields are added to the row; an answer that does not use them has the fingerprint it had."""
		rows = [dict.fromkeys(epm_v1.ROW, "x") | dict.fromkeys(epm_v1.LATER)]
		old = [{f: v for f, v in rows[0].items() if f not in epm_v1.LATER}]
		self.assertEqual(epm_v1.fingerprint([1], rows), epm_v1.fingerprint([1], old))


class TestLeftAtNothing(SourceCase):
	def deliver(self, item, qty=4, **row):
		return sales.document(
			"Delivery Note",
			self.company,
			"2027-01-20",
			customer="_THL Buyer",
			items=[
				{
					"item_code": item,
					"qty": qty,
					"rate": 30,
					"warehouse": self.finished,
					"cost_center": self.name(hand.SELLING),
					**row,
				}
			],
		)

	def value(self, doc):
		return -self.entry(doc).stock_value_difference

	def found(self):
		return [row.voucher_no for row in cogs.left_at_nothing(self.company, *JAN)[0]]

	def test_the_batch_on_the_row(self):
		item = self.item()
		self.make(item, "A")
		doc = self.deliver(item, use_serial_batch_fields=1, batch_no=self.batch(item, "A"))
		self.assertEqual((self.value(doc), self.found()), (40, []))
		self.assertNotIn("ZERO_COST", {i["code"] for i in self.read()["issues"]})

	def test_a_bundle_and_no_batch_on_the_row(self):
		item = self.item()
		self.make(item, "A")
		doc = self.sell(item, [("A", 4)], kind="Delivery Note")
		self.assertFalse(doc.items[0].batch_no)
		self.assertEqual((self.value(doc), self.found()), (40, []))

	def test_an_item_that_is_not_traced(self):
		item = self.item(is_stock_item=1)
		self.make(item, None)
		doc = self.deliver(item)
		self.assertEqual((self.value(doc), self.found()), (40, []))

	def test_erpnext_picks_the_batch(self):
		"""T02-13. v15.62.0 writes the stock entry before the bundle it values it by: 4 of 10 each leave at nothing, and
		no cost of goods sold is posted. The answer is not complete, and names the delivery; nothing is put in its place."""
		item = self.item()
		self.make(item, "A")
		before = self.books()
		doc = self.deliver(item)
		posted = frappe.get_all("GL Entry", {"voucher_no": doc.name, "is_cancelled": 0}, "debit")
		if self.value(doc):  # an ERPNext that values it
			self.assertEqual((self.value(doc), self.found()), (40, []))
			return
		self.assertEqual(posted, [])
		self.assertEqual(self.found(), [doc.name])
		answer = self.read()
		(issue,) = [i for i in answer["issues"] if i["code"] == "ZERO_COST"]
		self.assertEqual((issue["severity"], answer["status"]), ("ERROR", "PARTIAL"))
		self.assertIn(doc.name, issue["message"])
		self.assertFalse([r for r in answer["rows"] if r["source_name"] == doc.name and r["event"] == "COGS"])
		filters = {"company": self.company, "from_date": JAN[0], "to_date": JAN[1]}
		self.assertIn(doc.name, sales_profitability.execute(filters)[2])
		self.assertNotEqual(self.books(), before)  # the delivery itself, and
		before = self.books()
		self.read()
		self.assertEqual(self.books(), before)

	def test_the_way_out(self):
		"""Cancelled and submitted again with its batch: 40, and nothing is missing any more."""
		item = self.item()
		self.make(item, "A")
		self.deliver(item).cancel()
		doc = self.deliver(item, use_serial_batch_fields=1, batch_no=self.batch(item, "A"))
		self.assertEqual((self.value(doc), self.found()), (40, []))
		self.assertEqual(self.postings()["COGS"], -40)

	def test_who_sees_some_customers_reads_no_names(self):
		item = self.item()
		self.make(item, "A")
		doc = self.deliver(item)
		if self.value(doc):
			return
		filters = frappe._dict(company=self.company, from_date=JAN[0], to_date=JAN[1])
		self.assertIn(doc.name, profitability.goods_at_nothing(filters))
		with patch("controlling.profitability.permitted", return_value={"customer": {"Somebody"}}):
			said = profitability.goods_at_nothing(filters)
		self.assertTrue(said)
		self.assertNotIn(doc.name, said)
		self.assertNotIn(item, said)

	def test_goods_that_are_worth_nothing(self):
		"""Samples that came in at no value leave at none: nothing is missing."""
		item = self.item(is_stock_item=1)
		sales.document(
			"Stock Entry",
			self.company,
			"2027-01-02",
			stock_entry_type="Material Receipt",
			items=[
				{"item_code": item, "qty": 10, "t_warehouse": self.finished, "allow_zero_valuation_rate": 1}
			],
		)
		doc = self.deliver(item, allow_zero_valuation_rate=1)
		self.assertEqual((self.value(doc), self.found()), (0, []))

	def test_another_month_and_a_cancelled_delivery(self):
		item = self.item()
		self.make(item, "A")
		doc = self.deliver(item)
		self.assertEqual(cogs.left_at_nothing(self.company, "2027-02-01", "2027-02-28"), ([], True))
		doc.cancel()
		self.assertEqual(self.found(), [])
