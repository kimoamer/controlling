"""A simulated factory: five months of buying, production, selling and expenses, for a trial without real data.

`plan()` makes a list of events from fixed inputs. `create()` turns them into ERPNext documents and does the
month-end work; `expect()` works out the same months in plain Python without reading the site, and `check()`
compares every report with it.

bench --site <test site> execute controlling.tests.factory.create
bench --site <test site> execute controlling.tests.factory.check
"""

import random
from collections import defaultdict
from datetime import date, datetime, timedelta

COMPANY, ABBR = "Simulation Factory", "SFC"
YEAR, MONTHS = 2026, (7, 8, 9, 10, 11)
VAT = 14
STORES, WIP, FINISHED = "Stores", "Work In Progress", "Finished Goods"
# material: (unit, opening price, opening quantity, what one delivery brings on top of the need)
MATERIALS = {
	"Sim Flour": ("Kg", 18.0, 30000),
	"Sim Sugar": ("Kg", 32.0, 12000),
	"Sim Oil": ("Kg", 60.0, 8000),
	"Sim Flavour": ("Kg", 250.0, 400),
	"Sim Film": ("Kg", 90.0, 2000),
	"Sim Carton": ("Nos", 7.0, 15000),
}
MIX = "Sim Base Mix"
# for 1,000 units: materials, and hours of each operation
RECIPES = {
	MIX: ({"Sim Flour": 600, "Sim Sugar": 250, "Sim Oil": 160}, {"Preparation": 4}),
	"Sim Biscuit": (
		{MIX: 4000, "Sim Flavour": 20, "Sim Film": 120, "Sim Carton": 1000},
		{"Processing": 20, "Packing": 12, "Wrapping": 8},
	),
	"Sim Wafer": (
		{MIX: 2500, "Sim Flavour": 30, "Sim Film": 150, "Sim Carton": 1000},
		{"Processing": 26, "Packing": 16, "Wrapping": 10},
	),
	"Sim Cake": (
		{MIX: 5000, "Sim Sugar": 300, "Sim Flavour": 25, "Sim Film": 200, "Sim Carton": 1000},
		{"Processing": 34, "Packing": 14},
	),
}
LOSS = {MIX: 1}  # percent
PRODUCTS = {"Sim Biscuit": (255.0, 5), "Sim Wafer": (215.0, 3), "Sim Cake": (330.0, 6)}  # price, weight
OPENING_GOODS = {
	MIX: (15000, 31.0),
	"Sim Biscuit": (3000, 190.0),
	"Sim Wafer": (3000, 160.0),
	"Sim Cake": (2500, 250.0),
}
RATES = {"Preparation": 1200.0, "Processing": 1500.0, "Packing": 700.0, "Wrapping": 600.0}
# normal hours, fixed and variable cost of a month; together they give the rates above
PRICES = {
	"Preparation": (380, 342000, 114000),
	"Processing": (680, 714000, 306000),
	"Packing": (360, 198000, 54000),
	"Wrapping": (160, 72000, 24000),
}
DEPARTMENTS = tuple(RATES)
CENTERS = ("Utilities", "Maintenance", "Quality", "Warehouse", *DEPARTMENTS, "Selling", "Administration")
# account, {cost center: amount of a month}, how it is posted
EXPENSES = (
	(
		"Salary",
		{
			"Preparation": 260000,
			"Processing": 330000,
			"Packing": 95000,
			"Wrapping": 40000,
			"Utilities": 60000,
			"Maintenance": 90000,
			"Quality": 70000,
			"Warehouse": 80000,
			"Selling": 180000,
			"Administration": 250000,
		},
		"Cash",
	),
	(
		"Depreciation",
		{"Preparation": 80000, "Processing": 160000, "Packing": 50000, "Wrapping": 20000, "Utilities": 30000},
		"Accumulated Depreciation",
	),
	("Office Rent", {"Warehouse": 60000, "Administration": 40000}, "Cash"),
	("Marketing Expenses", {"Selling": 75000}, "Cash"),
	("Telephone Expenses", {"Main": 6000}, "Cash"),  # nobody chose a center
	("Utility Expenses", {"Utilities": 300000}, "Sim Power Company"),
	("Office Maintenance Expenses", {"Maintenance": 110000}, "Sim Service Company"),
)
FIXED = ("Salary", "Depreciation", "Office Rent")
VARIABLE = ("Utility Expenses", "Office Maintenance Expenses")
EXHIBITION = 450000.0  # once, in September
CUSTOMERS = {
	"Sim Mart": 0.06,
	"Sim Grocers": 0.04,
	"Sim Export": 0.08,
	"Sim Cafes": 0.0,
	"Sim Schools": 0.02,
	"Sim Kiosks": 0.0,
}
KWH = {
	"Maintenance": 4000,
	"Quality": 2500,
	"Preparation": 32000,
	"Processing": 68000,
	"Packing": 15000,
	"Wrapping": 6000,
}
REPAIR = {"Preparation": 60, "Processing": 110, "Packing": 45, "Wrapping": 15}
SAMPLES = {"Preparation": 3, "Processing": 4, "Packing": 2, "Wrapping": 1}
LANDED = 60000.0  # freight of the October flour, known only in December


def plan():
	"""The events in the order they happen: the same list every time."""
	rnd = random.Random(2026)

	def near(value, spread):
		return value * (1 + rnd.uniform(-spread, spread))

	events = []

	def add(day, time, kind, **data):
		events.append({"date": day, "time": time, "kind": kind, **data})

	number = 0
	for step, month in enumerate(MONTHS):

		def day(n, month=month):
			return date(YEAR, month, 1) + timedelta(days=n - 1)

		need = defaultdict(float)
		orders = []
		slots = [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 23]
		for i, start in enumerate(slots):
			product = list(PRODUCTS)[i % 3]
			orders.append((start, product, rnd.randrange(16, 25) * 100))
		mix = sum(RECIPES[p][0][MIX] * q / 1000 for _d, p, q in orders)
		size = round(mix / 8 / 500 + 0.6) * 500
		orders += [(start, MIX, size) for start in (1, 3, 6, 9, 12, 15, 18, 21)]
		for start, product, qty in sorted(orders):
			number += 1
			materials, hours = RECIPES[product]
			over = 0.08 if (month, start) == (8, 10) else 0.0  # one order wasted mix
			used = {}
			for code, per in materials.items():
				amount = per * qty / 1000
				actual = near(amount, 0.015) * (1 + (over if code == MIX else 0))
				used[code] = round(actual) if code == "Sim Carton" else round(actual, 1)
				need[code] += used[code]
			spent = {op: round(near(per * qty / 1000, 0.06), 1) for op, per in hours.items()}
			add(
				day(start),
				"07:00:00",
				"order",
				key=f"W{number}",
				item=product,
				qty=qty,
				used=used,
				hours=spent,
				finish=day(start + (2 if product == MIX else 4)),
				started=f"{day(start)} 08:00:00",
			)
		for code, (_unit, price, _opening) in MATERIALS.items():
			total = need[code] * 1.02
			for n, share in ((1, 0.55), (13, 0.45)):
				qty = round(total * share / 10 + 0.5) * 10
				add(
					day(n),
					"06:00:00",
					"buy",
					item=code,
					qty=qty,
					rate=round(near(price * 1.015**step, 0.02), 2),
					supplier="Sim Packaging Supplier"
					if code in ("Sim Film", "Sim Carton")
					else "Sim Food Supplier",
					days=30,
				)
		for n in range(24):
			buyer = list(CUSTOMERS)[(n * 5 + step) % 6]
			rows = []
			for product in rnd.sample(list(PRODUCTS), rnd.choice((1, 2, 2, 3))):
				rate = PRODUCTS[product][0] * (1.05 if month >= 10 else 1) * (1 - CUSTOMERS[buyer])
				rows.append((product, rnd.randrange(30, 62) * 10, round(rate, 2)))
			add(
				day(6 + n),
				"20:00:00",
				"sell",
				key=f"S{month}-{n}",
				customer=buyer,
				rows=rows,
				way="Delivery" if n % 5 < 3 else "Invoice",
				days=30 if n % 2 else 45,
				invoiced=not (month == 11 and n == 23),
				freight=round(near(3.2, 0.2) * sum(q * PRODUCTS[p][1] for p, q, _r in rows), 2)
				if n % 3 == 0
				else 0,
				commission=2 if buyer == "Sim Export" else 0,
				back=round(rows[0][1] * 0.1) if n in (4, 13) else 0,
			)
		last = day(1, month + 1) - timedelta(days=1)
		for account, centers, against in EXPENSES:
			amounts = {
				c: float(round(a if account in ("Depreciation", "Office Rent") else near(a, 0.04), -1))
				for c, a in centers.items()
			}
			add(last, "09:00:00", "expense", account=account, amounts=amounts, against=against)
		if month == 9:
			add(
				day(17),
				"09:00:00",
				"expense",
				account="Marketing Expenses",
				amounts={"Selling": EXHIBITION},
				against="Cash",
				once=True,
			)
		add(
			last,
			"23:00:00",
			"readings",
			kwh={c: round(near(v, 0.1)) for c, v in KWH.items()},
			repair={c: round(near(v, 0.2)) for c, v in REPAIR.items()},
		)
	# left open at the end: materials moved to the line, part of the time spent, less of the goods made
	add(
		date(YEAR, 11, 26),
		"07:00:00",
		"open",
		key="OPEN",
		item="Sim Biscuit",
		qty=2000,
		made=800,
		timed=1200,
		hours={"Processing": 25.0, "Packing": 14.5, "Wrapping": 9.5},
		finish=date(YEAR, 11, 29),
		started="2026-11-26 08:00:00",
	)
	# a delivery finishing an order happens on its own day
	for event in [e for e in events if e["kind"] in ("order", "open")]:
		events.append({"date": event["finish"], "time": "18:00:00", "kind": "make", "order": event})
	for i, event in enumerate(events):
		event["seq"] = i
	events.sort(key=lambda e: (e["date"], e["time"], e["seq"]))
	return events


# --- the independent calculation -----------------------------------------------------------------------------


class Stock:
	"""Moving average by item and warehouse."""

	def __init__(self):
		self.qty, self.value = defaultdict(float), defaultdict(float)

	def put(self, code, place, qty, value):
		self.qty[code, place] += qty
		self.value[code, place] += value

	def take(self, code, place, qty):
		key = (code, place)
		assert self.qty[key] - qty > -1e-6, f"{code} in {place}: {self.qty[key]:.1f} is less than {qty}"
		value = self.value[key] * qty / self.qty[key]
		self.put(code, place, -qty, -value)
		return value


def expect(events, landed=True):
	"""What the months cost and earned, from the events alone."""
	stock = Stock()
	for code, (_unit, price, qty) in MATERIALS.items():
		stock.put(code, STORES, qty, qty * price)
	for code, (qty, price) in OPENING_GOODS.items():
		stock.put(code, STORES if code == MIX else FINISHED, qty, qty * price)
	out = {
		"orders": {},
		"hours": defaultdict(float),
		"charged": defaultdict(float),
		"ledger": defaultdict(float),
		"sales": {},
		"absorbed": defaultdict(float),
		"loaded": defaultdict(float),
		"cogs": defaultdict(float),
		"revenue": defaultdict(float),
		"readings": {},
		"stock": stock,
		"bought": 0.0,
		"freight": defaultdict(float),
		"commission": defaultdict(float),
	}
	added = False
	for e in events:
		month, kind = e["date"].month, e["kind"]
		if kind == "buy":
			extra = 0.0
			if landed and not added and month == 10 and e["item"] == "Sim Flour":
				extra, added = LANDED, True
			stock.put(e["item"], STORES, e["qty"], e["qty"] * e["rate"] + extra)
		elif kind in ("order", "open"):
			for op, spent in e["hours"].items():
				ended = datetime.fromisoformat(e["started"]) + timedelta(hours=spent)
				out["hours"][op, ended.month] += spent
				out["charged"][op, ended.month] += spent * RATES[op]
			if kind == "open":
				for code, per in RECIPES[e["item"]][0].items():
					qty = per * e["qty"] / 1000
					stock.put(code, WIP, qty, stock.take(code, STORES, qty))
		elif kind == "make":
			order = e["order"]
			materials = RECIPES[order["item"]][0]
			if order["kind"] == "open":
				made, part = order["made"], order["made"] / order["timed"]
				used = {c: stock.take(c, WIP, per * made / 1000) for c, per in materials.items()}
				left = sum(stock.value[c, WIP] for c in materials)
			else:
				made, part, left = order["qty"], 1, 0.0
				used = {c: stock.take(c, STORES, q) for c, q in order["used"].items()}
			operating = {op: spent * RATES[op] for op, spent in order["hours"].items()}
			loaded = sum(operating.values()) * part
			for op, amount in operating.items():
				out["loaded"][month, op] += amount * part
			good = made * (1 - LOSS.get(order["item"], 0) / 100)
			total = sum(used.values()) + loaded
			stock.put(order["item"], STORES if order["item"] == MIX else FINISHED, good, total)
			out["absorbed"][month] += loaded
			out["orders"][order["key"]] = {
				"item": order["item"],
				"good": good,
				"materials": sum(used.values()),
				"used": used,
				"operating": sum(operating.values()),
				"loaded": loaded,
				"into_stock": total,
				"in_process": left + sum(operating.values()) - loaded,
			}
		elif kind == "sell":
			sale = out["sales"][e["key"]] = {"month": month, "customer": e["customer"], "rows": []}
			for n, (code, qty, rate) in enumerate(e["rows"]):
				cost = stock.take(code, FINISHED, qty)
				back = e["back"] if n == 0 else 0
				if back:  # comes back at the cost it left with
					stock.put(code, FINISHED, back, cost * back / qty)
					cost -= cost * back / qty
				earned = round(qty * rate, 2) - round(back * rate, 2) if e["invoiced"] else 0.0
				out["cogs"][month, code] += cost
				out["revenue"][month, code] += earned
				sale["rows"].append((code, qty - back, earned, cost))
			weights = [qty * PRODUCTS[code][1] for code, qty, _r in e["rows"]]
			for (code, _q, _r), weight in zip(e["rows"], weights, strict=True):
				out["freight"][month, code] += e["freight"] * weight / sum(weights)
			if e["commission"] and e["invoiced"]:
				gross = sum(round(q * r, 2) for _c, q, r in e["rows"])
				total = round(gross * e["commission"] / 100, 2)
				for code, q, r in e["rows"]:
					out["commission"][month, code] += total * q * r / gross
		elif kind == "expense":
			for center, amount in e["amounts"].items():
				out["ledger"][month, e["account"], center] += amount
		elif kind == "readings":
			out["readings"][month] = e
	return out


def allocated(result, month):
	"""{center: cost after the month's allocation}: power, then repairs, then quality, each passed on whole."""
	cost = defaultdict(float)
	for (m, _account, center), amount in result["ledger"].items():
		if m == month:
			cost[center] += amount
	moved = 0.0
	for source, basis in (
		("Utilities", result["readings"][month]["kwh"]),
		("Maintenance", result["readings"][month]["repair"]),
		("Quality", SAMPLES),
	):
		pool = cost[source]
		moved += pool
		cost[source] = 0.0
		for center, weight in basis.items():
			cost[center] += pool * weight / sum(basis.values())
	return dict(cost), moved


# --- the same events as documents ------------------------------------------------------------------------------


def create():
	import frappe

	from controlling.tests import orders
	from controlling.tests.sales import components

	if frappe.db.exists("Company", COMPANY):
		frappe.throw(f"{COMPANY} is already here")
	setting = ("Manufacturing Settings", "disable_capacity_planning")
	before = frappe.db.get_single_value(*setting)
	frappe.db.set_single_value(*setting, 1)
	try:
		recipes = setup()
		for title in FIXED:
			orders.behavior(COMPANY, title, "Fixed")
		for title in VARIABLE:
			orders.behavior(COMPANY, title, "Variable")
		components(
			COMPANY, {"Freight and Forwarding Charges": "Freight", "Commission on Sales": "Commission"}
		)
		post(plan(), recipes)
		land()
		close_months()
	except Exception:
		frappe.db.rollback()  # all of it or nothing
		raise
	frappe.db.set_single_value(*setting, before)
	frappe.db.commit()  # run by hand from bench


def name(title):
	return f"{title} - {ABBR}"


def entry(rows, day, **fields):
	"""rows: [(account, center or None, debit less credit, {more fields})]"""
	import frappe

	return (
		frappe.get_doc(
			doctype="Journal Entry",
			company=COMPANY,
			posting_date=day,
			accounts=[
				{
					"account": name(account),
					"cost_center": center and name(center),
					"debit_in_account_currency": max(amount, 0),
					"credit_in_account_currency": max(-amount, 0),
					**more,
				}
				for account, center, amount, more in rows
			],
			**fields,
		)
		.insert()
		.submit()
	)


def setup():
	import frappe

	from controlling.tests import demo, orders
	from controlling.tests.sales import customer, document, master, supplier

	frappe.get_doc(
		doctype="Company",
		company_name=COMPANY,
		abbr=ABBR,
		default_currency="EGP",
		country="Egypt",
		chart_of_accounts="Standard",
	).insert()
	frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 0)  # one person runs the trial
	demo.add_centers({"company": COMPANY, "abbr": ABBR, "centers": CENTERS})
	frappe.get_doc(
		doctype="Account",
		account_name="VAT",
		company=COMPANY,
		parent_account=name("Duties and Taxes"),
		account_type="Tax",
	).insert()
	for code, unit, weight in [
		*((c, m[0], 0) for c, m in MATERIALS.items()),
		(MIX, "Kg", 0),
		*((c, "Nos", p[1]) for c, p in PRODUCTS.items()),
	]:
		master(
			"Item",
			code,
			item_code=code,
			item_group="All Item Groups",
			stock_uom=unit,
			is_stock_item=1,
			valuation_method="Moving Average",
			weight_per_unit=weight,
			weight_uom="Kg" if weight else None,
		)
	for buyer in CUSTOMERS:
		customer(buyer)
	for seller in (
		"Sim Food Supplier",
		"Sim Packaging Supplier",
		"Sim Power Company",
		"Sim Service Company",
		"Sim Carrier",
	):
		supplier(seller)
	opening = f"{YEAR}-06-30"
	rows = [(code, STORES, qty, price) for code, (_u, price, qty) in MATERIALS.items()]
	rows += [
		(code, STORES if code == MIX else FINISHED, qty, price)
		for code, (qty, price) in OPENING_GOODS.items()
	]
	document(
		"Stock Entry",
		COMPANY,
		opening,
		stock_entry_type="Material Receipt",
		items=[
			{
				"item_code": code,
				"qty": qty,
				"basic_rate": price,
				"t_warehouse": name(place),
				"expense_account": name("Temporary Opening"),
			}
			for code, place, qty, price in rows
		],
	)
	stock = sum(qty * price for _c, _p, qty, price in rows)
	entry(
		[
			("Cash", None, 6000000, {}),
			("Plants and Machineries", None, 14000000, {}),
			("Accumulated Depreciation", None, -2000000, {}),
			("Temporary Opening", None, stock, {}),
			("Capital Stock", None, -18000000 - stock, {}),
		],
		opening,
	)
	for department, rate in RATES.items():
		station = orders.workstation(COMPANY, f"Sim {department}", rate, department)
		frappe.db.set_value("Workstation", station, "production_capacity", 6)  # several lines side by side
		hours, fixed, variable = PRICES[department]
		for month in MONTHS:
			orders.price(
				COMPANY,
				department,
				hours,
				fixed,
				variable,
				f"{YEAR}-{month:02}-01",
				str(frappe.utils.get_last_day(f"{YEAR}-{month:02}-01")),
			)
	return {
		product: orders.bom(
			COMPANY,
			product,
			list(materials.items()),
			[(f"Sim {op}", h) for op, h in hours.items()],
			1000,
			LOSS.get(product, 0),
		)
		for product, (materials, hours) in RECIPES.items()
	}


def taxes(doctype):
	row = {"charge_type": "On Net Total", "account_head": name("VAT"), "rate": VAT, "description": "VAT"}
	if doctype == "Purchase Invoice":
		row.update(category="Total", add_deduct_tax="Add")
	return [row]


def post(events, recipes):
	import frappe

	from controlling.tests import orders

	open_orders, month = {}, None
	dues = []  # [(day, doctype, name)]
	for e in [*events, None]:
		while dues and (e is None or dues[0][0] < e["date"]):
			day, doctype, document_name = dues.pop(0)
			if day <= date(YEAR, 11, 30):
				pay(doctype, document_name, day)
		if e is None:
			break
		if month != e["date"].month:
			month = e["date"].month
			print("month", month, frappe.utils.now())
		kind, day = e["kind"], e["date"]
		if kind in ("order", "open"):
			doc = orders.order(
				COMPANY,
				recipes[e["item"]],
				e["qty"],
				str(day),
				transfer=kind == "open",
				**({"fg_warehouse": name(STORES)} if e["item"] == MIX else {}),
			)
			doc.db_set("description", e["key"], update_modified=False)
			open_orders[e["key"]] = doc
			if kind == "open":
				orders.produce(doc, e["qty"], str(day), purpose="Material Transfer for Manufacture")
			for op, spent in e["hours"].items():
				orders.work(doc, f"Sim {op}", spent, e.get("timed", e["qty"]), e["started"])
		elif kind == "make":
			order = e["order"]
			doc = open_orders[order["key"]]
			for card in frappe.get_all("Job Card", {"work_order": doc.name, "docstatus": 0}, pluck="name"):
				frappe.delete_doc("Job Card", card)
			doc.reload()
			orders.produce(doc, order.get("made", order["qty"]), str(day), order.get("used"))
		elif kind == "buy":
			doc = invoice_document(
				"Purchase Invoice",
				e,
				supplier=e["supplier"],
				bill_no=f"{day}-{e['item']}",
				update_stock=1,
				items=[
					{"item_code": e["item"], "qty": e["qty"], "rate": e["rate"], "warehouse": name(STORES)}
				],
			)
			dues.append((day + timedelta(days=e["days"]), doc.doctype, doc.name))
		elif kind == "sell":
			sell(e, dues)
		elif kind == "expense":
			spend(e, dues)
		elif kind == "readings":
			dues.sort()
		dues.sort(key=lambda d: d[0])


def invoice_document(doctype, e, when=None, **fields):
	from controlling.tests.sales import document

	when = when or e["date"]
	return document(
		doctype,
		COMPANY,
		str(when),
		posting_time=e["time"],
		due_date=str(when + timedelta(days=e.get("days", 30))),
		taxes=taxes(doctype),
		disable_rounded_total=1,
		**fields,
	)


def sell(e, dues):
	import frappe

	from controlling.tests.sales import document, link

	center = {"cost_center": name("Selling"), "warehouse": name(FINISHED)}
	rows = [{"item_code": code, "qty": qty, "rate": rate, **center} for code, qty, rate in e["rows"]]
	sale = None
	if e["way"] == "Delivery" or not e["invoiced"]:
		sale = out = document(
			"Delivery Note",
			COMPANY,
			str(e["date"]),
			posting_time=e["time"],
			customer=e["customer"],
			items=rows,
		)
		rows = [
			{**row, "delivery_note": out.name, "dn_detail": made.name}
			for row, made in zip(rows, out.items, strict=True)
		]
	if e["invoiced"]:
		bill = invoice_document(
			"Sales Invoice", e, customer=e["customer"], items=rows, update_stock=int(not sale)
		)
		sale = sale or bill
		# a customer in ten pays late
		late = 60 if e["seq"] % 10 == 0 else e["seq"] % 12 - 3
		dues.append((e["date"] + timedelta(days=e["days"] + late), bill.doctype, bill.name))
	if e["back"]:
		give_back(sale, bill, e)
	if e["freight"]:
		carrier = service(e, "Sim Carrier", "Freight and Forwarding Charges", {"Selling": e["freight"]}, dues)
		link(carrier, sale)
	if e["commission"] and e["invoiced"]:
		amount = frappe.utils.flt(bill.base_net_total * e["commission"] / 100, 2)
		paid = entry(
			[("Commission on Sales", "Selling", amount, {}), ("Cash", None, -amount, {})], str(e["date"])
		)
		link(paid, bill, source_row=paid.accounts[0].name)


def give_back(sale, bill, e):
	"""A tenth of the first row comes back the same evening, with its credit note."""
	from erpnext.controllers.sales_and_purchase_return import make_return_doc

	for doc in {sale.name: sale, bill.name: bill}.values():
		back = make_return_doc(doc.doctype, doc.name)
		back.update({"posting_date": str(e["date"]), "posting_time": "21:00:00", "set_posting_time": 1})
		back.items = [row for row in back.items if row.idx == 1]
		for row in back.items:
			row.qty = -e["back"]
		if doc.doctype == "Sales Invoice":
			back.update(
				{"update_outstanding_for_self": 0, "disable_rounded_total": 1, "due_date": str(e["date"])}
			)
		back.insert().submit()


def service(e, seller, account, amounts, dues):
	from controlling.tests.sales import item

	doc = invoice_document(
		"Purchase Invoice",
		e,
		supplier=seller,
		bill_no=f"{e['date']}-{e['seq']}",
		items=[
			{
				"item_code": item("Sim Service", stock=0),
				"qty": 1,
				"rate": amount,
				"expense_account": name(account),
				"cost_center": name(center),
			}
			for center, amount in amounts.items()
		],
	)
	dues.append((e["date"] + timedelta(days=30), doc.doctype, doc.name))
	return doc


def spend(e, dues):
	if e["against"].startswith("Sim "):
		return service(e, e["against"], e["account"], e["amounts"], dues)
	rows = [(e["account"], center, amount, {}) for center, amount in e["amounts"].items()]
	voucher = {"voucher_type": "Depreciation Entry"} if e["account"] == "Depreciation" else {}
	return entry(
		[*rows, (e["against"], None, -sum(e["amounts"].values()), {})],
		str(e["date"]),
		user_remark="Exhibition, once" if e.get("once") else None,
		**voucher,
	)


def pay(doctype, document_name, day):
	import frappe
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	if frappe.db.get_value(doctype, document_name, "outstanding_amount") > 0:
		doc = get_payment_entry(doctype, document_name, bank_account=name("Cash"))
		doc.update({"posting_date": str(day), "reference_no": document_name, "reference_date": str(day)})
		doc.insert().submit()


def land():
	"""In December the carrier bills the freight of October's flour: ERPNext values again all that used it."""
	import frappe
	from erpnext.stock.doctype.repost_item_valuation.repost_item_valuation import repost

	from controlling.tests.sales import bill

	account = "Expenses Included In Valuation"
	bought = frappe.get_all(
		"Purchase Invoice Item",
		filters={
			"item_code": "Sim Flour",
			"docstatus": 1,
			"expense_account": ("like", f"%{ABBR}"),
			"qty": (">", 0),
		},
		fields=["parent"],
	)
	invoice = frappe.get_doc(
		"Purchase Invoice",
		{"name": ("in", [b.parent for b in bought]), "company": COMPANY, "posting_date": f"{YEAR}-10-01"},
	)
	bill(COMPANY, f"{YEAR}-12-05", "Sim Carrier", "Sim Service", LANDED, account, "Main")
	doc = frappe.get_doc(
		doctype="Landed Cost Voucher",
		company=COMPANY,
		posting_date=f"{YEAR}-12-05",
		distribute_charges_based_on="Amount",
		purchase_receipts=[
			{
				"receipt_document_type": invoice.doctype,
				"receipt_document": invoice.name,
				"supplier": invoice.supplier,
				"grand_total": invoice.grand_total,
			}
		],
		taxes=[{"expense_account": name(account), "description": "Flour freight", "amount": LANDED}],
	)
	doc.get_items_from_purchase_receipts()
	doc.insert().submit()
	for row in frappe.get_all(
		"Repost Item Valuation",
		{"status": "Queued", "company": COMPANY, "docstatus": 1},
		pluck="name",
		order_by="creation",
	):
		repost(frappe.get_doc("Repost Item Valuation", row))


def month(number):
	from frappe.utils import get_last_day

	return f"{YEAR}-{number:02}-01", str(get_last_day(f"{YEAR}-{number:02}-01"))


def close_months():
	"""The policy, the meters and one allocation for each month."""
	import frappe

	from controlling.tests import demo

	# the other side of what production loaded on the goods: nobody chooses a center for it
	frappe.db.set_value(
		"Account",
		name("Expenses Included In Valuation"),
		{"controlling_cost_center_policy": "Optional", "balance_must_be": "Credit"},
	)
	demo.key_figure("Sim Power Reading")
	demo.key_figure("Sim Repair Hours")
	demo.key_figure(
		"Sim Units Invoiced",
		unit="Nos",
		target_type="Item",
		source="Documents",
		aggregation="Total of the Period",
		document_type="Sales Invoice",
		table_field="items",
		date_field="posting_date",
		target_field="item_code",
		quantity_field="stock_qty",
	)
	both = "Ledger and Earlier Segments"
	cycle = demo.cycle(
		COMPANY,
		"Factory overheads",
		[
			{"source": "Utilities", "method": "Key Figure", "key_figure": "Sim Power Reading"},
			{
				"source": "Maintenance",
				"take_from": both,
				"method": "Key Figure",
				"key_figure": "Sim Repair Hours",
			},
			{"source": "Quality", "take_from": both, "method": "Fixed Weight"},
			{
				"source": "Warehouse",
				"method": "Key Figure",
				"key_figure": "Sim Units Invoiced",
				"target_type": "Item",
			},
		],
		[
			*((1, center, {}) for center in KWH),
			*((2, center, {}) for center in REPAIR),
			*((3, center, {"value": value}) for center, value in SAMPLES.items()),
		],
	)
	readings = expect(plan())["readings"]
	for number in MONTHS:
		start, end = month(number)
		demo.reading(COMPANY, "Sim Power Reading", readings[number]["kwh"], start, end, reference="Meters")
		demo.reading(
			COMPANY, "Sim Repair Hours", readings[number]["repair"], start, end, reference="Repair log"
		)
		frappe.get_doc(
			doctype="Allocation Run", cycle=cycle.name, company=COMPANY, from_date=start, to_date=end
		).insert().submit()


# --- the reports against the calculation -------------------------------------------------------------------------


def check():
	"""Print and return the largest difference of each figure; more than one unit of currency is an error."""
	import frappe

	from controlling import production, profitability
	from controlling.controlling.report.cost_after_allocation import cost_after_allocation

	events = plan()
	want, worst = expect(events), defaultdict(float)

	def compare(figure, got, expected):
		worst[figure] = max(worst[figure], abs((got or 0) - expected))

	def total(amounts, number):
		return sum(value for key, value in amounts.items() if key[0] == number)

	for (code, place), qty in want["stock"].qty.items():
		held = frappe.db.get_value(
			"Bin", {"item_code": code, "warehouse": name(place)}, ["actual_qty", "stock_value"]
		)
		compare("stock quantity", held[0], qty)
		compare("stock value", held[1], want["stock"].value[code, place])

	sold = defaultdict(float)
	for e in events:
		for n, (code, qty, _rate) in enumerate(e["rows"] if e["kind"] == "sell" and e["invoiced"] else []):
			sold[e["date"].month, code] += qty - (e["back"] if n == 0 else 0)

	for number in MONTHS:
		start, end = month(number)
		period = {"company": COMPANY, "from_date": start, "to_date": end}
		cost, _moved = allocated(want, number)
		rows = cost_after_allocation.execute(
			frappe._dict(period, view="Cost Centers", statement="Profit and Loss")
		)[1]
		results = {row["cost_center"]: row["result"] for row in rows if row.get("cost_center")}
		for center in (*DEPARTMENTS, "Utilities", "Maintenance", "Quality", "Administration"):
			left = cost[center] - want["loaded"].get((number, center), 0)
			compare("cost after allocation", results.get(name(center)), left)
		capacity = production.capacity(period).centers
		for center in DEPARTMENTS:
			row, (hours, fixed, _variable) = capacity[name(center)], PRICES[center]
			compare("hours", row["hours"], want["hours"][center, number])
			compare("department cost", row["actual_fixed"] + row["actual_variable"], cost[center])
			compare("unused capacity", row["unused"], fixed - fixed / hours * want["hours"][center, number])
		sums = defaultdict(float)
		for part in profitability.read({**period, "basis": profitability.POSTING}).parts:
			sums[part.item_code, part.component] += part.amount
			sums["all"] += part.amount
		units = sum(sold[number, code] for code in PRODUCTS)
		for code in PRODUCTS:
			for component, expected in (
				(profitability.SALES, -want["revenue"][number, code]),
				(profitability.COGS, want["cogs"][number, code]),
				(profitability.FREIGHT, want["freight"][number, code]),
				(profitability.COMMISSION, want["commission"][number, code]),
				(profitability.OTHER, cost["Warehouse"] * sold[number, code] / units),
			):
				compare(f"item {component}", sums[code, component], expected)
		costs = sum(total(want[kind], number) for kind in ("cogs", "ledger", "freight", "commission"))
		loaded = want["absorbed"][number] + (LANDED if number == 10 else 0)
		compare("profit of the month", -sums["all"], total(want["revenue"], number) - costs + loaded)

	keys = dict(frappe.get_all("Work Order", {"company": COMPANY}, ["name", "description"], as_list=True))
	made = {e["key"]: e for e in events if e["kind"] in ("order", "open")}
	prices = {code: price for code, (_unit, price, _qty) in MATERIALS.items()}
	recipe, hours = RECIPES[MIX]
	prices[MIX] = (
		sum(q * prices[c] for c, q in recipe.items()) + hours["Preparation"] * RATES["Preparation"]
	) / 1000
	period = {"company": COMPANY, "from_date": month(MONTHS[0])[0], "to_date": month(MONTHS[-1])[1]}
	found = production.read({**period, "orders": production.PRODUCED}).orders
	compare("number of orders", len(found), len(want["orders"]))
	for order in found:
		key = keys[order.name]
		e, expected = made[key], want["orders"][key]
		for field in ("good", "materials", "operating", "into_stock", "in_process"):
			compare(f"order {field}", order[field], expected[field])
		for row in order.differences:
			if row.kind == "Material":
				used, price = e["used"][row.resource], prices[row.resource]
				allowed, spent = (
					RECIPES[e["item"]][0][row.resource] * e["qty"] / 1000,
					expected["used"][row.resource],
				)
			else:
				title = row.resource.removeprefix("Sim ")
				used, price = e["hours"][title], RATES[title]
				allowed, spent = RECIPES[e["item"]][1][title] * e["qty"] / 1000, used * price
			compare("usage difference", row.usage, (used - allowed) * price)
			compare("price difference", row.price, spent - used * price)
	wrong = {figure: round(value, 2) for figure, value in worst.items() if value > 1}
	print({figure: round(value, 3) for figure, value in worst.items()})
	print("ERRORS" if wrong else "every figure agrees", wrong or "")
	return wrong
