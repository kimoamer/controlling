"""The January 2027 sample of plan v4 and its case C02-b: local and export sales, and whose customers a channel's
freight belongs to. Real documents on a site, rolled back at the end.

Sales of 650,000, goods of 400,000 and freight of 100,000 that ERPNext splits 60 / 40: an operating profit of 150,000."""

import csv
import io
import json
from unittest.mock import patch

import frappe
import openpyxl
from frappe.api import handle
from frappe.utils import flt, set_request

from controlling.tests import channels, demo, sales
from controlling.tests.channels import EXPORT, FREIGHT, LOCAL, NILE, SAFA, SHIPPING, WAHA, A, B, C
from controlling.tests.test_epm_january import NONE, January

OWN = "Source Cost Center Sales"
# local freight of A, 36,000, when the export customer buys it too: by all the sales, and by the local ones
GENERAL = {NILE: 20250, SAFA: 6750, WAHA: 9000}
ONLY_LOCAL = {NILE: 27000, SAFA: 9000}


class Channels(January):
	month, shared = channels.JAN, False

	@classmethod
	def setUpClass(cls):
		super(January, cls).setUpClass()  # the companies of the factory's January are not needed
		cls.company = channels.build(cls.title, cls.abbr, cls.shared)

	def policy(self, title="policy", **fields):
		return channels.policy(self.company, f"_Test Ch {title}", **fields)

	def of_ledger(self):
		"""{(center, account): amount} of Profit and Loss, from the ledger itself."""
		return dict(
			((center, account), amount)
			for center, account, amount in frappe.db.sql(
				"""select g.cost_center, g.account, sum(g.debit - g.credit) from `tabGL Entry` g
				join `tabAccount` a on a.name = g.account where g.company = %s and g.is_cancelled = 0
				and a.report_type = 'Profit and Loss' and g.posting_date between %s and %s group by 1, 2""",
				(self.company, self.month["from_date"], self.month["to_date"]),
			)
		)

	def after(self):
		"""{(center, account): (ledger, after allocation)} of Cost After Allocation. Its ledger is always the ledger."""
		rows, _note = self.report(
			"Cost After Allocation", view="Cost Centers and Accounts", statement="Profit and Loss"
		)
		found = {(row.cost_center, row.account): (row.ledger, row.result) for row in rows}
		self.assertEqual({key: ledger for key, (ledger, _r) in found.items() if ledger}, self.of_ledger())
		return found

	def download(self, name, kind="CSV", **filters):
		"""The rows of the file the Export button sends: the request of the browser, and the file read back."""
		response = self.call(
			"frappe.desk.query_report.export_query",
			report_name=name,
			file_format_type=kind,
			filters=json.dumps({"company": self.company, **self.month, **filters}),
			visible_idx="[]",
			custom_columns="[]",
		)
		extension = "csv" if kind == "CSV" else "xlsx"
		self.assertIn(f"{name}.{extension}", response.headers["Content-Disposition"])
		return self.rows_of(response, kind)

	def rows_of(self, response, kind="CSV"):
		if kind == "CSV":
			head, *rows = csv.reader(io.StringIO(response.data.decode()))
		else:
			sheet = openpyxl.load_workbook(io.BytesIO(response.data)).active
			head, *rows = sheet.iter_rows(values_only=True)
		return [frappe._dict(zip(head, row, strict=True)) for row in rows]

	def call(self, method, **form):
		"""A request as the site answers it, by the user of the moment; only the sign-in is left out."""
		before = {key: getattr(frappe.local, key, None) for key in ("request", "form_dict", "response")}
		try:
			set_request(method="POST", path=f"/api/method/{method}")
			frappe.local.form_dict, frappe.local.response = frappe._dict(form), frappe._dict(docs=[])
			return handle(frappe.local.request)
		finally:
			for key, value in before.items():
				setattr(frappe.local, key, value)

	def spend(self, center, amount, date="2027-01-29", account="Marketing Expenses", **fields):
		return demo.journal(self.company, date, account, {center: amount}, **fields)

	def center(self, title, parent=None, is_group=0):
		top = self.full(parent or self.company)
		return frappe.get_doc(
			doctype="Cost Center",
			cost_center_name=title,
			company=self.company,
			parent_cost_center=top,
			is_group=is_group,
		).insert()

	def customers(self, run, sequence=10, item=A):
		"""{customer: amount} of one product in one step."""
		return {
			row.customer: row.amount
			for row in run.customer_shares
			if row.sequence == sequence and row.item == item
		}


class TestSample(Channels):
	title, abbr = "_Test Channels", "TCHN"

	def test_c01a_a_split_is_proven_and_used_when_chosen(self):
		rows, _note = self.report(
			"Cost Center and Statement Coverage", view="Lines", statement="Profit and Loss"
		)
		freight = {
			row.cost_center.split(" - ")[0]: (
				row.debit,
				"GL_SPLIT_CONFIRMED" in row.reasons,
				row.allocated_from,
			)
			for row in rows
			if row.account == self.full(FREIGHT)
		}
		shipping = self.full(SHIPPING)
		self.assertEqual(freight, {LOCAL: (60000, True, shipping), EXPORT: (40000, True, shipping)})
		books = self.books()
		run = self.preview(self.policy("closed", include_ledger_allocated=0))
		self.assertEqual([(s.ledger_allocated, s.pool) for s in run.segments], [(60000, 0), (40000, 0)])
		self.assertEqual((run.status, run.moved), ("Blocked", 0))
		run = self.preview(self.policy("open"))
		self.assertEqual([(s.ledger_allocated, s.pool) for s in run.segments], [(0, 60000), (0, 40000)])
		self.assertEqual(self.books(), books)

	def test_sample_with_settings_only(self):
		"""Every figure of the plan's tables, then the same books after the preview, the approval and the reversal."""
		books = self.books()
		run = self.preview(self.policy())
		self.assertEqual((run.status, run.problems), ("Preview", ""))
		self.assertEqual({s.target: s.amount for s in run.shares}, {A: 36000, B: 24000, C: 40000})
		freight = {(A, NILE): 27000, (A, SAFA): 9000, (B, NILE): 24000, (C, WAHA): 40000}
		self.assertEqual(self.pairs(run), freight)
		self.assertEqual(self.books(), books)
		# 335,000 less 215,000 of goods; 75,000 less 45,000; 240,000 less 140,000; and the freight is nobody's yet
		self.assertEqual(self.profit("Customer"), {NILE: 120000, SAFA: 30000, WAHA: 100000, NONE: -100000})

		run.submit()
		self.assertEqual((run.status, self.books()), ("In Effect", books))
		net = frappe.db.sql(
			"""select sequence, sum(amount), sum(if(amount < 0, amount, 0)) from `tabManagement Accounting Line Item`
			where allocation_run = %s group by sequence order by sequence""",
			run.name,
		)
		self.assertEqual(net, ((10, 0, -60000), (20, 0, -40000)))
		lines = frappe.get_all(
			"Management Accounting Line Item",
			{"allocation_run": run.name, "amount": (">", 0)},
			["account", "cost_center", "holder_type", "holder", "customer", "amount"],
		)
		self.assertEqual({(line.holder, line.customer): line.amount for line in lines}, freight)
		self.assertEqual(
			{(line.account, line.cost_center, line.holder_type) for line in lines},
			{(self.full(FREIGHT), self.full(center), "Item") for center in (LOCAL, EXPORT)},
		)

		self.assertEqual(self.profit("Customer"), {NILE: 69000, SAFA: 21000, WAHA: 60000})
		self.assertEqual(self.profit("Cost Center"), {LOCAL: 90000, EXPORT: 60000})
		for first, second in (("Customer", "Item"), ("Item", "Customer")):
			rows, _note = self.report(
				"Sales Profitability", basis="Posting Period", group_by=first, then_by=second
			)
			found = {
				(row[f"key_{1 + (first == 'Customer')}"], row[f"key_{1 + (first == 'Item')}"]): (
					row.net,
					row.cogs,
					row.freight,
					row.profit,
				)
				for row in rows
				if not row.is_total
			}
			self.assertEqual(
				found,
				{
					(A, NILE): (225000, 135000, 27000, 63000),
					(A, SAFA): (75000, 45000, 9000, 21000),
					(B, NILE): (110000, 80000, 24000, 6000),
					(C, WAHA): (240000, 140000, 40000, 60000),
				},
			)
		# every center keeps the cost it explains
		self.assertEqual(self.after(), {key: (cost, cost) for key, cost in self.of_ledger().items()})

		run.reload().cancel()
		self.assertEqual((run.status, self.books()), ("Reversed", books))
		self.assertEqual(self.profit("Customer")[NONE], -100000)

	def test_the_same_without_financial_budget(self):
		"""Case G03, simulated: the app asks which apps are installed, and is told there is no Financial Budget. A site
		that never had it is not the same proof."""
		apps = [app for app in frappe.get_installed_apps() if app != "financial_budget"]
		with patch.object(frappe, "get_installed_apps", return_value=apps):
			self.test_sample_with_settings_only()


class TestOneProductInTwoChannels(Channels):
	"""Case C02-b: the export customer buys the product the local channel sells, for 100,000."""

	title, abbr, shared = "_Test Channels Shared", "TCHX", True

	def restricted(self, title="restricted", **fields):
		return self.policy(title, customer_allocation_scope=OWN, **fields)

	def sell(self, buyer, quantity, center, code=A, **fields):
		"""Money only, without the goods."""
		rows = [(code, quantity, fields.pop("rate", 1000))]
		date = fields.pop("date", "2027-01-20")
		return sales.invoice(self.company, date, sales.customer(buyer), rows, center, **fields)

	def test_all_company_sales(self):
		"""What a cycle of 0.9.0 does, and still does unless the policy says otherwise."""
		for i, scope in enumerate((None, "All Company Sales")):
			run = self.preview(self.policy(f"general {i}", customer_allocation_scope=scope))
			self.assertEqual(self.customers(run), GENERAL)
			self.assertEqual((run.review_notes, run.segments[0].customer_allocation_scope), ("", None))

	def test_only_the_customers_of_the_channel(self):
		"""The item's 36,000 are the same; no part of them is the export customer's, before and after approval."""
		books = self.books()
		run = self.preview(self.restricted())
		self.assertEqual(self.customers(run), ONLY_LOCAL)
		self.assertEqual(self.customers(run, 20, C), {WAHA: 40000})
		self.assertEqual({s.target: s.amount for s in run.shares}, {A: 36000, B: 24000, C: 40000})
		# the preview says what decided it and what it left out, and names no customer of the other channel
		self.assertEqual(run.segments[0].customer_allocation_scope, OWN)
		self.assertIn(f"by Net Amount, of the sales on {self.full(LOCAL)}", run.review_notes)
		self.assertIn(
			f"Segment 10: sold on other cost centers, and not counted: {A} 100,000.00.", run.review_notes
		)
		self.assertNotIn(WAHA, run.review_notes)
		run.submit()
		freight = {NILE: 51000, SAFA: 9000, WAHA: 40000}
		self.assertEqual(self.profit("Customer", "freight"), freight)
		self.assertEqual(self.profit("Cost Center", "freight"), {LOCAL: 60000, EXPORT: 40000})
		self.assertEqual(self.books(), books)
		run.reload().cancel()
		self.assertEqual(self.profit("Customer", "freight"), {NILE: 0, SAFA: 0, WAHA: 0, NONE: 100000})
		self.assertEqual(self.books(), books)

	def test_each_step_by_itself_in_any_order(self):
		"""A in both steps: local freight for its local customers, export freight for the export one. The customer's
		total is 40,000 either way, so each share is followed: the preview, the lines, the report and the reversal."""
		shares = {
			(LOCAL, A, NILE): 27000,
			(LOCAL, A, SAFA): 9000,
			(LOCAL, B, NILE): 24000,
			(EXPORT, A, WAHA): 10000,
			(EXPORT, C, WAHA): 30000,
		}
		pairs = {(item, buyer): amount for (_center, item, buyer), amount in shares.items()}
		by_center = {(self.full(center), item): 0 for center, item, _buyer in shares}
		for (center, item, _buyer), amount in shares.items():
			by_center[self.full(center), item] += amount
		books = self.books()
		unattributed = {(NONE, NONE): 100000}
		self.assertEqual(self.freight("Item", "Customer"), unattributed)
		for first, second in ((10, 20), (20, 10)):
			targets = [
				(first, A, {"value": 60}),
				(first, B, {"value": 40}),
				(second, A, {"value": 25}),
				(second, C, {"value": 75}),
			]
			run = self.preview(self.restricted(f"order {first}", first=first, second=second, targets=targets))
			center = {first: LOCAL, second: EXPORT}
			self.assertEqual(
				{(center[r.sequence], r.item, r.customer): r.amount for r in run.customer_shares}, shares
			)
			self.assertEqual(self.freight("Item", "Customer"), unattributed)  # a preview gives nothing yet
			run.submit()
			self.assertEqual(
				{
					(
						line.cost_center.removesuffix(f" - {self.abbr}"),
						line.holder,
						line.customer,
					): line.amount
					for line in self.lines(run)
					if line.amount > 0
				},
				shares,
			)
			self.assertEqual(self.freight("Item", "Customer"), pairs)
			self.assertEqual(self.freight("Cost Center", "Item"), by_center)
			self.assertEqual(
				self.profit("Customer"), {NILE: 69000, SAFA: 21000, WAHA: 100000}
			)  # 190,000: sales of 750,000, goods of 460,000 and freight of 100,000
			self.assertEqual(self.books(), books)
			run.reload().cancel()
			self.assertEqual(self.freight("Item", "Customer"), unattributed)
			self.assertEqual(self.books(), books)

	def freight(self, first, second):
		rows, _note = self.report(
			"Sales Profitability", basis="Posting Period", group_by=first, then_by=second
		)
		return {(row.key_1, row.key_2): row.freight for row in rows if row.freight and not row.is_total}

	def lines(self, run):
		return frappe.get_all(
			"Management Accounting Line Item",
			{"allocation_run": run.name},
			["sequence", "account", "cost_center", "holder_type", "holder", "customer", "amount"],
			order_by="sequence, amount",
		)

	def test_an_invoice_of_two_channels(self):
		"""Each row counts on its own cost center, whatever the head of the invoice says."""
		doc = self.sell(NILE, 75, LOCAL, submit=False, cost_center=self.full(EXPORT))
		doc.append("items", {"item_code": A, "qty": 50, "rate": 1000, "cost_center": self.full(EXPORT)})
		doc.save().submit()
		run = self.preview(self.restricted())
		self.assertEqual(self.customers(run), {NILE: 28800, SAFA: 7200})  # 300 and 75
		self.assertIn(f"{A} 150,000.00", run.review_notes)
		run = self.preview(self.policy())
		self.assertEqual(sum(row.basis for row in run.customer_shares if row.item == A), 525000)

	def test_by_quantity(self):
		"""15 boxes are 75 pieces: the stock unit counts, and only on the channel's rows."""
		item = frappe.get_doc("Item", A)
		item.append("uoms", {"uom": "Box", "conversion_factor": 5})
		item.save()
		doc = self.sell(SAFA, 15, LOCAL, submit=False)
		doc.items[0].update({"uom": "Box", "conversion_factor": 5})
		doc.save().submit()
		run = self.preview(self.restricted(customer_basis="Quantity"))
		self.assertEqual(self.customers(run), {NILE: 21600, SAFA: 14400})  # 225 and 75 + 75
		self.assertIn(f"{A} 100.00", run.review_notes)

	def test_cost_center_without_sales(self):
		"""The cost sits on a center that sells nothing. Its customers are not guessed from the whole company; the
		policy can bring the cost to the channel first. The ledger keeps it where it was posted at every stage."""
		self.center("Trucks")
		quiet = self.books()
		voucher = self.spend("Trucks", 1000)
		books = self.books()
		new = set(books["GL Entry"]) - set(quiet["GL Entry"])
		self.assertEqual((len(new), books["Stock Ledger Entry"]), (2, quiet["Stock Ledger Entry"]))
		self.assertEqual(
			frappe.get_all(
				"GL Entry",
				{"voucher_no": voucher.name, "debit": (">", 0)},
				["account", "cost_center", "finance_book", "account_currency", "debit"],
				as_list=True,
			),
			((self.full("Marketing Expenses"), self.full("Trucks"), None, "EGP", 1000),),
		)
		step = {"account": "Marketing Expenses", "method": "Equal Parts", "target_type": "Item"}
		step.update(customer_basis="Net Amount", customer_allocation_scope=OWN)
		posted = {"Trucks": (1000, 1000), LOCAL: (0, 0)}  # {center: (ledger, after allocation)}
		self.assertEqual(self.campaign(), (posted, {NONE: 1000}))

		# the item alone: no customer in the preview, in what is applied, or in the report
		run = self.preview(
			demo.cycle(self.company, "_Test Ch trucks", [{"source": "Trucks", **step}], [(1, A, {})])
		)
		self.assertEqual(self.customers(run, 1), {None: 1000})
		self.assertIn("no customer bought these items", run.review_notes)
		run.submit()
		self.assertEqual(self.campaign(), (posted, {NONE: 1000}))
		self.assertEqual(self.profit("Item", "overhead")[A], 1000)
		self.assertEqual(self.books(), books)
		run.reload().cancel()

		steps = [
			{"source": "Trucks", "account": "Marketing Expenses", "method": "Equal Parts"},
			{"source": LOCAL, "take_from": "Earlier Segments", **step},
		]
		cycle = demo.cycle(self.company, "_Test Ch trucks local", steps, [(1, LOCAL, {}), (2, A, {})])
		run = self.preview(cycle)
		self.assertEqual(self.customers(run, 2), {NILE: 750, SAFA: 250})
		self.assertEqual(self.campaign(), (posted, {NONE: 1000}))  # expected by the preview, not in effect
		run.submit()
		trucks, local = self.full("Trucks"), self.full(LOCAL)
		self.assertEqual(
			[(r.sequence, r.cost_center, r.holder, r.customer, r.amount) for r in self.lines(run)],
			[
				(1, trucks, trucks, None, -1000),
				(1, local, local, None, 1000),
				(2, local, local, None, -1000),
				(2, local, A, SAFA, 250),
				(2, local, A, NILE, 750),
			],
		)
		moved = {"Trucks": (1000, 0), LOCAL: (0, 1000)}
		self.assertEqual(self.campaign(), (moved, {NILE: 750, SAFA: 250}))
		self.assertEqual(self.books(), books)
		run.reload().cancel()
		self.assertEqual(self.campaign(), (posted, {NONE: 1000}))
		self.assertEqual(self.books(), books)

	def campaign(self):
		"""({center: (ledger, after allocation)}, {customer: cost}) of the campaign, on the screen and in the file."""
		account, centers = self.full("Marketing Expenses"), ("Trucks", LOCAL)
		found = self.after()
		screen = {center: found.get((self.full(center), account), (0, 0)) for center in centers}
		file = {center: (0, 0) for center in centers}
		for row in self.download("Cost After Allocation", view="Cost Centers and Accounts"):
			if row.Account == account:
				file[row["Cost Center"].removesuffix(f" - {self.abbr}")] = (
					flt(row.Ledger),
					flt(row["After Allocation"]),
				)
		self.assertEqual(file, screen)
		shares = {buyer: cost for buyer, cost in self.profit("Customer", "overhead").items() if cost}
		exported = self.download("Sales Profitability", basis="Posting Period", group_by="Customer")
		self.assertEqual(
			{r.Customer: flt(r["Overhead and Other"]) for r in exported if flt(r["Overhead and Other"])},
			{**shares, "Total": 1000},
		)
		return screen, shares

	def test_group_and_the_center_under_it(self):
		"""A group is one channel: every sale under it once. One of its centers is only that center."""
		self.center("Domestic", is_group=1)
		for title in ("Cairo", "Delta"):
			self.center(title, "Domestic")
		self.spend("Cairo", 900)
		self.sell(NILE, 20, "Cairo")
		self.sell(SAFA, 10, "Delta")
		step = {"account": "Marketing Expenses", "method": "Equal Parts", "target_type": "Item"}
		step.update(customer_basis="Net Amount", customer_allocation_scope=OWN)
		for source, shares in (("Domestic", {NILE: 600, SAFA: 300}), ("Cairo", {NILE: 900})):
			cycle = demo.cycle(self.company, f"_Test Ch {source}", [{"source": source, **step}], [(1, A, {})])
			self.assertEqual(self.customers(self.preview(cycle), 1), shares)

	def test_returns_count_where_the_goods_were_sold(self):
		"""Safa returns 25 of its 75, and the credit note was booked on the export center."""
		sold = frappe.get_doc("Sales Invoice", {"company": self.company, "customer": SAFA})
		back = sales.give_back(sold, "2027-01-25", {1: 25})
		row = back.items[0].name
		cycle = self.restricted()
		wanted = {NILE: 29454.55, SAFA: 6545.45}  # 225 and 50 of 36,000
		for center, noted in ((self.full(LOCAL), False), (self.full(EXPORT), True), (None, False)):
			frappe.db.set_value("Sales Invoice Item", row, "cost_center", center)
			run = self.preview(cycle)
			self.assertEqual(self.customers(run), wanted, center)
			self.assertEqual(back.name in run.review_notes, noted, center)
			run.delete()

		# a credit note of its own says itself where it belongs
		self.sell(NILE, -25, EXPORT, is_return=1)
		self.assertEqual(self.customers(self.preview(cycle)), wanted)
		self.sell(NILE, -25, LOCAL, is_return=1)
		self.assertEqual(self.customers(self.preview(cycle)), {NILE: 28800, SAFA: 7200})  # 200 and 50

	def test_more_returned_than_sold(self):
		"""Safa bought in December and returned in January: it takes none, and what is left goes to who bought."""
		old = self.sell(SAFA, 100, LOCAL, date="2026-12-20")
		sales.give_back(old, "2027-01-25", {1: 100})
		run = self.preview(self.restricted())
		self.assertEqual(self.customers(run), {NILE: 36000, SAFA: 0})
		self.assertIn(f"these customers take none of the item: {A} / {SAFA}", run.review_notes)
		# nobody is left: the item keeps its share, and the export customer does not fill the place
		sold = frappe.get_doc(
			"Sales Invoice", {"company": self.company, "customer": NILE, "net_total": 225000}
		)
		sales.give_back(sold, "2027-01-26", {1: 225})
		run = self.preview(self.restricted("nobody"))
		self.assertEqual(self.customers(run), {None: 36000})
		self.assertEqual((run.status, run.moved), ("Preview", 100000))
		self.assertEqual(self.customers(self.preview(self.policy("all"))), {NILE: 0, SAFA: 0, WAHA: 36000})

	def test_a_sale_nobody_can_place(self):
		"""A row without a cost center, as older data may have: A keeps its share without customers, B and C do not
		wait for it, and the invoice is named. The general scope does not need the center."""
		row, invoice = frappe.db.get_value(
			"Sales Invoice Item",
			{"item_code": A, "cost_center": self.full(LOCAL), "qty": 75, "docstatus": 1},
			["name", "parent"],
		)
		cycle = self.restricted()
		for center in (None, "Main - _TC", self.full("No Such Center")):
			frappe.db.set_value("Sales Invoice Item", row, "cost_center", center)
			run = self.preview(cycle)
			self.assertEqual(self.customers(run), {None: 36000})
			self.assertEqual(
				(self.customers(run, 10, B), self.customers(run, 20, C)), ({NILE: 24000}, {WAHA: 40000})
			)
			self.assertIn(f"{A} ({invoice})", run.review_notes)
			self.assertNotIn("no customer bought", run.review_notes)
			run.delete()
		self.assertEqual(self.customers(self.preview(self.policy())), GENERAL)

	def test_no_coin_is_lost(self):
		self.sell(SAFA, 1, LOCAL, rate=333.33)
		self.sell(WAHA, 1, LOCAL, rate=0.07)
		self.spend(LOCAL, 100.01, account=FREIGHT)
		self.spend(LOCAL, -33.34, account=FREIGHT)
		run = self.preview(self.restricted()).submit()
		for share in run.shares:
			parts = [row.amount for row in run.customer_shares if row.item == share.target]
			self.assertEqual(flt(sum(parts), 2), share.amount)
			self.assertGreaterEqual(min(parts), 0)
		self.assertEqual(flt(sum(s.amount for s in run.shares), 2), 100066.67)
		self.assertEqual(set(self.profit("Customer", "freight")), {NILE, SAFA, WAHA})

	def test_what_changes_after_the_preview_stops_the_approval(self):
		"""A sale of the channel, one that moved to another channel, and one that is only named as left out."""
		run = self.preview(self.restricted())
		row = frappe.db.get_value("Sales Invoice Item", {"item_code": A, "qty": 75, "docstatus": 1})
		for change in (
			lambda: self.sell(NILE, 1, LOCAL),
			lambda: frappe.db.set_value("Sales Invoice Item", row, "cost_center", self.full(EXPORT)),
			lambda: self.sell(WAHA, 1, EXPORT),
		):
			change()
			self.assertRaisesRegex(frappe.ValidationError, "changed since this preview", run.submit)
			run.reload()
			run.refresh_preview()
		run.submit()
		self.assertEqual(self.customers(run), {NILE: 36000})

	def test_prepared_in_one_language_and_approved_in_another(self):
		"""The notes are part of what is approved, in the language they were read in: another one is not a change."""
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)
		frappe.local.lang = "en"
		run = self.preview(self.restricted())
		notes = run.review_notes
		self.assertIn("of the sales on", notes)
		frappe.local.lang = "ar"
		run.reload().submit()
		self.assertEqual((run.status, run.review_notes, frappe.local.lang), ("In Effect", notes, "ar"))

	def test_the_setting_goes_with_what_it_needs(self):
		steps = [
			{"source": LOCAL, "account": FREIGHT, "method": "Equal Parts", "target_type": "Item"},
			{
				"source_type": "Item",
				"source": A,
				"take_from": "Earlier Segments",
				"method": "Equal Parts",
				"target_type": "Item",
				"customer_basis": "Quantity",
				"customer_allocation_scope": OWN,
			},
		]
		targets = [(1, A, {}), (2, B, {})]
		with self.assertRaisesRegex(frappe.ValidationError, "is not a cost center"):
			demo.cycle(self.company, "_Test Ch item", steps, targets)
		steps[1]["customer_basis"] = None
		cycle = demo.cycle(self.company, "_Test Ch item", steps, targets)
		self.assertFalse(cycle.segments[1].customer_allocation_scope)
		# a later step cannot take on what is already divided among customers, in this scope too
		steps[0].update(customer_basis="Quantity", customer_allocation_scope=OWN)
		with self.assertRaisesRegex(frappe.ValidationError, "among customers"):
			demo.cycle(self.company, "_Test Ch further", steps, targets)

	def test_a_new_revision_leaves_the_applied_run(self):
		"""January was applied for the whole company. The policy changes from February; January stays as it was."""
		general = self.policy()
		january = self.preview(general).submit()
		lines = "select name, customer, amount, modified from `tabManagement Accounting Line Item` where allocation_run = %s order by name"
		before = frappe.db.sql(lines, january.name)
		copy = frappe.copy_doc(general)
		copy.update({"docstatus": 0, "replaces": general.name, "valid_from": "2027-02-01"})
		for segment in copy.segments:
			segment.customer_allocation_scope = OWN
		copy.insert().submit()
		self.assertEqual((copy.revision, str(general.reload().valid_to)), (2, "2027-01-31"))
		self.spend(SHIPPING, 1000, "2027-02-10", FREIGHT)
		for buyer, center in ((NILE, LOCAL), (WAHA, EXPORT)):
			self.sell(buyer, 10, center, date="2027-02-11")
		run = self.preview(copy, {"from_date": "2027-02-01", "to_date": "2027-02-28"}).submit()
		self.assertEqual(self.customers(run), {NILE: 360})
		january.reload()
		self.assertEqual((january.status, self.customers(january)), ("In Effect", GENERAL))
		self.assertEqual(frappe.db.sql(lines, january.name), before)

	def test_a_user_of_one_customer(self):
		"""No preview from part of the sales, and nothing of the other customers in the lines, the run or the export."""
		run = self.preview(self.restricted()).submit()
		email = f"{frappe.generate_hash(length=10)}@example.com"
		user = frappe.get_doc(doctype="User", email=email, first_name="Channels", send_welcome_email=0)
		user.append("roles", {"role": "Accounts User"})
		user.insert()
		frappe.get_doc(doctype="User Permission", user=email, allow="Customer", for_value=WAHA).insert()
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(email)
		self.assertFalse(frappe.has_permission("Allocation Run", doc=run.name))
		line = "Management Accounting Line Item"
		seen = frappe.get_list(
			line, {"allocation_run": run.name}, ["customer", "sum(amount) as amount"], group_by="customer"
		)
		self.assertEqual({row.customer: row.amount for row in seen if row.customer}, {WAHA: 40000})
		rows, note = self.report("Sales Profitability", basis="Posting Period", group_by="Customer")
		self.assertFalse({NILE, SAFA} & {row.key_1 for row in rows})
		self.assertIn("not the whole company", note)
		frappe.set_user("Administrator")
		run.reload().cancel()
		cycle = frappe.get_doc("Allocation Cycle", run.cycle)
		frappe.set_user(email)
		self.assertRaises(frappe.PermissionError, self.preview, cycle)
