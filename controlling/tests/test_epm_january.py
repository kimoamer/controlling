"""The January example of plan v3 (chapter 15) and its cases V3-C01 to V3-C06, on a site with real documents: work
orders, job cards, manufacture entries, sales and carrier invoices, allocation runs. Rolled back at the end.

Two products and two customers. Net sales 32,100, cost of goods sold 21,000, freight 1,500, a campaign of 2,000 and
600 of the factory's cost that no product carries: an operating profit of 7,000, however it is read."""

import copy

import frappe
from frappe.desk.query_report import run as run_report
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import coverage, management_lines
from controlling.tests import demo, orders, sales

JAN = {"from_date": "2026-01-01", "to_date": "2026-01-31"}
FEB = {"from_date": "2026-02-01", "to_date": "2026-02-28"}
BOTH = {"from_date": JAN["from_date"], "to_date": FEB["to_date"]}
A, B = "_Test Jan Herbs", "_Test Jan Juice"
NILE, SAFA = "_Test Jan Nile", "_Test Jan Safa"
WORK = "_Test Jan Line"
NONE = "Not Attributed"
CAMPAIGN, FREIGHT = "Marketing Expenses", "Freight and Forwarding Charges"


class January(FrappeTestCase):
	month = JAN

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		activity = copy.deepcopy(demo.ACTIVITIES["factory"])
		activity.update(company=cls.title, abbr=cls.abbr, entries=[])
		activity["centers"] = ["Preparation", "Selling", "Shared", "Helpdesk"]
		company = cls.company = demo.build(activity).name
		frappe.db.set_value(
			"Company", company, {"controlling_separate_approver": 0, "controlling_service_basis": "Quantity"}
		)
		frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 1)
		for account, component in (
			("Salary", "Labour"),
			("Utility Expenses", "Electricity"),
			("Office Rent", "Rent"),
		):
			frappe.db.set_value("Account", cls.full(account), "controlling_loading_component", component)
		orders.behavior(company, "Salary", "Variable")
		orders.behavior(company, "Utility Expenses", "Variable")
		orders.behavior(company, "Office Rent", "Fixed")
		sales.components(company, {FREIGHT: "Freight"})
		# 100 an hour: 50 of labour, 20 of energy, 30 of fixed cost; the center normally works 120 hours
		orders.workstation(company, WORK, 50, "Preparation")
		station = frappe.get_doc("Workstation", WORK)
		station.update({"hour_rate_electricity": 20, "hour_rate_rent": 30})
		station.save()
		orders.price(company, "Preparation", 120, 3600, 8400, JAN["from_date"], JAN["to_date"])
		cls.build()

	@classmethod
	def build(cls):
		company = cls.company
		for account, amount in (("Salary", 5000), ("Utility Expenses", 2000), ("Office Rent", 3600)):
			demo.journal(company, "2026-01-25", account, {"Preparation": amount})
		cls.entries = [
			cls.make(A, 40, hours=40, start="2026-01-03 08:00:00"),
			cls.make(B, 50, hours=60, start="2026-01-06 08:00:00"),
		]
		nile, safa = sales.customer(NILE), sales.customer(SAFA)
		cls.nile = cls.sell("2026-01-20", nile, [(A, 90, 90), (B, 60, 120)])
		cls.safa = cls.sell("2026-01-21", safa, [(A, 60, 100), (B, 90, 120)])
		cls.freight = cls.carrier(1500)
		cls.links = [
			sales.link(cls.freight, cls.nile, share=60),
			sales.link(cls.freight, cls.safa, share=40),
		]
		cls.campaign = sales.bill(
			company, "2026-01-28", "_Test Jan Agency", "_Test Jan Campaign", 2000, CAMPAIGN, "Selling"
		)

	@classmethod
	def full(cls, title):
		return f"{title} - {cls.abbr}"

	@classmethod
	def carrier(cls, amount, date="2026-01-29"):
		return sales.bill(
			cls.company, date, "_Test Jan Carrier", "_Test Jan Transport", amount, FREIGHT, "Selling"
		)

	@classmethod
	def make(cls, product, price, hours, start):
		"""200 made of 200 of a raw material; the goods are of the factory's center."""
		raw = sales.item(f"{product} Raw")
		frappe.db.set_value("Item", sales.item(product), "valuation_method", "Moving Average")
		sales.receive(cls.company, "2026-01-02", raw, 200, price)
		recipe = orders.bom(cls.company, product, [(raw, 200)], [(WORK, hours)], quantity=200)
		order = orders.order(cls.company, recipe, 200, "2026-01-02")
		orders.work(order, WORK, hours, 200, start)
		entry = orders.produce(order, 200, "2026-01-15", submit=False)
		for row in entry.items:
			row.cost_center = cls.full("Preparation")
		entry.save()
		return entry.submit()

	@classmethod
	def sell(cls, date, buyer, rows, **fields):
		fields = fields or {"update_stock": 1, "set_warehouse": cls.full("Finished Goods")}
		return sales.invoice(cls.company, date, buyer, rows, "Selling", **fields)

	def setUp(self):
		frappe.db.savepoint("january")
		self.addCleanup(frappe.db.rollback, save_point="january")

	def cycle(self, title, customers=None):
		"""The campaign's policy, approved: 60% to one product and 40% to the other, and by what the customers of
		each take its part."""
		return demo.cycle(
			self.company,
			f"_Test Jan {title}",
			[
				{
					"title": "Campaign",
					"source": "Selling",
					"account": CAMPAIGN,
					"method": "Percentage",
					"target_type": "Item",
					"customer_basis": customers,
				}
			],
			[(1, A, {"value": 60}), (1, B, {"value": 40})],
		)

	def preview(self, cycle, period=None):
		return frappe.get_doc(doctype="Allocation Run", cycle=cycle.name, **(period or self.month)).insert()

	def books(self):
		return frappe.db.sql(
			"""select (select count(*) from `tabGL Entry` where company = %(c)s),
				(select sum(debit) from `tabGL Entry` where company = %(c)s and is_cancelled = 0),
				(select count(*) from `tabStock Ledger Entry` where company = %(c)s),
				(select sum(stock_value_difference) from `tabStock Ledger Entry` where company = %(c)s
					and is_cancelled = 0)""",
			{"c": self.company},
		)

	def ledger(self, period=None):
		"""Operating profit of the ledger itself."""
		period = period or self.month
		return flt(
			frappe.db.sql(
				"""select sum(g.credit - g.debit) from `tabGL Entry` g join `tabAccount` a on a.name = g.account
				where g.company = %s and g.is_cancelled = 0 and a.report_type = 'Profit and Loss'
				and g.posting_date between %s and %s""",
				(self.company, period["from_date"], period["to_date"]),
			)[0][0],
			2,
		)

	def report(self, name, **filters):
		result = run_report(
			name, filters={"company": self.company, **self.month, **filters}, ignore_prepared_report=True
		)
		return [frappe._dict(r) for r in result["result"] if isinstance(r, dict)], result["message"]

	def profit(self, by, field="profit", **filters):
		"""{what it is read by: amount}; the total is always that of the ledger."""
		rows, self.note = self.report("Sales Profitability", basis="Posting Period", group_by=by, **filters)
		found = {row.key_1.removesuffix(f" - {self.abbr}"): flt(row[field], 2) for row in rows}
		total = found.pop("Total")
		self.assertAlmostEqual(sum(found.values()), total, places=2)
		if field == "profit":
			period = {key: filters.get(key, self.month[key]) for key in self.month}
			self.assertEqual(total, self.ledger(period))
		return found

	def pairs(self, run):
		return {(row.item, row.customer or None): row.amount for row in run.customer_shares}


class TestJanuary(January):
	title, abbr = "_Test January", "TJAN"

	def test_c01_loaded_once(self):
		"""28,000 made, 300 of 400 sold: the 10,000 of operating cost is in the goods, and goes to no product
		again. What no hour used, 600, stays a cost of the period on the factory's center."""
		made = [(entry.fg_completed_qty, entry.total_incoming_value) for entry in self.entries]
		self.assertEqual(made, [(200, 12000), (200, 16000)])
		stock = frappe.db.sql(
			"select sum(stock_value) from tabBin where warehouse = %s", self.full("Finished Goods")
		)[0][0]
		self.assertEqual(flt(stock), 7000)
		self.assertEqual(self.profit("Item", "cogs"), {A: 9000, B: 12000, NONE: 0})
		(line,) = [
			row
			for row in self.report("Production Cost", view="Department Capacity")[0]
			if row.cost_center == self.full("Preparation")
		]
		self.assertEqual((line.hours, line.normal_hours, line.unused), (100, 120, 600))
		centers = {
			row.cost_center: row
			for row in self.report("Cost After Allocation", statement="Profit and Loss")[0]
			if row.cost_center
		}
		self.assertEqual(centers[self.full("Preparation")].result, 600)

		# a policy that would give the factory's cost to the products finds it already in them
		books = self.books()
		run = self.preview(
			demo.cycle(
				self.company,
				"_Test Jan factory to products",
				[
					{
						"source": "Preparation",
						"account": "Indirect Expenses",
						"method": "Equal Parts",
						"target_type": "Item",
					}
				],
				[(1, A, {}), (1, B, {})],
			)
		)
		step = run.segments[0]
		self.assertEqual(
			(step.ledger, step.loaded, step.pending_review, step.allocated), (10600, 10000, 600, 0)
		)
		self.assertEqual((run.status, run.moved), ("Blocked", 0))
		self.assertEqual(self.books(), books)

	def test_c02_freight_links(self):
		"""900 and 600 by invoice, 780 and 720 by product, and never more than the whole row."""
		self.assertEqual(self.profit("Customer", "freight"), {NILE: 900, SAFA: 600, NONE: 0})
		self.assertEqual(self.profit("Item", "freight"), {A: 780, B: 720, NONE: 0})
		rows, _note = self.report(
			"Sales Profitability", basis="Posting Period", group_by="Customer", then_by="Item"
		)
		self.assertEqual(
			{(r.key_1, r.key_2): r.freight for r in rows if r.freight and not r.is_total},
			{(NILE, A): 540, (NILE, B): 360, (SAFA, A): 240, (SAFA, B): 360},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "already linked"):
			sales.link(self.freight, self.nile, share=1)

		# cancelled by the carrier: the links cost nothing; its new invoice is linked again, once
		self.freight.reload().cancel()
		self.assertEqual(sum(self.profit("Customer", "freight").values()), 0)
		again = self.carrier(1600)
		self.assertEqual(self.profit("Customer", "freight")[NONE], 1600)
		sales.link(again, self.nile, share=60)
		sales.link(again, self.safa, share=40)
		self.assertEqual(self.profit("Customer", "freight"), {NILE: 960, SAFA: 640, NONE: 0})

	def test_c02_other_units(self):
		"""Pieces and kilos have no common quantity: the customer is known, the product is not."""
		kilo = "_Test Jan Kilo"
		sales.master(
			"Item", kilo, item_code=kilo, item_group="All Item Groups", stock_uom="Kg", is_stock_item=0
		)
		mixed = self.sell("2026-01-22", NILE, [(A, 10, 100), (kilo, 5, 10)], update_stock=0)
		sales.link(self.carrier(300), mixed, share=100)
		self.assertEqual(self.profit("Customer", "freight")[NILE], 1200)
		self.assertEqual(self.profit("Item", "freight"), {A: 780, B: 720, kilo: 0, NONE: 300})

	def test_c03_seven_thousand_however_read(self):
		self.assertEqual(self.ledger(), 7000)
		books = self.books()
		run = self.preview(self.cycle("campaign")).submit()
		self.assertEqual({s.target: s.amount for s in run.shares}, {A: 1200, B: 800})
		self.assertEqual(run.customer_shares, [])
		moved = frappe.get_all(management_lines.LINE, {"allocation_run": run.name}, ["amount", "gl_entry"])
		self.assertEqual(sum(line.amount for line in moved), 0)
		self.assertEqual([line.amount for line in moved if line.gl_entry], [-2000])
		self.assertEqual(self.books(), books)
		self.assertEqual(self.profit("Cost Center"), {"Selling": 7600, "Preparation": -600})
		self.assertEqual(self.profit("Item"), {A: 3120, B: 4480, NONE: -600})
		# the campaign was decided by product only: no customer is made up for it
		self.assertEqual(self.profit("Customer"), {NILE: 4200, SAFA: 5400, NONE: -2600})

	def test_c03_product_and_customer(self):
		"""The second rule: each product's part over those who bought it. It takes the place of the part no
		customer was known for, and is never added to it."""
		first = self.preview(self.cycle("campaign")).submit()
		books = self.books()
		first.reload().cancel()
		cycle = frappe.get_doc("Allocation Cycle", first.cycle)
		cycle.cancel()
		amended = frappe.copy_doc(cycle)
		amended.update({"amended_from": cycle.name, "docstatus": 0})
		amended.segments[0].customer_basis = "Quantity"
		run = self.preview(amended.insert().submit())
		self.assertEqual({s.target: s.amount for s in run.shares}, {A: 1200, B: 800})
		self.assertEqual(
			[(r.sequence, r.item, r.customer, r.basis, r.percent, r.amount) for r in run.customer_shares],
			[
				(1, A, NILE, 90, 60, 720),
				(1, A, SAFA, 60, 40, 480),
				(1, B, NILE, 60, 40, 320),
				(1, B, SAFA, 90, 60, 480),
			],
		)
		run.submit()
		self.assertEqual(self.books(), books)
		lines = frappe.get_all(
			management_lines.LINE,
			{"allocation_run": run.name},
			["holder_type", "holder", "customer", "account", "cost_center", "sequence", "amount"],
			order_by="amount, holder",
		)
		self.assertEqual(sum(line.amount for line in lines), 0)
		self.assertEqual(
			{(line.account, line.cost_center) for line in lines},
			{(self.full(CAMPAIGN), self.full("Selling"))},
		)
		self.assertEqual(
			{(line.holder, line.customer): line.amount for line in lines if line.holder_type == "Item"},
			{(A, NILE): 720, (A, SAFA): 480, (B, NILE): 320, (B, SAFA): 480},
		)
		self.assertEqual(self.profit("Customer"), {NILE: 3160, SAFA: 4440, NONE: -600})
		self.assertEqual(self.profit("Item"), {A: 3120, B: 4480, NONE: -600})
		self.assertEqual(self.profit("Cost Center"), {"Selling": 7600, "Preparation": -600})
		self.assertEqual(self.profit("Item", customer=NILE, field="overhead"), {A: 720, B: 320})
		# the department's view of the same run: products, whoever bought them
		rows, _note = self.report("Cost After Allocation", view="Beneficiaries")
		self.assertEqual({r.beneficiary: r.result for r in rows if r.beneficiary}, {A: 1200, B: 800})
		# applied once; reversed, the ledger is as it was
		self.assertEqual(self.preview(amended).status, "Blocked")
		run.reload().cancel()
		self.assertEqual(self.profit("Customer"), {NILE: 4200, SAFA: 5400, NONE: -2600})


class TestCustomersOfAnItem(January):
	"""Edges of the division of a product's share among its customers."""

	title, abbr = "_Test January Pairs", "TJNP"

	def test_by_net_amount_and_whole_coins(self):
		run = self.preview(self.cycle("net", "Net Amount"))
		# 8,100 and 6,000 of A; 7,200 and 10,800 of B
		self.assertEqual(
			self.pairs(run), {(A, NILE): 689.36, (A, SAFA): 510.64, (B, NILE): 320, (B, SAFA): 480}
		)
		self.assertEqual(sum(row.amount for row in run.customer_shares), 2000)

	def test_returns_and_products_nobody_bought(self):
		"""Goods that came back weigh nothing. A product with no buyer left keeps its share without a customer."""
		sales.give_back(self.safa, "2026-01-30", {1: 60})
		run = self.preview(self.cycle("returned", "Quantity"))
		self.assertEqual(self.pairs(run)[A, NILE], 1200)
		self.assertEqual(self.pairs(run)[A, SAFA], 0)
		sales.give_back(self.nile, "2026-01-30", {1: 90})
		run.refresh_preview()
		self.assertEqual(self.pairs(run)[A, None], 1200)
		self.assertEqual(run.status, "Preview")
		run.submit()
		self.assertEqual(self.profit("Customer", "overhead"), {NILE: 320, SAFA: 480, NONE: 1800})
		self.assertEqual(self.profit("Item", "overhead"), {A: 1200, B: 800, NONE: 600})

	def test_a_sale_after_the_preview_stops_the_approval(self):
		run = self.preview(self.cycle("late sale", "Quantity"))
		# the same proportions, so the same amounts: the weights approved must still be those of the sales
		for buyer, quantities in ((NILE, (90, 60)), (SAFA, (60, 90))):
			rows = [(A, quantities[0], 1), (B, quantities[1], 1)]
			self.sell("2026-01-31", buyer, rows, update_stock=0)
		self.assertRaisesRegex(frappe.ValidationError, "changed since this preview", run.submit)
		run.reload()
		run.refresh_preview()
		self.assertEqual(run.customer_shares[0].basis, 180)
		run.submit()

	def test_only_the_period_and_the_company(self):
		self.sell("2026-02-10", SAFA, [(A, 500, 100)], update_stock=0)
		other = copy.deepcopy(demo.ACTIVITIES["service"])
		other.update(company="_Test January Other", abbr="TJNO", entries=[])
		company = demo.build(other).name
		sales.invoice(company, "2026-01-20", SAFA, [(A, 500, 100)], "Program One")
		run = self.preview(self.cycle("scope", "Quantity"))
		self.assertEqual(self.pairs(run)[A, SAFA], 480)

	def test_the_cost_goes_no_further(self):
		"""A later step that takes from the product would lose whose part it moves."""
		steps = [
			{
				"source": "Selling",
				"account": CAMPAIGN,
				"method": "Equal Parts",
				"target_type": "Item",
				"customer_basis": "Quantity",
			},
			{
				"source_type": "Item",
				"source": A,
				"take_from": "Earlier Segments",
				"method": "Equal Parts",
				"target_type": "Customer",
			},
		]
		with self.assertRaisesRegex(frappe.ValidationError, "among customers"):
			demo.cycle(self.company, "_Test Jan further", steps, [(1, A, {}), (2, NILE, {})])
		steps[0]["customer_basis"] = None
		run = self.preview(demo.cycle(self.company, "_Test Jan further", steps, [(1, A, {}), (2, NILE, {})]))
		self.assertEqual([s.allocated for s in run.segments], [2000, 2000])
		# only a product is divided so: the setting of another beneficiary type is dropped
		steps[0].update(target_type="Cost Center", customer_basis="Quantity")
		cycle = demo.cycle(self.company, "_Test Jan center", steps[:1], [(1, "Shared", {})])
		self.assertFalse(cycle.segments[0].customer_basis)

	def test_credits_through_several_accounts(self):
		"""Positive and negative cost of several accounts: every account, product and customer adds up."""
		demo.journal(self.company, "2026-01-30", "Telephone Expenses", {"Selling": 100.01})
		demo.journal(self.company, "2026-01-30", "Travel Expenses", {"Selling": -33.34})
		steps = [
			{
				"source": "Selling",
				"account": "Indirect Expenses",
				"method": "Fixed Weight",
				"target_type": "Item",
				"customer_basis": "Quantity",
			}
		]
		targets = [(1, A, {"value": 1}), (1, B, {"value": 2})]
		run = self.preview(demo.cycle(self.company, "_Test Jan coins", steps, targets)).submit()
		by = {"account": {}, "holder": {}, "customer": {}}
		for line in frappe.get_all(
			management_lines.LINE,
			{"allocation_run": run.name},
			["account", "holder", "customer", "amount"],
		):
			for field, found in by.items():
				found[line[field]] = flt(found.get(line[field], 0) + line.amount, 2)
		self.assertEqual(set(by["account"].values()), {0})
		total = flt(run.segments[0].allocated)
		self.assertEqual(flt(by["holder"][A] + by["holder"][B], 2), total)
		self.assertEqual(flt(by["customer"][NILE] + by["customer"][SAFA], 2), total)
		shares = {s.target: s.amount for s in run.shares}
		self.assertEqual({item: by["holder"][item] for item in shares}, shares)

	def test_who_sees_the_customers(self):
		run = self.preview(self.cycle("seen", "Quantity")).submit()
		email = f"{frappe.generate_hash(length=10)}@example.com"
		user = frappe.get_doc(doctype="User", email=email, first_name="January", send_welcome_email=0)
		user.append("roles", {"role": "Accounts User"})
		user.insert()
		frappe.get_doc(doctype="User Permission", user=email, allow="Customer", for_value=NILE).insert()
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(email)
		seen = frappe.get_list(management_lines.LINE, {"allocation_run": run.name}, pluck="customer")
		self.assertEqual({name for name in seen if name}, {NILE})
		self.assertFalse(frappe.has_permission("Allocation Run", doc=run.name))
		rows, note = self.report("Sales Profitability", basis="Posting Period", group_by="Customer")
		self.assertNotIn(SAFA, {row.key_1 for row in rows})
		self.assertIn("not the whole company", note)
		self.assertIn("not the whole company", self.report("Cost After Allocation")[1])
		# weights read from part of the sales would be wrong, not just partial
		frappe.set_user("Administrator")
		run.reload().cancel()
		frappe.set_user(email)
		self.assertRaises(
			frappe.PermissionError,
			frappe.get_doc(doctype="Allocation Run", cycle=run.cycle, **JAN).insert,
		)


class TestAfterApproval(January):
	title, abbr = "_Test January Later", "TJNL"

	def test_c04_weights_of_each_month(self):
		"""1,000 of January by 3 to 1 and 3,000 of February by 1 to 3. One run of both months divides all of it by the
		hours of both, 4 to 4: another result, and neither is an error."""
		demo.key_figure("_Test Jan Tickets", target_type="Item")
		for period, amount, hours in ((JAN, 1000, (3, 1)), (FEB, 3000, (1, 3))):
			demo.journal(self.company, period["to_date"], "Telephone Expenses", {"Helpdesk": amount})
			demo.reading(self.company, "_Test Jan Tickets", dict(zip((A, B), hours, strict=True)), **period)
		cycle = demo.cycle(
			self.company,
			"_Test Jan tickets",
			[
				{
					"source": "Helpdesk",
					"method": "Key Figure",
					"key_figure": "_Test Jan Tickets",
					"target_type": "Item",
				}
			],
			[(1, A, {}), (1, B, {})],
		)

		def shares(run):
			return {s.target: s.amount for s in run.shares}

		both = self.preview(cycle, BOTH)
		self.assertEqual(shares(both), {A: 2000, B: 2000})
		both.delete()
		first = self.preview(cycle).submit()
		self.assertEqual(shares(first), {A: 750, B: 250})
		second = self.preview(cycle, FEB)
		self.assertEqual(shares(second), {A: 750, B: 2250})
		second.delete()
		# over an applied January only February's cost is left, but by the hours of the whole period
		over = self.preview(cycle, BOTH)
		self.assertEqual((over.segments[0].consumed, shares(over)), (1000, {A: 1500, B: 1500}))
		over.submit()
		self.assertEqual(self.profit("Item", "overhead", **BOTH), {A: 2250, B: 1750, NONE: 2600})

	def test_c05_source_cancelled(self):
		"""The agency's invoice is cancelled after the approval, and billed again."""
		run = self.preview(cycle := self.cycle("cancelled", "Quantity")).submit()
		self.campaign.reload().cancel()
		self.assertEqual(self.profit("Customer"), {NILE: 4200, SAFA: 5400, NONE: -600})
		self.assertIn(run.name, self.note)  # named, and no share of a cost that is gone
		sales.bill(
			self.company, "2026-01-28", "_Test Jan Agency", "_Test Jan Campaign", 2500, CAMPAIGN, "Selling"
		)
		self.assertEqual(self.profit("Customer")[NONE], -3100)  # the expense is in the ledger, for all to see
		again = self.preview(cycle)
		self.assertIn(run.name, again.problems)
		self.assertRaises(frappe.ValidationError, again.submit)
		run.reload().cancel()
		again.reload()
		again.refresh_preview()
		again.submit()
		self.assertEqual(self.pairs(again)[A, NILE], 900)
		self.assertEqual(self.profit("Customer")[NONE], -600)

	def test_c05_manufacture_entry_cancelled(self):
		"""Ten hours more: the goods carry 11,000, more than the 5,000 of wages and 2,000 of energy. The 700 over may
		be the telephone's, so that much of its 1,000 waits, and 300 goes to the products."""
		entry = self.make(A, 40, hours=10, start="2026-01-10 08:00:00")
		demo.journal(self.company, "2026-01-26", "Telephone Expenses", {"Preparation": 1000})
		cycle = demo.cycle(
			self.company,
			"_Test Jan factory",
			[
				{
					"source": "Preparation",
					"account": "Indirect Expenses",
					"method": "Equal Parts",
					"target_type": "Item",
				}
			],
			[(1, A, {}), (1, B, {})],
		)
		run = self.preview(cycle).submit()
		step = run.segments[0]
		self.assertEqual(
			(step.loaded, step.pending_review, step.unclassified_held, step.allocated), (10300, 300, 700, 300)
		)
		entry.reload().cancel()
		again = self.preview(cycle)
		self.assertIn(entry.name, again.problems)
		self.assertIn(run.name, again.problems)
		self.assertRaises(frappe.ValidationError, again.submit)
		# no expense left the ledger: the credit of the ten hours went with the entry, so 1,000 more is of the period
		self.assertEqual(self.ledger(), 6000)
		run.reload().cancel()
		again.reload()
		again.refresh_preview()
		step = again.segments[0]
		self.assertEqual(
			(step.loaded, step.pending_review, step.unclassified_held, step.allocated), (10000, 600, 0, 1000)
		)

	def test_c05_freight_linked_after_approval(self):
		"""1,000 of freight nobody linked was allocated to the products; then it is linked to a sale."""
		late = self.carrier(1000)
		cycle = demo.cycle(
			self.company,
			"_Test Jan freight",
			[{"source": "Selling", "account": FREIGHT, "method": "Equal Parts", "target_type": "Item"}],
			[(1, A, {}), (1, B, {})],
		)
		run = self.preview(cycle)
		self.assertEqual((run.segments[0].direct, run.moved), (1500, 1000))
		run.submit()
		self.assertEqual(self.profit("Item", "freight"), {A: 1280, B: 1220, NONE: 0})
		sales.link(late, self.nile, share=100)
		self.assertEqual(self.profit("Customer", "freight"), {NILE: 1900, SAFA: 600, NONE: 0})
		self.assertIn(run.name, self.note)
		self.assertEqual(sum(self.profit("Item", "freight").values()), 2500)  # once, not 3,500
		run.reload().cancel()
		self.assertEqual(self.profit("Customer", "freight"), {NILE: 1900, SAFA: 600, NONE: 0})
		self.assertNotIn(run.name, self.note)


class TestSplitTwoWays(January):
	title, abbr = "_Test January Split", "TJNS"

	def test_c06_standard_and_temporary(self):
		"""Shared is split by ERPNext in the ledger, Helpdesk by Financial Budget in its report, expenses only.
		Neither is split again; Helpdesk's income is not covered, and its reference column is not in the total."""
		if "financial_budget" not in frappe.get_installed_apps():
			self.skipTest("Financial Budget is not installed")
		frappe.get_doc(
			doctype="Cost Center Allocation",
			company=self.company,
			main_cost_center=self.full("Shared"),
			valid_from="2026-01-01",
			allocation_percentages=[
				{"cost_center": self.full("Selling"), "percentage": 60},
				{"cost_center": self.full("Preparation"), "percentage": 40},
			],
		).insert().submit()
		demo.journal(self.company, "2026-01-27", "Telephone Expenses", {"Shared": 1000})
		demo.journal(self.company, "2026-01-27", "Travel Expenses", {"Helpdesk": 500})
		demo.journal(self.company, "2026-01-27", "Service", {"Helpdesk": -200})
		frappe.get_doc(
			doctype="Financial Statement Mapping",
			company=self.company,
			template="Manufacturing v1",
			enable_temporary_allocation=1,
			allocation_from_date="2026-01-01",
			allocation_to_date="2026-12-31",
			allocate_actual=1,
			allocation_rules=[
				{
					"source_cost_center": self.full("Helpdesk"),
					"target_cost_center": self.full("Selling"),
					"allocation_percentage": 100,
					"allocation_scope": "Expenses Only",
				}
			],
			reporting_columns=[
				{"column_code": code, "column_label": code, "cost_center": self.full(center), **extra}
				for code, center, extra in (
					("SELL", "Selling", {"include_by_default": 1}),
					("MAKE", "Preparation", {"include_by_default": 1}),
					("DESK", "Helpdesk", {"include_by_default": 0, "reference_only": 1}),
				)
			],
		).insert()

		def step(source, account):
			return {"source": source, "account": account, "method": "Equal Parts", "target_type": "Item"}

		run = self.preview(
			demo.cycle(
				self.company,
				"_Test Jan split",
				[
					step("Selling", "Telephone Expenses"),
					step("Helpdesk", "Indirect Expenses"),
					step("Helpdesk", "Service"),
				],
				[(i, item, {}) for i in (1, 2, 3) for item in (A, B)],
			)
		)
		standard, temporary, income = run.segments
		self.assertEqual((standard.ledger, standard.ledger_allocated, standard.pool), (600, 600, 0))
		self.assertEqual((temporary.ledger, temporary.temporary, temporary.pool), (500, 500, 0))
		self.assertEqual((income.temporary, income.pool), (0, -200))

		rows, _note = self.report(
			"Cost Center and Statement Coverage", view="Lines", statement="Profit and Loss"
		)
		by = {(r.account.split(" - ")[0], r.cost_center.split(" - ")[0]): r for r in rows if r.account}
		for center in ("Selling", "Preparation"):
			row = by["Telephone Expenses", center]
			self.assertEqual((row.allocated_from, row.temporary), (self.full("Shared"), None))
			self.assertIn("GL_SPLIT_CONFIRMED", row.reasons)
		self.assertEqual(by["Travel Expenses", "Helpdesk"].temporary, 500)
		self.assertIsNone(by["Service", "Helpdesk"].temporary)

		rows, _note = self.report("Cost Center and Statement Coverage", view="Summary")
		split = next(r for r in rows if r.code == "GL_SPLIT_CONFIRMED")
		self.assertEqual((split.value, split.main_value, split.lines, split.vouchers), (1000, None, 2, 1))


class TestCoverageOfJanuary(January):
	title, abbr = "_Test January Coverage", "TJNC"

	def summary(self, **filters):
		rows, self.note = self.report("Cost Center and Statement Coverage", view="Summary", **filters)
		return {row.code or row.label: row for row in rows}

	def test_beneficiaries_of_the_period(self):
		"""Income 32,100, goods 21,000, freight 1,500, campaign 2,000, factory 10,600 and its credit 10,000: 77,200 of
		absolute amounts, of which 54,600 have a product and a customer before the campaign is decided."""
		names = [
			"Attributed to an item",
			"Attributed to a customer",
			"Attributed to an item and its customer",
		]

		def covered():
			found = self.summary(statement="Profit and Loss")
			return [(found[name].value, found[name].covered_value) for name in names]

		self.assertEqual(covered(), [(77200, 54600)] * 3)
		run = self.preview(self.cycle("item only")).submit()
		self.assertEqual(covered(), [(77200, 56600), (77200, 54600), (77200, 54600)])
		run.reload().cancel()
		self.preview(self.cycle("pairs", "Quantity")).submit()
		self.assertEqual(covered(), [(77200, 56600)] * 3)
		# one department, chosen twice: itself and the group above it, whose centers each count once
		row = self.summary(statement="Profit and Loss", cost_center=[self.full("Selling")])[names[2]]
		self.assertEqual((row.value, row.covered_value), (56600, 56600))
		top = frappe.db.get_value("Cost Center", self.full("Selling"), "parent_cost_center")
		both = self.summary(statement="Profit and Loss", cost_center=[top, self.full("Selling")])
		self.assertEqual((both[names[2]].value, both["Mapped to a statement line"].lines), (77200, 0))
		self.assertEqual(
			both["Proven by document rows"],
			self.summary(statement="Profit and Loss")["Proven by document rows"],
		)
		# a voucher or a project has no part of a run: not available, never a wrong percentage
		row = self.summary(statement="Profit and Loss", voucher_no=self.nile.name)[names[0]]
		self.assertIsNone(row.value_percent)

	def test_disabled_center_is_named_and_not_held(self):
		"""ERPNext keeps no date of the disabling, so nothing says the entry was wrong when it was posted."""
		demo.journal(self.company, "2026-01-27", "Telephone Expenses", {"Helpdesk": 700})
		center = frappe.get_doc("Cost Center", self.full("Helpdesk"))
		center.disabled = 1
		center.save()
		row = self.summary(statement="Profit and Loss")["CC_DISABLED"]
		self.assertEqual((row.lines, row.value, row.main_value), (1, 700, None))
		run = self.preview(
			demo.cycle(
				self.company,
				"_Test Jan disabled",
				[{"source": "Helpdesk", "method": "Equal Parts", "target_type": "Item"}],
				[(1, A, {})],
			)
		)
		self.assertEqual((run.segments[0].held, run.moved), (0, 700))

	def test_filters_and_columns(self):
		project = frappe.get_doc(
			doctype="Project", project_name=f"_Test Jan {self.abbr}", company=self.company
		).insert()
		demo.journal(
			self.company, "2026-01-27", "Travel Expenses", {"Selling": 40, "Shared": 60}, project=project.name
		)
		lines, _note = self.report(
			"Cost Center and Statement Coverage",
			view="Lines",
			statement="Profit and Loss",
			project=project.name,
		)
		self.assertEqual(sorted(line.debit for line in lines if line.account), [40, 60])
		self.assertEqual({line.proof for line in lines if line.account}, {"Single Row"})
		self.assertEqual(self.summary(project=project.name)["Cost center present and valid"].vouchers, 1)
		several, _note = self.report(
			"Cost Center and Statement Coverage", view="Lines", statement="Profit and Loss", proof="Not Found"
		)
		self.assertEqual({line.proof for line in several if line.account} - {"Not Found"}, set())

		# 100 of another currency at 50: the three currencies of the line, each with its amount
		self.assertEqual(
			self.summary(transaction_currency="USD").get("Cost center present and valid").lines, 0
		)
		sales.document(
			"Purchase Invoice",
			self.company,
			"2026-01-30",
			supplier=sales.supplier("_Test Jan Agency"),
			currency="USD",
			conversion_rate=50,
			bill_no=frappe.generate_hash(length=8),
			items=[
				{
					"item_code": sales.item("_Test Jan Campaign", stock=0),
					"qty": 1,
					"rate": 100,
					"expense_account": self.full(CAMPAIGN),
					"cost_center": self.full("Selling"),
				}
			],
		)
		(line,) = [
			row
			for row in self.report(
				"Cost Center and Statement Coverage",
				view="Lines",
				statement="Profit and Loss",
				transaction_currency="USD",
			)[0]
			if row.account
		]
		self.assertEqual(
			(line.debit, line.transaction_amount, line.transaction_exchange_rate, line.account_amount),
			(5000, 100, 50, 5000),
		)
		self.assertEqual((line.transaction_currency, line.account_currency), ("USD", "EGP"))

	def test_reading_changes_nothing(self):
		before = self.books(), frappe.db.count("Allocation Run"), frappe.db.count(management_lines.LINE)
		for view in ("Summary", "Accounts", "Lines"):
			self.report("Cost Center and Statement Coverage", view=view)
		for name in ("Sales Profitability", "Cost After Allocation"):
			self.report(name)
		self.assertEqual(
			before, (self.books(), frappe.db.count("Allocation Run"), frappe.db.count(management_lines.LINE))
		)

	def test_several_reasons_count_once(self):
		"""Case C02 of the plan: every reason is shown, the amount is in one main reason only."""
		center = frappe.get_cached_value("Company", self.company, "cost_center")
		demo.journal(
			self.company, "2026-01-27", "Telephone Expenses", {center.removesuffix(f" - {self.abbr}"): 80}
		)
		entry = frappe.db.get_value("GL Entry", {"company": self.company, "debit": 80, "cost_center": center})
		# what an older ERPNext left on a line: the document's currency amount does not give the ledger's
		frappe.db.set_value(
			"GL Entry",
			entry,
			{
				"transaction_currency": "USD",
				"transaction_exchange_rate": 50,
				"debit_in_transaction_currency": 80,
			},
		)
		found = self.summary(statement="Profit and Loss", voucher_type="Journal Entry")
		self.assertEqual((found["CC_DEFAULT"].value, found["CC_DEFAULT"].main_value), (80, 0))
		self.assertEqual((found["FX_MISMATCH"].value, found["FX_MISMATCH"].main_value), (80, 80))
		reasons = [found[code].main_value or 0 for code in coverage.REASONS if code in found]
		self.assertEqual(sum(reasons), 80)
