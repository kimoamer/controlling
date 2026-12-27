"""read_actual, the reader the other apps and the comparison report use, on the shared example of January 2027."""

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling.api.epm_v1 import (
	AFTER,
	ATTRIBUTION,
	COMPONENT,
	DRIVER,
	ENVELOPE,
	ORIGINAL,
	POSTING,
	ROW,
	read_actual,
)
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.tests import demo, sales, training
from controlling.tests.training import CENTERS, PROFIT

COMPANY, ABBR, PREFIX = "_Test Actual Month", "TACM", "_TA "


def total(rows, **filters):
	return flt(
		sum(row["signed_base_amount"] or 0 for row in rows if all(row[k] == v for k, v in filters.items())), 2
	)


class TestActual(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.month = training.Month(COMPANY, ABBR, PREFIX).build()

	def setUp(self):
		frappe.db.savepoint("actual_case")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="actual_case")

	def read(self, view=ORIGINAL, **options):
		options = {"start": "2027-01-01", "end": "2027-01-31", **options}
		return read_actual(COMPANY, options.pop("start"), options.pop("end"), view=view, **options)

	def run_administration(self):
		run = frappe.get_doc("Allocation Run", start(self.month.administer().name, **training.JAN))
		return run.submit()

	def ledger(self, by="cost_center"):
		return dict(
			frappe.db.sql(
				f"""select g.{by}, sum(g.credit - g.debit) from `tabGL Entry` g
				join `tabAccount` a on a.name = g.account where g.company = %s and g.is_cancelled = 0
				and a.report_type = 'Profit and Loss' and g.posting_date between '2027-01-01' and '2027-01-31'
				group by 1""",
				COMPANY,
			)
		)

	def codes(self, answer):
		return {issue["code"] for issue in answer["issues"]}

	def centers(self, rows, field):
		return {code: total(rows, **{field: self.month.center(code)}) for code in CENTERS}

	# the example

	def test_the_ledger_before_and_after(self):
		books = demo.books(COMPANY)
		run = self.run_administration()
		answer = self.read()
		self.assertTrue(set(ENVELOPE) <= set(answer))
		self.assertTrue(all(tuple(row) == ROW for row in answer["rows"]))
		self.assertEqual(len({row["source_key"] for row in answer["rows"]}), len(answer["rows"]))
		posted = [row for row in answer["rows"] if row["layer"] == POSTING]
		self.assertEqual(total(posted), 36000)
		self.assertEqual(
			{k: total(posted, account=k) for k in self.ledger("account")}, self.ledger("account")
		)
		self.assertEqual(
			self.centers(posted, "original_cost_center"),
			{"7101": 56000, "1001": 0, "3001": -14000, "2001": -6000},
		)
		self.assertEqual({row["layer"] for row in answer["rows"] if row["qty"]}, {DRIVER})
		self.assertEqual(sum(flt(row["qty"]) for row in answer["rows"]), 8000)

		final = self.read(AFTER)
		self.assertEqual(final["status"], "COMPLETE", final["issues"])
		rows = final["rows"]
		self.assertEqual(total(rows), 36000)
		self.assertEqual(sum(flt(row["qty"]) for row in rows), 8000)
		self.assertEqual(
			{
				(item, customer): total(
					rows, item_code=self.month.name(item), customer=self.month.name(customer)
				)
				for item, customer in PROFIT
			},
			PROFIT,
		)
		self.assertEqual(
			self.centers(rows, "receiving_cost_center"), {"7101": 36000, "1001": 0, "3001": 0, "2001": 0}
		)
		# where each amount came from is still there
		self.assertEqual(
			self.centers(rows, "original_cost_center"),
			{"7101": 56000, "1001": 0, "3001": -14000, "2001": -6000},
		)
		(pool,) = final["allocations"]
		self.assertEqual((pool["taken"], pool["given"], pool["difference"]), (6000, 6000, 0))
		self.assertEqual(final["manifest"]["runs"][0]["name"], run.name)
		self.assertEqual(demo.books(COMPANY), books)

		run.cancel()
		back = self.read(AFTER)
		self.assertEqual(self.centers(back["rows"], "receiving_cost_center")["2001"], -6000)
		self.assertEqual(back["allocations"], [])

	def test_the_events_are_those_of_the_plan(self):
		"""The price before discount and the discount, as in the plan; the ledger has their sum in one entry. A credit
		is known as cost loaded on stock when its evidence is there, never by the name of its account."""
		self.assertEqual(total(self.read()["rows"], layer=POSTING, event="OTHER"), 30000 - 6000)
		self.month.prove(*self.month.entries.values())
		self.run_administration()
		rows = self.read()["rows"]
		posted = [row for row in rows if row["layer"] == POSTING]
		self.assertEqual(
			{event: total(posted, event=event) for event in {row["event"] for row in posted}},
			{
				"SALES_GROSS": 170000,
				"LINE_DISCOUNT": -10000,
				"COGS": -104000,
				"FACTORY_EXPENSE": -30000,
				"ABSORPTION": 30000,
				"SELLING_EXPENSE": -14000,
				"OTHER": -6000,  # nobody said what this account is
			},
		)
		entries = {}
		for row in posted:
			entries[row["gl_entry"]] = entries.get(row["gl_entry"], 0) + row["signed_base_amount"]
		ledger = frappe.get_all(
			"GL Entry", {"name": ("in", list(entries))}, ["name", "credit", "debit"], limit_page_length=0
		)
		self.assertEqual(
			{name: flt(amount, 2) for name, amount in entries.items()},
			{row.name: flt(row.credit - row.debit, 2) for row in ledger},
		)
		self.assertEqual(
			{(row["event"], row["component"]) for row in rows if row["layer"] == ATTRIBUTION},
			{("SELLING_SHARE", "FREIGHT"), ("SELLING_SHARE", "COMMISSION"), ("OTHER", None)},
		)
		self.assertFalse(any(row["layer"] == COMPONENT for row in self.read(AFTER)["rows"]))

	def test_a_return_takes_back_its_net_price(self):
		sales.give_back(self.month.invoices["H0015", "NILE"], "2027-01-28", {1: 100})
		rows = self.read()["rows"]
		self.assertEqual(total(rows, event="SALES_RETURN"), -2000)
		self.assertEqual(total(rows, event="LINE_DISCOUNT"), -10000)
		self.assertEqual(sum(flt(row["qty"]) for row in rows), 7900)

	def test_a_discount_and_a_return_in_another_currency(self):
		"""Ten units at 10 less 1 each, and two come back: 72 of the customer's currency is 3,600 at 50, in the ledger, by
		event and by item. The same figures as the plan's, in Financial Budget's test_revenue_integration (INT-02)."""
		buyer = sales.customer("_TA Abroad")
		parent = frappe.db.get_value(
			"Account", {"company": COMPANY, "account_type": "Receivable"}, "parent_account"
		)
		receivable = frappe.get_doc(
			doctype="Account",
			account_name="_TA Debtors USD",
			company=COMPANY,
			parent_account=parent,
			account_type="Receivable",
			account_currency="USD",
		).insert()
		before = {r["source_key"] for r in self.read()["rows"]}
		bill = sales.document(
			"Sales Invoice",
			COMPANY,
			"2027-01-20",
			customer=buyer,
			currency="USD",
			conversion_rate=50,
			debit_to=receivable.name,
			ignore_pricing_rule=1,
			items=[
				{
					"item_code": self.month.name("H0015"),
					"qty": 10,
					"price_list_rate": 10,
					"discount_amount": 1,
					"rate": 9,
					"cost_center": self.month.center("7101"),
				}
			],
		)
		self.assertEqual((bill.net_total, bill.base_net_total), (90, 4500))
		sales.give_back(bill, "2027-01-28", {1: 2})
		rows = [r for r in self.read()["rows"] if r["source_key"] not in before]
		posted = [r for r in rows if r["layer"] == POSTING]
		self.assertEqual(
			{event: total(posted, event=event) for event in {r["event"] for r in posted}},
			{"SALES_GROSS": 5000, "LINE_DISCOUNT": -500, "SALES_RETURN": -900},
		)
		self.assertEqual(total(posted), 3600)
		# the ledger has the net of the invoice in dollars, and not its price and discount apart: those say so
		self.assertEqual(
			{r["event"]: r["source_amount"] for r in posted},
			{"SALES_GROSS": None, "LINE_DISCOUNT": None, "SALES_RETURN": -18},
		)
		self.assertEqual(flt(sum(r["signed_base_amount"] / r["exchange_rate"] for r in posted), 2), 72)
		self.assertEqual({(r["source_currency"], r["exchange_rate"]) for r in posted}, {("USD", 50)})
		self.assertEqual(sum(flt(r["qty"]) for r in rows if r["layer"] == DRIVER), 8)
		self.assertEqual({(r["customer"], r["item_code"]) for r in rows}, {(buyer, self.month.name("H0015"))})

	def test_a_month_without_entries(self):
		answer = self.read(start="2027-06-01", end="2027-06-30")
		self.assertEqual((answer["status"], answer["rows"]), ("EMPTY", []))

	def test_a_linked_cost_explains_its_posting(self):
		rows = self.read()["rows"]
		(bill,) = [
			row for row in rows if row["account"] == self.month.account("Freight") and row["layer"] == POSTING
		]
		shares = [row for row in rows if row["parent_key"] == bill["source_key"]]
		self.assertEqual({row["layer"] for row in shares}, {ATTRIBUTION})
		self.assertEqual((total([bill]), total(shares), bill["coverage"]), (-10000, -10000, "DIVIDED"))
		self.assertEqual({row["receiving_cost_center"] for row in shares}, {self.month.center("7101")})
		self.assertEqual({row["original_cost_center"] for row in shares}, {self.month.center("3001")})

	def test_rows_of_an_invoice_that_the_ledger_merged(self):
		buyer = self.month.name("NILE")
		service = [sales.item(f"{PREFIX}Service {n}", stock=0) for n in (1, 2)]
		doc = sales.invoice(
			COMPANY, "2027-01-20", buyer, [(service[0], 1, 70), (service[1], 1, 30)], CENTERS["7101"]
		)
		rows = [r for r in self.read()["rows"] if r["source_name"] == doc.name and r["layer"] == POSTING]
		self.assertEqual(len({row["gl_entry"] for row in rows}), 1)
		self.assertEqual(
			{row["item_code"]: row["signed_base_amount"] for row in rows}, {service[0]: 70, service[1]: 30}
		)

	def test_what_nobody_took_stays_once(self):
		"""60 of 100 linked to a sale: 40 is left on its center, and the original is not beside its shares."""
		bill = sales.bill(
			COMPANY, "2027-01-29", f"{PREFIX}Carrier", f"{PREFIX}Late", 100, "Freight Out", CENTERS["3001"]
		)
		sales.link(bill, self.month.invoices["H0015", "NILE"], share=60)
		rows = [row for row in self.read(AFTER)["rows"] if row["source_name"] == bill.name]
		self.assertEqual(
			{row["coverage"]: row["signed_base_amount"] for row in rows},
			{"COMPLETE": -60, "UNALLOCATED": -40},
		)
		self.assertEqual(total(self.read()["rows"], source_name=bill.name, layer=POSTING), -100)

	# what is asked for

	def test_which_runs(self):
		run = self.run_administration()
		every = self.read(AFTER)
		self.assertEqual(self.read(AFTER, run_ids=[run.name])["fingerprint"], every["fingerprint"])
		none = self.read(AFTER, run_ids=[])
		self.assertEqual(self.centers(none["rows"], "receiving_cost_center")["2001"], -6000)
		self.assertIn("PARTIAL_RUNS", self.codes(none))
		for wrong in ("no such run", 5):
			with self.assertRaisesRegex(frappe.ValidationError, "Not an applied allocation run"):
				self.read(AFTER, run_ids=[run.name, wrong])
		run.cancel()
		with self.assertRaisesRegex(frappe.ValidationError, "Not an applied allocation run"):
			self.read(AFTER, run_ids=[run.name])

	def test_part_of_a_month(self):
		"""A run is of its whole period: it is not cut, and the ledger's days are read as they are."""
		self.run_administration()
		part = self.read(AFTER, start="2027-01-20")
		self.assertIn("CUT_RUNS", self.codes(part))
		self.assertEqual(total(part["rows"]), -30000 - 14000 - 6000)
		self.assertEqual(self.centers(part["rows"], "receiving_cost_center")["2001"], -6000)

	def test_another_language_is_the_same_result(self):
		self.run_administration()
		english = self.read(AFTER)["fingerprint"]
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)
		frappe.local.lang = "ar"
		self.assertEqual(self.read(AFTER)["fingerprint"], english)

	def test_a_finance_book(self):
		"""1,000 of every book, 200 of the default one and 500 of another: 1,200 or 1,500. A run that took entries of
		the default book is left out beside the other one as a whole, and named; one of general entries stays."""
		books = [sales.master("Finance Book", f"{PREFIX}{n}", finance_book_name=f"{PREFIX}{n}") for n in "AB"]
		frappe.db.set_value("Company", COMPANY, "default_finance_book", books[0])
		frappe.clear_document_cache("Company", COMPANY)
		self.addCleanup(frappe.clear_document_cache, "Company", COMPANY)
		account, center = f"Telephone Expenses - {ABBR}", self.month.center("2001")
		for amount, book in ((1000, None), (200, books[0]), (500, books[1])):
			frappe.get_doc(
				doctype="Journal Entry",
				company=COMPANY,
				posting_date="2027-01-26",
				finance_book=book,
				accounts=[
					{"account": account, "debit_in_account_currency": amount, "cost_center": center},
					{"account": f"Cash - {ABBR}", "credit_in_account_currency": amount},
				],
			).insert().submit()
		step = {"source": CENTERS["2001"], "account": "Telephone Expenses", "method": "Equal Parts"}
		cycle = demo.cycle(COMPANY, f"{PREFIX}book", [step], [(1, CENTERS["3001"], {})])
		phones = frappe.get_doc("Allocation Run", start(cycle.name, **training.JAN)).submit()
		self.run_administration()
		self.assertEqual(phones.moved, 1200)
		for options, amount, moved in (
			({}, -1200, True),
			({"finance_book": books[0]}, -1200, True),
			({"finance_book": books[1], "include_default_book_entries": False}, -1500, False),
		):
			answer = self.read(AFTER, **options)
			rows = [row for row in answer["rows"] if row["account"] == account]
			self.assertEqual(total(rows), amount, options)
			self.assertEqual(
				total(rows, receiving_cost_center=self.month.center("3001")), amount if moved else 0
			)
			self.assertEqual("OTHER_BOOK" in self.codes(answer), not moved)
			self.assertEqual(len(answer["allocations"]), 1 + moved)

	def test_a_ledger_that_changed_after_the_run(self):
		self.run_administration()
		self.month.administration.reload()
		self.month.administration.cancel()
		answer = self.read(AFTER)
		self.assertEqual(answer["status"], "PARTIAL")
		self.assertIn("CHANGED_RUNS", self.codes(answer))
		self.assertEqual(total(answer["rows"]), 42000)

	def test_sales_without_a_channel_are_counted(self):
		sales.invoice(
			COMPANY,
			"2027-01-20",
			self.month.name("NILE"),
			[(self.month.name("H0015"), 1, 40000)],
			CENTERS["7101"],
		)
		(issue,) = [i for i in self.read()["issues"] if i["code"] == "CHANNEL_MISSING"]
		self.assertIn("4 of 5 sales rows name their channel, 80.0%", issue["message"])

	# who asks

	def user(self, *limits, roles=("Accounts User",)):
		name = f"actual.{frappe.generate_hash(length=6)}@example.com"
		doc = frappe.get_doc(doctype="User", email=name, first_name="Actual", send_welcome_email=0).insert()
		doc.add_roles(*roles)
		for kind, value in limits:
			demo.permit(name, kind, value)
		frappe.clear_cache(user=name)
		frappe.set_user(name)

	def test_one_customer(self):
		self.run_administration()
		self.user(("Customer", self.month.name("SAFA")))
		for view in (ORIGINAL, AFTER):
			answer = self.read(view)
			self.assertEqual((answer["status"], answer["allocations"]), ("PARTIAL", []))
			self.assertIn("RESTRICTED", self.codes(answer))
			self.assertNotIn(self.month.name("NILE"), frappe.as_json(answer))
			self.assertFalse(
				[
					r
					for r in answer["rows"]
					if r["layer"] == POSTING and r["account"] == self.month.account("Freight")
				]
			)
		cells = {item: total(answer["rows"], item_code=self.month.name(item)) for item in ("H0015", "H1029")}
		self.assertEqual(cells, {"H0015": 7125, "H1029": 5250})

	def test_one_cost_center(self):
		self.user(("Cost Center", self.month.center("7101")))
		answer = self.read()
		self.assertIn("RESTRICTED", self.codes(answer))
		self.assertEqual({r["original_cost_center"] for r in answer["rows"]}, {self.month.center("7101")})

	def test_another_company_and_no_role(self):
		self.user(("Company", frappe.db.get_value("Company", {"name": ("!=", COMPANY)})))
		self.assertRaises(frappe.PermissionError, self.read)
		frappe.set_user("Administrator")
		self.user(roles=("Sales User",))
		self.assertRaises(frappe.PermissionError, self.read)
