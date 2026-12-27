"""INT-01 (D-19): one cost is divided by Financial Budget's Temporary Allocation or by an Allocation Run, never by both.

March 2026: Shared Services 100,000 of salaries on the 5th. A run gives it to the programs by hours, 60 / 30 / 10; the
Temporary Allocation gives it to Program One. Whichever is there first keeps it. Both apps are the real ones."""

import copy
import importlib.util
import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import capabilities, coverage
from controlling.api import allocated_v1, epm_v1
from controlling.controlling.report.cost_after_allocation import cost_after_allocation
from controlling.controlling.report.cost_center_and_statement_coverage import (
	cost_center_and_statement_coverage,
)
from controlling.tests import demo, sales

MARCH = {"from_date": "2026-03-01", "to_date": "2026-03-31"}
MAPPING = "Financial Statement Mapping"


def new_enough():
	if "financial_budget" not in frappe.get_installed_apps():
		return False
	try:
		return bool(importlib.util.find_spec("financial_budget.api.temporary_allocation_v1"))
	except ImportError:
		return False


class TestGivenTwice(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not new_enough():
			raise unittest.SkipTest("needs Financial Budget 0.11.0")
		activity = copy.deepcopy(demo.ACTIVITIES["service"])
		activity.update(company="_Test Given Twice", abbr="TGTW")
		cls.company = demo.build(activity).name
		cls.cycle = demo.configure(activity).name
		cls.mapping = (
			frappe.get_doc(doctype=MAPPING, company=cls.company, template="Manufacturing v1").insert().name
		)

	def setUp(self):
		frappe.db.savepoint("given_twice")
		self.addCleanup(frappe.db.rollback, save_point="given_twice")

	def center(self, title):
		return demo.full_name(self.company, "Cost Center", title)

	def temporary(
		self,
		source="Shared Services",
		target="Program One",
		on=1,
		start="2026-03-01",
		end="2026-03-31",
		**fields,
	):
		scope = {k: fields.pop(k) for k in ("allocation_scope", "report_line") if k in fields}
		doc = frappe.get_doc(MAPPING, self.mapping)
		doc.update(
			{
				"enable_temporary_allocation": on,
				"allocation_from_date": start,
				"allocation_to_date": end,
				"allocate_actual": 1,
				"allocate_budget": 0,
				**fields,
			}
		)
		doc.set("allocation_rules", [])
		doc.append(
			"allocation_rules",
			{
				"source_cost_center": self.center(source),
				"target_cost_center": self.center(target),
				"allocation_percentage": 100,
				**scope,
			},
		)
		doc.save()
		return doc

	def run_of(self, submit=True, cycle=None, **period):
		doc = frappe.get_doc(
			doctype="Allocation Run", cycle=cycle or self.cycle, **{**MARCH, **period}
		).insert()
		return doc.submit() if submit else doc

	def refused(self, *words, **fields):
		before = frappe.db.get_value(MAPPING, self.mapping, ["enable_temporary_allocation", "modified"])
		frappe.db.savepoint("refused")
		with self.assertRaises(frappe.ValidationError) as e:
			self.temporary(**fields)
		frappe.db.rollback(save_point="refused")
		for word in words:
			self.assertIn(word, str(e.exception))
		self.assertEqual(
			frappe.db.get_value(MAPPING, self.mapping, ["enable_temporary_allocation", "modified"]), before
		)

	def old_overlap(self):
		"""Both at once, as they could be before this check."""
		run = self.run_of()
		with patch("controlling.api.allocated_v1.read_allocated", return_value=[]):
			self.temporary()
		return run

	# the run first

	def test_the_run_first(self):
		books = demo.books()
		run = self.run_of()
		self.assertEqual(run.moved, 100000)
		self.refused(run.name, "Shared Services", "100,000")
		self.assertEqual(demo.books(), books)

		run.reload()
		run.cancel()
		self.temporary()  # nothing holds the cost any more
		again = self.run_of(submit=False)
		self.assertEqual((again.status, again.moved, again.segments[0].temporary), ("Blocked", 0, 100000))
		self.temporary(on=0)
		again.reload()
		again.refresh_preview()
		again.submit()
		self.refused(again.name)  # enabled again
		self.assertEqual(demo.books(), books)

	def test_a_preview_holds_nothing(self):
		self.run_of(submit=False)
		self.temporary()

	def test_what_does_not_meet(self):
		"""The plan alone, another month, a center the run did not touch, an account outside the scope."""
		self.run_of()
		self.temporary(allocate_actual=0, allocate_budget=1)
		self.temporary(start="2026-04-01", end="2026-06-30")
		self.temporary(source="Program Two")
		self.temporary(allocation_scope="Income Only")
		self.refused(allocation_scope="Expenses Only")

	def test_one_month_of_several(self):
		"""The rules run from January to June; the run took March only."""
		run = self.run_of()
		self.refused(run.name, start="2026-01-01", end="2026-06-30")
		self.temporary(start="2026-01-01", end="2026-03-04")  # the salaries are of the 5th

	def test_a_group_of_centers(self):
		"""The run's step names a group. What it took is known by the center it was posted on."""
		root = self.center("Shared Services").replace("Shared Services", "Pool")
		parent = frappe.db.get_value("Cost Center", self.center("Shared Services"), "parent_cost_center")
		group = frappe.get_doc(
			doctype="Cost Center",
			cost_center_name="Pool",
			parent_cost_center=parent,
			company=self.company,
			is_group=1,
		).insert()
		self.assertEqual(group.name, root)
		shared = frappe.get_doc("Cost Center", self.center("Shared Services"))
		shared.parent_cost_center = group.name
		shared.save()
		cycle = demo.cycle(
			self.company,
			"_Test group",
			[{"source": "Pool", "method": "Fixed Weight"}],
			[(1, "Program Two", {"value": 1})],
		)
		run = self.run_of(cycle=cycle.name)
		self.assertEqual(run.moved, 100000)
		self.refused(run.name, "Shared Services")

	def test_another_company(self):
		activity = copy.deepcopy(demo.ACTIVITIES["service"])
		activity.update(company="_Test Given Elsewhere", abbr="TGEL")
		demo.build(activity)
		self.run_of(cycle=demo.configure(activity).name)
		self.temporary()

	# the temporary allocation first

	def test_the_temporary_allocation_first(self):
		self.temporary(end="2026-03-04")  # the preview sees rules that leave the salaries alone
		run = self.run_of(submit=False)
		self.assertEqual(run.moved, 100000)
		self.temporary()
		with self.assertRaises(frappe.ValidationError):
			run.submit()
		self.assertFalse(frappe.db.count("Management Accounting Line Item", {"allocation_run": run.name}))

	def test_rules_that_cannot_be_read(self):
		run = self.run_of(submit=False)
		with patch(
			"financial_budget.api.temporary_allocation_v1.read_rules", side_effect=RuntimeError("no table")
		):
			with self.assertRaises(frappe.ValidationError):
				run.submit()
			data = coverage.read({"company": self.company, "statement": coverage.PL, "mapping": 0, **MARCH})
			self.assertTrue(data.lines)  # the ledger is read all the same

	# a cost that belongs to a sale

	def linked(self, share=30):
		sales.customer("_Test Given Buyer")
		sales.item("_Test Given Service", stock=0)
		paper = sales.invoice(
			self.company, "2026-03-09", "_Test Given Buyer", [("_Test Given Service", 1, 5000)], "Program One"
		)
		freight = demo.journal(self.company, "2026-03-10", "Telephone Expenses", {"Program Three": 1000})
		return lambda: sales.link(freight, paper, share=share)

	def test_a_linked_cost(self):
		"""300 of 1,000 belong to a sale. The rules share all of the center, so they cannot leave the 300 out."""
		link = self.linked()()
		self.refused(link.name, "300", source="Program Three")
		self.temporary(source="Program Three", start="2026-03-11")
		self.temporary(on=0)
		link.delete()
		self.temporary(source="Program Three")

	def test_a_link_after_the_rules(self):
		link = self.linked()
		self.temporary(source="Program Three")
		with self.assertRaisesRegex(frappe.ValidationError, "Temporary Allocation"):
			link()
		self.temporary(on=0)
		self.assertTrue(link().name)

	def test_seven_hundred_are_left_for_a_run(self):
		self.linked()()
		cycle = demo.cycle(
			self.company,
			"_Test the rest",
			[{"source": "Program Three", "account": "Telephone Expenses", "method": "Fixed Weight"}],
			[(1, "Program Two", {"value": 1})],
		)
		run = self.run_of(cycle=cycle.name)
		self.assertEqual((run.moved, run.segments[0].direct), (700, 300))
		rows = allocated_v1.read_allocated(self.company, *MARCH.values(), [self.center("Program Three")])
		self.assertEqual(
			sorted((r["kind"], flt(r["amount"], 2)) for r in rows),
			[("Allocation Run", 700), ("Sales Cost Link", 300)],
		)

	# overlaps from before

	def test_an_old_overlap_is_told(self):
		"""Nothing is deleted or corrected. The views of the ledger answer; what was divided is not called final."""
		run = self.old_overlap()
		note = capabilities.given_twice_note(self.company, *MARCH.values())
		for word in (run.name, "Shared Services", frappe.utils.formatdate("2026-03-05")):
			self.assertIn(word, note)
		self.assertIsNone(capabilities.given_twice_note(self.company, "2026-04-01", "2026-04-30"))
		for report in (cost_after_allocation, cost_center_and_statement_coverage):
			told = report.execute({"company": self.company, "statement": coverage.PL, **MARCH})[2]
			self.assertIn(run.name, told, report.__name__)
		original = epm_v1.read_actual(self.company, *MARCH.values())
		after = epm_v1.read_actual(self.company, *MARCH.values(), view="AFTER")
		self.assertNotIn("DOUBLE_ALLOCATION", [i["code"] for i in original["issues"]])
		self.assertIn("DOUBLE_ALLOCATION", [i["code"] for i in after["issues"]])
		self.assertEqual(after["status"], "PARTIAL")
		run.reload()
		self.assertEqual(run.docstatus, 1)
		run.cancel()
		self.assertIsNone(capabilities.given_twice_note(self.company, *MARCH.values()))

	def test_an_old_overlap_does_not_lock_the_mapping(self):
		"""Other settings can still be saved. More of the cost cannot be taken in."""
		self.old_overlap()
		doc = frappe.get_doc(MAPPING, self.mapping)
		doc.append(
			"rules",
			{"account": demo.full_name(self.company, "Account", "Salary"), "report_line": "OPEX_ADMIN"},
		)
		doc.save()
		cycle = demo.cycle(
			self.company,
			"_Test rent",
			[{"source": "Program One", "account": "Office Rent", "method": "Fixed Weight"}],
			[(1, "Program Two", {"value": 1})],
		)
		other = self.run_of(cycle=cycle.name)
		self.refused(other.name, source="Program One", target="Program Three")

	def test_the_view_of_financial_budget(self):
		"""Its view After Temporary Allocation is refused for March, and answers for April and as posted."""
		from financial_budget.financial_budget.advanced_statements import income_statement

		run = self.old_overlap()
		frappe.db.set_value("Financial Budget Settings", None, "enable_profit_and_loss", 1)
		demo.journal(self.company, "2026-04-05", "Salary", {"Shared Services": 500})
		self.temporary_until("2026-06-30")

		def page(view, start, end):
			return income_statement.build(
				{
					"scope": frappe.as_json([{"company": self.company}]),
					"from_date": start,
					"to_date": end,
					"allocation_view": view,
					"group_by": "Cost Center",
				}
			)

		with self.assertRaisesRegex(frappe.ValidationError, run.name):
			page("After Temporary Allocation", *MARCH.values())
		self.assertTrue(page("Original Cost Centers", *MARCH.values())[0])
		self.assertTrue(page("After Temporary Allocation", "2026-04-01", "2026-04-30")[0])

	def temporary_until(self, end):
		doc = frappe.get_doc(MAPPING, self.mapping)
		doc.allocation_to_date = end
		doc.save()

	# who may read

	def test_no_more_than_needed(self):
		run = self.run_of()
		row = allocated_v1.read_allocated(self.company, *MARCH.values())[0]
		self.assertEqual((row["document"], row["amount"]), (run.name, 100000))
		with patch("frappe.has_permission", return_value=False):
			row = allocated_v1.read_allocated(self.company, *MARCH.values())[0]
		self.assertEqual((row["document"], row["amount"]), (None, None))
		self.assertEqual(row["cost_center"], self.center("Shared Services"))
		self.assertNotIn(run.name, frappe.as_json(row))
