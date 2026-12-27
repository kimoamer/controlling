"""The released plan beside the actual result, on the shared example of January 2027: a plan of 52,000 and an actual
of 36,000.

Here the plan is a stand-in with the figures of the specification, so the report is proved without another app. The
real plan, from Revenue Budget through Financial Budget, is in test_plan_and_actual."""

from collections import defaultdict
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import capabilities, statement
from controlling.api import epm_v1
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.controlling.report.advanced_profitability_statement.advanced_profitability_statement import (
	DETAILS,
	execute,
)
from controlling.statement import ACTUAL, AFTER, BEFORE, DETAILED, PLAN
from controlling.tests import demo, sales, training
from controlling.tests.training import JAN, PROFIT

COMPANY, ABBR, PREFIX = "_Test Statement Month", "TSTM", "_TS "
CELLS = {  # (item, customer): quantity, price before discount, freight, commission, administration
	("H0015", "NILE"): (3500, 21, 3500, 1750, 2470.59),
	("H0015", "SAFA"): (1500, 21, 1500, 750, 1058.82),
	("H1029", "NILE"): (2000, 21, 2000, 1000, 1411.77),
	("H1029", "SAFA"): (1500, 22, 1000, 500, 1058.82),
}
COST = {
	("H0015", "NILE"): 42000,
	("H0015", "SAFA"): 18000,
	("H1029", "NILE"): 22857.15,
	("H1029", "SAFA"): 17142.85,
}
PARTS = {
	"H0015": {"RAW": 38000, "PACK": 9000, "LABOR": 6600, "POWER": 4000, "DEP": 2400},
	"H1029": {"RAW": 25000, "PACK": 6000, "LABOR": 4400, "POWER": 3000, "DEP": 1600},
}
CONVERSION = {"LABOR": "Labour", "POWER": "Electricity", "DEP": "Depreciation"}
PLANNED = {
	("H0015", "NILE"): 20279.41,
	("H0015", "SAFA"): 8691.18,
	("H1029", "NILE"): 12731.08,
	("H1029", "SAFA"): 10298.33,
}


def plan_rows(month, view, channel="LOCAL"):
	"""The plan of the specification in the shape of read_released_plan."""
	rows = []

	def add(
		key, event, account, center, amount, item=None, customer=None, layer="POSTING", parent=None, **more
	):
		row = dict.fromkeys(epm_v1.ROW)
		row.update(
			source_key=key,
			parent_key=parent,
			root_key=parent or key,
			layer=layer,
			event=event,
			period_start="2027-01-01",
			account=month.account(account),
			original_cost_center=month.center(center),
			receiving_cost_center=month.center("7101") if layer == "ATTRIBUTION" else None,
			product_cost_center=month.center("7101") if item else None,
			item_code=month.name(item) if item else None,
			customer=month.name(customer) if customer else None,
			sales_channel=channel if customer else None,
			signed_base_amount=amount,
			coverage="COMPLETE",
			**more,
		)
		rows.append(row)

	for cell, (qty, price, *_costs) in CELLS.items():
		add(f"G{cell}", "SALES_GROSS", "sales", "7101", qty * price, *cell)
		add(f"Q{cell}", "SALES_QTY", "sales", "7101", None, *cell, "DRIVER", qty=qty, uom="Nos")
		add(f"D{cell}", "LINE_DISCOUNT", "sales", "7101", -qty * (price - 20), *cell)
	for name, account in CONVERSION.items():
		amount = sum(parts[name] for parts in PARTS.values())
		add(f"C{name}", "FACTORY_EXPENSE", account, "1001", -amount, component=f"{name}_EXPENSE")
		add(f"L{name}", "ABSORPTION", "loading", "1001", amount, component=f"{name}_ABSORBED")
	for item, parts in PARTS.items():
		add(f"S{item}", "COGS", "sold", "7101", -sum(parts.values()), item)
		for name, amount in parts.items():
			add(
				f"S{item}{name}",
				"COGS_COMPONENT",
				"sold",
				"7101",
				-amount,
				item,
				None,
				"COMPONENT",
				f"S{item}",
				component=name,
			)
		for cell, amount in COST.items():
			if cell[0] == item:
				add(f"S{cell}", "COGS_SALE", "sold", "7101", -amount, *cell, "ATTRIBUTION", f"S{item}")
	for column, name, center, event in (
		(2, "Freight", "3001", "SELLING_EXPENSE"),
		(3, "Commission", "3001", "SELLING_EXPENSE"),
		(4, "administration", "2001", "ADMINISTRATION"),
	):
		component = {"component": name.upper()} if event == "SELLING_EXPENSE" else {}
		share = "SELLING_SHARE" if component else event
		add(name, event, name, center, -flt(sum(cell[column] for cell in CELLS.values()), 2), **component)
		for cell, costs in CELLS.items():
			add(f"{name}{cell}", share, name, center, -costs[column], *cell, "ATTRIBUTION", name, **component)
	if view == epm_v1.ORIGINAL:
		return rows
	divided = {row["parent_key"] for row in rows if row["layer"] == "ATTRIBUTION"}
	return [
		dict(row, receiving_cost_center=row["receiving_cost_center"] or row["original_cost_center"])
		for row in rows
		if row["layer"] != "COMPONENT" and row["source_key"] not in divided
	]


class TestStatement(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.month = training.Month(COMPANY, ABBR, PREFIX).build()
		cls.month.prove(*cls.month.entries.values())
		run = frappe.get_doc("Allocation Run", start(cls.month.administer().name, **JAN))
		cls.administration = run.submit()

	def setUp(self):
		frappe.db.savepoint("statement_case")
		self.change = lambda rows: rows
		self.answer = {"status": "COMPLETE", "issues": [], "release_id": "TEST-RELEASE"}

		def released(company, from_date, to_date, release=None, view=None, **book):
			return {**self.answer, "rows": self.change(plan_rows(self.month, view))}, None

		patcher = patch.object(capabilities, "released_plan", released)
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="statement_case")

	def filters(self, **values):
		return {"company": COMPANY, **JAN, "show_plan": 1, **values}

	def read(self, **values):
		return statement.read(self.filters(**values))

	def cells(self, data, code, side):
		"""{member without the test's prefix: amount} of a line."""
		line = next(line for line in data.lines if line.code == code)

		def short(value):
			return value and str(value).removeprefix(PREFIX).removesuffix(f" - {ABBR}").split(" ")[0]

		return {tuple(short(v) for v in member): cell[side] for member, cell in line.cells.items()}

	def whole(self, data, side):
		return {
			line.code: line.cells[()][side]
			for line in data.lines
			if line.kind != "part" and any(line.cells[()].values())
		}

	def test_the_statement_of_the_specification(self):
		for view in (BEFORE, AFTER):
			data = self.read(view=view)
			expected = {
				"QUANTITY": (8500, 8000),
				"GROSS_SALES": (180000, 170000),
				"LINE_DISCOUNT": (-10000, -10000),
				"NET_SALES": (170000, 160000),
				"COGS": (-100000, -104000),
				"GROSS_PROFIT": (70000, 56000),
				"FREIGHT": (-8000, -10000),
				"COMMISSION": (-4000, -4000),
				"CONTRIBUTION": (58000, 42000),
				"ADMINISTRATION": (-6000, -6000),
				"OPERATING": (52000, 36000),
				"NET_RESULT": (52000, 36000),
			}
			self.assertEqual(self.whole(data, PLAN), {code: plan for code, (plan, _a) in expected.items()})
			self.assertEqual(
				self.whole(data, ACTUAL), {code: actual for code, (_p, actual) in expected.items()}
			)
			result = data.lines[-1].cells[()]
			difference, percent = statement.variance(result)
			self.assertEqual((difference, flt(percent, 4)), (-16000, flt(-16 / 52 * 100, 4)))

	def test_centers_before_and_after(self):
		data = self.read(view=BEFORE, columns_by="Cost Center")
		self.assertEqual(
			self.cells(data, "NET_RESULT", PLAN),
			{("7101",): 70000, ("3001",): -12000, ("2001",): -6000, ("1001",): 0, (): 52000},
		)
		self.assertEqual(
			self.cells(data, "NET_RESULT", ACTUAL),
			{("7101",): 56000, ("3001",): -14000, ("2001",): -6000, ("1001",): 0, (): 36000},
		)
		self.assertFalse(data.bridge)
		data = self.read(view=AFTER, columns_by="Cost Center")
		for side, total in ((PLAN, 52000), (ACTUAL, 36000)):
			after = self.cells(data, "NET_RESULT", side)
			self.assertEqual((after[("7101",)], after[()]), (total, total))
			self.assertFalse(any(value for member, value in after.items() if member not in (("7101",), ())))
			bridge = {line.code: line.cells for line in data.bridge}
			for member in data.members:
				before, out, received, end = (
					bridge[code][member][side] for code in ("BEFORE", "OUT", "IN", "AFTER")
				)
				self.assertEqual(flt(before + out + received, 2), end)
				self.assertEqual(end, data.lines[-1].cells[member][side])
			freight = (self.month.center("3001"),)
			sold = -12000 if side == PLAN else -14000
			self.assertEqual([bridge[c][freight][side] for c in ("BEFORE", "OUT", "LEFT")], [sold, -sold, 0])
			self.assertEqual(bridge["BEFORE"][()][side], total)

	def test_every_cell_in_either_order(self):
		for first, second, turn in (("Item", "Customer", 1), ("Customer", "Item", -1)):
			data = self.read(columns_by=first, then_by=second)
			plan, actual = (self.cells(data, "OPERATING", side) for side in (PLAN, ACTUAL))
			for cell, amount in PLANNED.items():
				self.assertEqual((plan[cell[::turn]], actual[cell[::turn]]), (amount, PROFIT[cell]))
			first_total = {"Item": ("H0015", 28970.59, 21750), "Customer": ("NILE", 33010.49, 23625)}[first]
			self.assertEqual((plan[first_total[:1]], actual[first_total[:1]]), first_total[1:])

	def test_a_swap_that_keeps_every_total_is_seen_in_the_cells(self):
		"""Freight of 64 moved between four cells: each item and each customer keeps its sum."""
		signs = {("H0015", "NILE"): 64, ("H0015", "SAFA"): -64, ("H1029", "NILE"): -64, ("H1029", "SAFA"): 64}

		def swap(rows):
			for row in rows:
				for cell, amount in signs.items():
					if row["source_key"] == f"Freight{cell}":
						row["signed_base_amount"] += amount
			return rows

		self.change = swap
		data = self.read(columns_by="Item", then_by="Customer")
		plan = self.cells(data, "OPERATING", PLAN)
		self.assertEqual({cell: flt(plan[cell] - amount, 2) for cell, amount in PLANNED.items()}, signs)
		self.assertEqual((plan[("H0015",)], plan[()]), (28970.59, 52000))
		by_customer = self.cells(self.read(columns_by="Customer"), "OPERATING", PLAN)
		self.assertEqual(by_customer[("NILE",)], 33010.49)

	def test_a_plan_that_does_not_go_so_far(self):
		"""No plan is not a plan of nothing."""

		def no_channel(rows):
			return [dict(row, sales_channel=None) for row in rows]

		self.change = no_channel
		data = self.read(columns_by="Sales Channel")
		line = data.lines[-1].cells
		self.assertIsNone(line[("LOCAL",)][PLAN])
		# the run gave the administration to customers, not to a channel
		self.assertEqual((line[("LOCAL",)][ACTUAL], line[(None,)][ACTUAL]), (42000, -6000))
		self.assertEqual((line[()][PLAN], line[()][ACTUAL]), (52000, 36000))
		self.assertIn("Sales Channel", " ".join(text for _severity, text in data.notes))
		data = self.read(columns_by="Item", then_by="Sales Channel")
		self.assertEqual(self.cells(data, "NET_RESULT", PLAN)[("H0015",)], 28970.59)
		self.assertIsNone(self.cells(data, "NET_RESULT", PLAN)[("H0015", "LOCAL")])
		self.assertIsNone(self.read(sales_channel="LOCAL").lines[-1].cells[()][PLAN])

		def freight_of_nobody(rows):
			divided = [row for row in rows if not row["source_key"].startswith("Freight")]
			(whole,) = [
				row for row in plan_rows(self.month, epm_v1.ORIGINAL) if row["source_key"] == "Freight"
			]
			return [*divided, dict(whole, receiving_cost_center=whole["original_cost_center"])]

		self.change = freight_of_nobody
		data = self.read(columns_by="Customer")
		freight, profit = (self.cells(data, code, PLAN) for code in ("FREIGHT", "CONTRIBUTION"))
		self.assertEqual((freight[("NILE",)], freight[(None,)], freight[()]), (None, -8000, -8000))
		self.assertEqual((profit[("NILE",)], profit[()]), (None, 58000))
		self.assertEqual(self.cells(data, "GROSS_PROFIT", PLAN)[("NILE",)], 45142.85)

	def test_a_factory_cost_that_is_not_all_given(self):
		"""160 of a factory cost stayed out of the stock: 75 and 25 are given to items. While nobody says what the other 60
		are, no item has a whole plan. Once they are kept on purpose, the items have theirs."""

		def shared(coverage):
			def change(rows):
				like = next(row for row in rows if row["event"] == "FACTORY_EXPENSE")
				left = dict(like, event="RETAINED", layer="ATTRIBUTION", parent_key="R")
				parts = (("H0015", -75, "NO_CUSTOMER"), ("H1029", -25, "NO_CUSTOMER"), (None, -60, coverage))
				return [
					*rows,
					*(
						dict(
							left,
							source_key=f"R{item}",
							item_code=item and self.month.name(item),
							signed_base_amount=amount,
							coverage=said,
						)
						for item, amount, said in parts
					),
				]

			return change

		self.change = shared("UNALLOCATED")
		data = self.read(columns_by="Item")
		factory, profit, gross = (
			self.cells(data, code, PLAN) for code in ("FACTORY", "NET_RESULT", "GROSS_PROFIT")
		)
		self.assertEqual(factory, {("H0015",): None, ("H1029",): None, (None,): -60, (): -160})
		self.assertEqual((profit[("H0015",)], profit[("H1029",)], profit[()]), (None, None, 51840))
		self.assertIsNotNone(gross[("H0015",)])  # what does not depend on it stays
		# one item asked for: its plan is not known either
		one = self.read(item_code=self.month.name("H0015"))
		self.assertIsNone(self.cells(one, "FACTORY", PLAN)[()])
		self.change = shared("RETAINED")
		data = self.read(columns_by="Item")
		self.assertEqual(
			self.cells(data, "FACTORY", PLAN), {("H0015",): -75, ("H1029",): -25, (None,): -60, (): -160}
		)
		self.assertEqual(self.cells(data, "NET_RESULT", PLAN)[("H0015",)], 28895.59)

	def test_a_sale_nobody_planned(self):
		"""Inside a complete plan a new customer has a plan of nothing: the whole sale is variance."""
		self.change = lambda rows: [
			dict(row, signed_base_amount=0) if row["customer"] == self.month.name("SAFA") else row
			for row in rows
		]
		cell = self.read(columns_by="Customer").lines[-1].cells[(self.month.name("SAFA"),)]
		self.assertEqual((cell[PLAN], cell[ACTUAL]), (0, 12375))
		self.assertEqual(statement.variance(cell), (12375, None))

	def test_only_one_customer(self):
		for extra in ({}, {"columns_by": "Item"}, {"view": DETAILED}):
			whole = self.read(customer=self.month.name("NILE"), **extra).lines[-1].cells[()]
			self.assertEqual((whole[PLAN], whole[ACTUAL]), (33010.49, 23625))

	def test_the_cost_of_goods_sold_opened(self):
		data = self.read(view=DETAILED, columns_by="Item")
		for item, parts in PARTS.items():
			for name, amount in parts.items():
				self.assertEqual(self.cells(data, f"COGS|{name}", PLAN)[(item,)], -amount)
		made = {"RAW": 40000, "PACK": 10000, "LABOR": 7500, "POWER": 5000, "DEP": 2500}
		for name, amount in made.items():
			self.assertEqual(self.cells(data, f"COGS|{name}", ACTUAL)[("H0015",)], -amount)
		labels = {line.code: line.label for line in data.lines if line.kind == "part"}
		self.assertEqual((labels["COGS|RAW"], labels["COGS|DEP"]), ("Raw Material", "Depreciation"))
		data = self.read(view=DETAILED, columns_by="Item", then_by="Customer")
		cost = next(line for line in data.lines if line.code == "COGS")
		for member in data.members:
			for side in (PLAN, ACTUAL):
				parts = sum(line.cells[member][side] for line in data.lines if line.kind == "part")
				self.assertEqual(flt(parts, 2), cost.cells[member][side])
		self.assertEqual(data.lines[-1].cells[()][ACTUAL], 36000)

	def test_the_factory_cost_and_what_was_loaded_on_goods(self):
		"""Beside each other in the view of the ledger's centers, by what the cost is, and nothing in the profit."""
		data = self.read(view=BEFORE, columns_by="Cost Center")
		for name, plan, actual in (("LABOR", 11000, 15000), ("POWER", 7000, 10000), ("DEP", 4000, 5000)):
			for end, sign in (("EXPENSE", -1), ("ABSORBED", 1)):
				line = f"FACTORY|{name}_{end}"
				found = [self.cells(data, line, side)[("1001",)] for side in (PLAN, ACTUAL)]
				self.assertEqual(found, [sign * plan, sign * actual], line)
		labels = {line.code: line.label for line in data.lines}
		self.assertEqual(labels["FACTORY|POWER_ABSORBED"], "Electricity, Loaded on Goods")
		self.assertEqual(self.cells(data, "FACTORY", ACTUAL)[("1001",)], 0)

	def test_quantities_stay_out_of_the_money(self):
		data = self.read(columns_by="Item")
		self.assertEqual(
			self.cells(data, "QUANTITY", PLAN), {("H0015",): 5000, ("H1029",): 3500, (None,): 0, (): 8500}
		)
		self.assertEqual(
			self.cells(data, "QUANTITY", ACTUAL), {("H0015",): 5000, ("H1029",): 3000, (None,): 0, (): 8000}
		)
		everything = execute(self.filters(show_details=1))[1]
		self.assertEqual(flt(sum(row["amount"] for row in everything), 2), 52000 + 36000)
		(shown,) = [row for row in execute(self.filters())[1] if row["line"] == "QUANTITY"]
		self.assertIsNone(shown["currency"])

		def boxes(rows):
			return [{**r, "uom": "Box"} if r["item_code"] == self.month.name("H1029") else r for r in rows]

		self.change = boxes
		data = self.read(columns_by="Item")
		self.assertEqual(self.cells(data, "QUANTITY", PLAN)[("H0015",)], 5000)
		self.assertEqual(
			(self.cells(data, "QUANTITY", PLAN)[()], self.cells(data, "QUANTITY", ACTUAL)[()]), (None, None)
		)
		self.assertIn("different stock units", " ".join(text for _severity, text in data.notes))

	def test_the_stock_of_the_items(self):
		"""What was made and what is left, told for an item and the company and for nobody else."""
		data = self.read(columns_by="Item", show_stock=1)
		stock = {line.code: line.cells for line in data.stock}
		one = (self.month.name("H0015"),)
		found = [
			{
				code: stock[f"STOCK_{code}{end}"][one][ACTUAL]
				for code in ("OPENING", "PRODUCTION", "SOLD", "OTHER", "CLOSING")
			}
			for end in ("", "_QTY")
		]
		self.assertEqual(
			found[0], {"OPENING": 0, "PRODUCTION": 78000, "SOLD": -65000, "OTHER": 0, "CLOSING": 13000}
		)
		self.assertEqual(
			found[1], {"OPENING": 0, "PRODUCTION": 6000, "SOLD": -5000, "OTHER": 0, "CLOSING": 1000}
		)
		self.assertEqual(
			(stock["STOCK_PRODUCTION"][()][ACTUAL], stock["STOCK_CLOSING"][()][ACTUAL]), (130000, 26000)
		)
		self.assertIsNone(stock["STOCK_CLOSING"][one][PLAN])  # this plan says nothing about its stock
		by_customer = self.read(columns_by="Item", then_by="Customer", show_stock=1)
		cells = next(line for line in by_customer.stock if line.code == "STOCK_CLOSING").cells
		self.assertIsNone(cells[(*one, self.month.name("NILE"))][ACTUAL])
		self.assertEqual(cells[one][ACTUAL], 13000)
		rows = execute(self.filters(columns_by="Item", show_stock=1))[1]
		self.assertEqual(rows[-1]["line"], "STOCK_CLOSING_QTY")
		self.assertFalse(self.read(columns_by="Item").stock)

	def test_stock_over_two_months(self):
		"""The opening is that of the first month and the closing that of the last; the production is of both."""
		filters = {"to_date": "2027-02-28", "columns_by": "Item", "show_stock": 1}
		data = self.read(**filters, periodicity="Monthly")
		lines = {line.code: line.cells for line in data.stock}
		one = self.month.name("H0015")
		months = sorted({member[0] for member in data.members if len(member) == 2})
		self.assertEqual([str(month) for month in months], ["2027-01-01"])
		data = self.read(**filters)
		lines = {line.code: line.cells[(one,)][ACTUAL] for line in data.stock if line.kind == "stock"}
		self.assertEqual(
			(lines["STOCK_OPENING"], lines["STOCK_PRODUCTION"], lines["STOCK_CLOSING"]), (0, 78000, 13000)
		)
		data = self.read(from_date="2027-02-01", **filters)
		self.assertEqual([line.cells[()][ACTUAL] for line in data.stock if line.kind == "stock"], [0] * 5)

	def test_no_plan(self):
		"""The actual stands alone and the report says why there is nothing beside it."""
		with patch.object(capabilities, "released_plan", lambda *a, **k: (None, "no app here")):
			data = self.read(columns_by="Item")
			columns, rows, message, _chart, cards = execute(self.filters(columns_by="Item"))
		self.assertIn("no app here", message)
		self.assertIsNone(data.lines[-1].cells[()][PLAN])
		self.assertEqual(data.lines[-1].cells[()][ACTUAL], 36000)
		self.assertFalse([c for c in columns if c["fieldname"].endswith(("_plan", "_variance", "_percent"))])
		self.assertEqual([card["value"] for card in cards], [36000])
		self.assertEqual(rows[-1]["m0_actual"], 36000)

	def test_a_plan_that_cannot_be_divided_is_not_compared(self):
		"""The plan as posted is right, and its shares do not lead to their costs: Financial Budget then answers with a
		conflict and without rows, which is not a plan of nothing."""

		def released(company, from_date, to_date, release=None, view=None, **book):
			if view == epm_v1.ORIGINAL:
				return {**self.answer, "rows": plan_rows(self.month, view)}, None
			issue = {"code": "SHARES_DETACHED", "severity": "ERROR", "message": "Shares without a cost"}
			return {**self.answer, "status": "CONFLICT", "issues": [issue], "rows": []}, None

		with patch.object(capabilities, "released_plan", released):
			after, before = self.read(), self.read(view=BEFORE)
		self.assertIsNone(after.plan)
		self.assertIsNone(after.lines[-1].cells[()][PLAN])
		self.assertIn("Shares without a cost", " ".join(text for _severity, text in after.notes))
		self.assertEqual(
			(after.lines[-1].cells[()][ACTUAL], before.lines[-1].cells[()][PLAN]), (36000, 52000)
		)

	def test_a_plan_that_changed_is_not_compared(self):
		self.answer = {
			"status": "CONFLICT",
			"release_id": "X",
			"issues": [{"code": "LIMITS_CHANGED", "severity": "ERROR", "message": "Budgets changed"}],
		}
		data = self.read()
		self.assertIsNone(data.plan)
		self.assertIn("Budgets changed", data.reason)

	def test_the_entries_behind_every_cell(self):
		"""A click on an amount opens rows that add up to it, for each view."""
		for view in (BEFORE, AFTER, DETAILED):
			filters = self.filters(view=view, columns_by="Cost Center", then_by="Item")
			columns, rows, *_rest = execute(filters)
			amounts = [c for c in columns if c["fieldname"].endswith(("_plan", "_actual"))]
			for row in rows:
				if row.get("bridge") or row["kind"] == "part" or row["line"] == "BRIDGE":
					continue
				for one in amounts[-2:] + amounts[:2]:
					side = "Plan" if one["fieldname"].endswith("_plan") else "Actual"
					behind = execute(
						{
							**filters,
							"show_details": 1,
							"line": row["line"],
							"member": frappe.as_json(one["member"]),
						}
					)[1]
					found = flt(sum(r["amount"] for r in behind if r["side"] == side), 2)
					self.assertEqual(found, row[one["fieldname"]], (view, row["line"], one["label"]))

	def test_months_add_up(self):
		self.month.journal("administration", "2001", 700, date="2027-02-10")
		self.change = lambda rows: rows
		filters = {"to_date": "2027-02-28", "columns_by": "Cost Center"}
		whole = self.cells(self.read(**filters), "NET_RESULT", ACTUAL)
		data = self.read(**filters, periodicity="Monthly")
		line = data.lines[-1].cells
		by_month = defaultdict(float)
		for member, cell in line.items():
			if len(member) == 2:
				by_month[str(member[0])] += cell[ACTUAL]
		self.assertEqual(dict(by_month), {"2027-01-01": 36000, "2027-02-01": -700})
		self.assertEqual((line[()][ACTUAL], whole[()]), (35300, 35300))

	def test_many_members_share_a_column(self):
		with patch.dict(statement.WIDTH, {1: (2,)}):
			data = self.read(columns_by="Customer")
			sales_by = self.cells(data, "NET_SALES", ACTUAL)
			self.assertEqual(len(data.members), 4)  # both customers fit, beside no customer and the total
			service = sales.item(f"{PREFIX}Herbs Service", stock=0)
			for name in ("One", "Two"):
				buyer = sales.customer(f"{PREFIX}{name}")
				doc = sales.invoice(
					COMPANY, "2027-01-20", buyer, [(service, 1, 10)], training.CENTERS["7101"]
				)
				self.assertEqual(doc.docstatus, 1)
			data = self.read(columns_by="Customer")
		folded = self.cells(data, "NET_SALES", ACTUAL)
		self.assertEqual(folded[()], sales_by[()] + 20)
		self.assertEqual(len(data.members), 4)
		self.assertIn((statement.OTHERS,), data.members)
		self.assertEqual(flt(sum(v for k, v in folded.items() if k), 2), folded[()])

	def test_last_year(self):
		demo.open_year(COMPANY, 2026)
		self.month.journal("administration", "2001", 450, date="2026-01-10")
		data = self.read(show_last_year=1, columns_by="Cost Center")
		self.assertEqual(self.cells(data, "NET_RESULT", statement.LAST_YEAR)[()], -450)
		self.assertEqual(self.cells(data, "NET_RESULT", ACTUAL)[()], 36000)

	def test_the_report(self):
		columns, rows, message, _chart, cards = execute(self.filters(columns_by="Item", then_by="Customer"))
		names = {c["fieldname"] for c in columns}
		self.assertTrue({"m0_plan", "m0_actual", "m0_variance", "m0_percent"} <= names)
		self.assertNotIn("m0_last_year", names)
		self.assertTrue(all(names - {"currency"} <= row.keys() for row in rows))
		self.assertIn("TEST-RELEASE", message)
		self.assertEqual([card["value"] for card in cards], [52000, 36000, -16000])
		(whole,) = [c for c in columns if c["fieldname"].endswith("_plan") and c["member"] == []]
		self.assertEqual((whole["fieldname"], rows[-1]["m0_plan"]), ("m0_plan", 52000))
		few, *_rest = execute(self.filters(show_variance=0, show_variance_percent=0, show_plan=0))
		self.assertEqual([c["fieldname"] for c in few], ["label", "m0_actual", "currency"])

	def test_the_entries_have_arabic_headings(self):
		"""The headings are kept in a list, where a search for texts to translate does not find them."""
		english = [label for _name, label, *_rest in DETAILS if frappe._(label, lang="ar") == label]
		self.assertEqual(english, [])

	def test_who_may_see_one_customer_only(self):
		"""Their own rows, no whole company beside them, and the plan's own refusal instead of a part of it."""
		user = "statement-customer@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				doctype="User",
				email=user,
				first_name="Statement",
				send_welcome_email=0,
				roles=[{"role": "Accounts User"}],
			).insert()
		for doctype, name in (("Company", COMPANY), ("Customer", self.month.name("NILE"))):
			frappe.get_doc(doctype="User Permission", user=user, allow=doctype, for_value=name).insert()
		frappe.set_user(user)
		with patch.object(capabilities, "released_plan", lambda *a, **k: (None, "whole plan only")):
			data = self.read(columns_by="Customer")
			_columns, rows, message, *_rest = execute(self.filters(columns_by="Customer", show_details=1))
		names = {value for member in data.members for value in member}
		self.assertNotIn(self.month.name("SAFA"), names)
		self.assertFalse([row for row in rows if "SAFA" in frappe.as_json(row)])
		self.assertIn("not the whole company", message)
		self.assertEqual(self.cells(data, "NET_SALES", ACTUAL)[("NILE",)], 110000)
		with patch.object(capabilities, "released_plan", lambda *a, **k: (None, "whole plan only")):
			data = self.read(columns_by="Item", show_stock=1)
		self.assertIn(
			"The stock is that of the whole company", " ".join(text for _severity, text in data.notes)
		)
		self.assertFalse([cell for line in data.stock for cell in line.cells.values() if cell.get(ACTUAL)])
