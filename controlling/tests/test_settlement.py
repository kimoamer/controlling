"""Production Cost Settlement on documents of ERPNext: 400 of gas, 240 of it on 100 units made of materials of 1,000, and 60
of them sold at 20. The difference of 160 belongs to the goods: 96 to those sold and 64 to the 40 left."""

import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, now_datetime

from controlling import (
	allocation,
	cogs,
	coverage,
	monthly,
	profitability,
	settled,
	settlement,
	settlement_posting,
)
from controlling.api import epm_v1
from controlling.api.allocated_v1 import read_allocated
from controlling.controlling.report.cost_center_and_statement_coverage import (
	cost_center_and_statement_coverage as coverage_report,
)
from controlling.controlling.report.sales_profitability import sales_profitability
from controlling.controlling.report.settled_production_cost import settled_production_cost as settled_cost
from controlling.tests.settling import CHECKER, MAKER, ROLES, Factory, problems, ready


class SettlementCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.addClassCleanup(ready())

	def tearDown(self):
		frappe.db.rollback()
		frappe.set_user("Administrator")

	def refused(self, action, *words):
		with self.assertRaises((frappe.ValidationError, frappe.PermissionError)) as e:
			action()
		frappe.db.rollback()
		frappe.set_user("Administrator")
		for word in words:
			self.assertIn(word, frappe.utils.strip_html(str(e.exception)))


class TestPosting(SettlementCase):
	def test_the_example_and_back(self):
		factory = Factory().example(reclassify=True)
		self.assertEqual((factory.stock(), factory.profit()), ((40, 496), 296))
		doc = factory.settle()
		self.assertEqual(doc.status, "Completed", doc.findings)
		self.assertEqual((factory.stock(), factory.profit()), ((40, 560), 360))
		self.assertEqual(factory.balance("Cost of Goods Sold"), 744)
		self.assertEqual(factory.balance("Sales Cost Difference"), 96)
		self.assertEqual(factory.balance("Settlement Contra"), -160)
		again = [row.document for row in doc.documents]
		settlement_posting.post(doc.name)  # nothing is posted twice
		self.assertEqual([row.document for row in frappe.get_doc(doc.doctype, doc.name).documents], again)
		doc = factory.reverse(doc)
		self.assertEqual((doc.status, doc.docstatus), ("Reversed", 2), doc.findings)
		self.assertEqual((factory.stock(), factory.profit()), ((40, 496), 296))

	def test_goods_in_batches_of_one_value(self):
		factory = Factory(batches=True)
		one, other = f"{factory.abbr}-1", f"{factory.abbr}-2"
		factory.example(batches={one: 60, other: 40})
		doc = factory.settle()
		self.assertEqual(doc.status, "Completed", doc.findings)
		self.assertEqual((factory.stock(), factory.profit()), ((40, 560), 360))
		# ERPNext 15.62.0 leaves the company out of the bundle of what is there, which then gets the default one of the site
		bundles = frappe.get_all(
			"Serial and Batch Bundle",
			{"voucher_no": doc.documents[0].document},
			["type_of_transaction", "company", "docstatus"],
			order_by="type_of_transaction",
			as_list=True,
		)
		self.assertEqual(bundles, (("Inward", factory.company, 1), ("Outward", factory.company, 1)))
		doc = factory.reverse(doc)
		self.assertEqual((doc.status, factory.stock()), ("Reversed", (40, 496)), doc.findings)

	def meanwhile(self, action, *args):
		"""Somebody else does it to the end while the transaction of this test goes on. What it reads stays as it was."""
		frappe.db.get_value("Company", {}, "name")  # it begins with its first reading
		mine = frappe.local.db
		frappe.local.db = other = frappe.database.get_db(
			host=frappe.conf.db_host,
			port=frappe.conf.db_port,
			user=frappe.conf.db_name,
			password=frappe.conf.db_password,
			cur_db_name=frappe.conf.db_name,
		)
		try:
			action(*args)
			other.commit()
		finally:
			other.close()
			frappe.local.db = mine

	def test_goods_that_leave_while_their_value_changes(self):
		"""ERPNext 15.62.0 takes the value of batches, and the rate of a transfer, from what the entry read when it began. And
		it looks for the ledger line before among those of an earlier time, also if the entry had to wait for them."""
		for batches, move in ((False, "sell"), (True, "sell"), (False, "transfer")):
			for back in (False, True):
				with self.subTest(batches=batches, move=move, back=back):
					factory = Factory(batches=batches)
					batch = f"{factory.abbr}-1" if batches else None
					factory.example(batches={batch: 100} if batch else None)
					doc = factory.settle(post=back)
					before, after = (560, 496) if back else (496, 560)
					self.assertEqual(factory.stock(), (40, before))

					def leave(factory=factory, batch=batch, move=move):
						if move == "sell":
							return factory.sell(10, day="2026-04-10", batch=batch)
						row = {"item_code": factory.item, "qty": 10, "cost_center": factory.n("Main")}
						row.update(s_warehouse=factory.n("Goods A"), t_warehouse=factory.n("Goods B"))
						return factory.stock_entry("Material Transfer", "2026-04-10", "12:00:00", [row])

					waited = str(now_datetime())
					self.meanwhile(factory.reverse if back else factory.post, doc)
					with patch("frappe.model.document.now", return_value=waited):
						self.refused(leave, doc.documents[0].document, "submit it again")
					self.assertEqual(factory.stock(), (40, after))
					entry = leave()
					self.assertEqual(factory.stock(), (30, after * 3 / 4))
					if move == "transfer":
						self.assertEqual(factory.stock("Goods B"), (10, after / 4), entry.name)
					frappe.db.rollback()

	def test_an_entry_that_began_before_the_settlement_was_complete(self):
		factory = Factory().example()
		doc = factory.settle(post=False)
		self.meanwhile(factory.post, doc)
		factory.spend(50, day=25)
		frappe.db.commit()
		doc.reload()
		self.assertEqual(doc.status, "Needs Review")

	def test_another_revision_of_what_was_taken_back(self):
		"""Amended as the page does it: it brings the documents of the first one, and the policy that was replaced meanwhile."""
		factory = Factory().example()
		first = factory.reverse(factory.settle())
		self.assertEqual(first.status, "Reversed", first.findings)
		frappe.set_user(CHECKER)
		factory.policy.reload()
		factory.policy.cancel()
		policy = factory.allow()
		frappe.set_user(CHECKER)
		doc = frappe.copy_doc(first)
		doc.update({"amended_from": first.name, "docstatus": 0, "status": first.status})
		self.assertEqual(doc.documents[0].document, first.documents[0].document)
		doc.insert()
		self.assertEqual((doc.status, doc.revision, doc.policy), ("Ready", 2, policy.name), doc.problems)
		self.assertEqual([(row.document, row.status) for row in doc.documents], [(None, "Planned")])
		doc.send_for_review()
		frappe.db.commit()
		# who made this revision does not approve it either
		self.refused(lambda: factory.submit(doc), "someone else must approve")
		self.assertEqual((factory.stock(), factory.profit()), ((40, 496), 296))

	def test_people_and_the_worker_speak_different_languages(self):
		"""The one who prepares reads Arabic, the one who approves English, and the worker starts in the language of the site."""
		factory = Factory().example(reclassify=True)
		doc = factory.settle(approve=False)
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)
		prints = set()
		for lang in ("ar", "en"):
			frappe.local.lang = lang
			prints.add(settlement.compute(doc).fingerprint)
		self.assertEqual(len(prints), 1)
		frappe.local.lang = "ar"
		doc.send_for_review()
		frappe.db.commit()
		frappe.local.lang = "en"
		doc = factory.submit(doc)
		frappe.db.commit()
		frappe.set_user(CHECKER)
		frappe.local.lang = "fr"
		settlement_posting.post(doc.name)
		doc.reload()
		self.assertEqual(doc.status, "Completed", doc.findings)
		self.assertEqual(
			frappe.local.lang, frappe.translate.get_user_lang(CHECKER)
		)  # what it says is for the approver

	def test_who_prepared_does_not_approve(self):
		factory = Factory().example()
		doc = factory.settle(approve=False)
		doc.send_for_review()
		frappe.db.commit()

		def approve():
			frappe.set_user(MAKER)
			frappe.get_doc(doc.doctype, doc.name).submit()

		with self.assertRaises(frappe.PermissionError):
			approve()
		frappe.db.rollback()
		frappe.set_user("Administrator")
		# nor does the one who may approve, of what was prepared under the same name
		user = frappe.get_doc("User", MAKER)
		user.add_roles(*ROLES[CHECKER])
		try:
			self.refused(approve, "someone else must approve")
		finally:
			user.reload()
			user.remove_roles(*(set(ROLES[CHECKER]) - set(ROLES[MAKER])))
		self.assertEqual(frappe.db.count("Stock Reconciliation", {"company": factory.company}), 0)


class TestWhatIsLeftToAllocate(SettlementCase):
	"""After the settlement nothing of the 160 is free, wherever ERPNext posted the other side."""

	def cycle(self, factory, account=None, target_type="Cost Center", center="Factory"):
		target = factory.n("Kitchen") if target_type == "Cost Center" else factory.item
		return frappe.get_doc(
			doctype="Allocation Cycle",
			title=f"{factory.abbr} {frappe.generate_hash(length=4)}",
			company=factory.company,
			valid_from="2026-01-01",
			segments=[
				{
					"sequence": 1,
					"title": "Step",
					"source_type": "Cost Center",
					"source": factory.n(center),
					"account": account and factory.n(account),
					"take_from": "Ledger",
					"source_percent": 100,
					"target_type": target_type,
					"method": "Equal Parts",
				}
			],
			targets=[{"sequence": 1, "target_type": target_type, "target": target}],
		)

	def approved(self, doc):
		doc.insert()
		frappe.set_user(CHECKER)
		frappe.get_doc(doc.doctype, doc.name).submit()
		frappe.set_user("Administrator")
		return doc.reload()

	def compute(self, factory, *args, **kwargs):
		return allocation.compute(self.cycle(factory, *args, **kwargs), *factory.period.values())

	def test_nothing_is_free_after_it(self):
		factory = Factory().example()
		before = self.compute(factory, "Gas Expense", "Item").segments[0]
		self.assertEqual((before.loaded, before.pool), (240, 160))  # what a cycle would give a second time
		doc = factory.settle()
		for account in ("Gas Expense", "Overhead Applied", "Settlement Contra", None):
			for kind in ("Cost Center", "Item"):
				with self.subTest(account=account, kind=kind):
					found = self.compute(factory, account, kind)
					(segment,) = found.segments
					self.assertEqual((segment.pool, segment.allocated, found.moved), (0, 0, 0))
					self.assertEqual((segment.consumed, segment.loaded, segment.held), (0, 0, 0))
					self.assertTrue(found.nothing_to_allocate)
		(segment,) = self.compute(factory, "Gas Expense", "Item").segments
		self.assertEqual((segment.ledger, segment.settled), (400, 400))
		self.assertIn(doc.name, " ".join(self.compute(factory, "Gas Expense").review))
		factory.reverse(doc)
		again = self.compute(factory, "Gas Expense", "Item").segments[0]
		self.assertEqual((again.loaded, again.pool, again.get("settled")), (240, 160, None))

	def test_a_cost_kept_for_the_period_waits_for_its_decision(self):
		factory = Factory().example()
		doc = factory.settle(period_cost=60)
		self.assertEqual(self.compute(factory, "Gas Expense").segments[0].pool, 0)
		frappe.set_user(CHECKER)
		frappe.get_doc(doc.doctype, doc.name).release_period_cost(doc.sources[0].name, 60, "idle")
		frappe.db.commit()
		frappe.set_user("Administrator")
		for kind in ("Cost Center", "Item"):
			(segment,) = self.compute(factory, "Gas Expense", kind).segments
			self.assertEqual((segment.pool, segment.settled), (60, 340))
			self.assertEqual((segment.loaded, segment.held, segment.consumed), (0, 0, 0))
		cycle = self.approved(self.cycle(factory, "Gas Expense"))
		run = self.approved(frappe.get_doc(doctype="Allocation Run", cycle=cycle.name, **factory.period))
		self.assertEqual(run.segments[0].allocated, 60)
		self.assertEqual(self.compute(factory, "Gas Expense").segments[0].pool, 0)
		frappe.db.commit()

		def back():
			frappe.set_user(CHECKER)
			frappe.get_doc(doc.doctype, doc.name).reverse("test")

		self.refused(back, run.name)

	def test_another_account_and_another_month_are_free(self):
		factory = Factory()
		factory.spend(75, "Power Expense")
		factory.spend(30, "Gas Expense", "Kitchen")
		factory.example()
		factory.settle()
		self.assertEqual(self.compute(factory, "Power Expense").segments[0].pool, 75)
		self.assertEqual(self.compute(factory, "Gas Expense", "Item", center="Kitchen").segments[0].pool, 30)
		frappe.get_doc(
			doctype="Journal Entry",
			company=factory.company,
			posting_date="2026-04-10",
			accounts=[
				{
					"account": factory.n("Gas Expense"),
					"cost_center": factory.n("Factory"),
					"debit_in_account_currency": 50,
				},
				{"account": factory.n("Cash"), "credit_in_account_currency": 50},
			],
		).insert().submit()
		(april,) = allocation.compute(self.cycle(factory, "Gas Expense"), "2026-04-01", "2026-04-30").segments
		self.assertEqual((april.pool, april.get("settled")), (50, None))

	def test_a_settled_cost_cannot_be_settled_after_a_run(self):
		factory = Factory().example()
		cycle = self.approved(self.cycle(factory, "Gas Expense"))
		run = self.approved(frappe.get_doc(doctype="Allocation Run", cycle=cycle.name, **factory.period))
		frappe.db.commit()
		doc = factory.settle(approve=False)
		self.assertIn("ALLOCATED", problems(doc))
		self.assertIn(run.name, doc.problems)
		self.refused(doc.send_for_review)

	def test_the_monthly_sheet(self):
		factory = Factory().example()
		doc = factory.settle()
		sheet = frappe.get_doc(
			doctype="Monthly Cost Allocation",
			company=factory.company,
			account=factory.n("Gas Expense"),
			**factory.period,
		)
		(row,) = monthly.calculate(sheet).sources()
		self.assertEqual((row["amount"], row["moved"], row["settled"], row["open_amount"]), (400, 0, 400, 0))
		self.assertEqual(row["status"], "Settled")
		sheet.append(
			"details",
			{
				"row_id": "1",
				"expense_account": factory.n("Gas Expense"),
				"source_cost_center": factory.n("Factory"),
				"cost_center": factory.n("Kitchen"),
				"basis": "Percent",
				"value": 100,
			},
		)
		found = monthly.calculate(sheet)
		self.assertIn(doc.name, " ".join(found.problems))
		(check,) = found.checks
		self.assertEqual((check["ledger"], check["settled"], check["moved"]), (400, 400, 0))
		self.assertEqual((check["other"], check["eligible"]), (0, 0))

	def test_it_cannot_be_kept_on_purpose_as_well(self):
		factory = Factory().example()
		factory.settle()
		sheet = frappe.get_doc(
			doctype="Monthly Cost Allocation",
			company=factory.company,
			account=factory.n("Gas Expense"),
			**factory.period,
			retained=[
				{
					"expense_account": factory.n("Gas Expense"),
					"source_cost_center": factory.n("Factory"),
					"amount": 100,
					"reason": "test",
				}
			],
		)
		self.assertTrue(monthly.calculate(sheet).problems)

	def test_a_sale_cannot_take_it_as_well(self):
		factory = Factory().example()
		doc = factory.settle()

		def link():
			frappe.get_doc(
				doctype="Sales Cost Link",
				source_type="Journal Entry",
				source=factory.gas.name,
				source_row=factory.gas.accounts[0].name,
				target_type="Sales Invoice",
				target=factory.sale.name,
				share=100,
			).insert()

		self.refused(link, doc.name)
		factory.reverse(doc)
		link()

	def test_its_evidence_stays(self):
		factory = Factory().example()
		doc = factory.settle()

		def cancel():
			frappe.set_user(CHECKER)
			frappe.get_doc("Loading Evidence", factory.evidence.name).cancel()

		self.refused(cancel, doc.name)
		factory.reverse(doc)
		cancel()

	def test_other_apps_are_told(self):
		factory = Factory().example()
		self.assertEqual(read_allocated(factory.company, *factory.period.values()), [])
		doc = factory.settle()
		(row,) = read_allocated(factory.company, *factory.period.values())
		self.assertEqual((row["kind"], row["document"], row["amount"]), (doc.doctype, doc.name, 400))
		self.assertEqual(row["account"], factory.n("Gas Expense"))
		self.assertEqual(
			read_allocated(factory.company, *factory.period.values(), [factory.n("Kitchen")]), []
		)
		factory.reverse(doc)
		self.assertEqual(read_allocated(factory.company, *factory.period.values()), [])

	def test_the_coverage_report(self):
		factory = Factory().example()
		filters = {"company": factory.company, "statement": coverage.PL, **factory.period}
		before = coverage_report.execute({**filters, "view": "Lines"})
		self.assertNotIn("settled", {c["fieldname"] for c in before[0]})
		doc = factory.settle()
		columns, rows = coverage_report.execute({**filters, "view": "Lines"})[:2]
		self.assertIn("settled", {c["fieldname"] for c in columns})
		(gas,) = [row for row in rows if row["account"] == factory.n("Gas Expense")]
		self.assertEqual((gas["settled"], gas["open"], gas["consumed"]), (400, 0, 0))
		self.assertEqual((gas["settlement"], "SETTLED" in gas["reasons"]), (doc.name, True))
		summary = {row["code"]: row for row in coverage_report.execute(filters)[1]}
		self.assertIn("SETTLED", summary)


class TestWhatGoodsCost(SettlementCase):
	def parts(self, factory, sale, to_date=None):
		sold = cogs.trace(factory.company, to_date or factory.period["to_date"], {factory.item}).sold
		found = sold[sale.items[0].name]
		self.assertEqual(found.made_by, {factory.made.name})
		return {part: flt(amount, 2) for part, amount in found.parts.items() if flt(amount, 2)}

	def test_goods_left_keep_what_they_are_made_of(self):
		for batches in (False, True):
			with self.subTest(batches=batches):
				factory = Factory(batches=batches)
				names = [f"{factory.abbr}-1", f"{factory.abbr}-2"] if batches else [None]
				factory.example(batches=dict(zip(names, (60, 40), strict=False)) if batches else None)
				self.assertEqual(self.parts(factory, factory.sale), {"Raw Material": 600, "Gas": 144})
				factory.settle()
				self.assertEqual(self.parts(factory, factory.sale), {"Raw Material": 600, "Gas": 144})
				later = factory.sell(10, day="2026-04-10", batch=names[-1])
				found = self.parts(factory, later, "2026-04-30")
				self.assertEqual(found, {"Raw Material": 100, "Gas": 24, "Gas Settlement": 16})
				stock = cogs.trace(factory.company, "2026-04-30", {factory.item}).stock
				left = stock[factory.item, factory.n("Goods A")]
				self.assertEqual(
					{part: flt(amount, 2) for part, amount in left.items() if flt(amount, 2)},
					{"Raw Material": 300, "Gas": 72, "Gas Settlement": 48},
				)

	def test_a_count_is_still_not_identified(self):
		factory = Factory().example()
		factory.stock_entry(
			"Material Receipt",
			12,
			"10:00:00",
			[
				{
					"item_code": factory.item,
					"qty": 10,
					"basic_rate": 5,
					"t_warehouse": factory.n("Goods A"),
					"expense_account": factory.n("Temporary Opening"),
				}
			],
		)
		stock = cogs.trace(factory.company, factory.period["to_date"], {factory.item}).stock
		self.assertEqual(flt(stock[factory.item, factory.n("Goods A")][cogs.UNIDENTIFIED], 2), 50)

	def test_the_difference_of_the_goods_sold_belongs_to_their_sale(self):
		"""Of the 840 the 60 cost, 744 are the ledger's cost of goods sold and 96 come from the gas or from its reclassification."""
		for reclassify in (False, True):
			with self.subTest(reclassify=reclassify):
				factory = Factory().example(reclassify=reclassify)
				filters = {"company": factory.company, **factory.period}
				doc = factory.settle()
				result = profitability.read(filters)
				sold = [part for part in result.parts if part.component == profitability.SETTLED]
				self.assertEqual(sum(part.amount for part in sold), 96)
				self.assertEqual({part.document for part in sold}, {factory.sale.name})
				self.assertEqual({part.customer for part in sold}, {"_Settle Customer 1"})
				self.assertEqual({part.settlement for part in sold}, {doc.name})
				account = "Sales Cost Difference" if reclassify else "Gas Expense"
				self.assertEqual({part.account for part in sold}, {factory.n(account)})
				self.assertEqual(flt(-sum(part.amount for part in result.parts), 2), 360)
				rest = [part for part in result.parts if part.component == profitability.OTHER]
				self.assertEqual(flt(sum(part.amount for part in rest), 2), 0)
				self.assertEqual(sum(part.qty for part in result.parts), 60)
				columns, rows = sales_profitability.execute({**filters, "group_by": "Customer"})[:2]
				self.assertIn("settled", {c["fieldname"] for c in columns})
				(row,) = [row for row in rows if row.get("key_1") == "_Settle Customer 1"]
				self.assertEqual((row["net"], row["cogs"], row["settled"]), (1200, 744, 96))
				self.assertEqual((row["gross_profit"], row["qty"]), (360, 60))
				# the same sale, with all that was posted for it
				result = profitability.read({**filters, "basis": profitability.SALE, "as_of": "2026-04-30"})
				self.assertEqual(flt(-sum(part.amount for part in result.parts), 2), 360)

	def test_a_company_without_settlements_has_no_new_column(self):
		factory = Factory().example()
		columns = sales_profitability.execute({"company": factory.company, **factory.period})[0]
		self.assertNotIn("settled", {c["fieldname"] for c in columns})

	def test_the_actual_for_other_apps(self):
		for reclassify in (False, True):
			with self.subTest(reclassify=reclassify):
				factory = Factory().example(reclassify=reclassify)
				factory.settle()
				read = lambda view, **kw: epm_v1.read_actual(  # noqa: E731
					factory.company, *factory.period.values(), view=view, **kw
				)
				original = read(epm_v1.ORIGINAL, components=True)
				posted = [row for row in original["rows"] if row["layer"] == epm_v1.POSTING]
				self.assertEqual(flt(sum(row["signed_base_amount"] for row in posted), 2), 360)
				events = {row["event"] for row in posted if row["account"] == factory.n("Settlement Contra")}
				self.assertEqual(events, {"SETTLEMENT"})
				loaded = [row for row in posted if row["event"] == "ABSORPTION"]
				self.assertEqual(sum(row["signed_base_amount"] for row in loaded), 240)
				(share,) = [
					row
					for row in original["rows"]
					if row["layer"] == epm_v1.ATTRIBUTION and row["component"] == "GAS_SETTLEMENT"
				]
				self.assertEqual((share["signed_base_amount"], share["event"]), (-96, "COGS_SALE"))
				self.assertEqual(share["customer"], "_Settle Customer 1")
				parts = {}
				for row in original["rows"]:
					if row["layer"] == epm_v1.COMPONENT:
						parts[row["component"]] = parts.get(row["component"], 0) - row["signed_base_amount"]
				self.assertEqual(parts, {"RAW": 600, "GAS": 144, "GAS_SETTLEMENT": 96})
				after = read(epm_v1.AFTER)
				money = [row for row in after["rows"] if row["layer"] != epm_v1.DRIVER]
				self.assertEqual(flt(sum(row["signed_base_amount"] for row in money), 2), 360)
				quantity = [row["qty"] for row in after["rows"] if row["event"] == "SALES_QTY"]
				self.assertEqual(quantity, [60])
				self.assertEqual(original["status"], "COMPLETE", original["issues"])

	def test_the_sale_of_the_next_month(self):
		factory = Factory().example()
		factory.settle()
		factory.sell(10, day="2026-04-10")
		rows = epm_v1.read_actual(factory.company, "2026-04-01", "2026-04-30", components=True)["rows"]
		parts = {
			row["component"]: -row["signed_base_amount"] for row in rows if row["layer"] == epm_v1.COMPONENT
		}
		self.assertEqual(parts, {"RAW": 100, "GAS": 24, "GAS_SETTLEMENT": 16})

	def test_what_is_held_says_nothing_of_other_ledger_lines(self):
		factory = Factory().example()
		doc = factory.settle()
		lines = coverage.read({"company": factory.company, **factory.period, "mapping": 0}).lines
		held = {line.account: line.settled for line in lines if line.settlement}
		self.assertEqual({line.settlement for line in lines if line.settlement}, {doc.name})
		self.assertEqual(
			held,
			{
				factory.n("Gas Expense"): 400,
				factory.n("Overhead Applied"): -240,
				factory.n("Settlement Contra"): -64,
			},
		)
		self.assertEqual(
			settled.settled_by(factory.company, factory.n("Gas Expense"), factory.n("Factory"), "2026-03-20"),
			doc.name,
		)


class TestOtherAppsAndReports(SettlementCase):
	def test_the_temporary_allocation_of_financial_budget(self):
		"""One cost is settled or divided by the other app, whichever is there first."""
		try:
			from financial_budget.api import temporary_allocation_v1  # noqa: F401
		except ImportError:
			raise unittest.SkipTest("needs Financial Budget 0.11.0") from None
		if "financial_budget" not in frappe.get_installed_apps():
			raise unittest.SkipTest("needs Financial Budget 0.11.0")
		factory = Factory().example()

		def divide(on=1):
			mapping.reload()
			mapping.update(
				{
					"enable_temporary_allocation": on,
					"allocation_from_date": factory.period["from_date"],
					"allocation_to_date": factory.period["to_date"],
					"allocate_actual": 1,
					"allocate_budget": 0,
				}
			)
			mapping.set("allocation_rules", [])
			mapping.append(
				"allocation_rules",
				{
					"source_cost_center": factory.n("Factory"),
					"target_cost_center": factory.n("Kitchen"),
					"allocation_percentage": 100,
				},
			)
			mapping.save()
			frappe.db.commit()

		doc = factory.settle()
		mapping = frappe.get_doc(
			doctype="Financial Statement Mapping", company=factory.company, template="Manufacturing v1"
		).insert()
		frappe.db.commit()
		self.refused(divide, doc.name)
		factory.reverse(doc)
		divide()
		again = factory.settle(approve=False)
		self.assertIn("TEMPORARY", problems(again))
		self.assertIn(mapping.name, again.problems)
		frappe.set_user("Administrator")
		divide(on=0)
		frappe.set_user(MAKER)
		again.reload()
		again.save()
		self.assertEqual(again.problems, "")

	def test_the_statement_and_its_stock(self):
		from controlling import statement

		for reclassify in (False, True):
			with self.subTest(reclassify=reclassify):
				factory = Factory().example(reclassify=reclassify)
				filters = {
					"company": factory.company,
					**factory.period,
					"lines": statement.MANAGEMENT,
					"columns_by": "Customer",
					"show_stock": 1,
				}
				self.assertNotIn("STOCK_SETTLED", {line.code for line in statement.read(filters).stock})
				factory.settle()
				# the ledger's own classification: the cost stays on the line of the account it is on
				cost, factory = (-840, 0) if reclassify else (-744, -96)
				wanted = [cost, factory, 360]
				codes = (statement.COGS, statement.FACTORY, statement.NET_RESULT)
				sale = ("_Settle Customer 1",)
				for view in (statement.BEFORE, statement.AFTER, statement.DETAILED):
					found = statement.read({**filters, "view": view})
					lines = {line.code: line.cells for line in found.lines}

					def cells(member, lines=lines):
						return [flt(lines[code][member][statement.ACTUAL], 2) for code in codes]

					self.assertEqual(cells(()), wanted)
					if view != statement.BEFORE:  # and it is the customer's
						self.assertEqual(cells(sale), wanted)
					if view == statement.DETAILED:
						parts = {
							line.label: line.cells[sale][statement.ACTUAL]
							for line in found.lines
							if line.kind == "part" and line.cells[sale][statement.ACTUAL]
						}
						self.assertEqual(parts, {"Raw Material": -600, "Gas": -144, "Gas, Settled": -96})
					stock = {
						line.code: line.cells[()][statement.ACTUAL] for line in found.stock if line.cells
					}
					self.assertEqual(
						{code: stock[code] for code in stock if not code.endswith("_QTY")},
						{
							"STOCK_OPENING": 0,
							"STOCK_PRODUCTION": 1240,
							"STOCK_SOLD": -744,
							"STOCK_SETTLED": 64,
							"STOCK_OTHER": 0,
							"STOCK_CLOSING": 560,
						},
					)
					self.assertEqual(stock["STOCK_PRODUCTION_QTY"], 100)

	def test_from_the_first_cost_to_the_last(self):
		for reclassify in (False, True):
			with self.subTest(reclassify=reclassify):
				factory = Factory().example(reclassify=reclassify)
				filters = {"company": factory.company, **factory.period}
				self.assertEqual(settled_cost.execute(filters)[1], [])
				doc = factory.settle(period_cost=0 if reclassify else 60)
				sold, stock = (96, 64) if reclassify else (60, 40)
				rows = settled_cost.execute({**filters, "group_by": "Item, Warehouse, Customer, Voucher"})[1]
				self.assertEqual(
					[
						(row["qty"], row["original"], row["settled"], row["cost"], row.get("customer"))
						for row in rows[:-1]
					],
					[(60, 744, sold, 744 + sold, "_Settle Customer 1"), (40, 496, stock, 496 + stock, None)],
				)
				self.assertEqual(rows[0]["voucher_no"], factory.sale.name)
				rows = settled_cost.execute({**filters, "view": settled_cost.LEDGER})[1]
				self.assertFalse([row for row in rows if row.get("is_wrong")])
				self.assertEqual(
					[row["amount"] for row in rows if row.get("is_total")], [744, sold, 744 + sold]
				)
				self.assertEqual(flt(sum(row["amount"] for row in rows if row.get("indent")), 2), sold)
				named = {row["voucher_no"] for row in rows if row["voucher_no"]}
				self.assertEqual(
					named, {factory.gas.name, factory.made.name, *(row.document for row in doc.documents)}
				)

	def test_a_user_of_some_customers_sees_none_of_it(self):
		factory = Factory().example()
		doc = factory.settle()
		frappe.get_doc(
			doctype="User Permission", user=MAKER, allow="Customer", for_value="_Settle Customer 2"
		).insert()
		frappe.set_user(MAKER)
		self.assertEqual(frappe.get_list(doc.doctype), [])
		self.assertEqual(frappe.get_list("Production Settlement Line"), [])
		self.assertFalse(frappe.has_permission(doc.doctype, "read", doc.name))
		with self.assertRaises(frappe.PermissionError):
			settled_cost.execute({"company": factory.company, **factory.period})
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(doc.doctype, doc.name).goods_sold()
		# nor does such a user decide for the whole company, or start what can never be opened again
		frappe.set_user("Administrator")
		policy = frappe.copy_doc(frappe.get_doc("Production Settlement Policy", doc.policy))
		policy.valid_from = "2027-01-01"
		empty = frappe.new_doc(doc.doctype, company=factory.company, from_date="2027-01-01")
		frappe.set_user(MAKER)
		for new in (policy, empty):
			with self.assertRaises(frappe.PermissionError):
				new.insert()
