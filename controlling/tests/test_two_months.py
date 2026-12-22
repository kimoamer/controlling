"""Two consecutive months on a site, with real documents: work orders, job cards, manufacture entries, salary
and rent entries, sales invoices, allocation runs approved, reversed and made again. Rolled back at the end.

The figures are those of the 0.6.3 review: what December gives an item must not change because November, already
applied, is in the period; and an item's cost must not depend on which independent branch comes first."""

import copy

import frappe
from frappe.desk.query_report import run as run_report
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import management_lines
from controlling.tests import demo, orders, sales

NOV = {"from_date": "2026-11-01", "to_date": "2026-11-30"}
DEC = {"from_date": "2026-12-01", "to_date": "2026-12-21"}
BOTH = {"from_date": NOV["from_date"], "to_date": DEC["to_date"]}
RAW, PRODUCT, OTHER = "_Test 2M Raw", "_Test 2M Product", "_Test 2M Other"
WORK = "_Test 2M Preparation"
HOLDS = ("loaded", "pending_review", "unclassified_held")


class TestTwoMonths(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		activity = copy.deepcopy(demo.ACTIVITIES["factory"])
		activity.update(company="_Test Two Months", abbr="T2M", entries=[])
		cls.company = demo.build(activity).name
		frappe.db.set_value("Company", cls.company, "controlling_separate_approver", 0)
		frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 1)
		for code in (RAW, PRODUCT, OTHER):
			frappe.db.set_value("Item", sales.item(code), "valuation_method", "Moving Average")
		sales.receive(cls.company, "2026-10-01", RAW, 5000, 10)
		orders.workstation(cls.company, WORK, 10, "Preparation")
		for account in ("Salary", "Office Rent"):
			frappe.db.set_value("Account", f"{account} - T2M", "controlling_loading_component", None)

	def setUp(self):
		frappe.db.savepoint("two_months")
		self.addCleanup(frappe.db.rollback, save_point="two_months")

	def produce(self, month, hours):
		"""Ten made, sold in the month; the operation loads hours x 10 of labour."""
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 10)], [(WORK, hours)], quantity=10)
		doc = orders.order(self.company, recipe, 10, f"2026-{month}-01")
		orders.work(doc, WORK, hours, 10, f"2026-{month}-02 08:00:00")
		entry = orders.produce(doc, 10, f"2026-{month}-15")
		self.assertEqual(flt(entry.total_additional_costs), hours * 10)
		sales.invoice(
			self.company,
			f"2026-{month}-20",
			sales.customer("_Test 2M Buyer"),
			[(PRODUCT, 10, 500)],
			"Selling",
			update_stock=1,
			set_warehouse="Finished Goods - T2M",
		)
		return entry

	def cost(self, month, account="Salary", amount=1000):
		return demo.journal(self.company, f"2026-{month}-10", account, {"Preparation": amount})

	def cycle(self, title, percent=100):
		return demo.cycle(
			self.company,
			title,
			[
				{
					"source": "Preparation",
					"method": "Equal Parts",
					"target_type": "Item",
					"source_percent": percent,
				}
			],
			[(1, PRODUCT, {})],
		)

	def preview(self, cycle, period):
		return frappe.get_doc(doctype="Allocation Run", cycle=cycle.name, **period).insert()

	def figures(self, run):
		"""(loaded, pending, held, moved) of the run."""
		return (*(sum(flt(s.get(f)) for s in run.segments) for f in HOLDS), flt(run.moved))

	def books(self):
		return frappe.db.sql(
			"""select (select count(*) from `tabGL Entry` where company = %(c)s),
				(select sum(debit) from `tabGL Entry` where company = %(c)s and is_cancelled = 0),
				(select count(*) from `tabStock Ledger Entry` where company = %(c)s),
				(select sum(stock_value_difference) from `tabStock Ledger Entry` where company = %(c)s
					and is_cancelled = 0)""",
			{"c": self.company},
		)

	def overhead(self, period, item=PRODUCT):
		rows = run_report(
			"Sales Profitability",
			filters={"company": self.company, "basis": "Posting Period", "group_by": "Item", **period},
			ignore_prepared_report=True,
		)["result"]
		return sum(flt(r.get("overhead")) for r in rows if isinstance(r, dict) and r.get("key_1") == item)

	def after_allocation(self, period, view):
		"""{(center, account or beneficiary): (ledger, given, received)} of Cost After Allocation."""
		rows = run_report(
			"Cost After Allocation",
			filters={"company": self.company, "view": view, "statement": "Profit and Loss", **period},
			ignore_prepared_report=True,
		)["result"]
		return {
			(r["cost_center"].removesuffix(" - T2M"), r.get("beneficiary") or r.get("account")): (
				flt(r["ledger"]),
				flt(r["given"]),
				flt(r["received"]),
			)
			for r in rows
			if isinstance(r, dict) and r.get("cost_center")
		}

	def through_the_months(self, cycle, november, december):
		"""November approved, December alone, then both months over the applied November; reversed and again."""
		books = self.books()
		nov = self.preview(cycle, NOV)
		self.assertEqual(self.figures(nov), november)
		nov.submit()
		alone = self.preview(cycle, DEC)
		self.assertEqual(self.figures(alone), december)
		alone.delete()
		both = self.preview(cycle, BOTH)
		self.assertEqual(self.figures(both), december, "December changed by including the applied November")
		both.submit()
		self.assertEqual(self.overhead(BOTH), november[3] + december[3])
		report = self.after_allocation(BOTH, "Beneficiaries")
		self.assertEqual(report["Preparation", PRODUCT][2], november[3] + december[3])
		# nothing is left, whatever the period
		for period in (NOV, DEC, BOTH):
			again = self.preview(cycle, period)
			self.assertEqual((again.status, flt(again.moved)), ("Blocked", 0), period)
			again.delete()
		# November reversed alone: made again it is the same, and December's run is not touched
		nov.reload().cancel()
		again = self.preview(cycle, NOV)
		self.assertEqual((self.figures(again), again.fingerprint), (november, nov.fingerprint))
		again.submit()
		self.assertEqual(self.overhead(BOTH), november[3] + december[3])
		# December's reversed: the same preview, approval and figures again
		both.reload().cancel()
		self.assertEqual(self.overhead(NOV), november[3])
		last = self.preview(cycle, BOTH)
		self.assertEqual(self.figures(last), december)
		last.submit()
		self.assertEqual(self.overhead(BOTH), november[3] + december[3])
		self.assertEqual(self.books(), books)  # nothing posted, no stock moved, through all of it
		return again, last

	def test_another_account_in_december(self):
		self.produce("11", 90)
		self.cost("11")
		self.produce("12", 10)
		self.cost("12", "Office Rent")
		nov, dec = self.through_the_months(
			self.cycle("_Test 2M another account"), (0, 0, 900, 100), (0, 0, 100, 900)
		)
		# the record behind it: the held line, and the manufacture entries its hold answers for
		rows = frappe.get_all(
			management_lines.LINE,
			{"allocation_run": nov.name, "amount": 0},
			["account", "unclassified_held", "gl_entry"],
		)
		self.assertEqual([(r.account, r.unclassified_held) for r in rows], [("Salary - T2M", 900)])
		met = [frappe.parse_json(run.reload().loading_met) for run in (nov, dec)]
		self.assertEqual(
			[[row[1:] for row in rows] for rows in met],
			[[["Preparation - T2M", "Labour", 900]], [["Preparation - T2M", "Labour", 100]]],
		)
		self.assertNotEqual(met[0][0][0], met[1][0][0])

	def test_half_of_the_source(self):
		self.cost("11")
		self.produce("12", 40)
		self.cost("12")
		self.through_the_months(self.cycle("_Test 2M half", 50), (0, 0, 0, 500), (0, 0, 400, 300))

	def test_classified_wages(self):
		"""November's wages are wholly held (400 loaded, 600 pending); December loaded nothing."""
		frappe.db.set_value("Account", "Salary - T2M", "controlling_loading_component", "Labour")
		self.produce("11", 40)
		self.cost("11")
		self.cost("11", "Office Rent", 200)
		self.cost("12", amount=700)
		cycle = self.cycle("_Test 2M wages")
		self.through_the_months(cycle, (400, 600, 0, 200), (0, 0, 0, 700))
		# late wages of November are more of what its operations did not load: they wait
		self.cost("11", amount=50)
		late = self.preview(cycle, BOTH)
		self.assertEqual((self.figures(late), late.status), ((0, 50, 0, 0), "Blocked"))

	def test_held_entry_cancelled_after_approval(self):
		"""A held line is evidence like a moved one: once it is cancelled the run must be reversed first."""
		frappe.db.set_value("Account", "Salary - T2M", "controlling_loading_component", "Labour")
		self.produce("11", 40)
		wages = self.cost("11")
		self.cost("11", "Office Rent", 200)
		cycle = self.cycle("_Test 2M cancelled")
		nov = self.preview(cycle, NOV).submit()
		wages.cancel()
		self.cost("11", amount=1000)
		again = self.preview(cycle, NOV)
		self.assertIn(nov.name, again.problems)
		self.assertRaises(frappe.ValidationError, again.submit)
		nov.reload().cancel()
		again.reload().save()
		self.assertEqual((self.figures(again), again.problems or ""), ((400, 600, 0, 200), ""))
		again.submit()

	def test_branches_in_both_orders(self):
		self.produce("11", 40)
		self.cost("11")
		found = {}
		for percent, expected in ((100, (300, 300)), (50, (300, 150))):
			for order in (("Processing", "Packing"), ("Packing", "Processing")):
				items = {"Processing": PRODUCT, "Packing": OTHER}
				cycle = demo.cycle(
					self.company,
					f"_Test 2M {percent} {order[0]}",
					[
						{"source": "Preparation", "method": "Equal Parts"},
						*(
							{
								"source": center,
								"take_from": "Earlier Segments",
								"method": "Equal Parts",
								"target_type": "Item",
								"source_percent": percent if center == "Packing" else 100,
							}
							for center in order
						),
					],
					[(1, c, {}) for c in items] + [(i, items[c], {}) for i, c in enumerate(order, 2)],
				)
				run = self.preview(cycle, NOV).submit()
				found[percent, order] = tuple(self.overhead(NOV, item) for item in (PRODUCT, OTHER))
				left = {"Preparation": 0, "Processing": 200, "Packing": 500 - expected[1]}
				balance = dict.fromkeys(left, 0.0)
				balance["Preparation"] = 1000.0
				for row in frappe.get_all(
					management_lines.LINE, {"allocation_run": run.name}, ["holder", "holder_type", "amount"]
				):
					if row.holder_type == "Cost Center":
						balance[row.holder.removesuffix(" - T2M")] += row.amount
				self.assertEqual(balance, left)
				# the same in Cost After Allocation, by center and account and by item
				report = self.after_allocation(NOV, "Cost Centers and Accounts")
				salary = "Salary - T2M"
				self.assertEqual(report["Preparation", salary], (1000, -1000, 0))
				self.assertEqual(report["Processing", salary], (0, 0, 500))
				self.assertEqual(report["Packing", salary], (0, 0, 500))
				report = self.after_allocation(NOV, "Beneficiaries")
				self.assertEqual(report["Processing", PRODUCT][2], expected[0])
				self.assertEqual(report["Packing", OTHER][2], expected[1])
				run.cancel()
		self.assertEqual(
			found,
			{
				(percent, order): expected
				for percent, expected in ((100, (300, 300)), (50, (300, 150)))
				for order in (("Processing", "Packing"), ("Packing", "Processing"))
			},
		)
