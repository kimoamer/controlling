"""The actual side of the shared example of January 2027: two items, two customers, one channel.

The plan side is in Revenue Budget and Financial Budget; `Month` builds the ledger of the same company, or of one of
its own when they are not on the site. The figures are typed from the specification."""

import frappe

from controlling.channels import FIELD
from controlling.tests import demo, orders, sales

JAN = {"from_date": "2027-01-01", "to_date": "2027-01-31"}
CENTERS = {
	"7101": "7101 Herbs",
	"1001": "1001 Factory",
	"3001": "3001 Local Freight",
	"2001": "2001 Administration",
}
SALES = {  # (item, customer): quantity, price before the discount; 20 after it, but for the one with another price
	("H0015", "NILE"): (3500, 21),
	("H0015", "SAFA"): (1500, 21),
	("H1029", "NILE"): (2000, 22),
	("H1029", "SAFA"): (1000, 21),
}
FREIGHT = {("H0015", "NILE"): 5500, ("H0015", "SAFA"): 1500, ("H1029", "NILE"): 2500, ("H1029", "SAFA"): 500}
COMMISSION = {
	("H0015", "NILE"): 1750,
	("H0015", "SAFA"): 750,
	("H1029", "NILE"): 1000,
	("H1029", "SAFA"): 500,
}
PRODUCTION = {  # item: made, raw material, packaging, wages, power, depreciation
	"H0015": (6000, 48000, 12000, 9000, 6000, 3000),
	"H1029": (4000, 32000, 8000, 6000, 4000, 2000),
}
ACCOUNTS = {
	"Labour": "Factory Wages",
	"Electricity": "Factory Electricity",
	"Depreciation": "Factory Depreciation",
	"Freight": "Freight Out",
	"Commission": "Sales Commission",
	"loading": "Costs Loaded on Stock",
	"administration": "Administration",
	"sales": "Herb Sales",
	"sold": "Herbs Sold",
}
PROFIT = {  # after all shares, by the specification
	("H0015", "NILE"): 14625,
	("H0015", "SAFA"): 7125,
	("H1029", "NILE"): 9000,
	("H1029", "SAFA"): 5250,
}


class Month:
	"""company, abbr: of the ledger. prefix: before the items' and the customers' names, for a company of its own.
	loads: whether the cost of the factory is put on the goods, or stays an expense of the month."""

	centers, accounts, production, sales = CENTERS, ACCOUNTS, PRODUCTION, SALES
	serving = {"Freight": FREIGHT, "Commission": COMMISSION}  # noqa: RUF012
	conversion = ("Labour", "Electricity", "Depreciation")
	customers, channels, valuation = ("NILE", "SAFA"), ("LOCAL",), "Moving Average"
	income = ("sales",)
	loads = True

	def __init__(self, company, abbr, prefix=""):
		self.company, self.abbr, self.prefix = company, abbr, prefix

	def center(self, code):
		return f"{self.centers[code]} - {self.abbr}"

	def account(self, name):
		return f"{self.accounts[name]} - {self.abbr}"

	def name(self, code):
		return f"{self.prefix}{code}"

	def build(self):
		self.masters()
		self.make()
		self.spend()
		self.sell()
		self.serve()
		return self

	def masters(self):
		if not frappe.db.exists("Company", self.company):
			demo.build(
				{
					"company": self.company,
					"abbr": self.abbr,
					"centers": list(self.centers.values()),
					"entries": [],
				}
			)
		demo.open_year(self.company, 2027)
		frappe.db.set_value(
			"Company",
			self.company,
			{"controlling_separate_approver": 0, "controlling_service_basis": "Quantity"},
		)
		demo.add_centers({"company": self.company, "abbr": self.abbr, "centers": list(self.centers.values())})
		for name, title in self.accounts.items():
			group = "Direct Income" if name in self.income else "Indirect Expenses"
			sales.master(
				"Account",
				self.account(name),
				account_name=title,
				company=self.company,
				parent_account=demo.full_name(self.company, "Account", group),
				account_type="Cost of Goods Sold" if name == "sold" else None,
			)
		for name in self.conversion:
			frappe.db.set_value("Account", self.account(name), "controlling_loading_component", name)
		box = sales.master(
			"Item Group",
			"_Test Packaging",
			item_group_name="_Test Packaging",
			parent_item_group="All Item Groups",
			controlling_material_component="Packaging",
		)
		for name in ("Freight", "Commission"):
			frappe.db.set_value("Account", self.account(name), "controlling_margin_component", name)
		for channel in self.channels:
			sales.master("Sales Channel", channel, channel_code=channel, channel_name=channel.title())
		self.materials = {}
		for item in self.production:
			sales.item(self.name(item))
			frappe.db.set_value("Item", self.name(item), "valuation_method", self.valuation)
			for kind in ("Raw", "Box"):
				self.materials[item, kind] = sales.item(f"{self.name(item)} {kind}")
			frappe.db.set_value("Item", self.materials[item, "Box"], "item_group", box)
		for customer in self.customers:
			sales.customer(self.name(customer))

	def make(self):
		"""Each item in one batch, the cost of the factory put on it by hand on the stock entry."""
		self.entries = {}
		for item, (made, raw, box, *costs) in self.production.items():
			for kind, amount in (("Raw", raw), ("Box", box)):
				sales.receive(self.company, "2027-01-02", self.materials[item, kind], made, amount / made)
			recipe = orders.bom(
				self.company,
				self.name(item),
				[(self.materials[item, kind], made) for kind in ("Raw", "Box")],
				quantity=made,
			)
			order = orders.order(self.company, recipe, made, "2027-01-02")
			entry = orders.produce(order, made, "2027-01-10", submit=False)
			for row in entry.items:
				row.cost_center = self.center("1001")
			for name, amount in zip(self.conversion, costs if self.loads else (), strict=self.loads):
				entry.append(
					"additional_costs",
					{"expense_account": self.account("loading"), "description": name, "amount": amount},
				)
			entry.save()
			self.entries[item] = entry.submit()

	def prove(self, *entries, submit=True):
		"""The paper that says which wages, power and depreciation were put on the goods by hand."""
		doc = frappe.get_doc(
			doctype="Loading Evidence",
			company=self.company,
			from_date=JAN["from_date"],
			to_date=JAN["to_date"],
			reference="Factory cost sheet",
			rows=[
				{
					"stock_entry": entry.name,
					"cost_row": row.name,
					"expense_account": self.account(row.description),
					"cost_center": self.center("1001"),
					"amount": row.base_amount,
				}
				for entry in entries
				for row in entry.additional_costs
			],
		).insert()
		return doc.submit() if submit else doc

	def journal(self, account, center, amount, date="2027-01-25"):
		return demo.journal(self.company, date, self.accounts[account], {self.centers[center]: amount})

	def spend(self):
		totals = [sum(row[i] for row in self.production.values()) for i in (3, 4, 5)]
		for name, amount in zip(self.conversion, totals, strict=True):
			self.journal(name, "1001", amount)
		self.administration = self.journal("administration", "2001", 6000)

	def sell(self):
		self.invoices = {}
		for (item, customer), (quantity, price) in self.sales.items():
			doc = sales.invoice(
				self.company,
				"2027-01-15",
				self.name(customer),
				[(self.name(item), quantity, 20)],
				self.centers["7101"],
				submit=False,
				update_stock=1,
				set_warehouse=demo.full_name(self.company, "Account", "Finished Goods"),
			)
			doc.items[0].update(
				{
					FIELD: "LOCAL",
					"price_list_rate": price,
					"discount_amount": price - 20,
					"rate": 20,
					"margin_type": None,  # a site may keep the first price of an item, and add the rest as a margin
					"margin_rate_or_amount": 0,
					"income_account": self.account("sales"),
					"expense_account": self.account("sold"),
				}
			)
			doc.save()
			self.invoices[item, customer] = doc.submit()

	def serve(self):
		"""One bill of freight and one of commission, each linked to the four sales by its own papers."""
		for name, costs in self.serving.items():
			total = sum(costs.values())
			bill = sales.bill(
				self.company,
				"2027-01-28",
				f"{self.prefix}Carrier",
				f"{self.prefix}{name} Bill",
				total,
				self.accounts[name],
				self.centers["3001"],
			)
			for sale, amount in costs.items():
				sales.link(bill, self.invoices[sale], share=amount / total * 100)
			setattr(self, name.lower(), bill)

	def administer(self):
		"""The administration to the four sales by their net amount: 100,000 and 60,000."""
		return demo.cycle(
			self.company,
			f"{self.prefix or 'ISIS '}Administration",
			[
				{
					"title": "Administration",
					"source": self.centers["2001"],
					"account": self.accounts["administration"],
					"method": "Percentage",
					"target_type": "Item",
					"customer_basis": "Net Amount",
				}
			],
			[(1, self.name("H0015"), {"value": 62.5}), (1, self.name("H1029"), {"value": 37.5})],
			valid_from=JAN["from_date"],
		)
