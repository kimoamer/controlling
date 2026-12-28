"""A company that makes, loads, sells and settles, for the tests of the settlement of production cost. Everything is a
document of ERPNext, made and approved by users with the roles of their work.

A settlement posts each of its documents in a transaction of its own, so nothing here can be rolled back at the end of a
test. Every Factory therefore is a company of its own, with items of its own."""

import frappe
from frappe.utils import flt, get_last_day

from controlling import settlement, settlement_posting

MAKER, CHECKER = "settle.maker@example.com", "settle.checker@example.com"
ROLES = {
	MAKER: (
		"Accounts User",
		"Stock User",
		"Manufacturing User",
		"Sales User",
		"Purchase User",
		"Item Manager",
	),
	CHECKER: ("Accounts Manager", "Accounts User", "Stock Manager", "Stock User", "Sales User"),
}
ACCOUNTS = ("Gas Expense", "Power Expense", "Overhead Applied", "Settlement Contra", "Sales Cost Difference")


SETTINGS = {
	"valuation_method": "Moving Average",
	"do_not_use_batchwise_valuation": 1,
	"use_serial_batch_fields": 1,
	"allow_negative_stock": 0,
	"enable_stock_reservation": 1,
}
RATE = {"doc_type": "Stock Reconciliation Item", "field_name": "valuation_rate", "property": "precision"}


def set_stock(values):
	stock = frappe.get_doc("Stock Settings")
	stock.update(values)
	stock.flags.ignore_validate = True
	stock.save()


def ready():
	"""What all the companies share. Returns what puts the settings of the site back: other tests have their own."""
	frappe.set_user("Administrator")
	before = {field: frappe.db.get_single_value("Stock Settings", field) for field in SETTINGS}
	had_rate = frappe.db.exists("Property Setter", RATE)
	set_stock(SETTINGS)
	if not had_rate:  # the rate of a balance needs more decimals than a price, see RATE_DECIMALS
		frappe.make_property_setter(
			{
				"doctype": RATE["doc_type"],
				"fieldname": RATE["field_name"],
				"property": "precision",
				"value": "9",
				"property_type": "Select",
			},
			validate_fields_for_doctype=False,
		)

	def restore():
		frappe.set_user("Administrator")
		set_stock(before)
		if not had_rate:
			frappe.db.delete("Property Setter", RATE)
			frappe.clear_cache(doctype=RATE["doc_type"])
		frappe.db.commit()

	for user, roles in ROLES.items():
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				doctype="User",
				email=user,
				first_name=user.split("@")[0],
				send_welcome_email=0,
				roles=[{"role": role} for role in roles],
			).insert()
	for number in (1, 2):
		name = f"_Settle Customer {number}"
		if not frappe.db.exists("Customer", name):
			frappe.get_doc(
				doctype="Customer",
				customer_name=name,
				customer_group=frappe.db.get_value("Customer Group", {"is_group": 0}),
				territory=frappe.db.get_value("Territory", {"is_group": 0}) or "All Territories",
			).insert()
	item("_Settle Raw")
	frappe.db.commit()
	return restore


def item(code, batches=False):
	if not frappe.db.exists("Item", code):
		frappe.get_doc(
			doctype="Item",
			item_code=code,
			item_group="All Item Groups",
			stock_uom="Nos",
			is_stock_item=1,
			valuation_method="Moving Average",
			has_batch_no=int(batches),
		).insert()
	return code


class Factory:
	def __init__(self, month="2026-03", batches=False):
		frappe.set_user("Administrator")
		self.month = month
		self.abbr = "S" + frappe.generate_hash(length=5).upper()
		self.company = f"_Settle {self.abbr}"
		frappe.get_doc(
			doctype="Company",
			company_name=self.company,
			abbr=self.abbr,
			default_currency="EGP",
			country="Egypt",
			create_chart_of_accounts_based_on="Standard Template",
			chart_of_accounts="Standard",
		).insert()
		for title in ("Factory", "Kitchen"):
			frappe.get_doc(
				doctype="Cost Center",
				cost_center_name=title,
				parent_cost_center=self.n(self.company),
				company=self.company,
			).insert()
		for title in ("Goods A", "Goods B"):
			frappe.get_doc(
				doctype="Warehouse",
				warehouse_name=title,
				company=self.company,
				parent_warehouse=self.n("All Warehouses"),
			).insert()
		for title in ACCOUNTS:
			frappe.get_doc(
				doctype="Account",
				account_name=title,
				parent_account=self.n("Direct Expenses"),
				company=self.company,
				root_type="Expense",
			).insert()
		self.component("Gas Expense", "Gas")
		self.item = item(f"_Settle {self.abbr} Goods", batches)
		self.policy = None

	def n(self, title):
		return f"{title} - {self.abbr}"

	def day(self, day):
		return day if len(str(day)) > 2 else f"{self.month}-{int(day):02d}"

	@property
	def period(self):
		return {"from_date": self.day(1), "to_date": str(get_last_day(self.day(1)))}

	def component(self, account, name):
		frappe.db.set_value("Account", self.n(account), "controlling_loading_component", name)
		frappe.clear_cache(doctype="Account")

	def document(self, doctype, submit=True, **fields):
		doc = frappe.get_doc({"doctype": doctype, "company": self.company, **fields}).insert()
		return doc.submit() if submit else doc

	def stock_entry(self, purpose, day, time, items, **fields):
		return self.document(
			"Stock Entry",
			purpose=purpose,
			stock_entry_type=purpose,
			set_posting_time=1,
			posting_date=self.day(day),
			posting_time=time,
			items=items,
			**fields,
		)

	def make(self, qty=100, materials=1000, loaded=240, day=5, batches=None, account="Overhead Applied"):
		self.stock_entry(
			"Material Receipt",
			day,
			"06:00:00",
			[
				{
					"item_code": "_Settle Raw",
					"qty": qty,
					"basic_rate": materials / qty,
					"t_warehouse": self.n("Stores"),
					"expense_account": self.n("Temporary Opening"),
					"cost_center": self.n("Factory"),
				}
			],
		)
		rows = [
			{
				"item_code": "_Settle Raw",
				"qty": qty,
				"s_warehouse": self.n("Stores"),
				"cost_center": self.n("Factory"),
			}
		]
		for batch, part in (batches or {None: qty}).items():
			if batch and not frappe.db.exists("Batch", batch):
				frappe.get_doc(doctype="Batch", batch_id=batch, item=self.item).insert()
			rows.append(
				{
					"item_code": self.item,
					"qty": part,
					"t_warehouse": self.n("Goods A"),
					"is_finished_item": 1,
					"cost_center": self.n("Factory"),
					**({"batch_no": batch, "use_serial_batch_fields": 1} if batch else {}),
				}
			)
		return self.stock_entry(
			"Manufacture",
			day,
			"08:00:00",
			rows,
			additional_costs=[
				{"expense_account": self.n(account), "description": "loading", "amount": loaded}
			]
			if loaded
			else [],
		)

	def prove(self, entry, amount, account="Gas Expense", center="Factory"):
		(cost,) = [row for row in entry.additional_costs if row.base_amount]
		frappe.set_user(MAKER)
		doc = self.document(
			"Loading Evidence",
			submit=False,
			**self.period,
			reference="test",
			rows=[
				{
					"stock_entry": entry.name,
					"cost_row": cost.name,
					"expense_account": self.n(account),
					"cost_center": self.n(center),
					"amount": amount,
				}
			],
		)
		return self.submit(doc)

	@staticmethod
	def submit(doc, user=CHECKER):
		frappe.set_user(user)
		doc = frappe.get_doc(doc.doctype, doc.name)
		doc.submit()
		frappe.set_user("Administrator")
		return doc

	def sell(self, qty, day=10, rate=20, batch=None, customer=1, warehouse="Goods A", against=None):
		row = {
			"item_code": self.item,
			"qty": qty,
			"rate": rate,
			"warehouse": self.n(warehouse),
			"cost_center": self.n("Main"),
			"income_account": self.n("Sales"),
			"expense_account": self.n("Cost of Goods Sold"),
			**({"batch_no": batch, "use_serial_batch_fields": 1} if batch else {}),
		}
		fields = {}
		if against:
			row["sales_invoice_item"] = against.items[0].name
			fields = {"is_return": 1, "return_against": against.name}
		return self.document(
			"Sales Invoice",
			customer=f"_Settle Customer {customer}",
			set_posting_time=1,
			posting_date=self.day(day),
			posting_time="12:00:00",
			due_date=self.day(day),
			update_stock=1,
			items=[row],
			**fields,
		)

	def spend(self, amount, account="Gas Expense", center="Factory", day=20):
		side = ("debit_in_account_currency", "credit_in_account_currency")
		one, other = side if amount > 0 else side[::-1]
		return self.document(
			"Journal Entry",
			posting_date=self.day(day),
			voucher_type="Journal Entry",
			accounts=[
				{"account": self.n(account), "cost_center": self.n(center), one: abs(amount)},
				{"account": self.n("Cash"), other: abs(amount)},
			],
		)

	def allow(self, sources=("Gas Expense",), reclassify=False, **fields):
		frappe.set_user(MAKER)
		doc = self.document(
			"Production Settlement Policy",
			submit=False,
			**{
				"valid_from": "2026-01-01",
				"contra_account": self.n("Settlement Contra"),
				"contra_cost_center": self.n("Factory"),
				"sources": [
					{
						"expense_account": self.n(account),
						"cost_center": self.n("Factory"),
						"basis": "Produced Quantity",
						"reason": "test",
					}
					for account in sources
				],
				"post_plain_items": 1,
				"post_pooled_batches": 1,
				"tested_on": "test",
				"reclassify_sold": int(reclassify),
				"sold_account": self.n("Sales Cost Difference") if reclassify else None,
				"sold_cost_center": self.n("Main") if reclassify else None,
				**fields,
			},
		)
		self.policy = self.submit(doc)
		return self.policy

	def example(self, actual=400, loaded=240, sold=60, batches=None, **policy):
		"""100 made of materials of 1,000 with some of the month's gas on them, part of them sold at 20."""
		self.made = self.make(loaded=loaded, batches=batches)
		self.sale = self.sell(sold, batch=next(iter(batches), None) if batches else None) if sold else None
		self.gas = self.spend(actual)
		self.evidence = self.prove(self.made, loaded) if loaded else None
		self.allow(**policy)
		frappe.db.commit()
		return self

	def settle(self, period_cost=0, approve=True, post=True):
		frappe.set_user(MAKER)
		doc = self.document("Production Cost Settlement", submit=False, from_date=self.day(1))
		doc.get_sources()
		if period_cost:
			doc.sources[0].update({"period_cost": period_cost, "period_reason": "idle time"})
		doc.save()
		if approve:
			doc.send_for_review()
			frappe.db.commit()
			doc = self.submit(doc)
			frappe.db.commit()
			if post:
				self.post(doc)
		return doc

	def post(self, doc):
		frappe.set_user(CHECKER)
		settlement_posting.post(doc.name)
		frappe.set_user("Administrator")
		doc.reload()

	def reverse(self, doc):
		frappe.set_user(CHECKER)
		frappe.get_doc(doc.doctype, doc.name).reverse("test")
		frappe.db.commit()
		settlement_posting.reverse(doc.name)
		frappe.set_user("Administrator")
		doc.reload()
		return doc

	# what the books say

	def stock(self, warehouse="Goods A"):
		"""(quantity, value) of the goods, as the stock ledger has it last."""
		found = frappe.db.sql(
			"""select qty_after_transaction, stock_value from `tabStock Ledger Entry` where item_code = %s
				and warehouse = %s and is_cancelled = 0 order by posting_datetime desc, creation desc limit 1""",
			(self.item, self.n(warehouse)),
		)
		return tuple(flt(value, 2) for value in found[0]) if found else (0, 0)

	def balance(self, account):
		return flt(
			frappe.db.sql(
				"select sum(debit - credit) from `tabGL Entry` where account = %s and is_cancelled = 0",
				self.n(account),
			)[0][0],
			2,
		)

	def profit(self):
		return -flt(
			frappe.db.sql(
				"""select sum(g.debit - g.credit) from `tabGL Entry` g join `tabAccount` a on a.name = g.account
				where g.company = %s and g.is_cancelled = 0 and a.report_type = 'Profit and Loss'
					and g.posting_date between %s and %s""",
				(self.company, *self.period.values()),
			)[0][0],
			2,
		)


def problems(doc):
	return {code for code, _text in settlement.compute(doc).problems}
