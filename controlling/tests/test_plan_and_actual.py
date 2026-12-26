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

COMPANY, ABBR = "ISIS Training", "ITR"


class TestPlanAndActual(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not planned or not planned.installed():
			raise unittest.SkipTest("Needs Financial Budget and a Revenue Budget with read_approved_plan")
		frappe.db.set_single_value("Accounts Settings", "acc_frozen_upto", "2026-11-30")
		frappe.db.set_single_value("Financial Budget Settings", "separate_plan_approver", 0)
		source = planned.TestJanuary
		source.build()
		_plan, cls.release = source.released(source)
		frappe.db.set_single_value("Accounts Settings", "acc_frozen_upto", None)
		cls.month = training.Month(COMPANY, ABBR).build()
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
				self.assertEqual((plan[cell[::turn]], actual[cell[::turn]]), (amount, PROFIT[cell]))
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
				self.assertEqual(self.cells(data, f"COGS|{name}", PLAN)[(item,)], -amount)
		for name, amount in (("Raw Material", -64000), ("Labour", -12000)):
			self.assertEqual(self.cells(data, f"COGS|{name}", ACTUAL)[()], amount)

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
