"""The second example of the plan, its actual side: local and export sales, a return, an opening stock, goods by FIFO,
a discount agreed on the total, a campaign for one item, and a gain on the exchange rate. The figures are typed from
the specification."""

from typing import ClassVar

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import statement
from controlling.channels import FIELD
from controlling.tests import demo, sales, training
from controlling.tests.training import JAN

PREFIX = "_TMX "
H, D, NILE, OASIS, ROWAD = "H", "D", "NILE", "OASIS", "ROWAD"
OPENING = {H: (100, 165), D: (50, 260)}
OPENING_MATERIALS = {H: (100, 120), D: (50, 200)}


class Mixed(training.Month):
	centers: ClassVar = {
		"7101": "7101 Herbs",
		"7303": "7303 Dates",
		"1001": "1001 Factory",
		"3001": "3001 Local Freight",
		"3002": "3002 Export Freight",
		"4001": "4001 Marketing",
		"2001": "2001 Administration",
	}
	accounts: ClassVar = {
		"Labour": "Factory Wages",
		"Electricity": "Factory Electricity",
		"Rent": "Factory Rent",
		"Freight": "Freight Out",
		"Commission": "Sales Commission",
		"Service": "Customer Service",
		"Campaign": "Campaigns",
		"loading": "Costs Loaded on Stock",
		"administration": "Administration",
		"depreciation": "Office Depreciation",
		"interest": "Interest",
		"sales": "Goods Sales",
		"discount": "Agreed Discounts",
		"other": "Sundry Income",
		"sold": "Goods Sold",
	}
	income, conversion = ("sales", "discount", "other"), ("Labour", "Electricity", "Rent")
	production: ClassVar = {  # made, raw material and packaging, wages, power, rent; the raw material alone is not given
		H: (1000, 100000, 25000, 21000, 11000, 15000),
		D: (600, 90000, 33000, 18000, 6600, 12000),
	}
	customers, channels, valuation = (NILE, OASIS, ROWAD), ("LOCAL", "EXPORT"), "FIFO"
	opening = OPENING

	def masters(self):
		super().masters()
		for component, names in {
			"Sales": ("sales", "discount"),
			"Other Cost to Serve": ("Service", "Campaign"),
			"Overhead and Other": ("administration", "depreciation"),
		}.items():
			for name in names:
				frappe.db.set_value("Account", self.account(name), "controlling_margin_component", component)

	def make(self):
		for item, (quantity, rate) in self.opening.items():
			sales.receive(self.company, "2026-12-31", self.name(item), quantity, rate)
		super().make()

	def spend(self):
		for name, amount in (("Labour", 39000), ("Electricity", 17600), ("Rent", 30000)):
			self.journal(name, "1001", amount)
		self.journal("Freight", "3001", 11200)
		self.journal("Freight", "3002", 8800)
		self.journal("Campaign", "4001", 5500)
		self.journal("administration", "2001", 21000)
		self.journal("depreciation", "2001", 2000)
		self.journal("interest", "2001", 1600)
		self.journal("other", "2001", -2500)

	def sale(self, customer, item, quantity, price, date, channel, discount=0, currency="EGP", rate=1):
		"""Delivered from the store the goods are in: the opening stock is in Stores, the month's in Finished Goods."""
		opening = quantity <= self.opening[item][0] and channel == "LOCAL"
		doc = sales.invoice(
			self.company,
			date,
			self.name(customer),
			[(self.name(item), quantity, price)],
			self.centers["7101" if item == H else "7303"],
			submit=False,
			update_stock=1,
			currency=currency,
			conversion_rate=rate,
			debit_to=self.receivable(currency),
			set_warehouse=demo.full_name(self.company, "Account", "Stores" if opening else "Finished Goods"),
		)
		doc.items[0].update(
			{
				FIELD: channel,
				"price_list_rate": price,
				"discount_percentage": discount,
				"rate": price * (100 - discount) / 100,
				"margin_type": None,  # a site may keep the first price of an item, and add the rest as a margin
				"margin_rate_or_amount": 0,
				"income_account": self.account("sales"),
				"expense_account": self.account("sold"),
			}
		)
		doc.save()
		return doc.submit()

	def receivable(self, currency):
		if currency == "EGP":
			return demo.full_name(self.company, "Account", "Debtors")
		frappe.db.set_value("Currency", currency, "enabled", 1)
		return sales.master(
			"Account",
			f"Debtors {currency} - {self.abbr}",
			account_name=f"Debtors {currency}",
			company=self.company,
			parent_account=demo.full_name(self.company, "Account", "Accounts Receivable"),
			account_type="Receivable",
			account_currency=currency,
		)

	def sell(self):
		"""The local sales take the opening stock first, then the goods of the month; the export comes after them."""
		self.sale(NILE, H, 100, 300, "2027-01-12", "LOCAL", discount=5)
		herbs = self.sale(NILE, H, 520, 300, "2027-01-12", "LOCAL", discount=5)
		self.sale(NILE, D, 50, 400, "2027-01-12", "LOCAL")
		dates = self.sale(NILE, D, 230, 400, "2027-01-12", "LOCAL")
		self.oasis = self.sale(OASIS, H, 320, 6, "2027-01-20", "EXPORT", currency="EUR", rate=56)
		self.rowad = self.sale(ROWAD, D, 220, 9, "2027-01-20", "EXPORT", currency="USD", rate=51)
		self.back = sales.give_back(herbs, "2027-01-22", {1: 20})
		self.discounts(herbs, dates)

	def discounts(self, herbs, dates):
		"""2% of what the customer bought in the month, by one settlement."""
		doc = frappe.get_doc(
			doctype="Journal Entry",
			company=self.company,
			posting_date="2027-01-31",
			accounts=[
				{
					"account": self.account("discount"),
					"cost_center": self.center(center),
					"debit_in_account_currency": amount,
				}
				for center, amount in (("7101", 3420), ("7303", 2240))
			]
			+ [
				{
					"account": self.receivable("EGP"),
					"party_type": "Customer",
					"party": self.name(NILE),
					"credit_in_account_currency": 5660,
				}
			],
		).insert()
		doc.submit()
		for row, sale in zip(doc.accounts, (herbs, dates), strict=False):
			sales.link(doc, sale, source_row=row.name)

	def serve(self):
		for name, sale, amount in (
			("Commission", self.oasis, 1075.20),
			("Commission", self.rowad, 1009.80),
			("Service", self.rowad, 3500),
		):
			bill = sales.bill(
				self.company,
				"2027-01-28",
				f"{self.prefix}Agent",
				f"{self.prefix}{name} Bill",
				amount,
				self.accounts[name],
				self.centers["3002"],
			)
			sales.link(bill, sale)
		self.collect()

	def collect(self):
		"""1,920 euros, booked at 56 and received at 57: a gain of 1,920, once."""
		frappe.get_doc(
			doctype="Journal Entry",
			company=self.company,
			posting_date="2027-01-30",
			multi_currency=1,
			accounts=[
				{
					"account": demo.full_name(self.company, "Account", "Cash"),
					"debit_in_account_currency": 109440,
				},
				{
					"account": self.receivable("EUR"),
					"party_type": "Customer",
					"party": self.name(OASIS),
					"credit_in_account_currency": 1920,
					"exchange_rate": 56,
					"reference_type": "Sales Invoice",
					"reference_name": self.oasis.name,
				},
				{
					"account": demo.full_name(self.company, "Account", "Exchange Gain/Loss"),
					"cost_center": self.center("2001"),
					"credit_in_account_currency": 1920,
				},
			],
		).insert().submit()

	def share(self):
		"""Freight by the units each customer took, the campaign to its item, the administration as finance decided."""

		def row(key, account, source, item, **fields):
			return {
				"row_id": key,
				"expense_account": self.account(account),
				"source_cost_center": self.center(source),
				"item_code": self.name(item),
				"basis": "Weight",
				**fields,
			}

		doc = frappe.get_doc(
			doctype="Monthly Cost Allocation",
			company=self.company,
			**JAN,
			reference="January 2027",
			details=[
				row(
					f"F{number}",
					"Freight",
					source,
					item,
					customer=self.name(customer),
					sales_channel=channel,
					quantity=units,
					tariff=160,
				)
				for number, (source, item, customer, channel, units) in enumerate(
					(
						("3001", H, NILE, "LOCAL", 20),
						("3001", D, NILE, "LOCAL", 50),
						("3002", H, OASIS, "EXPORT", 15),
						("3002", D, ROWAD, "EXPORT", 40),
					)
				)
			]
			+ [
				row("C1", "Campaign", "4001", H, value=1),
				row("A1", "administration", "2001", H, value=11500, basis="Amount"),
				row("A2", "administration", "2001", D, value=9500, basis="Amount"),
			],
		).insert()
		doc.prepare_analysis()
		doc.submit()
		frappe.get_doc("Allocation Run", doc.preview()).submit()
		return doc.reload()


class MixedMaterials(Mixed):
	loads, opening = False, OPENING_MATERIALS


class MixedCase(FrappeTestCase):
	def read(self, month, by, view=statement.AFTER):
		"""{line: {member: actual}}; the whole company has no name."""
		found = statement.read({"company": month.company, **JAN, "view": view, "columns_by": by})
		return {
			line.code: {
				(member[0] or "").removeprefix(month.prefix) if member else "": flt(cell["actual"], 2)
				for member, cell in line.cells.items()
				if cell.get("actual")
			}
			for line in found.lines
		}

	def closing(self, month):
		return dict(
			frappe.db.sql(
				"""select replace(item_code, %s, ''), round(sum(stock_value_difference), 2)
				from `tabStock Ledger Entry` where company = %s and is_cancelled = 0 and item_code in %s
				group by item_code""",
				(month.prefix, month.company, [month.name(item) for item in month.production]),
			)
		)


class TestFullCost(MixedCase):
	def test_the_month_of_the_specification(self):
		month = Mixed("_Test Mixed Month", "TMXM", PREFIX).build()
		month.prove(*month.entries.values())
		self.assertEqual(self.closing(month), {H: 30960, D: 39900})
		month.share()
		items = self.read(month, "Item")
		self.assertEqual(items["NET_SALES"][""], 485840)
		self.assertEqual(items["COMMERCIAL_DISCOUNT"], {"": -5660, H: -3420, D: -2240})
		self.assertEqual(items["RETURNS"], {"": -5700, H: -5700})
		self.assertEqual((items["OTHER_INCOME"], items["OTHER_EXPENSE"]), ({"": 2500}, {"": 1920 - 1600}))
		self.assertEqual(items["COGS"], {"": -290240, H: -157540, D: -132700})
		self.assertEqual({k: items["OPERATING"][k] for k in (H, D)}, {H: 93884.80, D: 49630.20})
		# what no item has: 3,000 of rent the goods did not take, and the depreciation of the offices
		self.assertEqual(items["OPERATING"][""], 143515 - 3000 - 2000)
		self.assertEqual(items["NET_RESULT"][""], 141335)
		customers = self.read(month, "Customer")
		self.assertEqual(
			{k: customers["OPERATING"][k] for k in (NILE, OASIS, ROWAD)},
			{NILE: 89460, OASIS: 49004.80, ROWAD: 31550.20},
		)
		self.assertEqual(customers["NET_RESULT"][""], 141335)
		centers = self.read(month, "Cost Center", statement.BEFORE)
		self.assertEqual(centers["NET_RESULT"][month.center("1001")], -3000)
		self.assertEqual(centers["NET_RESULT"][month.center("3002")], -8800 - 1075.20 - 1009.80 - 3500)
		self.assertEqual(centers["NET_RESULT"][""], 141335)
		channels = self.read(month, "Sales Channel")
		self.assertEqual(
			{k: channels["OPERATING"][k] for k in month.channels}, {"LOCAL": 89460, "EXPORT": 80555}
		)


class TestMaterials(MixedCase):
	def test_goods_at_materials_only(self):
		"""10,110 less profit than at full cost: what the stock at the end and at the start would have carried."""
		month = MixedMaterials("_Test Mixed Materials", "TMXN", "_TMY ").build()
		month.share()
		self.assertEqual(self.closing(month), {H: 180 * 125, D: 150 * 205})
		items = self.read(month, "Item")
		self.assertEqual(items["COGS"], {"": -216750, H: -114500, D: -102250})
		self.assertEqual(items["FACTORY"][""], -86600)
		self.assertEqual(items["NET_RESULT"][""], 131225)
