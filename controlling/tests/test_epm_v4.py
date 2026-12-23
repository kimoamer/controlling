"""Cases of plan v4 that no earlier test had with real documents: the pool of A06, lines without a cost center, a
standard allocation that starts inside the period, and three months of changing weights. Rolled back at the end."""

import frappe

from controlling.tests import demo, sales
from controlling.tests.channels import EXPORT, FREIGHT, LOCAL, NILE, SHIPPING, A, B
from controlling.tests.test_epm_channels import Channels

FEB = {"from_date": "2027-02-01", "to_date": "2027-02-28"}


class TestCasesOfV4(Channels):
	title, abbr = "_Test Channels Cases", "TCHV"

	def by_item(self, source, **fields):
		step = {"source": source, "account": FREIGHT, "target_type": "Item", "method": "Percentage"}
		targets = [(1, A, {"value": 60}), (1, B, {"value": 40})]
		title = f"_Test Ch {frappe.generate_hash(length=6)}"
		return demo.cycle(self.company, title, [{**step, **fields}], targets)

	def figures(self, run):
		row = run.segments[0]
		return row.ledger, row.ledger_allocated, row.direct, row.held, row.pool

	def test_a06_only_what_is_open(self):
		"""100,000: 40,000 the ledger already split, 20,000 of a known sale, 10,000 nobody can prove, and 30,000 open.
		The 10,000 are a stock issue whose split and direct parts ERPNext merged on one line."""
		demo.journal(self.company, "2027-02-03", FREIGHT, {SHIPPING: 66666.67})
		sale = sales.invoice(self.company, "2027-02-04", sales.customer(NILE), [(A, 1, 1000)], LOCAL)
		for amount in (20000, 30000):
			bill = sales.bill(
				self.company, "2027-02-05", "Channel Carrier", "Channel Transport", amount, FREIGHT, LOCAL
			)
			if amount == 20000:
				sales.link(bill, sale, share=100)
		pallet = sales.item("Channel Pallet")
		sales.receive(self.company, "2027-02-01", pallet, 14, 1000)
		sales.document(
			"Stock Entry",
			self.company,
			"2027-02-06",
			stock_entry_type="Material Issue",
			items=[
				{
					"item_code": pallet,
					"qty": quantity,
					"s_warehouse": self.full("Stores"),
					"expense_account": self.full(FREIGHT),
					"cost_center": self.full(center),
				}
				for center, quantity in ((SHIPPING, 10), (LOCAL, 4))
			],
		)
		books = self.books()
		run = self.preview(self.by_item(LOCAL), FEB)
		self.assertEqual(self.figures(run), (100000, 40000, 20000, 10000, 30000))
		self.assertEqual({s.target: s.amount for s in run.shares}, {A: 18000, B: 12000})
		# choosing the shares of the ledger opens the proven 40,000, never the merged line
		run = self.preview(self.by_item(LOCAL, include_ledger_allocated=1), FEB)
		self.assertEqual(self.figures(run), (100000, 0, 20000, 10000, 70000))
		self.assertEqual(self.books(), books)

	def test_c01c_a_debit_and_a_credit_without_a_center(self):
		"""Together they are zero; the report shows both lines and 200."""
		accounts = []
		for title in ("Clearing In", "Clearing Out"):
			account = frappe.get_doc(
				doctype="Account",
				account_name=title,
				parent_account=self.full("Current Assets"),
				company=self.company,
				controlling_cost_center_policy="Required",
			).insert()
			accounts.append(account.name)
		rows = [{"account": accounts[0], "debit_in_account_currency": 100}]
		rows.append({"account": accounts[1], "credit_in_account_currency": 100})
		entry = frappe.get_doc(
			doctype="Journal Entry", company=self.company, posting_date="2027-02-02", accounts=rows
		)
		entry.insert()
		for row in entry.accounts:  # ERPNext fills the company's own center when a row is created without one
			row.cost_center = None
		entry.save().submit()
		name = "Cost Center and Statement Coverage"
		(row,) = (r for r in self.report(name, view="Summary", **FEB)[0] if r.code == "CC_MISSING")
		self.assertEqual((row.lines, row.vouchers, row.value), (2, 1, 200))
		lines = [
			r for r in self.report(name, view="Lines", reason="CC_MISSING", **FEB)[0] if r.account in accounts
		]
		self.assertEqual(sorted((r.debit, r.credit) for r in lines), [(0, 100), (100, 0)])

	def test_a08_a_split_that_starts_inside_the_period(self):
		"""ERPNext splits Shipping from 1 January. December's 10,000 stayed on Shipping and are open there; January's
		are not divided again, and a project's 5,000 have their owner."""
		demo.journal(self.company, "2026-12-20", FREIGHT, {SHIPPING: 10000})
		project = frappe.get_doc(
			doctype="Project", project_name="_Test Ch Stand", company=self.company
		).insert()
		demo.journal(self.company, "2027-01-20", FREIGHT, {LOCAL: 5000}, project=project.name)
		period = {"from_date": "2026-12-15", "to_date": "2027-01-31"}
		self.assertEqual(self.figures(self.preview(self.by_item(LOCAL), period)), (65000, 60000, 5000, 0, 0))
		self.assertEqual(self.figures(self.preview(self.by_item(SHIPPING), period)), (10000, 0, 0, 0, 10000))

	def test_p2_three_months_apart_and_together(self):
		"""1,000.01, 2,000 and 3,000.02 by hours 3:1, 1:1 and 1:2. Each month by its own hours gives another result
		than all of it by the hours of the quarter, and both add up to the ledger."""
		figure = demo.key_figure("_Test Ch Hours", target_type="Item")
		months = [
			({"from_date": f"2027-{month}-01", "to_date": f"2027-{month}-{last}"}, amount, hours)
			for month, last, amount, hours in (
				("01", 31, 1000.01, (3, 1)),
				("02", 28, 2000, (1, 1)),
				("03", 31, 3000.02, (1, 2)),
			)
		]
		account = "Telephone Expenses"
		for period, amount, hours in months:
			entry = demo.journal(self.company, period["to_date"], account, {EXPORT: amount})
			demo.reading(self.company, figure, dict(zip((A, B), hours, strict=True)), **period)
			if amount == 1000.01:
				whole = entry
		step = {"source": EXPORT, "account": account, "method": "Key Figure", "key_figure": figure}
		cycle = demo.cycle(
			self.company, "_Test Ch hours", [{**step, "target_type": "Item"}], [(1, A, {}), (1, B, {})]
		)
		quarter = {"from_date": "2027-01-01", "to_date": "2027-03-31"}

		def shares(run):
			return {s.target: s.amount for s in run.shares}

		# one entry of January, or seven of the same total: the same shares to the coin
		one = shares(self.preview(cycle, months[0][0]))
		whole.cancel()
		for amount in (*[142.86] * 6, 142.85):
			demo.journal(self.company, "2027-01-31", account, {EXPORT: amount})
		books = self.books()
		together = self.preview(cycle, quarter)
		self.assertEqual(shares(together), {A: 3333.35, B: 2666.68})  # 5 and 4 of 6,000.03
		runs = [self.preview(cycle, period).submit() for period, _amount, _hours in months]
		self.assertEqual(
			[shares(run) for run in runs],
			[one, {A: 1000, B: 1000}, {A: 1000.01, B: 2000.01}],
		)
		self.assertEqual(one, {A: 750.01, B: 250})
		for run, (_period, amount, _hours) in zip(runs, months, strict=True):
			self.assertEqual((run.segments[0].ledger, run.segments[0].remaining), (amount, 0))

		# nothing of a month is taken twice; reversed, all of it is open again
		self.assertRaises(frappe.ValidationError, together.submit)
		again = self.preview(cycle, quarter)
		self.assertEqual((again.status, again.moved, again.segments[0].consumed), ("Blocked", 0, 6000.03))
		runs[1].reload().cancel()
		again.refresh_preview()
		self.assertEqual((again.moved, again.segments[0].consumed), (2000, 4000.03))
		for run in (runs[0], runs[2]):
			run.reload().cancel()
		again.refresh_preview()
		self.assertEqual(shares(again), {A: 3333.35, B: 2666.68})
		self.assertEqual(self.books(), books)

	def test_cost_after_allocation_of_a_finance_book(self):
		"""1,000 of every book, 200 of the default one and 500 of another. The report could show only the first two.
		A run reads the default book, so beside another book's ledger it is left out as a whole, and named."""
		account = self.full("Telephone Expenses")
		books = [
			frappe.get_doc(doctype="Finance Book", finance_book_name=f"_Test Ch {b}").insert().name
			for b in "AB"
		]
		frappe.db.set_value("Company", self.company, "default_finance_book", books[0])
		frappe.clear_document_cache("Company", self.company)
		self.addCleanup(frappe.clear_document_cache, "Company", self.company)

		def spend(amount, book=None):
			rows = [
				{"account": account, "debit_in_account_currency": amount, "cost_center": self.full(LOCAL)}
			]
			rows.append({"account": self.full("Cash"), "credit_in_account_currency": amount})
			fields = {"company": self.company, "posting_date": "2027-02-10", "finance_book": book}
			frappe.get_doc(doctype="Journal Entry", accounts=rows, **fields).insert().submit()

		def read(**filters):
			rows, note = self.report("Cost After Allocation", statement="Profit and Loss", **FEB, **filters)
			return {r.cost_center.split(" - ")[0]: (r.ledger, r.result) for r in rows}, note

		spend(1000)
		other = {"finance_book": books[1], "include_default_book_entries": 0}
		step = {"source": LOCAL, "account": "Telephone Expenses", "method": "Equal Parts"}
		cycle = demo.cycle(self.company, "_Test Ch book", [step], [(1, EXPORT, {})])
		shared = self.preview(cycle, FEB).submit()
		self.assertEqual(
			read(**other)[0], {LOCAL: (1000, 0), EXPORT: (0, 1000)}
		)  # its entries are of every book
		shared.cancel()

		spend(200, books[0])
		spend(500, books[1])
		run = self.preview(cycle, FEB).submit()
		self.assertEqual(run.moved, 1200)
		for filters in ({}, {"finance_book": books[0], "include_default_book_entries": 1}):
			found, note = read(**filters)
			self.assertEqual(found, {LOCAL: (1200, 0), EXPORT: (0, 1200)})
			self.assertNotIn(run.name, note)
		found, note = read(**other)
		self.assertEqual(found, {LOCAL: (1500, 1500)})
		self.assertIn(run.name, note)
		# the choice ERPNext refuses in its own statements
		with self.assertRaisesRegex(frappe.ValidationError, "different finance book"):
			read(finance_book=books[1], include_default_book_entries=1)
