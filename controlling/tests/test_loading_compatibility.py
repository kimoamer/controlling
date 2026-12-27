"""Cost put on goods by hand where ERPNext marks nothing on the row, as in v15.62.0: from the stock entry to the
reports. One factory: 1,000 of electricity, and 100 units made of 400 of materials and 600 of that electricity.

The figures are typed from the acceptance sheet, not computed. Every document is a real one of ERPNext."""

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, flt

from controlling import allocation, cogs, coverage, loading, production
from controlling.api import epm_v1
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.controlling.doctype.loading_evidence.loading_evidence import unproven_rows
from controlling.tests import demo, sales
from controlling.tests.test_coverage import run as run_report

COMPANY, ABBR = "_Test Hand Loading", "THLD"
JAN, FEB = ("2027-01-01", "2027-01-31"), ("2027-02-01", "2027-02-28")
MAKING, SELLING = "Production", "Selling"
POWER, WAGES, INSURANCE, LOADED = (
	"Factory Power",
	"Factory Wages",
	"Factory Insurance",
	"Costs Loaded on Stock",
)
MAINTENANCE, GAS = "Factory Maintenance", "Factory Gas"  # both loaded as Other Conversion
GROUP = "Factory Costs"
ITEMS = ("_THL Tea", "_THL Anise")


def build(company, abbr):
	demo.build({"company": company, "abbr": abbr, "centers": [MAKING, SELLING], "entries": []})
	frappe.db.set_value("Company", company, "controlling_separate_approver", 0)
	expenses = f"Indirect Expenses - {abbr}"
	for title, parent, group in (
		(GROUP, expenses, 1),
		(POWER, f"{GROUP} - {abbr}", 0),
		(WAGES, f"{GROUP} - {abbr}", 0),
		(INSURANCE, f"{GROUP} - {abbr}", 0),
		(MAINTENANCE, f"{GROUP} - {abbr}", 0),
		(GAS, f"{GROUP} - {abbr}", 0),
		(LOADED, expenses, 0),
	):
		sales.master(
			"Account",
			f"{title} - {abbr}",
			account_name=title,
			company=company,
			parent_account=parent,
			is_group=group,
		)
	for title, component in (
		(POWER, "Electricity"),
		(WAGES, "Labour"),
		(MAINTENANCE, "Other Conversion"),
		(GAS, "Other Conversion"),
	):
		frappe.db.set_value("Account", f"{title} - {abbr}", "controlling_loading_component", component)
	for item in (*ITEMS, "_THL Leaves"):
		sales.item(item)
		frappe.db.set_value("Item", item, "valuation_method", "Moving Average")
	sales.customer("_THL Buyer")


class HandLoading(FrappeTestCase):
	company, abbr = COMPANY, ABBR

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		build(COMPANY, ABBR)

	def setUp(self):
		frappe.db.savepoint("hand_loading")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="hand_loading")

	@contextmanager
	def apart(self, **case):
		"""One case of a test, of which the next finds nothing."""
		with self.subTest(**case):
			frappe.db.savepoint("one_case")
			try:
				yield
			finally:
				frappe.db.rollback(save_point="one_case")

	# documents of ERPNext

	def name(self, title):
		return f"{title} - {self.abbr}"

	def make(self, *costs, item=ITEMS[0], date="2027-01-10", center=MAKING, materials=400):
		"""100 units, with one Additional Cost for each amount."""
		sales.receive(self.company, add_days(date, -1), "_THL Leaves", 100, materials / 100)
		return sales.document(
			"Stock Entry",
			self.company,
			date,
			stock_entry_type="Manufacture",
			posting_time="18:00:00",
			items=[
				{"item_code": "_THL Leaves", "qty": 100, "s_warehouse": self.name("Stores")},
				{
					"item_code": item,
					"qty": 100,
					"t_warehouse": self.name("Finished Goods"),
					"is_finished_item": 1,
					"cost_center": self.name(center),
				},
			],
			additional_costs=[
				{"expense_account": self.name(LOADED), "description": "By hand", "amount": amount}
				for amount in costs
			],
		)

	def spend(self, amount=1000, account=POWER, center=MAKING, date="2027-01-05"):
		return demo.journal(self.company, date, account, {center: amount})

	def sell(self, qty=50, item=ITEMS[0], date="2027-01-20"):
		return sales.invoice(
			self.company,
			date,
			"_THL Buyer",
			[(item, qty, 30)],
			SELLING,
			update_stock=1,
			set_warehouse=self.name("Finished Goods"),
		)

	# the paper, and what reads it

	def prove(self, *rows, submit=True, period=JAN):
		"""rows: (stock entry, number of its cost row, amount, account, cost center)."""
		doc = frappe.get_doc(
			doctype="Loading Evidence",
			company=self.company,
			from_date=period[0],
			to_date=period[1],
			reference="Power sheet",
			rows=[
				{
					"stock_entry": entry.name,
					"cost_row": entry.additional_costs[number].name,
					"amount": amount,
					"expense_account": self.name((*rest, POWER)[0]),
					"cost_center": self.name((*rest, POWER, MAKING)[1] if len(rest) > 1 else MAKING),
				}
				for entry, number, amount, *rest in rows
			],
		).insert()
		return doc.submit() if submit else doc

	def read(self, period=JAN, **options):
		options = {"view": epm_v1.ORIGINAL, "components": True, **options}
		return epm_v1.read_actual(self.company, *period, include_default_book_entries=True, **options)

	def postings(self, period=JAN, **options):
		"""{component or event: amount} of the POSTING rows."""
		out = {}
		for row in self.read(period, **options)["rows"]:
			if row["layer"] == epm_v1.POSTING:
				key = "COGS" if row["event"] == "COGS" else row["component"] or row["event"]
				out[key] = flt(out.get(key, 0) + row["signed_base_amount"], 2)
		return out

	def parts(self, period=JAN):
		"""{component: amount} below the COGS rows; each parent is the sum of its own."""
		rows = self.read(period)["rows"]
		out = {}
		for parent in rows:
			if parent["layer"] == epm_v1.POSTING and parent["event"] == "COGS":
				children = [row for row in rows if row["parent_key"] == parent["source_key"]]
				self.assertEqual(
					flt(sum(row["signed_base_amount"] for row in children), 2), parent["signed_base_amount"]
				)
				for row in children:
					out[row["component"]] = flt(out.get(row["component"], 0) + row["signed_base_amount"], 2)
		return out

	def cycle(self, account=POWER, title="Power to goods", center=MAKING, **shares):
		shares = shares or {"tea": 60, "anise": 40}
		return demo.cycle(
			self.company,
			f"_THL {title}",
			[
				{
					"title": title,
					"source": center,
					"account": account,
					"method": "Percentage",
					"target_type": "Item",
				}
			],
			[(1, item, {"value": share}) for item, share in zip(ITEMS, shares.values(), strict=False)],
		)

	def preview(self, cycle, period=JAN):
		return frappe.get_doc("Allocation Run", start(cycle.name, *period))

	def by_account(self, cycle, period=JAN):
		"""{account: (on goods already, held for review, allocated)} of a calculation that saves nothing."""
		found = allocation.compute(cycle, *period)
		out = {}
		for row in [*found.holds, *(row for row in found.lines if row.gl_entry)]:
			title = row.account.removesuffix(f" - {self.abbr}")
			loaded, waits, given = out.get(title, (0, 0, 0))
			waits += (row.pending_review or 0) + (row.unclassified_held or 0)
			out[title] = (flt(loaded + (row.loaded or 0), 2), flt(waits, 2), flt(given - row.amount, 2))
		return out

	def loaded(self, cycle, period=JAN):
		"""{account: the part of its cost the goods carry}."""
		return {name: parts[0] for name, parts in self.by_account(cycle, period).items() if parts[0]}

	def segment(self, run):
		(row,) = run.segments
		return tuple(row.get(field) for field in ("loaded", "pending_review", "pool", "allocated"))

	def lines(self, period=JAN):
		return coverage.read(
			{
				"company": self.company,
				"from_date": period[0],
				"to_date": period[1],
				"statement": coverage.PL,
				"mapping": 0,
			}
		).lines

	def ledger(self, period=JAN):
		"""Profit and loss of the period as ERPNext's own ledger has it, income positive."""
		return flt(
			frappe.db.sql(
				"""select sum(g.credit - g.debit) from `tabGL Entry` g join tabAccount a on a.name = g.account
				where g.company = %s and g.is_cancelled = 0 and g.posting_date between %s and %s
					and a.report_type = 'Profit and Loss'""",
				(self.company, *period),
			)[0][0],
			2,
		)

	def books(self):
		"""Both ledgers row by row, and the balance of every item in every warehouse."""
		bins = frappe.db.sql(
			"""select b.* from tabBin b join tabWarehouse w on w.name = b.warehouse where w.company = %s
			order by b.name""",
			self.company,
		)
		return {**demo.books(self.company), "Bin": bins}


class TestTheExample(HandLoading):
	"""L02: 600 of 1,000 is on the goods and proven; half of the goods is sold."""

	def example(self, **values):
		self.spend()
		entry = self.make(600, **values)
		self.sell()
		return entry

	def test_l02_the_figures_of_the_sheet(self):
		entry = self.example()
		self.prove((entry, 0, 600))
		made = entry.items[1]
		self.assertEqual((made.amount, made.valuation_rate), (1000, 10))
		stock = frappe.db.get_value(
			"Bin",
			{"item_code": ITEMS[0], "warehouse": self.name("Finished Goods")},
			["actual_qty", "stock_value"],
		)
		self.assertEqual(stock, (50, 500))
		found = self.postings()
		self.assertEqual((found["POWER_EXPENSE"], found["POWER_ABSORBED"], found["COGS"]), (-1000, 600, -500))
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})
		income = 50 * 30
		self.assertEqual(sum(found.values()), income - 900)
		self.assertEqual(sum(found.values()), self.ledger())
		held = cogs.trace(COMPANY, JAN[1], {ITEMS[0]}).stock[ITEMS[0], self.name("Finished Goods")]
		self.assertEqual({k: flt(v, 2) for k, v in held.items()}, {"Raw Material": 200, "Electricity": 300})

	def test_l02_what_is_on_the_goods_is_not_opened(self):
		"""The 600 goes to no product again. The other 400 waited until 0.12.0; the month is all proven, so it is free."""
		entry = self.example()
		self.prove((entry, 0, 600))
		run = self.preview(self.cycle())
		self.assertEqual(self.segment(run), (600, 0, 400, 400))
		self.assertEqual(run.status, "Preview")
		self.spend(600, date="2027-01-06")
		self.make(600, date="2027-01-21")  # nobody proved this one
		run.refresh_preview()
		self.assertEqual(self.segment(run), (600, 1000, 0, 0))
		self.assertEqual(run.status, "Blocked")  # nothing to move, by the rule of an empty run

	def test_l02_the_credit_is_left_alone(self):
		"""A step over every account would take the loading off the products a second time."""
		for center in (MAKING, SELLING):
			with self.apart(credit=center):
				entry = self.example(center=center)
				self.prove((entry, 0, 600))
				credited = [
					line for line in self.lines() if line.name in production.loading_credits(self.lines())
				]
				self.assertEqual(
					[(line.account, line.cost_center, line.amount) for line in credited],
					[(self.name(LOADED), self.name(center), -600)],
				)
				run = self.preview(self.cycle(None, center=center))
				self.assertIn("the ledger's credit for operating cost loaded on goods", run.problems)
				self.assertRaisesRegex(
					frappe.ValidationError, "the ledger's credit for operating cost", run.submit
				)
				moves, unknown = production.loaded_by_department(self.lines(), COMPANY)
				self.assertEqual((flt(sum(amount for *_key, amount in moves), 2), unknown), (0, 0))
				by_center = {}
				for _account, at, amount in moves:
					by_center[at] = by_center.get(at, 0) + amount
				self.assertEqual(
					{at: amount for at, amount in by_center.items() if amount},
					{} if center == MAKING else {self.name(SELLING): 600, self.name(MAKING): -600},
				)

	def test_l02_only_an_eligible_cost_moves(self):
		"""500 of insurance beside it: approved, reversed, and no row of the books is touched by any of it."""
		entry = self.example()
		self.spend(500, INSURANCE)
		draft = self.prove((entry, 0, 600), submit=False)
		before = self.books()
		self.assertTrue(before["GL Entry"] and before["Stock Ledger Entry"] and before["Bin"])
		draft.submit()
		run = self.preview(self.cycle(GROUP))
		self.assertEqual(self.segment(run), (600, 0, 900, 900))
		run.submit()
		after = self.read(view=epm_v1.AFTER)
		self.assertEqual(run.moved, 900)
		given = dict.fromkeys(ITEMS[:2], 0)
		for row in after["rows"]:
			if row["allocation_ref"] == run.name and row["item_code"]:
				given[row["item_code"]] += row["signed_base_amount"]
		self.assertEqual(given, {ITEMS[0]: -540, ITEMS[1]: -360})
		self.assertFalse([row for row in after["rows"] if row["layer"] == epm_v1.COMPONENT])
		# the original tells the ledger, and after the run the same total with every coin in one place
		self.assertEqual(sum(self.postings().values()), self.ledger())
		self.assertEqual(flt(sum(row["signed_base_amount"] or 0 for row in after["rows"]), 2), self.ledger())
		run.cancel()
		self.parts()
		self.assertEqual(self.books(), before)

	def test_the_cost_by_department(self):
		"""Cost After Allocation shows the 600 at the department that spent it; the totals are the ledger's."""
		entry = self.example(center=SELLING)
		self.prove((entry, 0, 600))
		result = run_report(
			"Cost After Allocation",
			filters={"company": COMPANY, "from_date": JAN[0], "to_date": JAN[1], "statement": coverage.PL},
			ignore_prepared_report=True,
		)
		rows = {row["cost_center"]: row for row in result["result"] if isinstance(row, dict)}
		self.assertEqual(rows[self.name(MAKING)]["loaded"], -600)
		self.assertEqual(rows[self.name(MAKING)]["result"], 400)
		self.assertEqual(rows[self.name(SELLING)]["loaded"], 600)
		self.assertNotIn("Operation references are unavailable", result["message"])


class TestWhatIsProven(HandLoading):
	def test_l01_no_additional_cost_holds_nothing(self):
		"""The goods carry materials alone, whatever this ERPNext marks: 1,000 of power goes 600 and 400."""
		self.spend()
		self.make()
		run = self.preview(self.cycle())
		self.assertEqual(self.segment(run), (0, 0, 1000, 1000))
		self.assertEqual({row.target: row.amount for row in run.shares}, {ITEMS[0]: 600, ITEMS[1]: 400})
		self.assertFalse(run.problems or run.review_notes, (run.problems, run.review_notes))
		run.submit()
		self.assertEqual(run.moved, 1000)

	def test_l03_two_rows_of_one_entry(self):
		"""250 and 350 of the same entry, department and component are 600, whichever comes first."""
		for order in ((250, 350), (350, 250)):
			for together in (True, False):
				with self.apart(order=order, together=together):
					self.spend()
					entry = self.make(*order)
					self.sell()
					rows = [(entry, i, amount) for i, amount in enumerate(order)]
					for given in [rows] if together else [[row] for row in rows]:
						self.prove(*given)
					self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})
					self.assertEqual(self.postings()["POWER_ABSORBED"], 600)
					self.assertEqual(self.segment(self.preview(self.cycle())), (600, 0, 400, 400))

	def test_l03_one_row_in_two_papers(self):
		self.spend()
		entry = self.make(600)
		self.sell()
		self.prove((entry, 0, 250))
		for amount in (350.01, 600):
			self.assertRaisesRegex(
				frappe.ValidationError, "is proven for a cost of", self.prove, (entry, 0, amount)
			)
		self.prove((entry, 0, 350))
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})
		self.assertEqual(self.segment(self.preview(self.cycle())), (600, 0, 400, 400))
		self.assertRaisesRegex(
			frappe.ValidationError, "is proven for a cost of", self.prove, (entry, 0, 0.01)
		)

	def test_l04_part_of_it_then_all(self):
		self.spend()
		self.spend(700, WAGES)
		entry = self.make(600)
		self.sell()
		self.prove((entry, 0, 250))
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -125, "UNIDENTIFIED": -175})
		found = self.postings()
		self.assertEqual((found["POWER_ABSORBED"], found["UNIDENTIFIED_ABSORBED"]), (250, 350))
		run = self.preview(self.cycle(GROUP))
		# 250 is on the goods; the 350 nobody proved may be of the power or of the wages, so neither is opened
		self.assertEqual(self.segment(run), (250, 1450, 0, 0))
		self.assertIn(entry.name, run.review_notes)
		self.prove((entry, 0, 350))
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})
		run.reload()
		run.refresh_preview()
		# all of it is known now: the wages of the department were never on these goods
		self.assertEqual(self.segment(run), (600, 0, 1100, 1100))

	def test_l05_nothing_approved(self):
		"""No paper, a draft or a cancelled one: the 600 is nobody's, and nothing it may be of is opened."""
		self.spend()
		self.spend(500, INSURANCE)
		entry = self.make(600)
		self.sell()
		cycle = self.cycle(GROUP)

		def check():
			self.assertEqual(self.parts(), {"RAW": -200, "UNIDENTIFIED": -300})
			self.assertNotIn("POWER_ABSORBED", self.postings())
			run = self.preview(cycle)
			run.refresh_preview()
			self.assertEqual(self.segment(run), (0, 1000, 500, 500))
			self.assertIn(entry.name, run.review_notes)
			self.assertIn("600", run.review_notes)

		check()
		doc = self.prove((entry, 0, 600), submit=False)
		check()
		doc.submit()
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})
		doc.cancel()
		check()
		(left,) = unproven_rows(COMPANY, *JAN)
		self.assertEqual((left["stock_entry"], left["amount"]), (entry.name, 600))

	def test_l05_the_credit_of_an_unproven_cost(self):
		"""While the power is held, its credit on the goods may not reach the products alone."""
		self.spend()
		self.make(600)
		run = self.preview(self.cycle(None))
		self.assertEqual(self.segment(run)[:2], (0, 1000))
		self.assertEqual(run.status, "Blocked")
		self.assertIn("the ledger's credit for operating cost loaded on goods", run.problems)
		self.assertRaisesRegex(frappe.ValidationError, "the ledger's credit for operating cost", run.submit)

	def test_l05_accounts_nobody_classified(self):
		"""No account says it is loaded on goods: as much as the goods carry waits, the rest is free."""
		self.spend(1000, INSURANCE)
		self.make(600)
		self.assertEqual(self.segment(self.preview(self.cycle(GROUP))), (0, 600, 400, 400))

	def test_l07_a_rework_cost_is_not_power(self):
		"""ERPNext marks it, and in v15.62.0 does not say of which operation: held, and called by no name."""
		self.spend()
		entry = self.make(600)
		self.sell()
		frappe.db.set_value(
			"Landed Cost Taxes and Charges", entry.additional_costs[0].name, "has_corrective_cost", 1
		)
		self.assertRaisesRegex(frappe.ValidationError, "which proves it already", self.prove, (entry, 0, 600))
		with only("has_corrective_cost"):
			self.assertEqual(self.parts(), {"RAW": -200, "UNIDENTIFIED": -300})
			self.assertEqual(self.postings()["UNIDENTIFIED_ABSORBED"], 600)
			self.assertEqual(self.segment(self.preview(self.cycle())), (0, 1000, 0, 0))
			self.assertEqual(production.loaded_by_department(self.lines(), COMPANY), ([], 600))


def only(*fields):
	"""An ERPNext whose additional costs have no other of the columns it marks a cost with."""
	real = frappe.db.has_column
	hidden = {*loading.MARKS, "operation_id"} - {*fields}
	return patch.object(
		frappe.db, "has_column", lambda doctype, column: column not in hidden and real(doctype, column)
	)


class TestTheAccountItNames(HandLoading):
	"""Maintenance of 300 and gas of 100, of one component, department and month. The paper says 80 of the gas is on
	the goods, so nothing of the maintenance is."""

	def example(self, gas=100, *rows, amount=80):
		self.spend(300, MAINTENANCE)
		if gas:
			self.spend(gas, GAS)
		entry = self.make(amount)
		self.prove(*((entry, 0, part, account) for part, account in rows or [(amount, GAS)]))
		return entry

	def test_the_account_of_the_paper(self):
		self.example()
		self.assertEqual(self.loaded(self.cycle(GROUP)), {GAS: 80})
		notes = self.preview(self.cycle(GROUP, "Notes")).review_notes
		self.assertIn(f"{self.name(GAS)}: approved evidence says 80", notes)

	def test_two_accounts_in_one_cost(self):
		"""One cost of 110 on the goods, 80 of the gas and 30 of the maintenance, in either order: 110 once."""
		for rows in (((80, GAS), (30, MAINTENANCE)), ((30, MAINTENANCE), (80, GAS))):
			with self.apart(rows=rows):
				self.example(100, *rows, amount=110)
				self.assertEqual(self.loaded(self.cycle(GROUP)), {GAS: 80, MAINTENANCE: 30})

	def test_more_than_the_account_has(self):
		"""80 named and 50 in the ledger: the 30 over is said, and is not called maintenance."""
		self.example(50)
		run = self.preview(self.cycle(GROUP))
		self.assertEqual(self.loaded(self.cycle(GROUP, "Again")), {GAS: 50})
		self.assertIn(self.name(GAS), run.review_notes)
		self.assertIn("30", run.review_notes)

	def test_an_account_no_step_takes(self):
		"""A cycle of the maintenance alone: the goods carry none of it, and the gas is in the ledger as it was."""
		self.example()
		self.assertEqual(self.loaded(self.cycle(MAINTENANCE)), {})

	def test_the_account_has_another_component_now(self):
		"""The paper is of the gas, whatever the account is loaded through today."""
		self.example()
		for component in ("Consumable", None):
			with self.apart(component=component):
				frappe.db.set_value("Account", self.name(GAS), "controlling_loading_component", component)
				self.assertEqual(self.loaded(self.cycle(GROUP)), {GAS: 80})

	def test_a_late_bill_of_the_gas(self):
		"""The run found 50 of gas and held it. The 40 billed later meets the 30 that is open, not the maintenance."""
		self.example(50)
		self.spend(500, INSURANCE)
		cycle = self.cycle(GROUP)
		run = self.preview(cycle)
		run.submit()
		self.assertEqual(
			[row[3:] for row in frappe.parse_json(run.reload().loading_met)["accounts"]],
			[[self.name(GAS), 50]],
		)
		self.spend(40, GAS, date="2027-01-28")
		self.spend(60, MAINTENANCE, date="2027-01-28")
		self.assertEqual(self.loaded(cycle), {GAS: 30})

	def test_a_run_that_named_no_account(self):
		"""Approved before the account was recorded: what it met of two accounts is not guessed. What must be open of
		one is held on it, and the rest by cost as before; all of it together is what is open."""
		self.example(20, (80, GAS), (100, MAINTENANCE), amount=180)
		self.spend(500, INSURANCE)
		cycle = self.cycle(GROUP)
		run = self.preview(cycle)
		run.submit()
		record = frappe.parse_json(run.reload().loading_met)
		self.assertEqual(sum(row[3] for row in record["met"]), 120)
		record.pop("accounts")
		run.db_set("loading_met", frappe.as_json(record))
		kept = run.reload().loading_met
		self.spend(400, GAS, date="2027-01-28")
		self.spend(400, MAINTENANCE, date="2027-01-28")
		self.assertEqual(sum(self.loaded(cycle).values()), 60)
		self.assertEqual(run.reload().loading_met, kept)


class TestTheRest(HandLoading):
	"""What is left of a cost once every cost on goods of its month is proven is an expense of the month, and the steps
	of the cycle may allocate it."""

	def check(self, cycle, period=JAN, **parts):
		self.assertEqual(
			self.by_account(cycle, period), {globals()[name]: row for name, row in parts.items()}
		)

	def test_the_sheet_of_stock(self):
		"""100 made of 1,000 of materials and a conversion cost of 400, of which 0, 240 or 400 is put on them; 60 sold.
		Cost of the goods sold, the 40 kept and the cost of the period are 1,400 each time."""
		for load, unit, sold, kept, free, effect in (
			(0, 10, 600, 400, 400, 1000),
			(240, 12.4, 744, 496, 160, 904),
			(400, 14, 840, 560, 0, 840),
		):
			with self.apart(load=load):
				self.spend(400)
				entry = self.make(*([load] if load else []), materials=1000)
				self.sell(60)
				if load:
					self.prove((entry, 0, load))
				self.assertEqual(entry.items[1].valuation_rate, unit)
				self.assertEqual(self.postings()["COGS"], -sold)
				value = frappe.db.get_value(
					"Bin", {"item_code": ITEMS[0], "warehouse": self.name("Finished Goods")}, "stock_value"
				)
				self.assertEqual(value, kept)
				self.assertEqual(self.ledger(), 60 * 30 - effect)
				before = self.books()
				run = self.preview(self.cycle())
				self.assertEqual(self.segment(run), (load, 0, free, free))
				if free:
					run.submit()
					after = self.read(view=epm_v1.AFTER)["rows"]
					given = [row for row in after if row["allocation_ref"] == run.name and row["item_code"]]
					self.assertEqual(sum(row["signed_base_amount"] for row in given), -free)
					total = sum(row["signed_base_amount"] or 0 for row in after)
					self.assertEqual(flt(total, 2), self.ledger())
				self.assertEqual(sold + kept + free, 1400)
				self.assertEqual(self.books(), before)

	def test_a_part_nobody_proved(self):
		"""240 on the goods and 140 proven: the other 100 may be anything's, so the whole rest waits. The paper is not
		taken over 240; with all of it proven 160 is free, and without the second paper it waits again."""
		self.spend(400)
		entry = self.make(240, materials=1000)
		cycle = self.cycle()
		self.prove((entry, 0, 140))
		self.check(cycle, POWER=(140, 260, 0))
		self.assertRaisesRegex(frappe.ValidationError, "is proven for a cost of", self.prove, (entry, 0, 101))
		self.assertRaisesRegex(frappe.ValidationError, "is proven for a cost of", self.prove, (entry, 0, 241))
		second = self.prove((entry, 0, 100))
		self.check(cycle, POWER=(240, 0, 160))
		second.cancel()
		self.check(cycle, POWER=(140, 260, 0))
		self.prove((entry, 0, 100))
		self.check(cycle, POWER=(240, 0, 160))

	def test_maintenance_and_gas(self):
		self.spend(300, MAINTENANCE)
		self.spend(100, GAS)
		self.prove((self.make(80), 0, 80, GAS))
		self.check(self.cycle(GROUP), MAINTENANCE=(0, 0, 300), GAS=(80, 0, 20))

	def test_a_department_waits_for_its_own_doubt(self):
		"""An entry of another department that nobody proved may be of any department's cost, so all of it waits."""
		self.spend(400)
		self.prove((self.make(240), 0, 240))
		self.make(50, center=SELLING, date="2027-01-12")
		self.check(self.cycle(), POWER=(240, 160, 0))

	def test_part_of_a_month(self):
		"""The other half may put more of the same cost on goods, so the rest of a part of a month waits."""
		self.spend(400)
		self.prove((self.make(240), 0, 240))
		cycle = self.cycle()
		self.check(cycle, (JAN[0], "2027-01-30"), POWER=(240, 160, 0))
		self.check(cycle, ("2027-01-02", JAN[1]), POWER=(240, 160, 0))
		self.spend(100, date="2027-02-02")
		self.prove((self.make(30, date="2027-02-03"), 0, 30), period=FEB)
		self.check(cycle, (JAN[0], "2027-02-10"), POWER=(270, 70, 160))
		self.check(cycle, (JAN[0], FEB[1]), POWER=(270, 0, 230))

	def test_more_on_goods_than_was_spent(self):
		"""150 of power is on the goods and 100 is in the ledger: the 50 is somebody's, so as much of the wages' rest
		waits. What reaches the products is the cost less all that is on the goods, never more."""
		self.spend(100)
		self.spend(500, WAGES)
		entry = self.make(150, 200)
		self.prove((entry, 0, 150), (entry, 1, 200, WAGES))
		self.check(self.cycle(GROUP), POWER=(100, 0, 0), WAGES=(200, 50, 250))
		self.assertEqual(100 + 500 - 150 - 200, 250)

	def test_a_late_bill(self):
		"""Power of 50 billed after the run: the goods of the month were all proven and met, so it is free, as it would
		be had the run been made again. Before 0.12.0 it waited."""
		self.spend(400)
		self.prove((self.make(240), 0, 240))
		cycle = self.cycle()
		run = self.preview(cycle)
		run.submit()
		self.spend(50, date="2027-01-30")
		late = self.preview(cycle)
		self.assertEqual(self.segment(late), (0, 0, 50, 50))
		late.submit()
		late.cancel()
		run.reload().cancel()
		self.assertEqual(self.segment(self.preview(cycle)), (240, 0, 210, 210))

	def test_goods_made_after_the_run(self):
		"""The run gave 160 of the power to the products, then goods took 100 more of it: that would count twice. It is
		said until the run is reversed, and the run made again gives 60."""
		self.spend(400)
		self.prove((self.make(240), 0, 240))
		cycle = self.cycle()
		run = self.preview(cycle)
		run.submit()
		entry = self.make(100, date="2027-01-25")
		self.prove((entry, 0, 100))
		frappe.clear_messages()
		self.assertEqual(self.preview(cycle).name, run.name)
		(said,) = frappe.get_message_log()
		self.assertIn(f"{entry.name} 100", " ".join(said["message"]))
		self.assertIn(run.name, " ".join(said["message"]))
		run.reload().cancel()
		self.assertEqual(self.segment(self.preview(cycle)), (340, 0, 60, 60))

	def test_credits(self):
		"""A supplier's credit of 100 on the power lowers its rest; one on another account goes where that one goes."""
		with self.apart(account=POWER):
			self.spend(400)
			self.spend(-100, date="2027-01-15")
			self.prove((self.make(240), 0, 240))
			run = self.preview(self.cycle())
			self.assertEqual(self.segment(run), (240, 0, 60, 60))
		with self.apart(account=GAS):
			self.spend(300, MAINTENANCE)
			self.spend(-100, GAS)
			self.prove((self.make(80), 0, 80, MAINTENANCE))
			run = self.preview(self.cycle(GROUP))
			self.assertEqual(self.segment(run), (80, 0, 120, 120))

	def test_it_is_said(self):
		self.spend(400)
		self.prove((self.make(240), 0, 240))
		run = self.preview(self.cycle())
		self.assertIn("the rest, 160", run.review_notes)
		self.assertFalse(run.problems)

	def test_on_through_a_center(self):
		"""The rest goes on with the cost: power to Selling, and from there to the products."""
		self.spend(400)
		self.prove((self.make(240), 0, 240))
		cycle = demo.cycle(
			self.company,
			"_THL Power through a center",
			[
				{"source": MAKING, "account": POWER, "method": "Equal Parts"},
				{
					"source": SELLING,
					"take_from": "Earlier Segments",
					"method": "Equal Parts",
					"target_type": "Item",
				},
			],
			[(1, SELLING, {}), (2, ITEMS[0], {})],
		)
		run = self.preview(cycle)
		self.assertEqual([row.allocated for row in run.segments], [400, 160])
		self.assertEqual(run.segments[1].loaded, 240)


class TestAcrossRuns(HandLoading):
	"""L06"""

	def test_evidence_after_the_preview(self):
		self.spend()
		self.spend(500, INSURANCE)
		entry = self.make(600)
		run = self.preview(self.cycle(GROUP))
		doc = self.prove((entry, 0, 600))
		self.assertRaisesRegex(frappe.ValidationError, "changed since this preview", run.submit)
		run.reload()
		run.refresh_preview()
		doc.cancel()
		self.assertRaisesRegex(frappe.ValidationError, "changed since this preview", run.submit)

	def test_evidence_a_run_counts(self):
		self.spend()
		self.spend(500, INSURANCE)
		entry = self.make(600)
		self.sell()
		doc = self.prove((entry, 0, 600))
		cycle = self.cycle(GROUP)
		before = self.books()
		run = self.preview(cycle)
		run.submit()
		self.assertRaisesRegex(frappe.ValidationError, run.name, doc.cancel)
		# the same period again finds nothing new, and loads nothing a second time
		self.assertEqual(start(cycle.name, *JAN), run.name)
		run.cancel()
		doc.reload()
		doc.cancel()
		again = self.preview(cycle)
		self.assertEqual(self.segment(again), (0, 1000, 500, 500))
		self.assertEqual(self.parts(), {"RAW": -200, "UNIDENTIFIED": -300})
		self.prove((entry, 0, 600))
		again.refresh_preview()
		self.assertEqual(self.segment(again), (600, 0, 900, 900))
		again.submit()
		self.assertEqual(again.moved, 900)
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})
		self.assertEqual(self.books(), before)

	def test_evidence_that_names_another_cost(self):
		"""The reversed run read power. The paper of today says wages, of the same amount: it is the one read."""
		self.spend()
		self.spend(700, WAGES)
		self.spend(500, INSURANCE)
		entry = self.make(600)
		doc = self.prove((entry, 0, 600))
		cycle = self.cycle(GROUP)
		run = self.preview(cycle)
		self.assertEqual(self.by_account(cycle)[POWER], (600, 0, 400))  # wages and insurance were on no goods
		self.assertEqual(self.segment(run), (600, 0, 1600, 1600))
		run.submit()
		run.cancel()
		doc.reload()
		doc.cancel()
		self.prove((entry, 0, 600, WAGES))
		again = self.preview(cycle)
		self.assertEqual(self.by_account(cycle)[WAGES], (600, 0, 100))  # and now the power was not
		self.assertEqual(self.segment(again), (600, 0, 1600, 1600))

	def test_two_months(self):
		"""Made and proven in January, sold in February: the goods still know their power, and February's own
		power is not held for January's goods."""
		self.spend()
		self.spend(800, date="2027-02-05")
		entry = self.make(600)
		self.prove((entry, 0, 600))
		self.sell(date="2027-02-10")
		self.assertEqual(self.parts(FEB), {"RAW": -200, "POWER": -300})
		self.assertEqual(self.postings(FEB)["POWER_EXPENSE"], -800)
		cycle = self.cycle()
		february = self.preview(cycle, FEB)
		self.assertEqual(self.segment(february), (0, 0, 800, 800))
		february.submit()
		both = self.preview(cycle, (JAN[0], FEB[1]))
		self.assertEqual(self.segment(both), (600, 0, 400, 400))

	def test_two_companies(self):
		other = "_Test Hand Loading B"
		build(other, "THLB")
		self.spend()
		mine = self.make(600)
		self.prove((mine, 0, 600))
		self.sell()
		self.company, self.abbr = other, "THLB"
		self.spend(300)
		theirs = self.make(200)
		self.sell()
		self.assertEqual(self.parts(), {"RAW": -200, "UNIDENTIFIED": -100})
		self.assertRaisesRegex(frappe.ValidationError, "no such additional cost", self.prove, (mine, 0, 100))
		self.prove((theirs, 0, 200))
		names = {mine.name, theirs.name}
		self.assertEqual({row.voucher for row in loading.approved(names)}, names)
		self.assertEqual({row.voucher for row in loading.approved(names, other)}, {theirs.name})
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -100})
		self.company, self.abbr = COMPANY, ABBR
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})

	def test_a_user_of_another_company(self):
		self.spend()
		self.prove((self.make(600), 0, 600))
		self.sell()
		build("_Test Hand Loading B", "THLB")
		email = "hand.loading@example.com"
		user = frappe.get_doc(doctype="User", email=email, first_name="Reader", send_welcome_email=0)
		user.append("roles", {"role": "Accounts User"})
		user.insert()
		frappe.set_user(email)
		self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})
		frappe.set_user("Administrator")
		frappe.get_doc(
			doctype="User Permission", user=email, allow="Company", for_value="_Test Hand Loading B"
		).insert()
		frappe.set_user(email)
		self.assertRaises(frappe.PermissionError, self.read)


class TestColumns(HandLoading):
	"""L07: what a person proved is read whatever columns ERPNext has."""

	VERSIONS = (
		(),
		("has_corrective_cost",),
		("has_operating_cost", "has_corrective_cost"),
		(*loading.MARKS, "operation_id"),
	)

	def test_the_same_result_with_any_columns(self):
		self.spend()
		entry = self.make(250, 350)
		self.sell()
		self.prove((entry, 0, 250), (entry, 1, 350))
		cycle = self.cycle()
		for fields in self.VERSIONS:
			with self.subTest(columns=fields), only(*fields):
				self.assertEqual(self.parts(), {"RAW": -200, "POWER": -300})
				self.assertEqual(self.postings()["POWER_ABSORBED"], 600)
				self.assertEqual(len(production.loading_credits(self.lines())), 1)
				run = self.preview(cycle)
				run.refresh_preview()
				self.assertEqual(self.segment(run), (600, 0, 400, 400))

	def test_no_missing_column_reaches_the_database(self):
		"""The names of the columns this ERPNext does not have are in no statement sent."""
		self.spend()
		entry = self.make(600)
		self.sell()
		self.prove((entry, 0, 600))
		sent, sql = [], frappe.db.sql
		missing = [
			field
			for field in (*loading.MARKS, "operation_id")
			if not frappe.db.has_column("Landed Cost Taxes and Charges", field)
		]

		def keep(query, *args, **kwargs):
			sent.append(str(query))
			return sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", keep):
			self.parts()
			self.preview(self.cycle())
			production.loaded_by_department(self.lines(), COMPANY)
			production.loading_rows(self.lines(), COMPANY)
			loading.cost_rows(COMPANY, *JAN)
		about = [query for query in sent if "Landed Cost Taxes and Charges" in query]
		self.assertTrue(about)
		self.assertEqual([(f, q) for q in about for f in missing if f"c.{f}" in q], [])
