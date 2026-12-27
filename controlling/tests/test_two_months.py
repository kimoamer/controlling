"""Two consecutive months on a site, with real documents: work orders, job cards, manufacture entries, salary
and rent entries, sales invoices, allocation runs approved, reversed and made again. Rolled back at the end.

The figures are those of the 0.6.3 and 0.7.0 reviews: what December gives an item must not change because November, already
applied, is in the period; and an item's cost must not depend on which independent branch comes first."""

import copy

import frappe
from frappe.desk.query_report import run as run_report
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import management_lines
from controlling.tests import demo, orders, sales
from controlling.tests.test_epm_review import unproven

NOV = {"from_date": "2026-11-01", "to_date": "2026-11-30"}
DEC = {"from_date": "2026-12-01", "to_date": "2026-12-21"}
BOTH = {"from_date": NOV["from_date"], "to_date": DEC["to_date"]}
RAW, PRODUCT, OTHER = "_Test 2M Raw", "_Test 2M Product", "_Test 2M Other"
WORK = "_Test 2M Preparation"
HOLDS = ("loaded", "pending_review", "unclassified_held")


class TestTwoMonths(FrappeTestCase):
	"""Of months that are not proven whole, where what is left of a loaded cost is held for review and recorded. The same in
	a proven month: test_loading_compatibility.TestTheRest and test_epm_holds.TestProvenMonths."""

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
		unproven(self)

	def produce(self, month, hours, rate=10, sold=True, day=2):
		"""Ten made, sold in the month; the operation loads hours x rate."""
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 10)], [(WORK, hours)], quantity=10)
		doc = orders.order(self.company, recipe, 10, f"2026-{month}-01")
		orders.work(doc, WORK, hours, 10, f"2026-{month}-{day:02} 08:00:00")
		entry = orders.produce(doc, 10, f"2026-{month}-15")
		self.assertEqual(flt(entry.total_additional_costs, 9), flt(hours * rate, 9))
		orders.prove(entry)
		if not sold:
			return entry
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

	def cost(self, month, account="Salary", amount=1000, center="Preparation"):
		return demo.journal(self.company, f"2026-{month}-10", account, {center: amount})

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

	def with_rent(self, title, percent=100):
		"""Preparation to the product, then Packing, whose rent alone keeps November's run worth approving."""
		self.cost("11", "Office Rent", 300, "Packing")
		step = {"method": "Equal Parts", "target_type": "Item"}
		return demo.cycle(
			self.company,
			title,
			[{**step, "source": "Preparation", "source_percent": percent}, {**step, "source": "Packing"}],
			[(1, PRODUCT, {}), (2, PRODUCT, {})],
		)

	def rates(self, **values):
		doc = frappe.get_doc("Workstation", WORK)
		doc.update({f"hour_rate_{name}": rate for name, rate in values.items()})
		doc.save()

	def wages_of(self, component="Labour"):
		frappe.db.set_value("Account", "Salary - T2M", "controlling_loading_component", component)

	def preview(self, cycle, period):
		return frappe.get_doc(doctype="Allocation Run", cycle=cycle.name, **period).insert()

	def figures(self, run):
		"""(loaded, pending, held, moved) of the run."""
		return (*(sum(flt(s.get(f)) for s in run.segments) for f in HOLDS), flt(run.moved))

	def books(self):
		return demo.books(self.company)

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

	def through_the_months(self, cycle, november, december, between=None):
		"""November approved, December alone, then both months over the applied November; reversed and again.
		between: what happens after November's approval."""
		books = self.books()
		nov = self.preview(cycle, NOV)
		self.assertEqual(self.figures(nov), november)
		self.assertEqual(self.overhead(NOV), 0)
		nov.submit()
		self.assertEqual(self.overhead(NOV), november[3])
		self.assertEqual(self.books(), books)
		if between:
			between()
			books = self.books()
		alone = self.preview(cycle, DEC)
		self.assertEqual(self.figures(alone), december)
		alone.delete()
		both = self.preview(cycle, BOTH)
		self.assertEqual(self.figures(both), december, "December changed by including the applied November")
		both.submit()
		self.assertEqual(self.overhead(BOTH), november[3] + december[3])
		report = self.after_allocation(BOTH, "Beneficiaries")
		received = sum(row[2] for (_center, beneficiary), row in report.items() if beneficiary == PRODUCT)
		self.assertEqual(received, november[3] + december[3])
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
		orders.needs_marks(self, "no evidence names an account without a component")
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
		met = [frappe.parse_json(run.reload().loading_met)["met"] for run in (nov, dec)]
		self.assertEqual(
			[[row[1:] for row in rows] for rows in met],
			[[["Preparation - T2M", "Labour", 900]], [["Preparation - T2M", "Labour", 100]]],
		)
		self.assertNotEqual(met[0][0][0], met[1][0][0])

	def test_half_of_the_source(self):
		orders.needs_marks(self, "no evidence names an account without a component")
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

	def test_credit_against_held_wages(self):
		"""1,000 of wages and a credit of 200, 400 loaded: the credit is decided with the wages, once."""
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		self.cost("11", amount=-200)
		self.cost("12", amount=700)
		cycle = self.with_rent("_Test 2M net wages")
		nov, _both = self.through_the_months(cycle, (400, 400, 0, 300), (0, 0, 0, 700))
		# the record of the credit is of no amount, and in no report
		rows = frappe.get_all(
			management_lines.LINE,
			{"allocation_run": nov.name, "account": "Salary - T2M"},
			["source_amount", "amount", "pending_review", "loaded"],
			order_by="source_amount",
		)
		self.assertEqual([tuple(r.values()) for r in rows], [(-200, 0, 0, 0), (1000, 0, 400, 400)])
		report = self.after_allocation(NOV, "Cost Centers and Accounts")
		self.assertEqual(report["Preparation", "Salary - T2M"], (800, 0, 0))
		report = self.after_allocation(BOTH, "Cost Centers and Accounts")
		self.assertEqual(
			report["Preparation", "Salary - T2M"], (1500, 0, 0)
		)  # detailed to an item, still its cost
		report = self.after_allocation(BOTH, "Beneficiaries")
		self.assertEqual((report["Preparation", PRODUCT][2], report["Packing", PRODUCT][2]), (700, 300))

	def test_credit_against_held_wages_in_half(self):
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		self.cost("11", amount=-200)
		self.cost("12", amount=700)
		cycle = self.with_rent("_Test 2M net half", 50)
		nov = self.preview(cycle, NOV).submit()
		self.assertEqual((nov.moved, self.overhead(NOV)), (300, 300))
		both = self.preview(cycle, BOTH)
		self.assertEqual((both.moved, both.problems or ""), (350, ""))

	def test_credit_cancelled_or_posted_late(self):
		"""Its cancellation asks for the run to be reversed; posted again after the approval it waits."""
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		credit = self.cost("11", amount=-200)
		cycle = self.with_rent("_Test 2M credit again")
		nov = self.preview(cycle, NOV).submit()
		credit.cancel()
		again = self.preview(cycle, NOV)
		self.assertIn(nov.name, again.problems)
		self.assertRaises(frappe.ValidationError, again.submit)
		nov.reload().cancel()
		again.reload().save()
		self.assertEqual((self.figures(again), again.problems or ""), ((400, 600, 0, 300), ""))
		again.submit()
		self.cost("11", amount=-200)
		late = self.preview(cycle, NOV)
		self.assertEqual((flt(late.moved), late.status), (0, "Blocked"))
		self.assertIn("-200", late.review_notes)
		self.assertEqual(self.overhead(NOV), 300)
		again.reload().cancel()
		late.reload().save()
		self.assertEqual(self.figures(late), (400, 400, 0, 300))

	def test_workstation_rate_changed(self):
		"""November's 400 were read as labour when approved; the new rate is December's only."""
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		self.cost("12")
		self.cost("12", "Office Rent", 100, "Packing")
		cycle = self.with_rent("_Test 2M new rate")

		def raise_the_rate():
			self.rates(labour=20)
			self.produce("12", 20, rate=20)

		self.through_the_months(cycle, (400, 600, 0, 300), (400, 600, 0, 100), raise_the_rate)

	def test_workstation_parts_changed(self):
		"""The same 10 an hour, now 4 of labour and 6 of electricity: 160 of December's 400 are labour."""
		self.wages_of()
		frappe.db.set_value("Account", "Office Rent - T2M", "controlling_loading_component", "Electricity")
		self.produce("11", 40)
		self.cost("11")
		self.cost("12")
		self.cost("12", "Office Rent", 500)
		self.cost("12", "Office Rent", 100, "Packing")
		cycle = self.with_rent("_Test 2M new parts")

		def split_the_rate():
			self.rates(labour=4, electricity=6)
			self.produce("12", 40)

		self.through_the_months(cycle, (400, 600, 0, 300), (400, 1100, 0, 100), split_the_rate)

	def test_workstation_moved_to_another_center(self):
		"""December's operations load Processing: its wages are not Preparation's."""
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		self.cost("12")
		cycle = self.with_rent("_Test 2M moved")

		nov = self.preview(cycle, NOV).submit()
		self.assertEqual(self.figures(nov), (400, 600, 0, 300))
		center = frappe.db.get_value("Workstation", WORK, "controlling_cost_center")
		frappe.db.set_value("Workstation", WORK, "controlling_cost_center", "Processing - T2M")
		self.produce("12", 40)
		for period in (DEC, BOTH):
			run = self.preview(cycle, period)
			self.assertEqual((self.figures(run), run.problems or ""), ((0, 0, 0, 1000), ""))
		run.submit()
		self.assertEqual(self.overhead(BOTH), 1300)
		# reversed: made again it reads the center of the day, which is November's once it is put back
		run.reload().cancel()
		nov.reload().cancel()
		frappe.db.set_value("Workstation", WORK, "controlling_cost_center", center)
		again = self.preview(cycle, NOV)
		self.assertEqual((self.figures(again), again.fingerprint), ((400, 600, 0, 300), nov.fingerprint))

	def test_manufacture_entry_cancelled_after_approval(self):
		orders.needs_marks(self, "an entry with approved evidence cannot be cancelled")
		self.wages_of()
		entry = self.produce("11", 40, sold=False)
		self.cost("11")
		cycle = self.with_rent("_Test 2M entry cancelled")
		nov = self.preview(cycle, NOV).submit()
		entry.reload().cancel()
		again = self.preview(cycle, BOTH)
		self.assertIn(entry.name, again.problems)
		self.assertIn(nov.name, again.problems)
		self.assertRaises(frappe.ValidationError, again.submit)
		nov.reload().cancel()
		again.reload().save()
		self.assertEqual((self.figures(again), again.problems or ""), ((0, 0, 0, 1300), ""))
		again.submit()

	def test_three_entries_of_one_coin(self):
		"""4 of labour and 6 of electricity an hour: one coin of labour, two of electricity, and nothing of them
		left for a late cost."""
		orders.needs_marks(self, "evidence cannot prove parts of a coin")
		self.rates(labour=4, electricity=6)
		self.wages_of()
		frappe.db.set_value("Account", "Office Rent - T2M", "controlling_loading_component", "Electricity")
		entries = [self.produce("11", 0.001, sold=False, day=day) for day in (2, 3, 4)]
		self.cost("11")
		self.cost("11", "Office Rent")
		cycle = self.with_rent("_Test 2M coins")
		nov = self.preview(cycle, NOV).submit()
		record = frappe.parse_json(nov.reload().loading_met)
		self.assertEqual(sorted(record["met"]), sorted(record["loading"]))
		self.assertEqual({row[0] for row in record["met"]}, {entry.name for entry in entries})
		self.assertEqual(
			sorted(row[2:] for row in record["met"]), [["Electricity", 0.01]] * 2 + [["Labour", 0.01]]
		)
		self.cost("11", "Telephone Expenses", 1)
		late = self.preview(cycle, NOV)
		self.assertEqual(self.figures(late), (0, 0, 0, 1))
		late.submit()
		self.assertEqual(self.overhead(NOV), 301)

	def approved_months(self, cycle):
		"""November (its wages wholly held, its rent 300 given) and December (700 of wages), each approved alone."""
		self.cost("12", amount=700)
		runs = []
		for period, moved in ((NOV, 300), (DEC, 700)):
			run = self.preview(cycle, period).submit()
			self.assertEqual(flt(run.moved), moved)
			runs.append(run)
		return runs

	def test_late_credit_after_two_approved_months(self):
		"""No item got November's wages: their credit waits, and takes nothing off December's 700."""
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		cycle = self.with_rent("_Test 2M credit of a held month")
		nov, dec = self.approved_months(cycle)
		self.cost("11", amount=-200)
		books = self.books()
		for period in (NOV, BOTH):
			late = self.preview(cycle, period)
			self.assertEqual((flt(late.moved), late.status), (0, "Blocked"), period)
			self.assertIn("-200", late.review_notes)
		wages, rent = ("Preparation", "Salary - T2M"), ("Packing", "Office Rent - T2M")
		for period, given, ledger in ((NOV, 300, 800), (DEC, 700, 700), (BOTH, 1000, 1500)):
			self.assertEqual(self.overhead(period), given)
			self.assertEqual(
				self.after_allocation(period, "Cost Centers and Accounts")[wages], (ledger, 0, 0)
			)
		self.assertEqual(self.after_allocation(BOTH, "Cost Centers and Accounts")[rent], (300, 0, 0))
		report = self.after_allocation(BOTH, "Beneficiaries")
		self.assertEqual((report["Preparation", PRODUCT][2], report["Packing", PRODUCT][2]), (700, 300))
		# December reversed: November's credit is no part of it when both are made again
		dec.reload().cancel()
		both = self.preview(cycle, BOTH)
		self.assertEqual((self.figures(both), both.problems or ""), ((0, 0, 0, 700), ""))
		both.submit()
		self.assertEqual(self.overhead(BOTH), 1000)
		# November reversed: the credit is decided with its wages, and still gives nothing to the item
		nov.reload().cancel()
		again = self.preview(cycle, NOV)
		self.assertEqual((self.figures(again), again.problems or ""), ((400, 400, 0, 300), ""))
		again.submit()
		self.assertEqual((self.overhead(BOTH), self.overhead(NOV)), (1000, 300))
		self.assertEqual(self.books(), books)

	def test_late_credit_of_december(self):
		"""The control: December's wages did reach the item, and so does their credit."""
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		cycle = self.with_rent("_Test 2M credit of a given month")
		self.approved_months(cycle)
		self.cost("12", amount=-200)
		late = self.preview(cycle, BOTH)
		self.assertEqual((flt(late.segments[0].allocated), late.problems or ""), (-200, ""))
		late.submit()
		self.assertEqual((self.overhead(BOTH), self.overhead(NOV)), (800, 300))

	def test_credit_of_a_project_uses_no_room(self):
		"""600 of 1,000 went to the item. The credit of a project goes to it directly, in the step that leaves
		projects out: the other credit is still 200 off the item, whichever is read first."""
		orders.needs_marks(self, "no evidence names an account without a component")
		self.wages_of(None)
		self.produce("11", 40)
		self.cost("11")
		project = (
			frappe.get_doc(doctype="Project", project_name="_Test 2M", company=self.company).insert().name
		)
		cycle = demo.cycle(
			self.company,
			"_Test 2M projects",
			[
				{
					"source": "Preparation",
					"method": "Equal Parts",
					"target_type": "Item",
					"leave_out_projects": 1,
				}
			],
			[(1, PRODUCT, {})],
		)
		first = self.preview(cycle, NOV)
		self.assertEqual(self.figures(first), (0, 0, 400, 600))
		first.submit()
		frappe.db.savepoint("credits")
		for order in ((-600, -200), (-200, -600)):
			with self.subTest(order=order):
				frappe.db.rollback(save_point="credits")
				for amount in order:
					demo.journal(
						self.company,
						"2026-11-10",
						"Salary",
						{"Preparation": amount},
						**({"project": project} if amount == -600 else {}),
					)
				run = self.preview(cycle, NOV)
				self.assertEqual(
					(flt(run.segments[0].direct), flt(run.segments[0].allocated), run.problems or ""),
					(-600, -200, ""),
				)
				run.submit()
				self.assertEqual(self.overhead(NOV), 400)
				self.assertEqual(self.preview(cycle, NOV).status, "Blocked")
				run.reload().cancel()
				self.assertEqual(self.overhead(NOV), 600)

	def test_entry_cancelled_and_one_month_read_again(self):
		"""Both months under one run. November's entry is cancelled: November alone is stopped too, and
		December, whose entry is sound, is not."""
		orders.needs_marks(self, "no evidence names an account without a component")
		self.wages_of(None)
		entry = self.produce("11", 40, sold=False)
		sound = self.produce("12", 10, sold=False, day=3)
		self.cost("11")
		self.cost("12")
		cycle = self.with_rent("_Test 2M part of the period")
		both = self.preview(cycle, BOTH).submit()
		self.assertEqual(self.figures(both), (0, 0, 500, 1800))
		self.cost("11", "Telephone Expenses", 80)
		self.cost("12", "Telephone Expenses", 90)
		for period, given in ((NOV, 80), (DEC, 90)):  # neither names the other month's entry
			run = self.preview(cycle, period)
			self.assertEqual((flt(run.moved), run.problems or ""), (given, ""))
		entry.reload().cancel()
		record = both.reload().loading_met
		for kept in (record, frappe.as_json({**frappe.parse_json(record), "dates": {}})):  # and before 0.7.2
			both.db_set("loading_met", kept)
			for period in (NOV, BOTH):
				run = self.preview(cycle, period)
				self.assertIn(entry.name, run.problems)
				self.assertIn(both.name, run.problems)
				self.assertNotIn(sound.name, run.problems)
				self.assertRaises(frappe.ValidationError, run.submit)
			run = self.preview(cycle, DEC)
			self.assertEqual((flt(run.moved), run.problems or ""), (90, ""))
		dates = frappe.parse_json(record)["dates"]
		self.assertEqual(dates, {entry.name: "2026-11-15", sound.name: "2026-12-15"})
		both.reload().cancel()
		again = self.preview(cycle, BOTH)
		self.assertEqual((self.figures(again), again.problems or ""), ((0, 0, 100, 2370), ""))
		again.submit()

	def test_coins_recorded_by_0_7_0(self):
		"""Its record of three entries of one coin: one entry with two, one with none. December's power is not
		held for them; a record that proves less names the run and the entry."""
		orders.needs_marks(self, "evidence cannot prove parts of a coin")
		self.rates(labour=4, electricity=6)
		self.wages_of()
		frappe.db.set_value("Account", "Office Rent - T2M", "controlling_loading_component", "Electricity")
		entries = [self.produce("11", 0.001, sold=False, day=day).name for day in (2, 3, 4)]
		self.cost("11")
		self.cost("11", "Office Rent")
		cycle = self.with_rent("_Test 2M old coins")
		nov = self.preview(cycle, NOV).submit()
		center = "Preparation - T2M"
		old = [[entries[2], center, "Electricity", 0.01], [entries[1], center, "Labour", 0.02]]
		nov.db_set("loading_met", frappe.as_json(old))
		self.cost("12", "Office Rent", 700)
		for period in (DEC, BOTH):
			run = self.preview(cycle, period)
			self.assertEqual((self.figures(run), run.problems or ""), ((0, 0, 0, 700), ""))
		run.submit()
		self.assertEqual(self.overhead(BOTH), 1000)
		run.reload().cancel()
		frappe.get_doc("Stock Entry", entries[1]).cancel()
		run = self.preview(cycle, BOTH)
		self.assertIn(nov.name, run.problems)
		self.assertIn(entries[1], run.problems)
		self.assertRaises(frappe.ValidationError, run.submit)
		self.assertEqual(frappe.parse_json(nov.reload().loading_met), old)  # never written again

	# Loading meets cost of its own month only (0.8.0). The first digits are the case of the review of 0.7.2.

	def month_by_month(self, cycle, november, december):
		"""Each month alone, then both under one run: the sum of the two, in the preview and in the reports."""
		books = self.books()
		for period, expected in ((NOV, november), (DEC, december)):
			run = self.preview(cycle, period)
			self.assertEqual(self.figures(run), expected, period)
			self.assertEqual(run.status == "Blocked", not expected[3], run.problems)
			run.delete()
		both = self.preview(cycle, BOTH)
		self.assertEqual(self.figures(both), tuple(map(sum, zip(november, december, strict=True))))
		both.submit()
		self.assertEqual(self.overhead(BOTH), november[3] + december[3])
		report = self.after_allocation(BOTH, "Beneficiaries")
		received = sum(row[2] for (_center, beneficiary), row in report.items() if beneficiary == PRODUCT)
		self.assertEqual(received, november[3] + december[3])
		ledger = [
			sum(row[0] for row in self.after_allocation(p, "Cost Centers").values()) for p in (NOV, DEC, BOTH)
		]
		self.assertEqual(flt(ledger[0] + ledger[1], 2), flt(ledger[2], 2))
		for period in (NOV, DEC, BOTH):
			again = self.preview(cycle, period)
			self.assertEqual((again.status, flt(again.moved)), ("Blocked", 0), period)
			again.delete()
		both.reload().cancel()
		self.assertEqual(self.overhead(BOTH), 0)
		again = self.preview(cycle, BOTH)
		self.assertEqual((self.figures(again), again.fingerprint), (self.figures(both), both.fingerprint))
		again.submit()
		self.assertEqual(self.books(), books)
		return again

	def test_month_01_november_coins_and_december_cost(self):
		self.wages_of()
		entry = self.produce("11", 0.002)
		self.cost("12", amount=700)
		run = self.month_by_month(self.with_rent("_Test 2M month 01"), (0, 0, 0, 300), (0, 0, 0, 700))
		for part in (entry.name, "2026-11", "0.02"):  # what met nothing is named
			self.assertIn(part, run.review_notes)

	def test_month_02_december_coins_and_november_cost(self):
		self.wages_of()
		entry = self.produce("12", 0.002)
		self.cost("11", amount=700)
		run = self.month_by_month(self.with_rent("_Test 2M month 02"), (0, 0, 0, 1000), (0, 0, 0, 0))
		self.assertIn(entry.name, run.review_notes)

	def test_month_06_both_in_a_first_approval(self):
		self.wages_of()
		self.produce("11", 40)
		self.cost("11", amount=500)
		self.cost("12", amount=700)
		self.month_by_month(self.with_rent("_Test 2M month 06"), (400, 100, 0, 300), (0, 0, 0, 700))

	def test_month_07_after_a_run_of_both_months(self):
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		cycle = self.with_rent("_Test 2M month 07")
		first = self.preview(cycle, BOTH).submit()
		self.assertEqual(self.figures(first), (400, 600, 0, 300))
		self.cost("12", amount=700)
		for period in (DEC, BOTH):
			run = self.preview(cycle, period)
			self.assertEqual((self.figures(run), run.problems or ""), ((0, 0, 0, 700), ""), period)
		run.submit()
		self.assertEqual((self.overhead(BOTH), self.overhead(NOV)), (1000, 0))

	def test_month_09_unclassified_account(self):
		orders.needs_marks(self, "no evidence names an account without a component")
		self.wages_of(None)
		self.produce("11", 40)
		self.cost("12", amount=700)
		self.month_by_month(self.with_rent("_Test 2M month 09"), (0, 0, 0, 300), (0, 0, 0, 700))

	def test_month_11_open_loading_of_an_approved_month(self):
		self.wages_of()
		self.produce("11", 0.002)
		cycle = self.with_rent("_Test 2M month 11")
		nov = self.preview(cycle, NOV).submit()
		self.assertEqual(self.figures(nov), (0, 0, 0, 300))
		self.cost("12", amount=700)
		for period in (DEC, BOTH):
			run = self.preview(cycle, period)
			self.assertEqual((self.figures(run), run.problems or ""), ((0, 0, 0, 700), ""), period)
		run.submit()
		self.assertEqual(self.overhead(BOTH), 1000)

	def test_late_credit_through_another_center(self):
		"""Both months under one run; the wages reach the item through Processing, all of them or half.
		November's were held there, so their credit waits; December's credit reaches the item."""
		self.wages_of()
		self.produce("11", 40)
		self.cost("11")
		self.cost("11", "Office Rent", 300, "Packing")
		self.cost("12", amount=700)
		for percent, given in ((100, 700), (50, 350)):
			with self.subTest(percent=percent):
				step = {"method": "Equal Parts", "target_type": "Item"}
				cycle = demo.cycle(
					self.company,
					f"_Test 2M through {percent}",
					[
						{"source": "Preparation", "method": "Equal Parts"},
						{
							**step,
							"source": "Processing",
							"take_from": "Earlier Segments",
							"source_percent": percent,
						},
						{**step, "source": "Packing"},
					],
					[(1, "Processing", {}), (2, PRODUCT, {}), (3, PRODUCT, {})],
				)
				first = self.preview(cycle, BOTH).submit()
				self.assertEqual(self.overhead(BOTH), given + 300)
				frappe.db.savepoint("late_credit")
				for month, change in (("11", 0), ("12", -200 * percent / 100)):
					self.cost(month, amount=-200)
					late = self.preview(cycle, BOTH)
					self.assertEqual(
						sum(flt(s.amount) for s in late.shares if s.target == PRODUCT), change, month
					)
					if late.status != "Blocked":
						late.submit()
					self.assertEqual(self.overhead(BOTH), given + 300 + change, month)
					frappe.db.rollback(save_point="late_credit")
				first.reload().cancel()

	def test_reversed_run_after_the_workstation_moved(self):
		"""Made again it is read as recorded, and says what today's workstation would give; the other only by
		choice, kept on the run."""
		orders.needs_marks(self, "evidence does not follow the workstation")
		self.wages_of()
		entry = self.produce("11", 40)
		self.cost("11")
		cycle = self.with_rent("_Test 2M reading")
		first = self.preview(cycle, NOV).submit()
		first.reload().cancel()
		same = self.preview(cycle, NOV)
		self.assertEqual((same.fingerprint, same.review_notes), (first.fingerprint, first.review_notes))
		same.delete()
		frappe.db.set_value("Workstation", WORK, "controlling_cost_center", "Processing - T2M")
		self.rates(labour=4, electricity=8)
		again = self.preview(cycle, NOV)
		self.assertEqual(self.figures(again), (400, 600, 0, 300))
		for part in (
			entry.name,
			"Preparation - T2M",
			"Processing - T2M",
			WORK,
			"12.0",
			f"{PRODUCT} from 300.0 to 1300.0",
		):
			self.assertIn(part, again.review_notes)
		again.read_loading_again = 1
		again.save()
		self.assertEqual(self.figures(again), (0, 0, 0, 1300))
		self.assertIn(f"{PRODUCT} from 1300.0 to 300.0", again.review_notes)
		again.submit()
		self.assertEqual((again.reload().read_loading_again, self.overhead(NOV)), (1, 1300))

	def test_invoice_dated_in_an_earlier_month(self):
		"""Posted in December, dated by the supplier in November: December's cost, named, and November's loading
		is not used for it."""
		self.wages_of()
		self.produce("11", 40)
		bill = sales.bill(
			self.company, "2026-12-05", "_Test 2M Agency", "_Test 2M Labour", 700, "Salary", "Preparation"
		)
		bill.db_set("bill_date", "2026-11-28")
		run = self.month_by_month(self.with_rent("_Test 2M invoice"), (0, 0, 0, 300), (0, 0, 0, 700))
		self.assertIn(f"{bill.name} (2026-11-28)", run.review_notes)

	def test_list_of_runs_over_several_months(self):
		"""Reads only: a run approved month by month is not in it; one that held December for November's loading
		is, with the amount; and one with no record is."""
		self.wages_of()
		self.produce("11", 40)
		self.cost("11", amount=100)
		self.cost("12", amount=700)
		run = self.preview(self.with_rent("_Test 2M list"), BOTH).submit()
		name = "Allocation Runs Over Several Months"

		def listed():
			rows = run_report(name, filters={"company": self.company}, ignore_prepared_report=True)["result"]
			return [(r["run"], r["across"], r["pending"]) for r in rows]

		self.assertEqual(listed(), [])
		# as 0.7.2 recorded it: 400 met by November's 100 and 300 of December's 700, whose rest waited
		record = frappe.parse_json(run.reload().loading_met)
		record.pop("received")
		record["met"][0][3] = 400
		run.db_set("loading_met", frappe.as_json(record))
		december = frappe.get_all(
			management_lines.LINE, {"allocation_run": run.name, "source_amount": 700}, pluck="name"
		)
		frappe.db.set_value(
			management_lines.LINE,
			{"name": ("in", december)},
			{"amount": 0, "loaded": 300, "pending_review": 400},
		)
		self.assertEqual(listed(), [(run.name, 300, 400)])
		run.db_set("loading_met", None)
		self.assertEqual(listed(), [(run.name, None, None)])  # not known, which is not zero
