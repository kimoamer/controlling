"""Production Cost Settlement on documents of ERPNext: 400 of gas, 240 of it on 100 units made of materials of 1,000, and 60
of them sold at 20. The difference of 160 belongs to the goods: 96 to those sold and 64 to the 40 left."""

import csv
import io
import json
import subprocess
import sys
import unittest
from collections import defaultdict
from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt, get_datetime, now_datetime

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


class TestLoadedWithoutExpense(SettlementCase):
	"""240 were put on goods. Without an entry of the expense itself there is nothing the 240 can be compared with."""

	def month(self, actual=None, center="Factory"):
		factory = Factory().example(actual=None)
		if actual:
			factory.gas = factory.spend(actual, center=center)
		frappe.db.commit()
		return factory

	def test_nothing_is_settled(self):
		for center in (None, "Kitchen"):
			with self.subTest(center=center):
				factory = self.month(actual=400 if center else None, center=center)
				before = factory.books()
				doc = factory.settle(approve=False)
				self.assertEqual(doc.status, "Blocked")
				self.assertEqual(problems(doc), {"MISSING_ACTUAL"})
				for word in (factory.company, "2026-03-01", "Gas Expense", "Factory", "240"):
					self.assertIn(word, doc.problems)
				self.assertEqual((doc.balances, doc.documents), ([], []))

				def send(doc=doc):
					frappe.set_user(MAKER)
					frappe.get_doc(doc.doctype, doc.name).send_for_review()

				self.refused(send, "no actual expense entry")
				self.refused(lambda doc=doc, factory=factory: factory.submit(doc))
				self.assertEqual((factory.held(), factory.made_by_settlements()), (0, 0))
				self.assertEqual(factory.books(), before)

	def test_the_expense_is_cancelled_after_the_review(self):
		factory = self.month(400)
		doc = factory.settle(approve=False)
		doc.send_for_review()
		frappe.db.commit()
		frappe.set_user("Administrator")
		factory.gas.reload().cancel()
		frappe.db.commit()
		before = factory.books()
		self.refused(lambda: factory.submit(doc), "no actual expense entry")
		self.assertEqual((factory.held(), factory.made_by_settlements()), (0, 0))
		self.assertEqual(factory.books(), before)

	def test_the_expense_is_cancelled_before_the_worker_comes(self):
		factory = self.month(400)
		doc = factory.settle(post=False)
		factory.gas.reload().cancel()
		frappe.db.commit()
		before = factory.books()
		factory.post(doc)
		self.assertEqual(doc.status, "Not Posted")
		self.assertIn("no actual expense entry", doc.documents[0].error)
		self.assertEqual((factory.made_by_settlements(), factory.books()), (0, before))

	def test_more_less_and_the_same_as_was_loaded(self):
		for actual, sold, stock, value, rate in (
			(400, 96, 64, 560, 14),
			(200, -24, -16, 480, 12),
			(240, 0, 0, 496, 12.4),
		):
			with self.subTest(actual=actual):
				factory = self.month(actual)
				doc = factory.settle()
				self.assertEqual(doc.status, "Completed", doc.findings)
				self.assertEqual((doc.sources[0].sold, doc.sources[0].stock), (sold, stock))
				self.assertEqual(factory.stock(), (40, value))
				(found,) = settlement_posting.closing_stock(doc) or [{"qty": 40, "value": value}]
				self.assertEqual(found["value"] / found["qty"], rate)
				self.assertEqual(len(doc.documents), 1 if stock else 0)

	def test_an_expense_that_was_taken_back_is_no_missing_one(self):
		"""Entries that come to nothing are entries: what was loaded was too much then, and goes back."""
		factory = self.month(400)
		back = frappe.get_doc(
			doctype="Journal Entry",
			company=factory.company,
			posting_date=factory.day(21),
			voucher_type="Journal Entry",
			reversal_of=factory.gas.name,
			accounts=[
				{
					"account": factory.n("Gas Expense"),
					"cost_center": factory.n("Factory"),
					"credit_in_account_currency": 400,
				},
				{"account": factory.n("Cash"), "debit_in_account_currency": 400},
			],
		).insert()
		back.submit()
		frappe.db.commit()
		doc = factory.settle(approve=False)
		self.assertEqual((doc.status, problems(doc)), ("Ready", set()), doc.problems)
		self.assertEqual((doc.sources[0].sold, doc.sources[0].stock), (-144, -96))

	def test_all_of_it_is_a_cost_of_the_period(self):
		factory = self.month(400)
		doc = factory.settle(period_cost=400, approve=False)
		self.assertEqual((doc.status, problems(doc)), ("Ready", set()), doc.problems)
		self.assertEqual((doc.sources[0].sold, doc.sources[0].stock), (-144, -96))


COLUMNS = (
	"expense_account",
	"cost_center",
	"stock_entry",
	"item_code",
	"batch_no",
	"stock_entry_row",
	"value",
)


class TestWeights(SettlementCase):
	"""400 of gas and two receipts that may take of it. Only the first was loaded, with 240."""

	def month(self, basis="Weight of Each Receipt", **sources):
		factory = Factory()
		factory.first = factory.make(qty=50, materials=500, loaded=240)
		factory.second = factory.make(qty=50, materials=500, loaded=0, day=6)
		factory.gas = factory.spend(400)
		factory.evidence = factory.prove(factory.first, 240)
		factory.allow(sources={"Gas Expense": {"basis": basis}, **sources})
		frappe.db.commit()
		return factory

	def draft(self, factory):
		doc = factory.settle(approve=False)
		frappe.db.commit()  # what is refused later takes only itself back
		return doc

	def row(self, factory, entry, value, account="Gas Expense", center="Factory", item=None, detail=""):
		return [factory.n(account), factory.n(center), entry.name, item or factory.item, "", detail, value]

	def text(self, rows, heads=COLUMNS):
		out = io.StringIO()
		csv.writer(out).writerows([heads, *rows])
		return out.getvalue()

	def bring(self, doc, content, name="weights.csv"):
		"""Attached and imported as the page does it."""
		frappe.set_user(MAKER)
		file = frappe.get_doc(
			doctype="File",
			file_name=name,
			attached_to_doctype=doc.doctype,
			attached_to_name=doc.name,
			content=content,
			is_private=1,
		).insert()
		try:
			doc = frappe.get_doc(doc.doctype, doc.name)
			doc.import_basis(file.file_url)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			raise
		finally:
			frappe.set_user("Administrator")
		return doc.reload()

	def shares(self, doc, account="Gas Expense"):
		"""{stock entry: what belongs to it in all}"""
		out = defaultdict(float)
		for row in doc.receipts:
			if row.expense_account.startswith(account):
				out[row.stock_entry] += row.eligible
		return {name: flt(value, 2) for name, value in out.items()}

	def test_what_the_values_make_of_it(self):
		factory = self.month()
		doc = self.draft(factory)
		for one, other, shares in (
			("1", "1", (200, 200)),
			("1", "0", (400, 0)),
			("1", "0.5", (266.67, 133.33)),
			("0", "1", (0, 400)),
		):
			with self.subTest(one=one, other=other):
				doc = self.bring(
					doc,
					self.text(
						[self.row(factory, factory.first, one), self.row(factory, factory.second, other)]
					),
				)
				self.assertEqual(doc.status, "Ready", doc.problems)
				self.assertEqual(
					self.shares(doc),
					dict(zip((factory.first.name, factory.second.name), shares, strict=True)),
				)

	def test_a_file_that_is_refused_leaves_the_table_as_it_was(self):
		factory = self.month()
		doc = self.draft(factory)
		first, second = factory.first, factory.second
		doc = self.bring(doc, self.text([self.row(factory, first, "2"), self.row(factory, second, "3")]))
		kept = [(row.name, row.stock_entry, row.value) for row in doc.basis]
		good = self.row(factory, first, "1")

		def row(value, **more):
			return self.row(factory, second, value, **more)

		for title, rows, words in (
			("another center", [good, row("1", center="Kitchen")], ("Line 3", "Kitchen")),
			("another account", [good, row("1", account="Power Expense")], ("Line 3", "Power Expense")),
			("twice", [good, row("1"), row("2")], ("Line 4",)),
			(
				"no such entry",
				[good, [*row("1")[:2], "MAT-STE-NONE", *row("1")[3:]]],
				("Line 3", "MAT-STE-NONE"),
			),
			("another item", [good, row("1", item="_Settle Raw")], ("Line 3",)),
			("another row", [good, row("1", detail="none")], ("Line 3",)),
			("nothing", [good, row("")], ("Line 3", "0")),
			("a comma", [good, row("0,5")], ("Line 3", "0,5", "1234.5")),
			("thousands", [good, row("1,000")], ("Line 3", "1,000")),
			("both", [good, row("1.000,50")], ("Line 3", "1.000,50")),
			("no number", [good, row("NaN")], ("Line 3", "NaN")),
			("endless", [good, row("inf")], ("Line 3", "inf")),
			("less than nothing", [good, row("-1")], ("Line 3", "-1")),
			("rounded away", [good, row("1.2E+05")], ("Line 3", "1.2E+05")),
			("half written", [good, row("5.")], ("Line 3", "5.")),
			("words", [good, row("1 kg")], ("Line 3", "1 kg")),
			("too small to keep", [good, row("0.0000000001")], ("Line 3",)),
			("too large to keep", [good, row("1000000000000000")], ("Line 3",)),
			("a cell more", [good, [*row("0"), "5"]], ("Line 3",)),
			("a cell less", [good, row("1")[:-1]], ("Line 3",)),
			("an empty line before it", [good, [], row("0,5")], ("Line 4",)),
		):
			with self.subTest(title):
				self.refused(lambda rows=rows: self.bring(doc, self.text(rows)), *words)
				doc.reload()
				self.assertEqual([(row.name, row.stock_entry, row.value) for row in doc.basis], kept)
		self.assertEqual(self.shares(doc), {first.name: 160, second.name: 240})

	def test_an_excel_file(self):
		from openpyxl import Workbook

		factory = self.month()
		doc = self.draft(factory)

		def book(value, tail=()):
			out, workbook = io.BytesIO(), Workbook()
			sheet = workbook.active
			for row in (
				COLUMNS,
				self.row(factory, factory.first, 1),
				self.row(factory, factory.second, value),
			):
				sheet.append([cell or None if isinstance(cell, str) else cell for cell in row])
			for cell in tail:
				sheet.cell(3, 9, cell)
			workbook.save(out)
			return out.getvalue()

		doc = self.bring(doc, book(0.5), "weights.xlsx")
		self.assertEqual(self.shares(doc), {factory.first.name: 266.67, factory.second.name: 133.33})
		doc = self.bring(doc, book("0.5"), "weights.xlsx")
		self.assertEqual(self.shares(doc), {factory.first.name: 266.67, factory.second.name: 133.33})
		doc = self.bring(doc, book(0), "weights.xlsx")
		self.assertEqual(self.shares(doc), {factory.first.name: 400, factory.second.name: 0})
		for value in (None, "0,5", True, -1, "=1/2", get_datetime("2026-01-05")):
			with self.subTest(value=value):
				self.refused(lambda value=value: self.bring(doc, book(value), "weights.xlsx"), "Line 3")
		with self.subTest("a cell under no heading"):
			self.refused(lambda: self.bring(doc, book(1, ["5"]), "weights.xlsx"), "Line 3")
		self.assertEqual([row.value for row in doc.reload().basis], [1, 0])

	def test_two_costs_with_their_rows_mixed(self):
		factory = self.month(
			**{"Power Expense": {"basis": "Weight of Each Receipt", "capitalize_unloaded": 1}}
		)
		factory.spend(100, account="Power Expense")
		frappe.db.commit()
		doc = self.draft(factory)
		first, second = factory.first, factory.second
		doc = self.bring(
			doc,
			self.text(
				[
					self.row(factory, second, "1", account="Power Expense"),
					self.row(factory, first, "3"),
					self.row(factory, first, "4", account="Power Expense"),
					self.row(factory, second, "1"),
				]
			),
		)
		self.assertEqual(doc.status, "Ready", doc.problems)
		self.assertEqual(self.shares(doc), {first.name: 300, second.name: 100})
		self.assertEqual(self.shares(doc, "Power Expense"), {first.name: 80, second.name: 20})

	def test_a_cost_that_takes_no_values(self):
		factory = self.month(**{"Power Expense": {"capitalize_unloaded": 1}})
		factory.spend(100, account="Power Expense")
		frappe.db.commit()
		doc = self.draft(factory)
		rows = [
			self.row(factory, factory.first, "1"),
			self.row(factory, factory.second, "1"),
			self.row(factory, factory.second, "1", account="Power Expense"),
		]
		self.refused(lambda: self.bring(doc, self.text(rows)), "Line 4", "Power Expense", "Produced Quantity")

	def test_an_entry_with_two_rows_of_the_item(self):
		factory = self.month()
		third = factory.make(qty=50, materials=500, loaded=0, day=7, rows=[20, 30])
		frappe.db.commit()
		doc = self.draft(factory)
		rows = [self.row(factory, factory.first, "1"), self.row(factory, factory.second, "1")]
		self.refused(
			lambda: self.bring(doc, self.text([*rows, self.row(factory, third, "1")])),
			"Line 4",
			"several rows",
		)
		details = [row.name for row in third.items if row.is_finished_item]
		doc = self.bring(
			doc, self.text([*rows, *(self.row(factory, third, "1", detail=name) for name in details)])
		)
		self.assertEqual(
			self.shares(doc), {factory.first.name: 100, factory.second.name: 100, third.name: 200}
		)

	def test_the_goods_of_a_group(self):
		"""Herbs and water of the same month: the gas belongs to the herbs, whose own groups are under theirs."""
		factory = Factory()
		herbs = factory.goods("Herbs", group="_Settle Mint", under="_Settle Herbs")
		water = factory.goods("Water", group="_Settle Water")
		made = factory.make(loaded=240, item=herbs)
		other = factory.make(loaded=0, item=water, day=6)
		factory.spend(400)
		factory.evidence = factory.prove(made, 240)
		factory.allow(
			sources={"Gas Expense": {"basis": "Weight of Each Receipt", "item_group": "_Settle Herbs"}}
		)
		frappe.db.commit()
		doc = self.draft(factory)
		rows = list(csv.reader(io.StringIO(doc.basis_template().lstrip("\ufeff"))))
		self.assertEqual([(row[2], row[3]) for row in rows[1:]], [(made.name, herbs)])
		self.refused(
			lambda: self.bring(
				doc,
				self.text(
					[
						self.row(factory, made, "1", item=herbs),
						self.row(factory, other, "1", item=water),
					]
				),
			),
			"Line 3",
			"_Settle Herbs",
		)
		doc = self.bring(doc, self.text([[*row[:-1], "1"] for row in rows[1:]]))
		self.assertEqual(doc.status, "Ready", doc.problems)
		self.assertEqual(self.shares(doc).get(made.name), 400)
		self.assertFalse(self.shares(doc).get(other.name))

	def test_who_takes_nothing_is_said_before_the_approval(self):
		factory = self.month()
		doc = self.draft(factory)
		for rows in (
			[self.row(factory, factory.first, "1")],
			[self.row(factory, factory.first, "1"), self.row(factory, factory.second, "0")],
		):
			with self.subTest(rows=len(rows)):
				doc = self.bring(doc, self.text(rows))
				self.assertEqual(doc.status, "Ready", doc.problems)
				self.assertIn(factory.second.name, doc.notes or "")
				self.assertNotIn(factory.first.name, doc.notes)

	def kept(self, doc):
		"""The table and all that came out of it, as somebody finds them who opens the draft again."""
		doc = frappe.get_doc(doc.doctype, doc.name)
		return (
			[(row.name, row.idx, row.stock_entry, row.value) for row in doc.basis],
			[(row.stock_entry, row.weight, row.eligible, row.difference) for row in doc.receipts],
			(doc.status, doc.problems, doc.notes, doc.total_difference),
		)

	def test_a_file_that_cannot_divide_the_cost_leaves_the_table_as_it_was(self):
		"""Until 0.14.1 it took the place of the good table, was called imported, and the settlement was blocked by it."""
		for basis, good, wrong in (
			(
				"Amount of Each Receipt",
				("300", "100"),
				((("100", "60"), "160", "400"), (("300", "99.99"), "399.99"), (("300", "100.001"), "400")),
			),
			# a receipt that was loaded has to be there, be it with nothing; one that was not may be left out
			(
				"Weight of Each Receipt",
				("3", "1"),
				(((None, "1"), "first"), (("0", "0"), "adds up to nothing")),
			),
		):
			factory = self.month(basis=basis)
			doc = self.draft(factory)

			def bring(values, factory=factory, doc=doc):
				rows = [
					self.row(factory, entry, value)
					for entry, value in zip((factory.first, factory.second), values, strict=True)
					if value is not None
				]
				return self.bring(doc, self.text(rows))

			for title, before in (("no table yet", None), ("a good table", good)):
				if before:
					doc = bring(before)
					self.assertEqual(doc.status, "Ready", doc.problems)
					self.assertEqual(self.shares(doc), {factory.first.name: 300, factory.second.name: 100})
				kept = self.kept(doc)
				for values, *words in wrong:
					with self.subTest(title, basis=basis, values=values):
						words = [factory.first.name if word == "first" else word for word in words]
						self.refused(lambda values=values, bring=bring: bring(values), *words)
						self.assertEqual(self.kept(doc), kept)

	def test_a_good_file_is_taken_whatever_else_is_in_the_way(self):
		"""The time of the closing, a cost with no entry, a key figure that is not there: none of it is of the file."""
		factory = self.month()
		doc = self.draft(factory)
		good = [self.row(factory, factory.first, "3"), self.row(factory, factory.second, "1")]
		with patch("controlling.settlement.now_datetime", return_value=get_datetime(factory.day(31))):
			doc = self.bring(doc, self.text(good))
		self.assertEqual((doc.status, self.shares(doc)[factory.first.name]), ("Preview Only", 300))
		figure = frappe.get_doc(
			doctype="Statistical Key Figure",
			figure_name=f"_Settle {factory.abbr}",
			unit="Hour",
			target_type="Item",
		).insert()
		with self.subTest("another cost has no values"):
			factory = self.month(
				**{
					"Power Expense": {
						"basis": "Key Figure",
						"key_figure": figure.name,
						"capitalize_unloaded": 1,
					}
				}
			)
			factory.spend(100, account="Power Expense")
			frappe.db.commit()
			doc = self.draft(factory)
			good = [self.row(factory, factory.first, "3"), self.row(factory, factory.second, "1")]
			doc = self.bring(doc, self.text(good))
			self.assertEqual((doc.status, problems(doc)), ("Blocked", {"KEY_FIGURE"}))
			self.assertEqual([row.value for row in doc.basis], [3, 1])
		with self.subTest("the expense is not there"):
			factory = self.month()
			factory.gas.reload().cancel()
			frappe.db.commit()
			doc = self.draft(factory)
			good = [self.row(factory, factory.first, "3"), self.row(factory, factory.second, "1")]
			doc = self.bring(doc, self.text(good))
			self.assertEqual((doc.status, problems(doc)), ("Blocked", {"MISSING_ACTUAL"}))
			self.assertEqual([row.value for row in doc.basis], [3, 1])

	def book(self, rows):
		"""The same rows as `text`, as Excel keeps them: numbers are numbers."""
		from openpyxl import Workbook

		out, workbook = io.BytesIO(), Workbook()
		for row in (COLUMNS, *([*row[:-1], float(row[-1])] for row in rows)):
			workbook.active.append([cell if cell != "" else None for cell in row])
		workbook.save(out)
		return out.getvalue()

	def by_hand(self, doc, rows):
		"""The table as somebody types it, saved."""
		frappe.set_user(MAKER)
		doc = frappe.get_doc(doc.doctype, doc.name)
		doc.set("basis", [dict(zip(COLUMNS, row, strict=True)) for row in rows])
		doc.save()
		frappe.db.commit()
		frappe.set_user("Administrator")
		return doc.reload()

	def every_way(self, doc, rows):
		"""[(how, a function that puts the rows in the place of the table)] for a file of either kind."""
		return (
			("csv", lambda: self.bring(doc, self.text(rows))),
			("excel", lambda: self.bring(doc, self.book(rows), "weights.xlsx")),
		)

	def test_an_amount_for_a_cost_of_which_nothing_belongs_to_goods(self):
		"""Until 0.14.2 it was kept in the table, no receipt took it, and nobody was told."""
		for title, spent in (("no entry of it", 0), ("all of it is of the period", 400)):
			factory = self.month(**{"Power Expense": {"basis": "Amount of Each Receipt"}})
			if spent:
				factory.spend(spent, account="Power Expense")
				frappe.db.commit()
			doc = self.draft(factory)
			if spent:
				frappe.set_user(MAKER)
				(row,) = [row for row in doc.sources if row.expense_account == factory.n("Power Expense")]
				row.update({"period_cost": spent, "period_reason": "the line stood still"})
				doc.save()
				frappe.db.commit()
				frappe.set_user("Administrator")
			first, second = factory.first, factory.second
			good = [self.row(factory, first, "3"), self.row(factory, second, "1")]

			def power(*values, factory=factory, good=good):
				entries = (factory.first, factory.second)
				rows = [
					self.row(factory, entry, value, account="Power Expense")
					for entry, value in zip(entries, values, strict=False)
				]
				return [*good, *rows]

			doc = self.bring(doc, self.text(good))
			self.assertEqual(doc.status, "Ready", doc.problems)
			kept = self.kept(doc)
			for values in (("400",), ("300", "100"), ("0.01", "0"), ("0.004",)):
				for how, bring in self.every_way(doc, power(*values)):
					with self.subTest(title, values=values, how=how):
						self.refused(bring, "Power Expense", f"{sum(map(float, values))}")
						self.assertEqual(self.kept(doc), kept)
			with self.subTest(title, how="by hand"):
				doc = self.by_hand(doc, power("400"))
				self.assertEqual((doc.status, problems(doc)), ("Blocked", {"BASIS_TOTAL"}))
				self.assertIn("400.0", doc.problems)
				self.assertIn("0.0 belongs to goods", doc.problems)
				frappe.set_user(MAKER)
				self.refused(frappe.get_doc(doc.doctype, doc.name).send_for_review, "Power Expense", "400.0")
				self.assertEqual(doc.reload().docstatus, 0)
			for values in (("0", "0"), ("0",), ()):  # nothing is what belongs to them, said or not
				for how, bring in self.every_way(doc, power(*values)):
					with self.subTest(title, values=values, how=how):
						doc = bring()
						self.assertEqual((doc.status, doc.problems or ""), ("Ready", ""))
						self.assertEqual(self.shares(doc), {first.name: 300, second.name: 100})
				doc = self.by_hand(doc, power(*values))
				self.assertEqual(doc.status, "Ready", doc.problems)

	def test_weights_of_a_cost_of_which_nothing_belongs_to_goods(self):
		"""They only say how a cost would be divided, so there is no sum to hold them to."""
		factory = self.month(**{"Power Expense": {"basis": "Weight of Each Receipt"}})
		doc = self.draft(factory)
		first, second = factory.first, factory.second
		for value in ("3", "0"):
			rows = [
				self.row(factory, first, "3"),
				self.row(factory, second, "1"),
				self.row(factory, first, value, account="Power Expense"),
			]
			with self.subTest(value=value):
				doc = self.bring(doc, self.text(rows))
				self.assertEqual(doc.status, "Ready", doc.problems)
				self.assertEqual(self.shares(doc), {first.name: 300, second.name: 100})

	def test_a_wrong_file_while_the_expense_is_missing(self):
		"""Until 0.14.2 the missing expense was found first, the file was not looked at, and the good table was gone."""
		for basis, good, wrong, right in (
			(
				"Weight of Each Receipt",
				("3", "1"),
				(((None, "1"), "first"), (("0", "0"), "adds up to nothing")),
				((("14", "6"), (280, 120)), (("0", "1"), (0, 400)), (("3", None), (400, 0))),
			),
			# what the amounts have to come to is not known before the expense is there
			(
				"Amount of Each Receipt",
				("300", "100"),
				(((None, "400"), "first"), (("300", "100.001"), "400.001")),
				((("250", "150"), (250, 150)), (("0", "400"), (0, 400))),
			),
		):
			factory = self.month(basis=basis)
			doc = self.draft(factory)

			def rows(values, factory=factory):
				return [
					self.row(factory, entry, value)
					for entry, value in zip((factory.first, factory.second), values, strict=True)
					if value is not None
				]

			doc = self.bring(doc, self.text(rows(good)))
			self.assertEqual(doc.status, "Ready", doc.problems)
			factory.gas.reload().cancel()
			frappe.db.commit()
			kept = self.kept(doc)
			for values, word in wrong:
				for how, bring in self.every_way(doc, rows(values)):
					with self.subTest(basis=basis, values=values, how=how):
						self.refused(bring, factory.first.name if word == "first" else word)
						self.assertEqual(self.kept(doc), kept)
			frappe.set_user(MAKER)
			self.refused(frappe.get_doc(doc.doctype, doc.name).send_for_review, "no actual expense entry")
			for values, shares in right:
				for how, bring in self.every_way(doc, rows(values)):
					with self.subTest(basis=basis, values=values, how=how):
						doc = bring()
						self.assertEqual((doc.status, problems(doc)), ("Blocked", {"MISSING_ACTUAL"}))
						self.assertEqual(len(doc.problems.splitlines()), 1, doc.problems)
				with self.subTest(basis=basis, values=values, how="the expense is there again"):
					gas = factory.spend(400)
					frappe.db.commit()
					doc = self.by_hand(doc, rows(values))
					self.assertEqual(doc.status, "Ready", doc.problems)
					names = (factory.first.name, factory.second.name)
					self.assertEqual(self.shares(doc), dict(zip(names, shares, strict=True)))
					gas.reload().cancel()
					frappe.db.commit()
			with self.subTest(basis=basis, how="by hand"):
				doc = self.by_hand(doc, rows((None, good[1])))
				self.assertEqual(problems(doc), {"MISSING_ACTUAL", "BASIS_MISSING"})
				self.assertEqual(len(settlement.compute(doc).found), 2)  # each is said once

	def test_a_wrong_file_while_nothing_was_loaded(self):
		"""The policy does not let the cost on goods that carry none of it. The table is not lost to that either."""
		for basis, good, wrong in (
			("Amount of Each Receipt", ("300", "100"), ("100", "60")),
			("Weight of Each Receipt", ("3", "1"), ("0", "0")),
		):
			factory = self.month(**{"Power Expense": {"basis": basis}})
			factory.spend(400, account="Power Expense")
			frappe.db.commit()
			doc = self.draft(factory)
			entries = (factory.first, factory.second)
			gas = [self.row(factory, entry, "1") for entry in entries]

			def power(values, factory=factory, gas=gas, entries=entries):
				rows = zip(entries, values, strict=True)
				return self.text(
					[
						*gas,
						*(self.row(factory, entry, value, account="Power Expense") for entry, value in rows),
					]
				)

			with self.subTest(basis=basis):
				doc = self.bring(doc, power(good))
				self.assertEqual((doc.status, problems(doc)), ("Blocked", {"NOTHING_LOADED"}))
				kept = self.kept(doc)
				self.refused(lambda power=power, wrong=wrong: self.bring(doc, power(wrong)), "Power Expense")
				self.assertEqual(self.kept(doc), kept)
				# the way out may be the period, and then no receipt has a part of it: no value is asked for
				doc = self.bring(doc, self.text(gas))
				self.assertEqual((doc.status, problems(doc)), ("Blocked", {"NOTHING_LOADED"}))

	def test_amounts_while_the_ledger_is_wrong(self):
		"""The cost of the month is a credit, or more than all of it is said to be of the period. No amounts come to less than
		nothing, so until 0.14.2 every file was refused for what is not in it."""
		for title, spent, period, code in (
			("a credit", -50, 0, "NEGATIVE_COST"),
			("more than there is", 400, 500, "PERIOD_COST"),
		):
			factory = self.month(basis="Amount of Each Receipt")
			doc = self.draft(factory)
			first, second = factory.first, factory.second
			doc = self.bring(
				doc, self.text([self.row(factory, first, "300"), self.row(factory, second, "100")])
			)
			factory.gas.reload().cancel()
			factory.spend(spent)
			frappe.db.commit()
			frappe.set_user(MAKER)
			doc = frappe.get_doc(doc.doctype, doc.name)
			doc.sources[0].update(
				{"period_cost": period, "period_reason": "idle time", "ledger_note": "test"}
			)
			doc.save()
			frappe.db.commit()
			frappe.set_user("Administrator")
			self.assertEqual(problems(doc), {code})
			kept = self.kept(doc)
			for how, bring in self.every_way(doc, [self.row(factory, second, "400")]):
				with self.subTest(title, values="B only", how=how):
					self.refused(bring, first.name)
					self.assertEqual(self.kept(doc), kept)
			good = [self.row(factory, first, "250"), self.row(factory, second, "150")]
			for how, bring in self.every_way(doc, good):
				with self.subTest(title, values="250 and 150", how=how):
					doc = bring()
					self.assertEqual((doc.status, problems(doc)), ("Blocked", {code}))
					self.assertEqual([row.value for row in doc.basis], [250, 150])
			frappe.set_user(MAKER)
			with self.subTest(title, how="sent for review"):
				self.refused(frappe.get_doc(doc.doctype, doc.name).send_for_review, "Gas Expense")

	def test_a_receipt_the_file_cannot_name(self):
		"""Water carries gas that the policy keeps for herbs. No file can give it a value, so none is refused for it."""
		factory = Factory()
		herbs = factory.goods("Herbs", group="_Settle Mint", under="_Settle Herbs")
		water = factory.goods("Water", group="_Settle Water")
		made = factory.make(loaded=0, item=herbs)
		other = factory.make(loaded=240, item=water, day=6)
		gas = factory.spend(400)
		factory.evidence = factory.prove(other, 240)
		factory.allow(
			sources={"Gas Expense": {"basis": "Weight of Each Receipt", "item_group": "_Settle Herbs"}}
		)
		frappe.db.commit()
		doc = self.draft(factory)
		for title, found in (
			("the expense", {"BASIS_MISSING"}),
			("none", {"BASIS_MISSING", "MISSING_ACTUAL"}),
		):
			with self.subTest(title):
				doc = self.bring(doc, self.text([self.row(factory, made, "1", item=herbs)]))
				self.assertEqual((doc.status, problems(doc)), ("Blocked", found))
				self.assertIn(other.name, doc.problems)
			gas.reload()
			if gas.docstatus == 1:
				gas.cancel()
				frappe.db.commit()

	def test_a_file_without_a_policy(self):
		factory = self.month()
		doc = self.draft(factory)
		good = [self.row(factory, factory.first, "3"), self.row(factory, factory.second, "1")]
		doc = self.bring(doc, self.text(good))
		kept = self.kept(doc)
		frappe.db.set_value("Production Settlement Policy", factory.policy.name, "docstatus", 2)
		frappe.db.commit()
		good[0][-1] = "1"
		self.refused(lambda: self.bring(doc, self.text(good)), factory.policy.name, "not an approved policy")
		self.assertEqual(self.kept(doc), kept)

	def test_a_heading_nobody_knows(self):
		"""`item_cod` is no `item_code`: the wrong item under it was left out, and the entry alone found a receipt."""
		factory = self.month()
		doc = self.draft(factory)
		first, second = factory.first, factory.second
		doc = self.bring(doc, self.text([self.row(factory, first, "3"), self.row(factory, second, "1")]))
		kept = self.kept(doc)
		heads = ["item_cod" if head == "item_code" else head for head in COLUMNS]
		self.assertNotEqual(heads, list(COLUMNS))
		rows = [self.row(factory, first, "1", item="_Settle Raw"), self.row(factory, second, "1", item="")]
		self.refused(lambda: self.bring(doc, self.text(rows, heads)), "item_cod")
		from openpyxl import Workbook

		out, workbook = io.BytesIO(), Workbook()
		for row in (heads, *rows):
			workbook.active.append([cell or None for cell in row])
		workbook.save(out)
		self.refused(lambda: self.bring(doc, out.getvalue(), "weights.xlsx"), "item_cod")
		self.assertEqual(self.kept(doc), kept)
		# with nothing under it nothing is lost
		for row in rows:
			row[heads.index("item_cod")] = ""
		doc = self.bring(doc, self.text(rows, heads))
		self.assertEqual(self.shares(doc), {first.name: 200, second.name: 200})
		(row,) = monthly.read_file(
			"x.csv", "row_id,expense_account,source_cost_center,value,note\n1,a,b,2,whatever"
		)
		self.assertEqual(row["value"], 2)

	def test_a_weight_that_nine_decimals_do_not_keep(self):
		"""14 and 6 of a tenth of a billionth were kept as one each: 200 and 200 instead of 280 and 120."""
		from openpyxl import Workbook

		factory = self.month()
		doc = self.draft(factory)
		first, second = factory.first, factory.second

		def csv_of(one, other):
			rows = [self.row(factory, first, one), self.row(factory, second, other)]
			return self.text(rows), "weights.csv"

		def excel_of(one, other):
			out, workbook = io.BytesIO(), Workbook()
			for row in (COLUMNS, self.row(factory, first, one), self.row(factory, second, other)):
				workbook.active.append([cell if cell != "" else None for cell in row])
			workbook.save(out)
			return out.getvalue(), "weights.xlsx"

		doc = self.bring(doc, *csv_of("3", "1"))
		kept = self.kept(doc)
		for title, file in (
			("csv", csv_of("0.0000000014", "0.0000000006")),
			("excel", excel_of(0.0000000014, 0.0000000006)),
			("excel, as text", excel_of("0.0000000014", "0.0000000006")),
		):
			with self.subTest(title):
				words = ("Line 2", "0.0000000014", "14", "Line 3", "0.0000000006", "6")
				self.refused(lambda file=file: self.bring(doc, *file), *words)
				self.assertEqual(self.kept(doc), kept)
		for one, other in (("1.0000000001", "1"), ("1", "0.3333333333"), ("123456789.123456789", "1")):
			with self.subTest(one=one, other=other):
				self.refused(lambda one=one, other=other: self.bring(doc, *csv_of(one, other)), "Line ")
				self.assertEqual(self.kept(doc), kept)
		for one, other, shares in (
			("14", "6", (280, 120)),
			("1.40000000000000", "0.600000000000", (280, 120)),  # zeros at the end change nothing
			("0.000000014", "0.000000006", (280, 120)),
			("0.700000000", "0.3", (280, 120)),
		):
			with self.subTest(one=one, other=other):
				doc = self.bring(doc, *csv_of(one, other))
				self.assertEqual(self.shares(doc), {first.name: shares[0], second.name: shares[1]})
		# a sum in a sheet ends in ...0004: that is not in the fifteen digits Excel itself shows
		doc = self.bring(doc, *excel_of(0.1 + 0.2, 0.1))
		self.assertEqual([row.value for row in doc.basis], [0.3, 0.1])
		self.assertEqual(self.shares(doc), {first.name: 300, second.name: 100})

	def test_a_draft_that_is_opened_and_saved_again(self):
		factory = self.month()
		doc = self.draft(factory)
		rows = [self.row(factory, factory.first, "0.123456789"), self.row(factory, factory.second, "0.3")]
		doc = self.bring(doc, self.text(rows))
		kept = self.kept(doc)
		self.assertEqual([row[-1] for row in kept[0]], [0.123456789, 0.3])
		for _again in range(2):
			frappe.set_user(MAKER)
			frappe.get_doc(json.loads(frappe.get_doc(doc.doctype, doc.name).as_json())).save()
			frappe.db.commit()
			self.assertEqual(self.kept(doc), kept)

	def test_rows_written_by_hand_or_by_another_program(self):
		factory = self.month()
		doc = self.draft(factory)

		def save(value, center="Factory", again=0):
			frappe.set_user(MAKER)
			sent = frappe.get_doc(doc.doctype, doc.name).as_dict()
			good = dict(zip(COLUMNS, self.row(factory, factory.first, 1), strict=True))
			other = dict(zip(COLUMNS, self.row(factory, factory.second, value, center=center), strict=True))
			sent["basis"] = [good, *[{k: v for k, v in other.items() if v is not None}] * (1 + again)]
			saved = frappe.get_doc(sent)
			saved.save()
			frappe.db.commit()
			frappe.set_user("Administrator")
			return saved.reload()

		for value in (
			"0,5",
			"",
			None,
			"NaN",
			float("nan"),
			float("inf"),
			-1,
			"x",
			True,
			"0.0000000006",
			6e-10,
		):
			with self.subTest(value=value):
				self.refused(lambda value=value: save(value), "row 2")
				self.assertEqual(doc.reload().basis, [])
		for value in (0.5, "0.5"):
			self.assertEqual(
				self.shares(save(value)), {factory.first.name: 266.67, factory.second.name: 133.33}
			)
		# what may be put right in the table itself is kept, and nothing is sent for review with it
		for more in ({"center": "Kitchen"}, {"again": 1}):
			with self.subTest(**more):
				doc = save(1, **more)
				self.assertEqual(doc.status, "Blocked")
				self.assertIn("row ", doc.problems)

	def test_a_row_of_a_cost_that_has_nothing_to_divide(self):
		"""Neither spent nor loaded this month: its rows are looked at all the same."""
		factory = self.month(**{"Power Expense": {"basis": "Weight of Each Receipt"}})
		doc = self.draft(factory)
		rows = [
			self.row(factory, factory.first, "1"),
			self.row(factory, factory.second, "1"),
			[
				*self.row(factory, factory.first, "1", account="Power Expense")[:2],
				"MAT-STE-NONE",
				"",
				"",
				"",
				"1",
			],
		]
		self.refused(lambda: self.bring(doc, self.text(rows)), "Line 4", "MAT-STE-NONE")

	def test_other_imports_read_numbers_as_before(self):
		(row,) = monthly.read_file(
			"x.csv", 'row_id,expense_account,source_cost_center,value\n1,a,b,"1,000.5"'
		)
		self.assertEqual(row["value"], 1000.5)


class TestNothingToPost(SettlementCase):
	"""All of the goods were sold and nothing is moved to another account, or nothing differs: no document of ERPNext is
	needed, and the month is closed no earlier for that."""

	def months(self):
		for title, example in (
			("all sold", {"actual": 400, "sold": 100}),
			("no difference", {"actual": 240, "sold": 60}),
		):
			yield title, Factory().example(**example)

	@contextmanager
	def early(self, factory):
		with patch("controlling.settlement.now_datetime", return_value=get_datetime(factory.day(31))):
			yield

	@contextmanager
	def setting(self, doctype, field, value):
		before = frappe.db.get_singles_dict(doctype).get(field) or ""  # as it is stored

		def put(value):
			frappe.db.set_single_value(doctype, field, value)
			frappe.clear_document_cache(doctype, doctype)
			frappe.db.commit()

		put(value)
		try:
			yield
		finally:
			frappe.db.rollback()
			put(before)

	def frozen(self, factory):
		return self.setting("Accounts Settings", "acc_frozen_upto", factory.day(31))

	def frozen_stock(self, factory):
		return self.setting("Stock Settings", "stock_frozen_upto", factory.day(31))

	@contextmanager
	def closed_period(self, factory):
		period = frappe.get_doc(
			doctype="Accounting Period",
			period_name=factory.abbr,
			company=factory.company,
			start_date=factory.day(1),
			end_date=factory.day(31),
			closed_documents=[{"document_type": "Journal Entry", "closed": 1}],
		).insert()
		frappe.db.commit()
		try:
			yield
		finally:
			frappe.db.rollback()
			period.delete()
			frappe.db.commit()

	@contextmanager
	def valued_again(self, factory, status="Queued"):
		doc = frappe.get_doc(
			doctype="Repost Item Valuation",
			based_on="Item and Warehouse",
			company=factory.company,
			item_code=factory.item,
			warehouse=factory.n("Goods A"),
			posting_date=factory.day(1),
			posting_time="00:00:00",
		)
		doc.flags.dont_run_in_test = True
		doc.insert().submit()
		doc.db_set("status", status)
		frappe.db.commit()
		try:
			yield
		finally:
			frappe.db.rollback()
			doc.db_set("status", "Completed")
			frappe.db.commit()

	WAYS = ("early", "frozen", "frozen_stock", "closed_period", "valued_again")

	def test_not_before_its_time(self):
		for title, factory in self.months():
			doc = factory.settle(approve=False)
			self.assertEqual((doc.status, doc.documents), ("Ready", []), doc.problems)
			doc.send_for_review()
			frappe.db.commit()
			before = factory.books()
			for way in self.WAYS:
				with self.subTest(title, way=way), getattr(self, way)(factory):
					self.refused(lambda doc=doc, factory=factory: factory.submit(doc))
					self.assertEqual(factory.held(), 0)
					# the figures may be looked at, and are not sent for review
					other = Factory().example(**self.shape(title)) if way == "early" else None
					if other:
						with self.early(other):
							draft = other.settle(approve=False)
							self.assertEqual((draft.status, draft.documents), ("Preview Only", []))
							self.assertTrue(draft.closed)
							self.refused(draft.send_for_review)
			self.assertEqual(factory.books(), before)
			doc = factory.submit(doc)
			frappe.db.commit()
			factory.post(doc)
			self.assertEqual((doc.status, doc.documents), ("Completed", []), doc.findings)
			self.assertEqual((factory.books(), factory.made_by_settlements()), (before, 0))

	@staticmethod
	def shape(title):
		return {"actual": 400, "sold": 100} if title == "all sold" else {"actual": 240, "sold": 60}

	def test_a_draft_shows_why(self):
		for title, factory in self.months():
			for way in self.WAYS:
				with self.subTest(title, way=way), getattr(self, way)(factory):
					doc = frappe.new_doc(
						"Production Cost Settlement", company=factory.company, from_date=factory.day(1)
					)
					doc.append("sources", self.source(factory))
					figures = settlement.compute(doc.update(self.period(factory)))
					self.assertEqual(figures.problems, [])
					self.assertEqual(figures.documents, [])
					code = {"early": "FUTURE", "valued_again": "REPOST"}.get(way, "FROZEN")
					self.assertEqual({code}, {code for code, _text in figures.closed})

	@staticmethod
	def source(factory):
		return {"expense_account": factory.n("Gas Expense"), "cost_center": factory.n("Factory")}

	@staticmethod
	def period(factory):
		return {**factory.period, "closing_on": f"{factory.day(31)} 23:59:59"}

	def test_what_comes_in_the_way_after_the_approval(self):
		for title, factory in self.months():
			for way, status in (("frozen", "Not Posted"), ("valued_again", "Waiting for Repost")):
				with self.subTest(title, way=way):
					doc = factory.settle(post=False)
					before, held = factory.books(), factory.held()
					self.assertEqual(doc.status, "Approved")
					with getattr(self, way)(factory):
						factory.post(doc)
						self.assertEqual(doc.status, status)
						self.assertTrue(doc.findings)
						self.assertFalse(doc.completed_on)
						settlement_posting.follow_up()
						self.assertEqual(doc.reload().status, status)
					if way == "frozen":
						frappe.set_user(CHECKER)
						frappe.get_doc(doc.doctype, doc.name).resume()
						frappe.db.commit()
						factory.post(doc)
					else:
						settlement_posting.follow_up()
						doc.reload()
					self.assertEqual((doc.status, doc.findings), ("Completed", None))
					self.assertEqual((factory.books(), factory.held()), (before, held))
					doc = factory.reverse(doc)
					self.assertEqual((doc.status, factory.held()), ("Reversed", 0))

	def test_a_review_is_confirmed_when_it_may_be(self):
		for title, factory in self.months():
			doc = factory.settle()
			late = factory.spend(50, day=25)
			frappe.db.commit()
			self.assertEqual(doc.reload().status, "Needs Review")

			def confirm(doc=doc):
				frappe.set_user(CHECKER)
				frappe.get_doc(doc.doctype, doc.name).confirm_review()

			self.refused(confirm)
			late.reload().cancel()
			frappe.db.commit()
			for way in ("frozen", "valued_again"):
				with self.subTest(title, way=way), getattr(self, way)(factory):
					self.refused(confirm)
					self.assertEqual(doc.reload().status, "Needs Review")
			confirm()
			frappe.set_user("Administrator")
			self.assertEqual((doc.reload().status, doc.documents), ("Completed", []))


class TestGoodsThatCameBack(SettlementCase):
	"""80 of the 100 are sold and 20 of them come back in the month: the 60 that stayed sold cost 744, and 96 more."""

	def month(self, back=None, sold=80, kind="Sales Invoice", loads=None, **sources):
		factory = Factory()
		factory.component("Power Expense", "Power")
		factory.made = factory.make(loaded=240)
		factory.sale = factory.sell(sold, day=8, kind=kind)
		factory.returns = [
			factory.sell(-qty, against=factory.sale, kind=kind, **more) for qty, more in back or ()
		]
		factory.gas = factory.spend(400 if not loads else 300)
		if loads:
			factory.spend(100, account="Power Expense")
		factory.evidence = factory.prove(factory.made, loads or 240)
		factory.allow(sources=("Gas Expense", "Power Expense") if loads else ("Gas Expense",))
		frappe.db.commit()
		return factory

	def seen(self, factory, sold, stock):
		"""Both views of the report say the same of the goods sold, and neither touches the books."""
		filters = {"company": factory.company, **factory.period}
		before = factory.books()
		rows = settled_cost.execute({**filters, "group_by": "Item"})[1]
		found = {
			row["kind"]: (row["qty"], row["original"], row["settled"], row["cost"])
			for row in rows
			if not row.get("is_total")
		}
		self.assertEqual(
			found, {k: v for k, v in (("Sold in the Month", sold), ("In the Closing Stock", stock)) if v}
		)
		total = [row for row in rows if row.get("is_total")][0]
		self.assertEqual(total["cost"], flt(sum(v[-1] for v in (sold, stock) if v), 2))
		bridge = settled_cost.execute({**filters, "view": settled_cost.LEDGER})[1]
		self.assertFalse([row for row in bridge if row.get("is_wrong")])
		self.assertEqual(
			[row["amount"] for row in bridge if row.get("is_total")], list(sold[1:]) if sold else [0, 0, 0]
		)
		self.assertEqual(factory.books(), before)
		# as the stock ledger has it: what left for customers in the month, less what they brought back
		(ledger,) = frappe.db.sql(
			"""select -sum(actual_qty), -sum(stock_value_difference) from `tabStock Ledger Entry` where company = %s
				and item_code = %s and is_cancelled = 0 and voucher_type in ('Sales Invoice', 'Delivery Note')
				and posting_date between %s and %s""",
			(factory.company, factory.item, *factory.period.values()),
		)
		self.assertEqual(tuple(flt(value, 2) for value in ledger), tuple(sold[:2]) if sold else (0, 0))

	def test_in_every_way(self):
		usual, stock = (60, 744, 96, 840), (40, 496, 64, 560)
		for title, month in (
			("one return", {"back": [(20, {"day": 12})]}),
			("two returns", {"back": [(15, {"day": 12}), (5, {"day": 13})]}),
			("a delivery", {"back": [(20, {"day": 12})], "kind": "Delivery Note"}),
			(
				"two costs",
				{"back": [(20, {"day": 12})], "loads": {"Gas Expense": 140, "Power Expense": 100}},
			),
		):
			with self.subTest(title):
				factory = self.month(**month)
				doc = factory.settle()
				self.assertEqual(doc.status, "Completed", doc.findings or doc.problems)
				self.assertEqual(factory.stock(), (40, 560))
				self.seen(factory, usual, stock)
				doc = factory.reverse(doc)
				self.assertEqual((doc.status, factory.stock()), ("Reversed", (40, 496)), doc.findings)

	def test_into_another_warehouse(self):
		for kind in ("Sales Invoice", "Delivery Note"):
			with self.subTest(kind):
				factory = self.month(back=[(20, {"day": 12, "warehouse": "Goods B"})], kind=kind)
				doc = factory.settle()
				self.assertEqual(doc.status, "Completed", doc.findings or doc.problems)
				self.assertEqual((factory.stock(), factory.stock("Goods B")), ((20, 280), (20, 280)))
				self.seen(factory, (60, 744, 96, 840), (40, 496, 64, 560))

	def test_all_of_it(self):
		factory = self.month(back=[(80, {"day": 12})])
		doc = factory.settle()
		self.assertEqual((doc.status, factory.stock()), ("Completed", (100, 1400)), doc.findings)
		self.seen(factory, None, (100, 1240, 160, 1400))

	def test_a_return_that_was_cancelled(self):
		factory = self.month(back=[(20, {"day": 12})])
		factory.returns[0].cancel()
		frappe.db.commit()
		doc = factory.settle()
		self.assertEqual((doc.status, factory.stock()), ("Completed", (20, 280)), doc.findings)
		self.seen(factory, (80, 992, 128, 1120), (20, 248, 32, 280))

	def test_a_return_that_came_later(self):
		"""In the next month, or in the evening of the last day, when the month was closed at noon: neither is in the figures of
		the settlement, and the cost of its goods does not change behind it."""
		with self.subTest("the next month"):
			factory = self.month()
			doc = factory.settle()
			factory.sell(-20, day="2026-04-10", against=factory.sale)
			frappe.db.commit()
			self.assertEqual(doc.reload().status, "Completed", doc.findings)
			self.seen(factory, (80, 992, 128, 1120), (20, 248, 32, 280))
		with self.subTest("after the closing time"):
			factory = self.month()
			doc = factory.settle(closing_on=f"{factory.period['to_date']} 12:00:00")
			self.assertEqual(doc.status, "Completed", doc.findings or doc.problems)
			factory.sell(-20, day=31, time="20:00:00", against=factory.sale)
			frappe.db.commit()
			rows = settled_cost.execute({"company": factory.company, **factory.period, "group_by": "Item"})[1]
			self.assertEqual(
				[(r["qty"], r["original"], r["settled"]) for r in rows if r["kind"] == "Sold in the Month"],
				[(80, 992, 128)],
			)

	def test_beside_another_sale_and_in_the_other_reports(self):
		"""The return goes to the row it takes back, not to another sale of the same goods."""
		factory = self.month(sold=50, back=[(20, {"day": 12})])
		other = factory.sell(30, day=9, customer=2)
		frappe.db.commit()
		doc = factory.settle()
		self.assertEqual(doc.status, "Completed", doc.findings or doc.problems)
		self.seen(factory, (60, 744, 96, 840), (40, 496, 64, 560))
		rows = settled_cost.execute(
			{"company": factory.company, **factory.period, "group_by": "Item, Customer, Voucher"}
		)[1]
		self.assertEqual(
			{
				row["voucher_no"]: (row["qty"], row["original"], row["cost"])
				for row in rows
				if row.get("customer")
			},
			{factory.sale.name: (30, 372, 420), other.name: (30, 372, 420)},
		)
		# the sales report has the return on its own rows, and comes to the same
		rows = sales_profitability.execute({"company": factory.company, **factory.period})[1]
		self.assertEqual(
			[
				flt(sum(flt(row.get(name)) for row in rows if not row.get("is_total")), 2)
				for name in ("cogs", "settled")
			],
			[744, 96],
		)


class TestChangedAfterTheApproval(SettlementCase):
	"""Figures of the approval stand only beside the books of the approval. 80 sold at 992 and 128 more are 1,120; with 20 that
	came back later the stock ledger says 744, and 744 with 128 is what nobody approved."""

	APPROVED = ((80, 992, 128, 1120), (20, 248, 32, 280))
	month = TestGoodsThatCameBack.month
	WRONG = (872, 1088, 840, 744, 96)

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")

	def both(self, factory, **more):
		"""[(columns, rows, message)] of the two views."""
		filters = {"company": factory.company, **factory.period, **more}
		return [settled_cost.execute({**filters, "view": view})[:3] for view in settled_cost.VIEWS]

	def exported(self, factory, view, kind):
		"""The file somebody downloads, as text: no message of the page is in it."""
		from frappe.desk import query_report
		from frappe.utils.xlsxutils import read_xlsx_file_from_attached_file

		frappe.local.form_dict = frappe._dict(
			report_name="Settled Production Cost",
			file_format_type=kind,
			filters=json.dumps({"company": factory.company, **factory.period, "view": view}),
			visible_idx="[]",
			csv_delimiter=",",
			csv_quoting="2",
			csv_decimal_sep=".",
			include_filters=0,
		)
		query_report.export_query()
		content = frappe.response.get("filecontent") or frappe.response.get("result")
		if kind == "Excel":
			return read_xlsx_file_from_attached_file(fcontent=content)
		return list(csv.reader(io.StringIO(content.decode() if isinstance(content, bytes) else content)))

	def withheld(self, factory, doc, *words, **more):
		"""Neither view, nor a file of it, has a figure of the settlement. Each says which it is, and why."""
		before, status = factory.books(), frappe.db.get_value(doc.doctype, doc.name, "status")
		for columns, rows, message in self.both(factory, **more):
			amounts = [c["fieldname"] for c in columns if c["fieldtype"] in ("Currency", "Float")]
			self.assertFalse([row for row in rows if any(row.get(name) for name in amounts)], rows)
			text = " ".join(str(value) for row in rows for value in row.values())
			for word in (doc.name, *words):
				self.assertIn(word, text)
				self.assertIn(word, message)
		for view in settled_cost.VIEWS:
			for kind in ("Excel", "CSV"):
				table = self.exported(factory, view, kind)
				text = " ".join(str(cell) for row in table for cell in row)
				for word in (doc.name, *words):
					self.assertIn(word, text)
				figures = {
					abs(flt(cell))
					for row in table[1:]
					for cell in row
					if isinstance(cell, int | float) or str(cell).replace(".", "").isdigit()
				}
				self.assertFalse(figures - {0}, table)
		self.assertEqual(factory.books(), before)
		self.assertEqual(frappe.db.get_value(doc.doctype, doc.name, "status"), status)

	def shown(self, factory):
		TestGoodsThatCameBack.seen(self, factory, *self.APPROVED)

	def test_a_return_that_was_entered_later(self):
		for kind in ("Sales Invoice", "Delivery Note"):
			for warehouse, status in (("Goods A", "Needs Review"), ("Goods B", None)):
				with self.subTest(kind=kind, warehouse=warehouse):
					factory = self.month(kind=kind)
					doc = factory.settle()
					self.assertEqual(doc.status, "Completed", doc.findings or doc.problems)
					self.shown(factory)
					late = factory.sell(-20, day=12, against=factory.sale, kind=kind, warehouse=warehouse)
					frappe.db.commit()
					if status:  # goods in a warehouse the settlement never saw leave its status as it is
						self.assertEqual(doc.reload().status, status)
					self.withheld(factory, doc, late.name)
					# it is taken back: the books say again what was approved, and so does the report
					late.reload().cancel()
					frappe.db.commit()
					self.shown(factory)

	def test_a_return_that_was_cancelled_later(self):
		for kind in ("Sales Invoice", "Delivery Note"):
			for warehouse in ("Goods A", "Goods B"):
				with self.subTest(kind=kind, warehouse=warehouse):
					factory = self.month(back=[(20, {"day": 12, "warehouse": warehouse})], kind=kind)
					doc = factory.settle()
					self.assertEqual(doc.status, "Completed", doc.findings or doc.problems)
					TestGoodsThatCameBack.seen(self, factory, (60, 744, 96, 840), (40, 496, 64, 560))
					factory.returns[0].reload().cancel()
					frappe.db.commit()
					self.withheld(factory, doc, factory.returns[0].name)

	def test_a_return_of_the_next_month(self):
		factory = self.month()
		doc = factory.settle()
		late = factory.sell(-20, day="2026-04-10", against=factory.sale)
		frappe.db.commit()
		self.shown(factory)
		late.reload().cancel()
		frappe.db.commit()
		self.shown(factory)
		self.assertEqual(doc.reload().status, "Completed")

	def test_goods_that_left_after_the_closing_time(self):
		"""The month was closed at noon, and nothing had moved after that. What leaves that evening, once it is approved, is in no
		figure of the settlement: it may come and go."""
		factory = self.month()
		doc = factory.settle(closing_on=f"{factory.period['to_date']} 12:00:00")
		self.assertEqual(doc.status, "Completed", doc.findings or doc.problems)
		evening = factory.sell(5, day=31, time="20:00:00")
		frappe.db.commit()
		self.assertEqual(factory.stock(), (15, 210))
		for step in ("it left", "it came back"):
			with self.subTest(step):
				if step == "it came back":
					evening.reload().cancel()
					frappe.db.commit()
				rows = self.both(factory, group_by="Item")[0][1]
				self.assertEqual(
					[
						(row["qty"], row["original"], row["settled"], row["cost"])
						for row in rows
						if row.get("qty")
					],
					list(self.APPROVED),
				)

	def test_an_earlier_month_that_was_changed(self):
		"""Goods that are said now to have been there before the month: what the sales took of them has another value."""
		factory = self.month()
		doc = factory.settle()
		row = {"item_code": factory.item, "qty": 100, "basic_rate": 1, "t_warehouse": factory.n("Goods A")}
		row.update(expense_account=factory.n("Temporary Opening"), cost_center=factory.n("Main"))
		factory.stock_entry("Material Receipt", "2026-02-10", "09:00:00", [row])
		frappe.db.commit()
		self.withheld(factory, doc, factory.sale.name)

	def test_a_cost_that_was_entered_later(self):
		factory = self.month()
		doc = factory.settle()
		late = factory.spend(50)
		frappe.db.commit()
		self.withheld(factory, doc, late.name)

	def test_a_status_alone_says_nothing(self):
		factory = self.month()
		doc = factory.settle()
		settlement_posting.needs_review(doc.name, "test")
		frappe.db.commit()
		self.shown(factory)
		self.assertIn(doc.name, self.both(factory)[0][2])
		# and one whose record of the approval is gone cannot be compared
		doc.reload().db_set("snapshot", None)
		frappe.db.commit()
		self.withheld(factory, doc)

	def test_the_months_that_did_not_change(self):
		"""They stay, and no total is given for what is not all there."""
		factory = self.month()
		march = factory.settle()
		other = factory.make(qty=100, loaded=240, day="2026-04-05")
		factory.spend(400, day="2026-04-20")
		factory.month = "2026-04"
		factory.prove(other, 240)
		frappe.db.commit()
		april = factory.settle()
		self.assertEqual(april.status, "Completed", april.findings or april.problems)
		late = factory.sell(-20, day="2026-03-12", against=factory.sale)
		frappe.db.commit()
		late.reload().cancel()
		factory.sell(5, day="2026-04-25")
		frappe.db.commit()
		filters = {"company": factory.company, "from_date": "2026-03-01", "to_date": "2026-04-30"}
		_columns, rows, message = settled_cost.execute({**filters, "group_by": "Item"})[:3]
		self.assertIn(april.name, message)
		self.assertNotIn(f"{march.name}:", message)
		self.assertEqual({str(row["month"]) for row in rows if row.get("cost")}, {"2026-03-01"})
		self.assertFalse([row for row in rows if row.get("is_total") and row.get("cost")])

	def test_the_way_to_a_new_figure(self):
		"""Not from the report: the return goes, the settlement is taken back, the return comes again and all is approved anew."""
		factory = self.month()
		doc = factory.settle()
		late = factory.sell(-20, day=12, against=factory.sale)
		frappe.db.commit()
		self.withheld(factory, doc, late.name)
		late.reload().cancel()
		frappe.db.commit()
		doc = factory.reverse(doc)
		self.assertEqual(doc.status, "Reversed", doc.findings)
		self.assertEqual(self.both(factory)[0][1], [])
		factory.sell(-20, day=12, against=factory.sale)
		frappe.db.commit()
		again = factory.settle()
		self.assertEqual(again.status, "Completed", again.findings or again.problems)
		TestGoodsThatCameBack.seen(self, factory, (60, 744, 96, 840), (40, 496, 64, 560))


class TestTakingBack(SettlementCase):
	"""15 of one batch and 25 of the other are left. A reversal ends only when each of them is there again, and when nothing
	of what was posted is left on any account."""

	def month(self, **more):
		factory = Factory(batches=True)
		factory.one, factory.other = f"{factory.abbr}-1", f"{factory.abbr}-2"
		factory.made = factory.make(batches={factory.one: 55, factory.other: 45})
		for batch, qty in ((factory.one, 40), (factory.other, 20)):
			factory.sell(qty, batch=batch)
		factory.gas = factory.spend(400)
		factory.evidence = factory.prove(factory.made, 240)
		factory.allow(**more)
		frappe.db.commit()
		return factory

	def taken_back(self, factory, doc, status="Reversed"):
		doc = factory.reverse(doc)
		self.assertEqual(doc.status, status, doc.findings)
		self.assertEqual(doc.docstatus, 2 if status == "Reversed" else 1)
		return doc

	def go_on(self, factory, doc):
		"""Continue, and the worker."""
		frappe.set_user(CHECKER)
		frappe.get_doc(doc.doctype, doc.name).resume()
		frappe.db.commit()
		settlement_posting.reverse(doc.name)
		frappe.set_user("Administrator")
		return doc.reload()

	def test_each_batch_is_there_again(self):
		factory = self.month()
		doc = factory.settle()
		self.assertEqual((doc.status, factory.stock()), ("Completed", (40, 560)), doc.findings)
		held, real = factory.held(), settlement.Settlement.batches_of
		moved = {factory.one: 20, factory.other: 20}

		def mixed(figures, place):
			found = real(figures, place)
			return {batch: type(qty)(moved[batch]) for batch, qty in found.items()}

		with patch.object(settlement.Settlement, "batches_of", mixed):
			doc = self.taken_back(factory, doc, "Reversal Failed")
			for word in (factory.one, factory.other, "15", "25", "20"):
				self.assertIn(word, doc.findings)
			self.assertEqual(factory.held(), held)
			# asked again while it is still so: it says the same and cancels nothing twice
			cancelled = factory.books()
			self.assertEqual(self.go_on(factory, doc).status, "Reversal Failed")
			self.assertEqual((factory.books(), factory.held()), (cancelled, held))
		self.assertEqual(self.go_on(factory, doc).status, "Reversed", doc.findings)
		self.assertEqual((factory.books(), factory.held()), (cancelled, 0))
		self.assertEqual(factory.stock(), (40, 496))

	def leftover(self, name, amount):
		"""The database answers as if so much of the document were still in the ledger. Nothing is written."""
		real = frappe.db.sql

		def sql(query, values=(), *args, **kwargs):
			found = real(query, values, *args, **kwargs)
			text = str(query)
			if "tabGL Entry" in text and "sum(" in text and name in str(values) and "group by" in text:
				if found and isinstance(found[0], dict):
					row = found[0]
					row.update({key: flt(value) + amount for key, value in row.items() if key == "amount"})
				elif not found and kwargs.get("as_dict"):
					found = [
						frappe._dict(company="_C", account="_Leftover", cost_center="_Center", amount=amount)
					]
			return found

		return patch.object(frappe.local.db, "sql", sql)

	def test_nothing_is_left_on_an_account(self):
		factory = self.month(reclassify=True)
		doc = factory.settle()
		self.assertEqual(
			[row.document_type for row in doc.documents], ["Stock Reconciliation", "Journal Entry"]
		)
		held = factory.held()
		for row in doc.documents:
			with self.subTest(row.document_type), self.leftover(row.document, 0.01):
				if doc.status == "Completed":
					doc = self.taken_back(factory, doc, "Reversal Failed")
				else:
					doc = self.go_on(factory, doc)
				self.assertEqual(doc.status, "Reversal Failed")
				self.assertIn(row.document, doc.findings)
				self.assertIn("0.01", doc.findings)
				self.assertEqual(factory.held(), held)
		self.assertEqual(self.go_on(factory, doc).status, "Reversed", doc.findings)
		self.assertEqual((factory.held(), factory.stock(), factory.profit()), (0, (40, 496), 296))
		for account in ("Settlement Contra", "Sales Cost Difference"):
			self.assertEqual(factory.balance(account), 0)

	def test_the_goods_are_valued_again_first(self):
		factory = self.month()
		doc = factory.settle()
		again = TestNothingToPost()
		with patch.object(settlement_posting, "pending", return_value={"Failed": ["RIV-1"]}):
			with patch.object(settlement_posting, "dependents", return_value=[]):
				doc = self.taken_back(factory, doc, "Reversal Failed")
		self.assertIn("RIV-1", doc.findings)
		self.assertTrue(factory.held())
		with again.valued_again(factory):
			self.assertEqual(self.go_on(factory, doc).status, "Reversing")
			settlement_posting.follow_up()
			self.assertEqual(doc.reload().status, "Reversing")
		settlement_posting.follow_up()
		self.assertEqual((doc.reload().status, factory.held()), ("Reversed", 0), doc.findings)

	def half(self):
		"""10 left in one warehouse and 30 in the other, a document each, and the second one was refused."""
		factory = Factory()
		factory.made = factory.make()
		factory.move(30)
		factory.sell(60)
		factory.spend(400)
		factory.evidence = factory.prove(factory.made, 240)
		factory.allow()
		frappe.db.commit()
		real = settlement_posting.post_stock

		def refuse(doc, row, figures):
			if row.step == "Stock 2":
				raise settlement_posting.Stopped("refused by the test")
			return real(doc, row, figures)

		with patch.object(settlement, "ROWS", 1), patch.object(settlement_posting, "post_stock", refuse):
			doc = factory.settle()
		self.assertEqual((doc.status, len(doc.documents)), ("Partly Failed", 2))
		self.assertEqual(self.of(factory, doc, "Stock 1"), ["Goods A"])
		self.assertEqual((factory.stock(), factory.stock("Goods B")), ((10, 140), (30, 372)))
		return factory, doc

	def of(self, factory, doc, step):
		return [row.warehouse.removesuffix(f" - {factory.abbr}") for row in doc.balances if row.step == step]

	def whole(self, factory):
		"""Both ledgers say the same of the stock, and neither lost a coin."""
		(in_stock,) = frappe.db.sql(
			"select sum(stock_value_difference) from `tabStock Ledger Entry` where company = %s and is_cancelled = 0",
			factory.company,
		)[0]
		self.assertEqual(flt(in_stock, 2), factory.balance("Stock In Hand"))
		(open_,) = frappe.db.sql(
			"select sum(debit - credit) from `tabGL Entry` where company = %s and is_cancelled = 0",
			factory.company,
		)[0]
		self.assertEqual(flt(open_, 2), 0)

	def test_only_a_part_was_posted(self):
		"""Only the first has anything to take back."""
		factory, doc = self.half()
		doc = self.taken_back(factory, doc)
		self.assertEqual((factory.stock(), factory.stock("Goods B")), ((10, 124), (30, 372)))
		self.assertEqual(factory.held(), 0)
		self.whole(factory)

	def test_what_happens_to_the_goods_that_were_never_valued(self):
		"""The other warehouse has the value it always had: what leaves it, or is reserved in it, keeps nothing from being taken
		back, and stays."""
		out = "2026-04-05"
		for title, action, left in (
			("sold", lambda f: f.sell(5, day=out, warehouse="Goods B"), (25, 310)),
			(
				"delivered",
				lambda f: f.sell(5, day=out, warehouse="Goods B", kind="Delivery Note"),
				(25, 310),
			),
			("reserved", lambda f: f.reserve(5, "Goods B"), (30, 372)),
			("moved on", lambda f: f.move(5, day=out, source="Goods B", target="Stores"), (25, 310)),
		):
			with self.subTest(title):
				factory, doc = self.half()
				made = action(factory)
				frappe.db.commit()
				doc = self.taken_back(factory, doc)
				self.assertEqual((factory.stock(), factory.stock("Goods B")), ((10, 124), left))
				self.assertEqual(made.reload().docstatus, 1)
				self.assertEqual(factory.held(), 0)
				freed = [(row.name, row.active_key, row.released_on) for row in doc.claims]
				self.assertTrue(all(when and not key for _name, key, when in freed))
				self.whole(factory)
				books = factory.books()
				settlement_posting.reverse(doc.name)  # the worker comes again: nothing is done twice
				settlement_posting.follow_up()
				doc.reload()
				self.assertEqual([(r.name, r.active_key, r.released_on) for r in doc.claims], freed)
				self.assertEqual(factory.books(), books)

	def test_what_happens_to_the_goods_that_were_valued(self):
		out = "2026-04-05"
		for title, action in (
			("sold", lambda f: f.sell(5, day=out)),
			("reserved", lambda f: f.reserve(5)),
			("moved to the other", lambda f: f.move(5, day=out)),
			("moved here", lambda f: f.move(5, day=out, source="Goods B", target="Goods A")),
		):
			with self.subTest(title):
				factory, doc = self.half()
				made = action(factory)
				frappe.db.commit()
				books, held = factory.books(), factory.held()
				name = made.name
				if title == "reserved":
					name = frappe.db.get_value("Stock Reservation Entry", {"voucher_no": made.name})
				self.refused(lambda: self.asked(doc), name)
				self.assertEqual((factory.books(), factory.held()), (books, held))
				self.assertEqual(doc.reload().status, "Partly Failed")
				made.reload().cancel()
				frappe.db.commit()
				self.taken_back(factory, doc)
				self.assertEqual((factory.stock(), factory.stock("Goods B")), ((10, 124), (30, 372)))
				self.whole(factory)

	def asked(self, doc):
		frappe.set_user(CHECKER)
		frappe.get_doc(doc.doctype, doc.name).reverse("test")

	def test_the_other_goods_leave_while_it_is_taken_back(self):
		"""Both were posted. The second document is taken back first: from then on its goods are not asked about again."""
		factory = Factory()
		factory.made = factory.make()
		factory.move(30)
		factory.sell(60)
		factory.spend(400)
		factory.prove(factory.made, 240)
		factory.allow()
		frappe.db.commit()
		with patch.object(settlement, "ROWS", 1):
			doc = factory.settle()
		self.assertEqual((doc.status, len(doc.documents)), ("Completed", 2), doc.findings)
		(second,) = self.of(factory, doc, "Stock 2")
		real = settlement_posting.reverse_step

		def then_sold(name, step):
			out = real(name, step)
			if step == "Stock 2":
				user = frappe.session.user
				frappe.set_user("Administrator")
				factory.sell(5, day="2026-04-05", warehouse=second)
				frappe.db.commit()
				frappe.set_user(user)
			return out

		with patch.object(settlement_posting, "reverse_step", then_sold):
			doc = self.taken_back(factory, doc)
		self.assertEqual(factory.stock(second), (25, 310))
		self.assertEqual(factory.held(), 0)
		self.whole(factory)

	def test_a_document_whose_rows_are_not_known(self):
		"""Which goods a document valued is read twice, from the settlement and from the document. Where the two differ nothing
		is cancelled."""
		factory, doc = self.half()
		row = next(row for row in doc.balances if row.step == "Stock 1")
		for step in (None, "Stock 2"):
			with self.subTest(step=step):
				row.db_set("step", step)
				frappe.db.commit()
				books = factory.books()
				self.refused(lambda: self.asked(doc), doc.documents[0].document, factory.n("Goods A"))
				self.assertEqual(factory.books(), books)
		row.db_set("step", "Stock 1")
		frappe.db.commit()
		self.taken_back(factory, doc)

	def test_without_the_record_of_the_approval(self):
		factory = self.month()
		doc = factory.settle()
		kept = doc.snapshot
		for broken in (None, "{}", json.dumps({**json.loads(kept), "balances": []})):
			with self.subTest(broken=broken and broken[:20]):
				doc.db_set("snapshot", broken)
				frappe.db.commit()
				doc = self.go_on(factory, doc) if doc.status == "Reversal Failed" else factory.reverse(doc)
				self.assertEqual((doc.status, doc.docstatus), ("Reversal Failed", 1), doc.findings)
				self.assertIn(factory.item, doc.findings)
				self.assertTrue(factory.held())
		doc.db_set("snapshot", kept)
		frappe.db.commit()
		self.assertEqual(self.go_on(factory, doc).status, "Reversed", doc.findings)


class TestSettlementsToCheck(SettlementCase):
	"""docs/tools/settlements_to_check.py as an administrator starts it, for one company of several whose names look alike to a
	search."""

	TOOL = frappe.get_app_path("controlling", "..", "docs", "tools", "settlements_to_check.py")

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		tag = frappe.generate_hash(length=4)
		cls.found = [f"{tag} Demo_A", f"{tag} DemoXA", f"{tag} Demo%A", f"{tag} Demo and A"]
		for name in cls.found:
			Factory(name=name).example().settle()

	def start(self, *args):
		return subprocess.run(
			[sys.executable, *args],
			capture_output=True,
			text=True,
			cwd=frappe.utils.get_bench_path() + "/sites",
		)

	def listed(self, *company):
		"""(the companies whose settlements it names, those whose policies it names)"""
		done = self.start(self.TOOL, frappe.local.site, *company)
		self.assertEqual(done.returncode, 0, done.stderr)
		rows = list(csv.DictReader(io.StringIO(done.stdout)))
		return tuple(
			{row["company"] for row in rows if row["finding"].startswith("POLICY") == policy}
			for policy in (False, True)
		)

	def test_only_the_company_that_was_named(self):
		for name in self.found:
			with self.subTest(name):
				settlements, policies = self.listed(name)
				self.assertLessEqual(settlements, {name})
				self.assertEqual(policies, {name})

	def test_all_of_them_only_when_none_was_named(self):
		self.assertLessEqual(set(self.found), self.listed()[1])
		for name in ("", " ", "%", "no such company"):
			with self.subTest(name):
				done = self.start(self.TOOL, frappe.local.site, name)
				self.assertNotEqual(done.returncode, 0)
				self.assertEqual(done.stdout, "")

	def test_it_cannot_write(self):
		code = f"""import runpy, frappe
tool = runpy.run_path({self.TOOL!r})
tool["Reader"].run = lambda self: frappe.db.sql("update tabCompany set modified = now()")
tool["main"]({frappe.local.site!r})"""
		done = self.start("-c", code)
		self.assertIn("READ ONLY", done.stderr)
