"""Cost put on goods by hand, proven or not, and what the cost of goods sold is made of."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import cogs, loading, production
from controlling.api.epm_v1 import AFTER, COMPONENT, POSTING, read_actual
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.controlling.doctype.loading_evidence.loading_evidence import unproven_rows
from controlling.tests import demo, orders, sales, training
from controlling.tests.training import CENTERS, JAN, PRODUCTION

COMPANY, ABBR, PREFIX = "_Test Loading Month", "TLDM", "_TL "
COMPONENTS = ("Raw Material", "Packaging", "Labour", "Electricity", "Depreciation")


class EvidenceCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.month = training.Month(COMPANY, ABBR, PREFIX).build()

	def setUp(self):
		frappe.db.savepoint("evidence_case")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="evidence_case")

	def prove(self, **values):
		return self.month.prove(*self.month.entries.values(), **values)

	def parts(self, item=None):
		"""{part: amount} of the goods sold, as the reader tells it."""
		out = {}
		for row in read_actual(COMPANY, JAN["from_date"], JAN["to_date"], components=True)["rows"]:
			if row["layer"] == COMPONENT and row["event"] == "COGS" and item in (None, row["item_code"]):
				out[row["component"]] = flt(out.get(row["component"], 0) - row["signed_base_amount"], 2)
		return out


class TestGoods(EvidenceCase):
	def test_what_the_goods_sold_were_made_of(self):
		"""5,000 of 6,000 and 3,000 of 4,000 sold: 104,000. The part not sold stays in stock with its own parts."""
		loaded = 18000 * 5 / 6 + 12000 * 3 / 4
		raw = {"Raw Material": 48000 * 5 / 6 + 32000 * 3 / 4, "Packaging": 12000 * 5 / 6 + 8000 * 3 / 4}
		self.assertEqual(self.parts(), {**raw, "Unidentified COGS": loaded})
		self.prove()
		expected = {
			name: sum(PRODUCTION[item][i] * share for item, share in (("H0015", 5 / 6), ("H1029", 3 / 4)))
			for i, name in enumerate(COMPONENTS, 1)
		}
		self.assertEqual(self.parts(), expected)
		self.assertEqual(sum(expected.values()), 104000)
		items = [self.month.name(item) for item in PRODUCTION]
		stock = cogs.trace(COMPANY, JAN["to_date"], items).stock
		left = {item: sum(stock[item, f"Finished Goods - {ABBR}"].values()) for item in items}
		self.assertEqual({item: flt(value, 2) for item, value in left.items()}, dict.fromkeys(items, 13000))

	def test_the_rows_of_the_reader(self):
		self.prove()
		rows = read_actual(COMPANY, JAN["from_date"], JAN["to_date"], components=True)["rows"]
		for posting in rows:
			if posting["layer"] != POSTING or posting["event"] != "COGS":
				continue
			parts = [row for row in rows if row["parent_key"] == posting["source_key"]]
			self.assertEqual(len(parts), 5)
			self.assertEqual(
				flt(sum(row["signed_base_amount"] for row in parts), 2), posting["signed_base_amount"]
			)
			item = posting["item_code"].removeprefix(PREFIX)
			self.assertEqual(
				{row["manufacturing_document"] for row in parts}, {self.month.entries[item].name}
			)
			self.assertTrue(all(row["stock_ledger_entry"] for row in parts))
		after = read_actual(COMPANY, JAN["from_date"], JAN["to_date"], view=AFTER, components=True)["rows"]
		self.assertFalse([row for row in after if row["layer"] == COMPONENT])

	def test_too_long_a_ledger_is_said(self):
		with patch.object(cogs, "LIMIT", 1):
			answer = read_actual(COMPANY, JAN["from_date"], JAN["to_date"], components=True)
		self.assertIn("NOT_TRACED", {issue["code"] for issue in answer["issues"]})
		self.assertEqual(
			sum(row["signed_base_amount"] for row in answer["rows"] if row["component"] == cogs.UNIDENTIFIED),
			-104000,
		)

	def make(self, item, qty, raw, date, costs=0, method="Moving Average"):
		"""`qty` of the item from a material of its own worth `raw`, and `costs` of labour proven by evidence."""
		material = sales.item(f"{item} Raw")
		sales.item(item)
		frappe.db.set_value("Item", item, "valuation_method", method)
		sales.receive(COMPANY, "2027-01-02", material, qty, raw / qty)
		order = orders.order(
			COMPANY, orders.bom(COMPANY, item, [(material, qty)], quantity=qty), qty, "2027-01-02"
		)
		entry = orders.produce(order, qty, date, submit=False)
		if costs:
			cost = {
				"expense_account": self.month.account("loading"),
				"description": "Labour",
				"amount": costs,
			}
			entry.append("additional_costs", cost)
			entry.save()
		entry.submit()
		if costs:
			self.month.prove(entry)
		return entry

	def sell(self, item, qty, date, **fields):
		fields = {"update_stock": 1, "set_warehouse": f"Finished Goods - {ABBR}", **fields}
		buyer = self.month.name("NILE")
		return sales.invoice(COMPANY, date, buyer, [(item, qty, 100)], CENTERS["7101"], **fields)

	def trace(self, item, *documents):
		"""What each document's goods were made of; their sum and the stock's must be the ledger's."""
		found = cogs.trace(COMPANY, JAN["to_date"], {item})
		value = frappe.db.sql("select sum(stock_value) from tabBin where item_code = %s", item)[0][0]
		held = sum(sum(p.values()) for (code, _w), p in found.stock.items() if code == item)
		self.assertAlmostEqual(held, flt(value), places=2)
		out = []
		for doc in documents:
			sold = found.sold[doc.items[0].name]
			ledger = frappe.db.get_value(
				"Stock Ledger Entry",
				{"voucher_detail_no": doc.items[0].name, "is_cancelled": 0},
				"sum(stock_value_difference)",
			)
			self.assertAlmostEqual(sum(sold.parts.values()), -flt(ledger), places=2)
			out.append({name: flt(amount, 2) for name, amount in sold.parts.items() if flt(amount, 2)})
		return out

	def test_ten_thousand_boxes(self):
		"""100,000 of materials and 30,000 loaded; 8,000 sold cost 104,000 and 26,000 stay."""
		item = f"{PREFIX}Box of tea"
		self.make(item, 10000, 100000, "2027-01-05", costs=30000)
		sold = self.sell(item, 8000, "2027-01-20")
		self.assertEqual(self.trace(item, sold), [{"Raw Material": 80000, "Labour": 24000}])
		found = cogs.trace(COMPANY, JAN["to_date"], {item}).stock[item, f"Finished Goods - {ABBR}"]
		self.assertEqual({k: flt(v, 2) for k, v in found.items()}, {"Raw Material": 20000, "Labour": 6000})

	def test_an_opening_balance_is_not_guessed(self):
		"""100 of old stock at 10 and 100 made at 20, of which 5 is labour. An average sale has half of each; the
		first layer of FIFO has nothing of the new."""
		for method, sales_of_two in (
			("Moving Average", [{"Unidentified COGS": 500, "Raw Material": 750, "Labour": 250}] * 2),
			(
				"FIFO",
				[
					{"Unidentified COGS": 1000},
					{"Raw Material": 1500, "Labour": 500},
				],
			),
		):
			item = sales.item(f"{PREFIX}Old {method}")
			frappe.db.set_value("Item", item, "valuation_method", method)
			sales.document(
				"Stock Entry",
				COMPANY,
				"2027-01-02",
				stock_entry_type="Material Receipt",
				items=[
					{
						"item_code": item,
						"qty": 100,
						"basic_rate": 10,
						"t_warehouse": f"Finished Goods - {ABBR}",
						"expense_account": f"Temporary Opening - {ABBR}",
					}
				],
			)
			self.make(item, 100, 1500, "2027-01-05", costs=500, method=method)
			sold = [self.sell(item, 100, f"2027-01-{day}") for day in (20, 21)]
			self.assertEqual(self.trace(item, *sold), sales_of_two, method)

	def test_moved_and_given_back(self):
		"""Goods keep what they are made of through another warehouse, and bring it back when they return."""
		item = f"{PREFIX}Moved"
		self.make(item, 100, 1000, "2027-01-05", costs=200)
		sales.document(
			"Stock Entry",
			COMPANY,
			"2027-01-06",
			stock_entry_type="Material Transfer",
			items=[
				{
					"item_code": item,
					"qty": 60,
					"s_warehouse": f"Finished Goods - {ABBR}",
					"t_warehouse": f"Stores - {ABBR}",
				}
			],
		)
		sold = self.sell(item, 50, "2027-01-20", set_warehouse=f"Stores - {ABBR}")
		back = sales.give_back(sold, "2027-01-22", {1: 20})
		self.assertEqual(
			self.trace(item, sold, back),
			[{"Raw Material": 500, "Labour": 100}, {"Raw Material": -200, "Labour": -40}],
		)

	def test_a_material_made_here(self):
		"""The labour of the half finished goods is still labour in the goods made of them."""
		half, whole = f"{PREFIX}Half", f"{PREFIX}Whole"
		self.make(half, 100, 1000, "2027-01-04", costs=300)
		sales.document(
			"Stock Entry",
			COMPANY,
			"2027-01-05",
			stock_entry_type="Material Transfer",
			items=[
				{
					"item_code": half,
					"qty": 100,
					"s_warehouse": f"Finished Goods - {ABBR}",
					"t_warehouse": f"Stores - {ABBR}",
				}
			],
		)
		sales.item(whole)
		recipe = orders.bom(COMPANY, whole, [(half, 100)], quantity=50)
		orders.produce(orders.order(COMPANY, recipe, 50, "2027-01-05"), 50, "2027-01-08")
		sold = self.sell(whole, 25, "2027-01-20")
		self.assertEqual(self.trace(whole, sold), [{"Raw Material": 500, "Labour": 150}])


class TestEvidence(EvidenceCase):
	def test_what_is_not_proven_is_said(self):
		rows = loading.cost_rows(COMPANY, JAN["from_date"], JAN["to_date"])
		self.assertEqual({row.status for row in rows}, {loading.UNPROVEN})
		self.assertEqual(sum(row.amount for row in rows), 30000)
		offered = unproven_rows(COMPANY, JAN["from_date"], JAN["to_date"])
		self.assertEqual((len(offered), sum(row["amount"] for row in offered)), (6, 30000))
		self.prove()
		self.assertEqual(unproven_rows(COMPANY, JAN["from_date"], JAN["to_date"]), [])
		rows = loading.cost_rows(COMPANY, JAN["from_date"], JAN["to_date"])
		self.assertEqual({row.status for row in rows}, {loading.APPROVED})
		self.assertTrue(all(row.item_code and row.loading_account for row in rows))

	def factory(self):
		"""A run of the factory's cost to one item: everything under one account of the three and of the insurance."""
		group = frappe.get_doc(
			doctype="Account",
			account_name="Factory Costs",
			company=COMPANY,
			is_group=1,
			parent_account=f"Indirect Expenses - {ABBR}",
		).insert()
		accounts = [self.month.account(name) for name in ("Labour", "Electricity", "Depreciation")]
		for name in (*accounts, f"Telephone Expenses - {ABBR}"):
			doc = frappe.get_doc("Account", name)
			doc.parent_account = group.name
			doc.save()
		step = {
			"title": "Factory",
			"source": CENTERS["1001"],
			"account": "Factory Costs",
			"method": "Equal Parts",
			"target_type": "Item",
		}
		cycle = demo.cycle(COMPANY, f"{PREFIX}factory", [step], [(1, self.month.name("H0015"), {})])
		return frappe.get_doc("Allocation Run", start(cycle.name, **JAN))

	def test_only_the_rest_waits_for_review(self):
		"""33,000 spent and 30,000 on the goods: 3,000 to look at, and nothing goes to a product twice."""
		self.month.journal("Labour", "1001", 3000)
		self.prove()
		(segment,) = self.factory().segments
		self.assertEqual((segment.loaded, segment.pending_review, segment.pool), (30000, 3000, 0))

	def test_it_is_refused(self):
		entry = self.month.entries["H0015"]
		doc = self.prove(submit=False)

		def refused(text, **values):
			copy = frappe.copy_doc(doc)
			copy.rows[0].update(values)
			with self.assertRaisesRegex(frappe.ValidationError, text):
				copy.insert()

		refused("by other evidence|is proven for a cost of", amount=9001)
		refused("more than zero", amount=0)
		refused("no such additional cost", cost_row="nothing")
		refused("no such additional cost", stock_entry=self.month.entries["H1029"].name)
		refused("not the one credited", expense_account=self.month.account("loading"))
		refused("Loaded Through Operation Rates As", expense_account=self.month.account("Freight"))
		refused("is a group", cost_center=f"{COMPANY} - {ABBR}")
		copy = frappe.copy_doc(doc)
		copy.append("rows", copy.rows[0].as_dict(no_default_fields=True))
		self.assertRaisesRegex(frappe.ValidationError, "repeats an earlier row", copy.insert)
		frappe.db.set_value(
			"Landed Cost Taxes and Charges", entry.additional_costs[0].name, "has_operating_cost", 1
		)
		refused("which proves it already", amount=1)

	def test_the_same_cost_is_not_proven_twice(self):
		first, second = self.prove(submit=False), self.prove(submit=False)
		first.submit()
		self.assertRaisesRegex(frappe.ValidationError, "is proven for a cost of", second.submit)

	def test_another_person_approves(self):
		frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 1)
		doc = self.prove(submit=False)
		self.assertRaisesRegex(frappe.ValidationError, "someone else must approve", doc.submit)

	def test_it_stands_while_a_run_counts_it(self):
		"""An applied run held 30,000 because of the evidence and moved 500 of telephone. Without the evidence its
		record would answer for nothing, so the run is reversed first."""
		doc = self.prove()
		self.assertEqual(len(production.loading_credits(self.lines())), 2)
		demo.journal(COMPANY, "2027-01-25", "Telephone Expenses", {CENTERS["1001"]: 500})
		run = self.factory()
		self.assertEqual((run.segments[0].loaded, run.moved), (30000, 500))
		run.submit()
		self.assertRaisesRegex(frappe.ValidationError, run.name, doc.cancel)
		run.cancel()
		doc.reload()
		doc.cancel()
		self.assertEqual(production.loading_credits(self.lines()), set())
		self.assertEqual(self.parts()["Unidentified COGS"], 24000)

	def lines(self):
		from controlling import coverage

		return coverage.read({"company": COMPANY, **JAN, "statement": coverage.PL, "mapping": 0}).lines
