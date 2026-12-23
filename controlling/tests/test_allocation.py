"""Allocation: the arithmetic without a site, then whole cycles on two activities. All rolled back.

Hand figures, March 2026:
service: 100,000 shared, hours 600 / 300 / 100 -> 60,000 / 30,000 / 10,000; Program One also has 20,000 direct
factory: 100,000 utilities, 4:3:2:1 -> 40,000 / 30,000 / 20,000 / 10,000; the 40,000 to products 2:3 ->
16,000 / 24,000; Preparation also has 20,000 direct
"""

import copy
import unittest
from collections import defaultdict

import frappe
from frappe.desk.query_report import run as run_report
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import coverage
from controlling.allocation import apportion, share_out, spread
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.tests import demo

MARCH = {"from_date": "2026-03-01", "to_date": "2026-03-31"}
REPORT = "Cost After Allocation"


class TestArithmetic(unittest.TestCase):
	def test_largest_remainder(self):
		self.assertEqual(apportion(10000, {"a": 1, "b": 1, "c": 1}), {"a": 3334, "b": 3333, "c": 3333})
		self.assertEqual(apportion(-10000, {"a": 1, "b": 1, "c": 1}), {"a": -3333, "b": -3333, "c": -3334})
		self.assertEqual(apportion(100, {"a": 1, "b": 2, "c": 0}), {"a": 33, "b": 67, "c": 0})
		# a credit inside the source keeps its sign, and all of the source gives back each line exactly
		self.assertEqual(apportion(70, {"x": 100, "y": -30}), {"x": 100, "y": -30})

	def test_fixed_amounts_come_first(self):
		self.assertEqual(
			share_out(100000, {"a": 20000}, {"b": 3, "c": 1}), ({"a": 20000, "b": 60000, "c": 20000}, None)
		)
		self.assertEqual(share_out(-100, {"a": 20}, {"b": 1}), ({"a": -20, "b": -80}, None))
		self.assertEqual(share_out(100, {"a": 40, "b": 35}, {}), ({"a": 40, "b": 35}, None))
		for bad in ((100, {"a": 101}, {}), (100, {}, {"a": 0, "b": 0}), (100, {}, {"a": 2, "b": -1})):
			shares, problem = share_out(*bad)
			self.assertTrue(problem and not shares, bad)

	def test_accounts_and_targets_both_add_up(self):
		groups, shares = {"x": 10001, "y": -334, "z": 333}, {"a": 3334, "b": 3333, "c": 3333}
		cells = spread(groups, shares)
		for group, units in groups.items():
			self.assertEqual(sum(v for (g, _t), v in cells.items() if g == group), units)
		for target, units in shares.items():
			self.assertEqual(sum(v for (_g, t), v in cells.items() if t == target), units)


class TestAllocation(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for kind, abbr in (("service", "TASV"), ("factory", "TAFA")):
			activity = copy.deepcopy(demo.ACTIVITIES[kind])
			activity.update(company=f"_Test Allocation {kind}", abbr=abbr)
			setattr(cls, kind, demo.build(activity).name)
			setattr(cls, f"{kind}_cycle", demo.configure(activity).name)

	def setUp(self):
		frappe.db.savepoint("allocation_test")
		self.addCleanup(frappe.db.rollback, save_point="allocation_test")

	def run_of(self, cycle, **period):
		cycle = getattr(cycle, "name", cycle)
		return frappe.get_doc(doctype="Allocation Run", cycle=cycle, **{**MARCH, **period}).insert()

	def amounts(self, run, sequence=1):
		return {s.target.split(" - ")[0]: s.amount for s in run.shares if s.sequence == sequence}

	def after(self, company, **filters):
		"""{first words of the row: amount after allocation} of the report, as it is shown."""
		result = run_report(
			REPORT,
			filters={"company": company, "statement": coverage.PL, **MARCH, **filters},
			ignore_prepared_report=True,
		)
		rows = [r for r in result["result"] if isinstance(r, dict)]
		return {(r.get("beneficiary") or r["cost_center"].split(" - ")[0]): flt(r["result"], 2) for r in rows}

	def ledger(self):
		return frappe.db.sql("select count(*), sum(debit), sum(credit), max(modified) from `tabGL Entry`")

	def test_service_by_approved_hours(self):
		before = self.ledger()
		run = self.run_of(self.service_cycle)
		shares = {"Program One": 60000, "Program Two": 30000, "Program Three": 10000}
		self.assertEqual((run.status, self.amounts(run), run.moved), ("Preview", shares, 100000))
		# a preview changes no report
		self.assertEqual(self.after(self.service)["Shared Services"], 100000)
		run.submit()
		after = self.after(self.service)
		self.assertNotIn("Shared Services", {k for k, v in after.items() if v})
		# 20,000 direct + 60,000 - 150,000 income
		self.assertEqual(after["Program One"], -70000)
		self.assertEqual(after["Program Two"], -20000)
		self.assertEqual(after["Program Three"], 10000)
		self.assertEqual(sum(after.values()), 123000 - 200000)

		# the same amount is not available again, and asking again opens the same run
		self.assertEqual(start(self.service_cycle, **MARCH), run.name)
		again = self.run_of(self.service_cycle)
		self.assertEqual((again.status, again.moved), ("Blocked", 0))
		self.assertIn(run.name, again.problems)
		self.assertRaises(frappe.ValidationError, again.submit)

		run.reload()
		run.cancel()
		self.assertEqual(run.status, "Reversed")
		self.assertEqual(self.after(self.service)["Shared Services"], 100000)
		again = frappe.get_doc("Allocation Run", again.name)
		again.refresh_preview()
		self.assertEqual((again.status, self.amounts(again)), ("Preview", shares))
		self.assertEqual(before, self.ledger())

	def books(self):
		"""Trial balance by company and account, and the stock ledger: what no run may change."""
		return (
			frappe.db.sql(
				"""select company, account, sum(debit), sum(credit), count(*) from `tabGL Entry`
				where is_cancelled = 0 group by company, account order by company, account"""
			),
			frappe.db.sql(
				"""select count(*), sum(stock_value_difference), sum(actual_qty) from `tabStock Ledger Entry`
				where is_cancelled = 0"""
			),
		)

	def test_books_unchanged_and_companies_apart(self):
		"""Kit section 5: ledger, stock ledger and trial balance before preview, after preview, after approval
		and after reversal. The two companies share account and center titles; each run stays in its own."""
		books, factory = self.books(), self.after(self.factory)
		service = self.run_of(self.service_cycle)
		self.assertEqual(self.books(), books)
		service.submit()
		self.assertEqual(self.books(), books)
		lines = frappe.get_all(
			"Management Accounting Line Item",
			{"allocation_run": service.name},
			["account", "cost_center", "amount", "company"],
		)
		abbr = frappe.get_cached_value("Company", self.service, "abbr")
		self.assertTrue(lines)
		for line in lines:
			self.assertEqual(line.company, self.service)
			self.assertTrue(line.account.endswith(f" - {abbr}") and line.cost_center.endswith(f" - {abbr}"))
		self.assertEqual(flt(sum(line.amount for line in lines), 2), 0)
		self.assertEqual(self.after(self.factory), factory)
		service.reload().cancel()
		self.assertEqual(self.books(), books)
		self.assertEqual(self.after(self.service)["Shared Services"], 100000)

	def test_factory_in_two_segments(self):
		run = self.run_of(self.factory_cycle)
		self.assertEqual(
			self.amounts(run),
			{"Preparation": 40000, "Processing": 30000, "Packing": 20000, "Wrapping": 10000},
		)
		self.assertEqual(self.amounts(run, 2), {"Demo Product S": 16000, "Demo Product P": 24000})
		run.submit()
		after = self.after(self.factory)
		# the products detail Preparation's 40,000: it still answers for it, once
		self.assertEqual((after["Preparation"], after["Processing"]), (60000, 30000))
		self.assertEqual(sum(after.values()), 125000 - 300000)
		detail = self.after(self.factory, view="Beneficiaries")
		self.assertEqual(
			(detail["Preparation"], detail["Demo Product S"], detail["Demo Product P"]), (20000, 16000, 24000)
		)
		self.assertEqual(sum(detail.values()), 125000 - 300000)
		lines = frappe.get_all(
			"Management Accounting Line Item", {"allocation_run": run.name}, ["sequence", "amount"]
		)
		for sequence in (1, 2):
			self.assertEqual(sum(line.amount for line in lines if line.sequence == sequence), 0)

	def test_coverage_report_shows_what_was_moved(self):
		run = self.run_of(self.service_cycle).submit()
		data = coverage.read({"company": self.service, **MARCH})
		moved = [line for line in data.lines if line.consumed]
		self.assertEqual(
			[(m.amount, m.consumed, m.open, m.runs) for m in moved], [(100000, 100000, 0, run.name)]
		)
		self.assertEqual(moved[0].reasons, ["RUN_CONSUMED"])

	def test_missing_reading_stops_unless_zero_is_chosen(self):
		reading = frappe.get_last_doc("Key Figure Reading", {"company": self.service})
		reading.cancel()
		demo.reading(self.service, "Demo Teaching Hours", {"Program One": 600, "Program Two": 300}, **MARCH)
		run = self.run_of(self.service_cycle)
		self.assertEqual((run.status, run.moved), ("Blocked", 0))
		self.assertIn("Program Three", run.problems)
		self.assertRaises(frappe.ValidationError, run.submit)
		cycle = frappe.copy_doc(frappe.get_doc("Allocation Cycle", self.service_cycle), ignore_no_copy=False)
		cycle.docstatus = 0  # in tests Frappe copies the status too
		cycle.segments[0].missing_reading = "Count as Zero"
		cycle.insert().submit()
		self.assertEqual(
			self.amounts(self.run_of(cycle)),
			{"Program One": 66666.67, "Program Two": 33333.33, "Program Three": 0},
		)

	def test_full_cost_of_a_service(self):
		"""Case G01: 20,000 of its own and its part of 100,000 by hours, for a company without stock."""
		self.run_of(self.service_cycle).submit()
		rows = run_report(
			REPORT,
			filters={
				"company": self.service,
				"statement": coverage.PL,
				"view": "Cost Centers and Accounts",
				**MARCH,
			},
			ignore_prepared_report=True,
		)["result"]
		cost = defaultdict(float)
		for row in rows:
			if isinstance(row, dict) and row["account"] in ("Salary - TASV", "Office Rent - TASV"):
				cost[row["cost_center"].split(" - ")[0]] += row["result"]
		self.assertEqual(
			dict(cost),
			{"Shared Services": 0, "Program One": 80000, "Program Two": 30000, "Program Three": 10000},
		)

	def test_a_basis_of_zero_or_of_another_measure(self):
		"""Case G02: hours that are all zero divide nothing, and a figure measured for items is not one of programs.
		A reading has no unit of its own: it is always in the unit of its figure."""
		frappe.get_last_doc("Key Figure Reading", {"company": self.service}).cancel()
		hours = {"Program One": 0, "Program Two": 0, "Program Three": 0}
		demo.reading(self.service, "Demo Teaching Hours", hours, **MARCH)
		run = self.run_of(self.service_cycle)
		self.assertEqual((run.status, run.moved), ("Blocked", 0))
		self.assertIn("basis of all targets together is zero", run.problems)
		self.assertRaises(frappe.ValidationError, run.submit)

		demo.key_figure("_Test Item Area", unit="Square Meter", target_type="Item")
		step = {"source": "Shared Services", "method": "Key Figure", "key_figure": "_Test Item Area"}
		with self.assertRaisesRegex(frappe.ValidationError, "is measured for"):
			demo.cycle(self.service, "_Test wrong measure", [step], [(1, "Program One", {})])
		demo.key_figure("_Test Rooms", unit="Square Meter")
		reading = demo.reading(self.service, "_Test Rooms", {"Program One": 5}, **MARCH)
		self.assertEqual((reading.unit, reading.reference), ("Square Meter", "Demo register"))
		copy = frappe.copy_doc(reading)
		copy.update({"docstatus": 0, "unit": "Hour", "from_date": "2026-04-01", "to_date": "2026-04-30"})
		self.assertEqual(copy.insert().unit, "Square Meter")

	def test_readings_must_cover_the_period_once(self):
		figure = demo.key_figure("_Test Hours")
		cycle = demo.cycle(
			self.service,
			"_Test quarter",
			[{"source": "Shared Services", "method": "Key Figure", "key_figure": figure}],
			[(1, "Program One", {}), (1, "Program Two", {})],
		)
		quarter = {"from_date": "2026-01-01", "to_date": "2026-03-31"}
		one, two = {"Program One": 10, "Program Two": 30}, {"Program One": 30, "Program Two": 10}
		demo.reading(self.service, figure, one, "2026-01-01", "2026-01-31")
		demo.reading(self.service, figure, two, "2026-03-01", "2026-03-31")
		self.assertEqual(self.run_of(cycle, **quarter).status, "Blocked")  # February is missing
		demo.reading(self.service, figure, two, "2026-02-01", "2026-02-28")
		run = self.run_of(cycle, **quarter)
		self.assertEqual(self.amounts(run), {"Program One": 58333.33, "Program Two": 41666.67})  # 70 : 50
		self.assertEqual(self.run_of(cycle, from_date="2026-01-15").status, "Blocked")  # cuts January
		self.assertRaises(
			frappe.ValidationError, demo.reading, self.service, figure, one, "2026-03-31", "2026-04-30"
		)

	def test_area_in_force_needs_one_reading(self):
		figure = demo.key_figure("_Test Area", unit="Square Meter", aggregation="In Force at Period End")
		demo.reading(
			self.service, figure, {"Program One": 600, "Program Two": 400}, "2026-01-01", "2026-12-31"
		)
		cycle = demo.cycle(
			self.service,
			"_Test area",
			[{"source": "Shared Services", "method": "Key Figure", "key_figure": figure}],
			[],  # everyone who has a figure
		)
		self.assertEqual(self.amounts(self.run_of(cycle)), {"Program One": 60000, "Program Two": 40000})

	def test_campaign_by_net_sales_read_from_invoices(self):
		"""300,000: 60 / 40 to two item groups, then 180,000 by net sales 500 : 300 : 200, a return included."""
		for group in ("_Test Herbs", "_Test Juices"):
			frappe.get_doc(
				doctype="Item Group", item_group_name=group, parent_item_group="All Item Groups"
			).insert()
		for item in ("_Test Mint", "_Test Anise", "_Test Sage", "_Test Apple"):
			frappe.get_doc(
				doctype="Item", item_code=item, item_group="_Test Herbs", stock_uom="Nos", is_stock_item=0
			).insert()
		customer = (
			frappe.get_doc(
				doctype="Customer",
				customer_name="_Test Buyer",
				customer_group=frappe.db.get_value("Customer Group", {"is_group": 0}),
			)
			.insert()
			.name
		)

		def invoice(item, amount, date="2026-04-05", **fields):
			frappe.get_doc(
				doctype="Sales Invoice",
				company=self.factory,
				customer=customer,
				set_posting_time=1,
				posting_date=date,
				due_date="2026-06-30",
				items=[
					{
						"item_code": item,
						"qty": -1 if amount < 0 else 1,
						"rate": abs(amount),
						"income_account": "Sales - TAFA",
						"cost_center": "Selling - TAFA",
					}
				],
				**fields,
			).insert().submit()

		invoice("_Test Mint", 600)
		invoice("_Test Mint", -100, is_return=1)
		invoice("_Test Anise", 300)
		invoice("_Test Sage", 200)
		invoice("_Test Apple", 777)  # not a target: shown as left out, gets nothing
		invoice("_Test Mint", 5000, date="2026-05-01")  # another month
		demo.journal(self.factory, "2026-04-10", "Marketing Expenses", {"Selling": 300000})
		figure = demo.key_figure(
			"_Test Net Sales",
			unit="Nos",
			target_type="Item",
			source="Documents",
			document_type="Sales Invoice",
			table_field="items",
			date_field="posting_date",
			target_field="item_code",
			quantity_field="base_net_amount",
		)
		cycle = demo.cycle(
			self.factory,
			"_Test campaign",
			[
				{"source": "Selling", "account": "Marketing Expenses", "target_type": "Item Group"},
				{
					"take_from": "Earlier Segments",
					"source_type": "Item Group",
					"source": "_Test Herbs",
					"method": "Key Figure",
					"key_figure": figure,
					"target_type": "Item",
				},
			],
			[
				(1, "_Test Herbs", {"value": 60}),
				(1, "_Test Juices", {"value": 40}),
				(2, "_Test Mint", {}),
				(2, "_Test Anise", {}),
				(2, "_Test Sage", {}),
			],
		)
		run = self.run_of(cycle, from_date="2026-04-01", to_date="2026-04-30").submit()
		self.assertEqual(
			self.amounts(run, 2), {"_Test Mint": 90000, "_Test Anise": 54000, "_Test Sage": 36000}
		)
		self.assertEqual(run.segments[1].basis_left_out, 777)
		detail = self.after(self.factory, view="Beneficiaries", from_date="2026-04-01", to_date="2026-04-30")
		self.assertNotIn("_Test Herbs", detail)  # passed through: counted once, on its items
		self.assertEqual((detail["_Test Juices"], detail["_Test Mint"]), (120000, 90000))

	def test_only_what_is_open_is_allocated(self):
		"""40,000 already split by ERPNext, 20,000 of a known project and 30,000 open; 0 of it twice."""
		month = {"from_date": "2026-06-01", "to_date": "2026-06-30"}
		project = (
			frappe.get_doc(doctype="Project", project_name="_Test Direct", company=self.factory).insert().name
		)
		frappe.get_doc(
			doctype="Cost Center Allocation",
			company=self.factory,
			main_cost_center="Utilities - TAFA",
			valid_from="2026-06-01",
			allocation_percentages=[{"cost_center": "Packing - TAFA", "percentage": 100}],
		).insert().submit()
		demo.journal(self.factory, "2026-06-02", "Utility Expenses", {"Utilities": 40000})
		demo.journal(self.factory, "2026-06-03", "Utility Expenses", {"Packing": 20000}, project=project)
		demo.journal(self.factory, "2026-06-04", "Utility Expenses", {"Packing": 30000})
		cycle = demo.cycle(
			self.factory,
			"_Test open part",
			[{"source": "Packing"}],
			[(1, "Preparation", {"value": 60}), (1, "Processing", {"value": 40})],
		)
		run = self.run_of(cycle, **month)
		row = run.segments[0]
		self.assertEqual(
			(row.ledger, row.ledger_allocated, row.direct, row.pool), (90000, 40000, 20000, 30000)
		)
		self.assertEqual(self.amounts(run), {"Preparation": 18000, "Processing": 12000})
		run.submit()
		# an invoice that arrives late: only it is left
		demo.journal(self.factory, "2026-06-28", "Utility Expenses", {"Packing": 500})
		late = self.run_of(cycle, **month)
		self.assertEqual((late.segments[0].consumed, late.moved), (30000, 500))

	def test_part_fixed_and_rounding(self):
		demo.journal(self.service, "2026-07-01", "Salary", {"Shared Services": 100.01})
		demo.journal(self.service, "2026-07-02", "Telephone Expenses", {"Shared Services": 33.35})
		demo.journal(self.service, "2026-07-03", "Salary", {"Shared Services": -10})
		month = {"from_date": "2026-07-01", "to_date": "2026-07-31"}
		cycle = demo.cycle(
			self.service,
			"_Test part",
			[{"source": "Shared Services", "method": "Equal Parts", "source_percent": 50}],
			[(1, "Program One", {"fixed_amount": 20}), (1, "Program Two", {}), (1, "Program Three", {})],
		)
		run = self.run_of(cycle, **month).submit()
		# half of 123.36 is 61.68; 20 fixed, 41.68 in two parts
		self.assertEqual(self.amounts(run), {"Program One": 20, "Program Two": 20.84, "Program Three": 20.84})
		data = coverage.read({"company": self.service, **month, "cost_center": ["Shared Services - TASV"]})
		self.assertEqual(flt(sum(line.open for line in data.lines), 2), 61.68)
		self.assertEqual(flt(sum(self.after(self.service, **month).values()), 2), 123.36)

	def test_partial_retry_on_site_leaves_original_balance(self):
		period = {"from_date": "2026-07-01", "to_date": "2026-07-31"}
		demo.journal(self.service, "2026-07-02", "Salary", {"Shared Services": 100000})
		policy = demo.cycle(
			self.service,
			"_Test partial retry",
			[{"source": "Shared Services", "method": "Equal Parts", "source_percent": 50}],
			[(1, "Program One", {}), (1, "Program Two", {})],
		)
		run = self.run_of(policy, **period).submit()
		self.assertEqual(start(policy.name, **period), run.name)
		demo.journal(self.service, "2026-07-05", "Salary", {"Shared Services": 2000})
		late = self.run_of(policy, **period)
		self.assertEqual((late.moved, late.segments[0].retained), (1000, 50000))
		late.submit()
		self.assertEqual(self.after(self.service, **period)["Shared Services"], 51000)
		# a period that overlaps the applied ones takes nothing of their lines again, and says why
		overlap = self.run_of(policy, from_date="2026-06-15", to_date="2026-07-31")
		self.assertEqual((overlap.status, overlap.moved), ("Blocked", 0))
		self.assertIn("already took its share", overlap.problems)
		overlap.delete()
		late.reload().cancel()
		run.reload().cancel()
		self.assertEqual(self.run_of(policy, **period).moved, 51000)

	def test_changed_ledger_stops_approval(self):
		run = self.run_of(self.service_cycle)
		demo.journal(self.service, "2026-03-20", "Salary", {"Shared Services": 10})
		self.assertRaisesRegex(frappe.ValidationError, "changed since this preview", run.submit)
		run.reload()
		run.refresh_preview()
		self.assertEqual(run.moved, 100010)
		run.submit()
		# a voucher behind the applied run is cancelled: nothing more is approved until it is reversed
		entry = frappe.get_all("GL Entry", {"account": "Salary - TASV", "debit": 10}, pluck="voucher_no")[0]
		frappe.get_doc("Journal Entry", entry).cancel()
		demo.journal(self.service, "2026-03-21", "Salary", {"Shared Services": 5})
		late = self.run_of(self.service_cycle)
		self.assertIn(run.name, late.problems)
		self.assertRaises(frappe.ValidationError, late.submit)
		run.reload()
		run.cancel()
		late.reload()
		late.refresh_preview()
		self.assertEqual((late.status, late.moved), ("Preview", 100005))

	def test_not_split_twice_with_the_temporary_allocation(self):
		if "financial_budget" not in frappe.get_installed_apps():
			self.skipTest("Financial Budget is not installed")
		frappe.get_doc(
			doctype="Financial Statement Mapping",
			company=self.service,
			template="Manufacturing v1",
			enable_temporary_allocation=1,
			allocation_from_date="2026-01-01",
			allocation_to_date="2026-03-15",
			allocate_actual=1,
			allocation_rules=[
				{
					"source_cost_center": "Shared Services - TASV",
					"target_cost_center": "Program One - TASV",
					"allocation_percentage": 100,
				}
			],
		).insert()
		# Each ledger line is decided by the rule: until the 15th Financial Budget splits Shared Services in
		# its report, so those lines are left to it; the later ones are allocated (0.5.0 blocked the whole run).
		demo.journal(self.service, "2026-03-20", "Salary", {"Shared Services": 2000})
		split, later = (
			frappe.db.sql(
				f"""select ifnull(sum(debit - credit), 0) from `tabGL Entry` g
				join `tabAccount` a on a.name = g.account and a.report_type = 'Profit and Loss'
				where g.company = %s and g.cost_center = 'Shared Services - TASV' and g.is_cancelled = 0
					and g.posting_date between {days}""",
				self.service,
			)[0][0]
			for days in ("'2026-03-01' and '2026-03-15'", "'2026-03-16' and '2026-03-31'")
		)
		run = self.run_of(self.service_cycle)
		self.assertTrue(split and later, (split, later))
		self.assertEqual((run.status, run.segments[0].temporary), ("Preview", split))
		self.assertEqual(run.segments[0].pool, later)
		self.assertIn("Shared Services - TASV", run.temporary_allocation)

	def test_wrong_policies_are_refused(self):
		def refused(message, segments, targets, **fields):
			with self.assertRaisesRegex(frappe.ValidationError, message):
				demo.cycle(self.factory, "_Test wrong", segments, targets, **fields)

		utilities = {"source": "Utilities"}
		refused("total 90", [utilities], [(1, "Packing", {"value": 90})])
		refused("return an amount", [utilities], [(1, "Utilities", {"value": 100})])
		refused(
			"return an amount",
			[utilities, {"source": "Packing", "take_from": "Ledger and Earlier Segments"}],
			[(1, "Packing", {"value": 100}), (2, "Utilities", {"value": 100})],
		)
		refused(
			"no earlier ones",
			[{**utilities, "take_from": "Earlier Segments"}],
			[(1, "Packing", {"value": 100})],
		)
		refused(
			"no such segment", [utilities], [(1, "Packing", {"value": 100}), (2, "Packing", {"value": 100})]
		)
		refused("listed twice", [utilities], [(1, "Packing", {"value": 50}), (1, "Packing", {"value": 50})])
		refused(
			"measured for",
			[
				{
					**utilities,
					"method": "Key Figure",
					"key_figure": "Demo Teaching Hours",
					"target_type": "Item",
				}
			],
			[],
		)
		with self.assertRaisesRegex(frappe.ValidationError, "does not belong"):
			frappe.get_doc(
				doctype="Allocation Cycle",
				title="_Test other company",
				company=self.factory,
				valid_from="2026-01-01",
				segments=[
					{"sequence": 1, "title": "x", "source_type": "Cost Center", "source": "Utilities - TAFA"}
				],
				targets=[
					{
						"sequence": 1,
						"target_type": "Cost Center",
						"target": "Program One - TASV",
						"value": 100,
					}
				],
			).insert()
		fixed = demo.cycle(
			self.factory,
			"_Test too much",
			[{**utilities, "method": "Fixed Amount Only"}],
			[(1, "Packing", {"fixed_amount": 100001})],
		)
		self.assertIn("more than the source", self.run_of(fixed).problems)

	def test_a_revision_ends_the_one_before(self):
		new = frappe.copy_doc(frappe.get_doc("Allocation Cycle", self.service_cycle), ignore_no_copy=False)
		# in tests Frappe copies the status too
		new.update({"docstatus": 0, "replaces": self.service_cycle, "valid_from": "2026-03-15"})
		new.insert()
		run = self.run_of(self.service_cycle).submit()
		frappe.db.savepoint("refused")
		self.assertRaisesRegex(frappe.ValidationError, run.name, new.submit)
		frappe.db.rollback(save_point="refused")  # as the request would
		run.cancel()
		new = frappe.get_doc("Allocation Cycle", new.name).submit()
		old = frappe.get_doc("Allocation Cycle", self.service_cycle)
		self.assertEqual((new.revision, str(old.valid_to)), (2, "2026-03-14"))
		self.assertRaises(frappe.ValidationError, self.run_of, self.service_cycle)

	def user(self, *roles):
		user = frappe.get_doc(
			doctype="User",
			email=f"{frappe.generate_hash(length=10)}@example.com",
			first_name="T",
			send_welcome_email=0,
		)
		for role in roles:
			user.append("roles", {"role": role})
		self.addCleanup(frappe.set_user, "Administrator")
		return user.insert().name

	def test_one_prepares_and_another_approves(self):
		frappe.db.set_value("Company", self.service, "controlling_separate_approver", 1)
		accountant, manager, auditor = (
			self.user("Accounts User"),
			self.user("Accounts Manager"),
			self.user("Auditor"),
		)
		frappe.set_user(accountant)
		run = self.run_of(self.service_cycle)
		self.assertRaises(frappe.PermissionError, run.submit)
		frappe.set_user(manager)
		own = self.run_of(self.service_cycle)
		self.assertRaisesRegex(frappe.ValidationError, "someone else must approve", own.submit)
		frappe.get_doc("Allocation Run", run.name).submit()
		for user in (accountant, manager, auditor):
			frappe.set_user(user)
			for view in ("Cost Centers", "Cost Centers and Accounts", "Beneficiaries"):
				self.assertTrue(self.after(self.service, view=view), (user, view))
		frappe.set_user(auditor)
		self.assertRaises(frappe.PermissionError, self.run_of, self.service_cycle)

	def test_a_limited_user_neither_allocates_nor_sees_the_shares(self):
		email = self.user("Accounts Manager")
		applied = self.run_of(self.service_cycle).submit()

		def permit(allow, value):
			frappe.get_doc(doctype="User Permission", user=email, allow=allow, for_value=value).insert()

		permit("Company", self.service)
		frappe.set_user(email)
		# a permission for the whole company hides nothing of it
		self.assertEqual(self.after(self.service)["Program Three"], 10000)
		self.assertFalse(coverage.read({"company": self.service, **MARCH}).restricted)
		frappe.set_user("Administrator")
		permit("Cost Center", "Program One - TASV")
		frappe.set_user(email)
		self.assertRaises(frappe.PermissionError, self.run_of, self.service_cycle)
		self.assertFalse(frappe.has_permission("Allocation Run", "read", doc=applied.name))
		self.assertEqual(set(self.after(self.service)), {"Program One"})
		self.assertRaises(frappe.PermissionError, coverage.read, {"company": self.factory, **MARCH})
