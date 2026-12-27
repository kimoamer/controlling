"""The whole way on one site: approved sales and costs in Revenue Budget, the plan released by Financial Budget, the
ledger of ERPNext, and the comparison here. January 2027: a plan of 52,000 and an actual of 36,000.

Skipped where the other apps are not installed or give no epm.v1 plan."""

import unittest

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import statement
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.controlling.report.advanced_profitability_statement.advanced_profitability_statement import (
	execute,
)
from controlling.statement import ACTUAL, AFTER, BEFORE, DETAILED, PLAN, TEMPLATE
from controlling.tests import training
from controlling.tests.test_statement import PARTS, PLANNED
from controlling.tests.training import JAN, PROFIT

try:
	from financial_budget.tests import test_revenue_integration as planned
except ImportError:
	planned = None

COMPANY, ABBR = "RB Test Company A", "RBTA"
SAMPLE = {"H0015": "RB-ITEM-A", "H1029": "RB-ITEM-B", "NILE": "RB Test Nile", "SAFA": "RB Test Safa"}


class Month(training.Month):
	"""The ledger of the company Revenue Budget plans for in its own tests, on the accounts and centers of its plan."""

	centers = {  # noqa: RUF012
		"7101": "7101 - RB Herbs",
		"1001": "1001 - RB Factory",
		"3001": "3001 - RB Local Selling",
		"2001": "2001 - RB Office",
	}
	accounts = {  # noqa: RUF012
		"Labour": "RB Labor",
		"Electricity": "RB Power",
		"Depreciation": "RB Depreciation",
		"Freight": "RB Freight",
		"Commission": "RB Commission",
		"loading": "RB Loaded on Stock",
		"administration": "RB Administration",
		"sales": "RB Sales",
		"sold": "RB Goods Sold",
	}

	def name(self, code):
		return SAMPLE[code]


class TestPlanAndActual(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not planned or not planned.installed():
			raise unittest.SkipTest("Needs Financial Budget and a Revenue Budget with read_approved_plan")
		planned.TestRelease.setUpClass()
		plan = planned.TestRelease("test_the_plan_of_january")
		plan.setUp()
		plan.january()
		_plan, cls.release = plan.released()
		frappe.db.set_single_value("Accounts Settings", "acc_frozen_upto", None)
		cls.month = Month(COMPANY, ABBR, "RB ").build()
		cls.month.prove(*cls.month.entries.values())
		frappe.get_doc("Allocation Run", start(cls.month.administer().name, **JAN)).submit()

	def tearDown(self):
		frappe.set_user("Administrator")

	def filters(self, **values):
		return {"company": COMPANY, **JAN, "show_plan": 1, **values}

	def read(self, **values):
		data = statement.read(self.filters(**values))
		self.assertTrue(data.plan, data.notes)
		return data

	def cells(self, data, code, side):
		line = next(line for line in data.lines if line.code == code)
		return {member: cell[side] for member, cell in line.cells.items()}

	def test_the_result_of_the_specification(self):
		"""The release in force is found by itself."""
		for view in (BEFORE, AFTER, DETAILED):
			data = self.read(view=view)
			self.assertEqual(data.plan["release_id"], self.release.name)
			for code, plan, actual in (
				("GROSS_SALES", 180000, 170000),
				("LINE_DISCOUNT", -10000, -10000),
				("NET_SALES", 170000, 160000),
				("COGS", -100000, -104000),
				("GROSS_PROFIT", 70000, 56000),
				("CONTRIBUTION", 58000, 42000),
				("FACTORY", 0, 0),
				("ADMINISTRATION", -6000, -6000),
				("OPERATING", 52000, 36000),
				("NET_RESULT", 52000, 36000),
			):
				self.assertEqual(
					(self.cells(data, code, PLAN)[()], self.cells(data, code, ACTUAL)[()]),
					(plan, actual),
					(view, code),
				)

	def test_items_customers_and_centers(self):
		for first, second, turn in (("Item", "Customer", 1), ("Customer", "Item", -1)):
			data = self.read(columns_by=first, then_by=second)
			plan, actual = (self.cells(data, "OPERATING", side) for side in (PLAN, ACTUAL))
			for cell, amount in PLANNED.items():
				member = tuple(SAMPLE[code] for code in cell)[::turn]
				self.assertEqual((plan[member], actual[member]), (amount, PROFIT[cell]))
		data = self.read(view=BEFORE, columns_by="Cost Center")
		center = self.month.center
		for side, amounts in ((PLAN, (70000, -12000, -6000, 0)), (ACTUAL, (56000, -14000, -6000, 0))):
			cells = self.cells(data, "OPERATING", side)
			self.assertEqual(tuple(cells[(center(c),)] for c in ("7101", "3001", "2001", "1001")), amounts)
		data = self.read(columns_by="Cost Center")
		self.assertEqual(self.cells(data, "OPERATING", PLAN)[(center("7101"),)], 52000)
		self.assertEqual(self.cells(data, "OPERATING", ACTUAL)[(center("7101"),)], 36000)

	def test_what_the_cost_is_made_of(self):
		data = self.read(view=DETAILED, columns_by="Item")
		for item, parts in PARTS.items():
			for name, amount in parts.items():
				self.assertEqual(self.cells(data, f"COGS|{name}", PLAN)[(SAMPLE[item],)], -amount)
		for name, amount in (("RAW", -64000), ("LABOR", -12000)):
			self.assertEqual(self.cells(data, f"COGS|{name}", ACTUAL)[()], amount)

	def test_the_factory_and_the_stock(self):
		"""What the factory spent and loaded, what was made and what is left, planned and actual."""
		data = self.read(view=BEFORE, columns_by="Cost Center")
		factory = (self.month.center("1001"),)
		for name, plan, actual in (("LABOR", 11000, 15000), ("POWER", 7000, 10000), ("DEP", 4000, 5000)):
			for end, sign in (("EXPENSE", -1), ("ABSORBED", 1)):
				line = f"FACTORY|{name}_{end}"
				found = [self.cells(data, line, side)[factory] for side in (PLAN, ACTUAL)]
				self.assertEqual(found, [sign * plan, sign * actual], line)
		data = self.read(columns_by="Item", show_stock=1)
		self.assertEqual([self.cells(data, "QUANTITY", side)[()] for side in (PLAN, ACTUAL)], [8500, 8000])
		stock = {line.code: line.cells for line in data.stock}
		for item, plan, actual in (
			("H0015", (60000, 0, 0), (78000, 13000, 1000)),
			("H1029", (40000, 0, 0), (52000, 13000, 1000)),
		):
			for side, amounts in ((PLAN, plan), (ACTUAL, actual)):
				found = [
					stock[code][(SAMPLE[item],)][side]
					for code in ("STOCK_PRODUCTION", "STOCK_CLOSING", "STOCK_CLOSING_QTY")
				]
				self.assertEqual(tuple(found), amounts, (item, side))

	def test_the_lines_of_the_financial_statement(self):
		"""The template that Financial Budget's own statement uses gives the same result on both sides."""
		if not frappe.db.exists("Financial Statement Mapping", {"company": COMPANY}):
			frappe.get_doc(doctype="Financial Statement Mapping", company=COMPANY).insert()
		data = self.read(lines=TEMPLATE)
		net = (
			self.cells(data, data.definition.net, PLAN)[()],
			self.cells(data, data.definition.net, ACTUAL)[()],
		)
		self.assertEqual(net, (52000, 36000))

	def test_the_lines_of_the_release_and_those_of_today(self):
		"""The release was made before the company had a mapping. A rule made since then moves both sides or neither."""
		name = frappe.db.get_value("Financial Statement Mapping", {"company": COMPANY})
		doc = (
			frappe.get_doc("Financial Statement Mapping", name)
			if name
			else frappe.get_doc(doctype="Financial Statement Mapping", company=COMPANY)
		)
		sales = self.month.account("sales")
		doc.set("rules", [{"account": sales, "report_line": "REV_LOCAL"}])
		doc.save()
		found = {}
		for classification in ("As Published", "Current"):
			data = self.read(lines=TEMPLATE, classification=classification)
			found[classification] = {
				code: tuple(self.cells(data, code, side)[()] for side in (PLAN, ACTUAL))
				for code in ("REV_LOCAL", "UNCL_INCOME", data.definition.net)
			}
		net = (52000, 36000)  # the plan has the line discount on an account of its own, without a rule
		self.assertEqual(
			found["As Published"], {"REV_LOCAL": (0, 0), "UNCL_INCOME": (170000, 160000), "NET_PROFIT": net}
		)
		self.assertEqual(
			found["Current"], {"REV_LOCAL": (180000, 160000), "UNCL_INCOME": (-10000, 0), "NET_PROFIT": net}
		)

	def test_the_report_and_its_cells(self):
		columns, rows, message, _chart, cards = execute(self.filters(columns_by="Item"))
		self.assertIn(self.release.name, message)
		self.assertEqual([card["value"] for card in cards], [52000, 36000, -16000])
		for one in [c for c in columns if c["fieldname"].endswith(("_plan", "_actual"))]:
			side = "Plan" if one["fieldname"].endswith("_plan") else "Actual"
			behind = execute(
				self.filters(
					columns_by="Item", show_details=1, line="NET_RESULT", member=frappe.as_json(one["member"])
				)
			)[1]
			self.assertEqual(
				flt(sum(r["amount"] for r in behind if r["side"] == side), 2), rows[-1][one["fieldname"]]
			)

	def test_dates_outside_the_plan(self):
		data = statement.read(self.filters(from_date="2026-12-01", to_date="2027-01-31"))
		self.assertIsNone(data.plan)
		self.assertEqual(self.cells(data, "NET_RESULT", ACTUAL)[()], 36000)

	def test_only_the_plan_has_what_only_the_plan_knows(self):
		"""The channel, the brand and the groups come with the plan's own rows, so they can be compared too."""
		data = self.read(columns_by="Sales Channel")
		self.assertEqual(
			(self.cells(data, "OPERATING", PLAN)[("LOCAL",)], self.cells(data, "OPERATING", PLAN)[()]),
			(52000, 52000),
		)
		data = self.read(columns_by="Item Group")
		(group,) = {frappe.db.get_value("Item", item, "item_group") for item in ("RB-ITEM-A", "RB-ITEM-B")}
		self.assertEqual(
			(self.cells(data, "OPERATING", PLAN)[(group,)], self.cells(data, "OPERATING", ACTUAL)[(group,)]),
			(52000, 36000),
		)

	def test_the_books_do_not_know_of_the_comparison(self):
		def books():
			return [
				frappe.db.sql(
					f"""select name, modified, is_cancelled, {amounts} from `tab{doctype}`
					where company = %s order by name""",
					COMPANY,
				)
				for doctype, amounts in (
					("GL Entry", "debit, credit, account, cost_center"),
					(
						"Stock Ledger Entry",
						"actual_qty, stock_value_difference, valuation_rate, qty_after_transaction",
					),
				)
			]

		before = books()
		self.assertTrue(all(before))
		run = frappe.get_doc("Allocation Run", {"company": COMPANY, "docstatus": 1})
		self.read(view=DETAILED, columns_by="Item", then_by="Customer")
		run.cancel()
		self.assertEqual(self.cells(self.read(columns_by="Cost Center"), "OPERATING", ACTUAL)[()], 36000)
		self.assertEqual(books(), before)
