"""The sales channel named on the row of the sale: whose customers a channel's cost belongs to."""

import copy

import frappe
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note, make_sales_invoice
from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice as bill_delivery
from frappe.tests.utils import FrappeTestCase

from controlling import allocation, profitability
from controlling.channels import FIELD
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.tests import demo, sales

H, D = "_Test Sc Herbs", "_Test Sc Dates"
NILE, SAFA, WAHA = "_Test Sc Nile", "_Test Sc Safa", "_Test Sc Waha"
LOCAL, EXPORT = "TEST-LOCAL", "TEST-EXPORT"
FREIGHT = "Freight and Forwarding Charges"
SELLING, SHIPPING, OTHER = "Selling", "Shipping", "Other"
JAN = {"from_date": "2027-01-01", "to_date": "2027-01-31"}


def channel(code):
	return sales.master("Sales Channel", code, channel_code=code, channel_name=code.title())


class ChannelCase(FrappeTestCase):
	title, abbr = "_Test Sales Channels", "TSCH"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		activity = copy.deepcopy(demo.ACTIVITIES["service"])
		activity.update(company=cls.title, abbr=cls.abbr, entries=[], centers=[SELLING, SHIPPING, OTHER])
		cls.company = demo.build(activity).name
		frappe.db.set_value("Company", cls.company, "controlling_separate_approver", 0)
		sales.components(cls.company, {FREIGHT: "Freight"})
		for code in (LOCAL, EXPORT):
			channel(code)
		for code in (H, D):
			sales.item(code, stock=0)
		for name in (NILE, SAFA, WAHA):
			sales.customer(name)

	def setUp(self):
		frappe.db.savepoint("a_test")  # every test starts from the company alone

	def tearDown(self):
		frappe.db.rollback(save_point="a_test")

	def full(self, title):
		return f"{title} - {self.abbr}"

	def sell(self, buyer, *rows, date="2027-01-15", center=SELLING, submit=True, **fields):
		"""rows: (item, quantity, rate, channel). Every sale is on one cost center unless said: it proves nothing."""
		doc = sales.invoice(
			self.company, date, buyer, [row[:3] for row in rows], center, submit=False, **fields
		)
		for line, row in zip(doc.items, rows, strict=True):
			line.set(FIELD, row[3])
		doc.save()
		return doc.submit() if submit else doc

	def spend(self, amount, center=SHIPPING, date="2027-01-28"):
		return demo.journal(self.company, date, FREIGHT, {center: amount})

	def segment(self, code=LOCAL, **fields):
		return {
			"title": code,
			"source": SHIPPING,
			"account": FREIGHT,
			"method": "Percentage",
			"target_type": "Item",
			"sales_channel": code,
			"customer_basis": "Net Amount",
			"customer_allocation_scope": "Sales Channel",
			**fields,
		}

	def cycle(self, *segments, targets=()):
		title = f"_Test Sc {frappe.generate_hash(length=6)}"
		return demo.cycle(self.company, title, list(segments), targets, valid_from=JAN["from_date"])

	def one_item(self, **fields):
		return self.cycle(self.segment(**fields), targets=[(1, H, {"value": 100})])

	def preview(self, cycle, **period):
		return frappe.get_doc("Allocation Run", start(cycle.name, **(period or JAN)))

	def shares(self, run, sequence=1):
		return {
			(row.item, row.customer): row.amount for row in run.customer_shares if row.sequence == sequence
		}

	def approve(self, run):
		run.submit()
		return run


class TestCustomersOfAChannel(ChannelCase):
	def test_only_the_channel_of_the_row_counts(self):
		"""36,000 of local freight by 3 to 1. The customer abroad takes none, though everything is sold on one cost
		center, one invoice has both channels, one customer buys through both, and the return names another center."""
		self.sell(NILE, (H, 250, 1000, LOCAL), (H, 70, 1000, EXPORT))
		sold = self.sell(SAFA, (H, 85, 1000, LOCAL))
		self.sell(WAHA, (H, 240, 1000, EXPORT), (D, 5, 1000, EXPORT))
		first = frappe.get_last_doc("Sales Invoice", {"customer": NILE, "company": self.company})
		back = sales.give_back(first, "2027-01-20", {1: 25})
		self.assertEqual(back.items[0].get(FIELD), LOCAL)
		frappe.db.set_value("Sales Invoice Item", back.items[0].name, "cost_center", self.full(OTHER))
		sales.give_back(sold, "2027-01-21", {1: 10})
		self.spend(36000)
		run = self.preview(self.one_item())
		self.assertEqual(self.shares(run), {(H, NILE): 27000, (H, SAFA): 9000})
		self.assertIn(f"{H} 310,000.00", run.review_notes)
		self.assertEqual(
			(run.segments[0].customer_allocation_scope, run.segments[0].sales_channel),
			("Sales Channel", LOCAL),
		)
		self.approve(run)
		found = profitability.read({"company": self.company, **JAN, "basis": "Posting Period"})
		freight = {}
		for part in found.parts:
			if part.account == self.full(FREIGHT) and part.item_code:
				key = (part.customer, part.sales_channel)
				freight[key] = freight.get(key, 0) + part.amount
		self.assertEqual(freight, {(NILE, LOCAL): 27000, (SAFA, LOCAL): 9000})

	def test_a_sale_without_a_channel(self):
		"""Nobody can say whose the item is, so its share has no customer. It is not given to the known ones."""
		self.sell(NILE, (H, 10, 100, LOCAL), (D, 10, 100, LOCAL))
		silent = self.sell(SAFA, (H, 10, 100, None))
		self.spend(1000)
		cycle = self.cycle(self.segment(), targets=[(1, H, {"value": 60}), (1, D, {"value": 40})])
		run = self.preview(cycle)
		self.assertEqual(self.shares(run), {(H, None): 600, (D, NILE): 400})
		self.assertIn(silent.name, run.review_notes)
		self.assertIn("2 of 3 rows name their channel", run.review_notes)

	def test_a_return_is_of_the_channel_of_its_sale(self):
		sold = self.sell(NILE, (H, 10, 100, LOCAL))
		self.sell(SAFA, (H, 10, 100, LOCAL))
		back = sales.give_back(sold, "2027-01-20", {1: 5})
		frappe.db.set_value("Sales Invoice Item", back.items[0].name, FIELD, EXPORT)
		self.spend(1500)
		run = self.preview(self.one_item())
		self.assertEqual(self.shares(run), {(H, NILE): 500, (H, SAFA): 1000})
		self.assertIn(back.name, run.review_notes)

	def test_the_channel_is_required_on_the_segment(self):
		with self.assertRaisesRegex(frappe.ValidationError, "choose the sales channel"):
			self.one_item(sales_channel=None)

	def test_the_other_scopes_are_as_before(self):
		self.sell(NILE, (H, 10, 100, LOCAL))
		self.sell(WAHA, (H, 30, 100, EXPORT))
		self.spend(400)
		for scope in (None, "All Company Sales"):
			run = self.preview(self.one_item(sales_channel=None, customer_allocation_scope=scope))
			self.assertEqual(self.shares(run), {(H, NILE): 100, (H, WAHA): 300})
			self.assertFalse(run.segments[0].sales_channel)


class TestWeightsOfAChannel(ChannelCase):
	def figure(self, code):
		return demo.key_figure(f"_Test Sc Units {code}", target_type="Item", sales_channel=code)

	def test_each_channel_by_its_own_weights(self):
		"""11,200 of local freight at 20 and 50, 8,800 of export at 15 and 40. The weights of both channels together
		would give 3,136 and 8,064 locally, and the totals would still agree."""
		self.spend(11200, SHIPPING)
		self.spend(8800, OTHER)
		for code, weights in ((LOCAL, {H: 20, D: 50}), (EXPORT, {H: 15, D: 40})):
			demo.reading(self.company, self.figure(code), weights, **JAN)
		by_units = {"method": "Key Figure", "customer_basis": None}
		cycle = self.cycle(
			self.segment(LOCAL, key_figure=self.figure(LOCAL), **by_units),
			self.segment(EXPORT, key_figure=self.figure(EXPORT), source=OTHER, **by_units),
		)
		run = self.preview(cycle)
		self.assertEqual(
			{(row.sequence, row.target): row.amount for row in run.shares},
			{(1, H): 3200, (1, D): 8000, (2, H): 2400, (2, D): 6400},
		)

	def test_a_key_figure_of_another_channel_is_refused(self):
		plain = demo.key_figure("_Test Sc Units of all", target_type="Item")
		for figure in (self.figure(EXPORT), plain):
			with self.assertRaisesRegex(frappe.ValidationError, "is not measured for the sales channel"):
				self.cycle(self.segment(LOCAL, method="Key Figure", key_figure=figure))

	def test_weights_read_from_the_invoices(self):
		figure = demo.key_figure(
			"_Test Sc Sold",
			unit="Nos",
			target_type="Item",
			sales_channel=LOCAL,
			source="Documents",
			document_type="Sales Invoice",
			table_field="items",
			date_field="posting_date",
			target_field="item_code",
			quantity_field="stock_qty",
			factor=1,
		)
		self.sell(NILE, (H, 30, 10, LOCAL), (D, 10, 10, LOCAL), (D, 500, 10, EXPORT))
		self.spend(400)
		cycle = self.cycle(self.segment(method="Key Figure", key_figure=figure, customer_basis=None))
		self.assertEqual({r.target: r.amount for r in self.preview(cycle).shares}, {H: 300, D: 100})
		silent = self.sell(NILE, (D, 1, 10, None))
		run = self.preview(cycle)
		run.refresh_preview()
		self.assertEqual(run.status, "Blocked")
		self.assertIn(silent.name, run.problems)

	def test_a_document_without_channels_cannot_measure_one(self):
		with self.assertRaisesRegex(frappe.ValidationError, "do not name a sales channel"):
			demo.key_figure(
				"_Test Sc Bought",
				unit="Nos",
				target_type="Item",
				sales_channel=LOCAL,
				source="Documents",
				document_type="Purchase Invoice",
				table_field="items",
				date_field="posting_date",
				target_field="item_code",
				quantity_field="stock_qty",
				factor=1,
			)


class TestChannelOnDocuments(ChannelCase):
	def test_invoice_rejects_a_different_valid_center_for_the_brand(self):
		brand = frappe.get_doc(
			doctype="Brand",
			brand="_Test Sc Brand",
			brand_defaults=[{
				"company": self.company,
				"default_warehouse": frappe.db.get_value("Warehouse", {"company": self.company, "is_group": 0}),
				"selling_cost_center": self.full(SELLING),
			}],
		).insert()
		frappe.db.set_value("Item", H, "brand", brand.name)
		self.addCleanup(frappe.clear_document_cache, "Item", H)
		draft = self.sell(NILE, (H, 1, 10, LOCAL), submit=False)
		draft.items[0].cost_center = self.full(SHIPPING)
		with self.assertRaisesRegex(frappe.ValidationError, self.full(SELLING)):
			draft.save()
		draft.reload()
		self.assertEqual(draft.items[0].cost_center, self.full(SELLING))
		draft.submit()

	def order(self, code):
		return frappe.get_doc(
			doctype="Sales Order",
			company=self.company,
			customer=NILE,
			transaction_date="2027-01-05",
			delivery_date="2027-01-10",
			items=[{"item_code": H, "qty": 10, "rate": 100, "delivery_date": "2027-01-10", FIELD: code}],
		).insert()

	def test_from_the_order_to_the_return(self):
		order = self.order(EXPORT).submit()
		dated = {"posting_date": "2027-01-10", "set_posting_time": 1}
		direct = make_sales_invoice(order.name)
		self.assertEqual(direct.items[0].get(FIELD), EXPORT)
		delivery = make_delivery_note(order.name)
		delivery.update(dated)
		delivery.insert().submit()
		self.assertEqual(delivery.items[0].get(FIELD), EXPORT)
		sale = bill_delivery(delivery.name)
		sale.update({**dated, "due_date": "2027-01-10"})
		sale.insert().submit()
		self.assertEqual(sale.items[0].get(FIELD), EXPORT)
		for doc in (sale, delivery):
			back = sales.give_back(doc, "2027-01-12", {1: 2})
			self.assertEqual(back.items[0].get(FIELD), EXPORT)

	def test_a_company_can_ask_for_it(self):
		self.sell(NILE, (H, 1, 10, None))
		frappe.db.set_value("Company", self.company, "controlling_require_sales_channel", 1)
		frappe.clear_document_cache("Company", self.company)
		self.addCleanup(frappe.clear_document_cache, "Company", self.company)
		draft = self.sell(NILE, (H, 1, 10, LOCAL), (H, 1, 10, None), submit=False)
		with self.assertRaisesRegex(frappe.ValidationError, "sales channel of rows: 2"):
			draft.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "sales channel of rows: 1"):
			self.order(None).submit()
		self.sell(NILE, (H, 1, 10, LOCAL))

	def test_codes(self):
		doc = frappe.get_doc(doctype="Sales Channel", channel_code=" _x ", channel_name="x")
		self.assertRaisesRegex(frappe.ValidationError, "English letters", doc.insert)
		doc = frappe.get_doc(
			doctype="Sales Channel", channel_code=" tsc-online ", channel_name="Online"
		).insert()
		self.assertEqual(doc.name, "TSC-ONLINE")


class TestClosedMonth(ChannelCase):
	def test_a_later_change_of_a_card_does_not_move_a_closed_month(self):
		item, buyer = frappe.get_doc("Item", H), frappe.get_doc("Customer", NILE)
		self.sell(NILE, (H, 10, 100, LOCAL))
		self.spend(500)
		run = self.approve(self.preview(self.one_item()))
		before = (item.item_group, buyer.customer_group, buyer.territory)

		def seen():
			return {
				(part.item_group, part.customer_group, part.territory)
				for part in profitability.read(
					{"company": self.company, **JAN, "basis": "Posting Period"}
				).parts
				if part.run == run.name and part.item_code
			}

		self.assertEqual(seen(), {before})
		group = sales.master(
			"Item Group",
			"_Test Sc Group",
			item_group_name="_Test Sc Group",
			parent_item_group="All Item Groups",
		)
		# saved as a person saves it: ERPNext writes the new group into every document that links both
		item.update(
			{"item_group": group, "brand": sales.master("Brand", "_Test Sc Brand", brand="_Test Sc Brand")}
		)
		item.save()
		buyer.update(
			{
				"customer_group": sales.master(
					"Customer Group",
					"_Test Sc Buyers",
					customer_group_name="_Test Sc Buyers",
					parent_customer_group="All Customer Groups",
				),
				"territory": sales.master(
					"Territory",
					"_Test Sc Land",
					territory_name="_Test Sc Land",
					parent_territory="All Territories",
				),
			}
		)
		buyer.save()
		self.assertEqual(seen(), {before})
		# a new name of the group is followed, as Frappe does for the other groups
		frappe.rename_doc("Customer Group", before[1], "_Test Sc Renamed", force=True)
		self.assertEqual(seen(), {(before[0], "_Test Sc Renamed", before[2])})
		self.assertEqual(allocation.CHANNEL_SALES, run.segments[0].customer_allocation_scope)
