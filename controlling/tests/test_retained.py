"""CO-05: part of a cost is left on its cost center by a decision, and that is told apart from what is only left over and
from what waits for evidence.

January 2027, one factory: 400 of power, 240 of it on the goods and proven, so 160 is free. The sheet gives 75 and 25 to
two items and retains 60. The figures are typed from the assignment."""

import importlib.util
import json
import unittest

import frappe
from frappe.utils import add_days, flt

from controlling import allocation, retained, statement
from controlling.api import allocated_v1, epm_v1
from controlling.controlling.report.cost_after_allocation import cost_after_allocation
from controlling.tests import demo, sales
from controlling.tests.test_loading_compatibility import (
	COMPANY,
	GROUP,
	ITEMS,
	JAN,
	MAKING,
	POWER,
	SELLING,
	WAGES,
	HandLoading,
)

SHEET = "Monthly Cost Allocation"
WHY = "The generator stood still for a week"


class Retained(HandLoading):
	def month(self, spent=400, load=240):
		self.spend(spent)
		self.entry = self.make(load, materials=1000)
		self.prove((self.entry, 0, load))

	def sheet(self, *shares, keep=None, basis="Amount", period=JAN, save=True, **fields):
		"""shares: the values of the two items. keep: {account: amount} of the factory."""
		doc = frappe.get_doc(
			doctype=SHEET,
			company=COMPANY,
			from_date=period[0],
			to_date=period[1],
			reference=fields.pop("reference", "January file"),
			details=[
				{
					"row_id": f"R{number}",
					"expense_account": self.name(POWER),
					"source_cost_center": self.name(MAKING),
					"item_code": item,
					"basis": basis,
					"value": value,
				}
				for number, (item, value) in enumerate(zip(ITEMS, shares, strict=False))
			],
			retained=[
				{
					"expense_account": self.name(account),
					"source_cost_center": self.name(MAKING),
					"amount": amount,
					"reason": WHY,
				}
				for account, amount in (keep or {}).items()
			],
			**fields,
		)
		return doc.insert() if save else doc

	def approve(self, doc):
		if doc.details:
			doc.prepare_analysis()
		doc.submit()
		return doc

	def apply(self, doc):
		self.approve(doc)
		run = frappe.get_doc("Allocation Run", doc.preview())
		run.submit()
		doc.reload()
		return run

	def check(self, doc):
		(row,) = doc.checks
		return tuple(
			row.get(field)
			for field in ("ledger", "loaded", "held", "retained", "eligible", "given", "remaining")
		)

	def free(self, title="Another"):
		"""{account: units a second cycle, of its own, would take}."""
		found = allocation.compute(self.cycle(GROUP, title), *JAN)
		out = {}
		for row in found.lines:
			if row.gl_entry:
				name = row.account.removesuffix(f" - {self.abbr}")
				out[name] = flt(out.get(name, 0) - row.amount, 2)
		return out

	def kept(self, title="Another"):
		(segment,) = allocation.compute(self.cycle(GROUP, title), *JAN).segments
		return flt(segment.kept_on_purpose)

	def refused(self, text, function, *args, **kwargs):
		with self.assertRaisesRegex(frappe.ValidationError, text):
			function(*args, **kwargs)


class TestTheExample(Retained):
	def test_seventy_five_twenty_five_and_sixty(self):
		self.month()
		books = self.books()
		doc = self.sheet(75, 25, keep={POWER: 60})
		self.assertEqual(doc.problems, "")
		self.assertEqual(self.check(doc), (400, 240, 0, 60, 100, 100, 0))
		run = self.apply(doc)
		self.assertEqual(self.segment(run), (240, 0, 100, 100))
		self.assertEqual(run.segments[0].kept_on_purpose, 60)
		self.assertEqual(
			{row.target: row.amount for row in run.shares}, dict(zip(ITEMS, (75, 25), strict=True))
		)
		self.assertEqual(self.free(), {})  # nothing is left for another cycle
		self.assertEqual(self.kept(), 60)
		self.assertEqual(self.books(), books)

	def test_without_the_decision_it_is_only_left_over(self):
		self.month()
		doc = self.sheet(75, 25)
		self.assertEqual(self.check(doc), (400, 240, 0, 0, 160, 100, 60))
		self.apply(doc)
		self.assertEqual(self.free(), {POWER: 60})
		self.assertEqual(self.kept(), 0)

	def test_all_of_it_and_no_shares(self):
		self.month()
		books = self.books()
		doc = self.sheet(keep={POWER: 160})
		self.assertEqual((doc.status, doc.problems), ("Ready", ""))
		self.assertEqual(self.check(doc), (400, 240, 0, 160, 0, 0, 0))
		self.approve(doc)
		self.assertEqual((doc.status, doc.documents), ("Approved", []))
		self.assertEqual(self.free(), {})
		self.assertEqual(self.kept(), 160)
		self.assertEqual(self.books(), books)
		self.refused("only retains cost", doc.preview)
		self.assertFalse(frappe.get_all("Management Accounting Line Item", {"company": COMPANY}))

	def test_weights_divide_what_the_decision_leaves(self):
		"""3 and 1 of 100, not of 160 with 60 taken off a second time."""
		self.month()
		doc = self.sheet(3, 1, keep={POWER: 60}, basis="Weight")
		self.assertEqual([row.amount for row in doc.details], [75, 25])
		run = self.apply(doc)
		self.assertEqual(
			{row.target: row.amount for row in run.shares}, dict(zip(ITEMS, (75, 25), strict=True))
		)
		self.assertEqual(self.free(), {})

	def test_percentages_are_of_the_rest(self):
		self.month()
		doc = self.sheet(50, 25, keep={POWER: 60}, basis="Percent")
		self.assertEqual([row.amount for row in doc.details], [50, 25])
		self.assertEqual(self.check(doc), (400, 240, 0, 60, 100, 75, 25))
		self.apply(doc)
		self.assertEqual(self.free(), {POWER: 25})  # left over, and not the 60


class TestItIsProtected(Retained):
	def test_the_same_cycle_again(self):
		self.month()
		doc = self.sheet(75, 25, keep={POWER: 60})
		run = self.apply(doc)
		cycle = frappe.get_doc("Allocation Cycle", run.cycle)
		again = allocation.compute(cycle, *JAN)
		self.assertTrue(again.nothing_to_allocate)
		with self.apart(case="a late bill"):
			self.spend(50, date="2027-01-30")
			late = allocation.compute(cycle, *JAN)
			self.assertEqual((late.segments[0].pool, late.segments[0].kept_on_purpose), (50, 60))
		run.cancel()
		again = frappe.get_doc("Allocation Run", doc.reload().preview())
		self.assertEqual(
			(again.segments[0].loaded, again.segments[0].kept_on_purpose, again.segments[0].pool),
			(240, 60, 100),
		)

	def test_a_step_between_cost_centers(self):
		"""Such a step takes no notice of what goods carry; the 60 it must leave all the same."""
		self.month()
		self.approve(self.sheet(keep={POWER: 60}))
		cycle = demo.cycle(
			COMPANY,
			"_THL To selling",
			[{"title": "All", "source": MAKING, "account": POWER, "method": "Percentage"}],
			[(1, SELLING, {"value": 100})],
		)
		(segment,) = allocation.compute(cycle, *JAN).segments
		self.assertEqual((segment.kept_on_purpose, segment.pool), (60, 340))

	def test_through_a_cost_center_to_the_goods(self):
		"""What goods carry goes with the cost that moves, and is not taken out of the 60."""
		self.month()
		self.approve(self.sheet(keep={POWER: 60}))
		steps = [
			{"title": "One", "source": MAKING, "account": POWER, "method": "Percentage"},
			{
				"title": "Two",
				"source": SELLING,
				"account": POWER,
				"method": "Percentage",
				"target_type": "Item",
				"take_from": "Earlier Segments",
			},
		]
		targets = [(1, SELLING, {"value": 100}), (2, ITEMS[0], {"value": 100})]
		one, two = allocation.compute(demo.cycle(COMPANY, "_THL Two steps", steps, targets), *JAN).segments
		self.assertEqual((one.kept_on_purpose, one.allocated), (60, 340))
		self.assertEqual((two.loaded, two.pool), (240, 100))

	def test_what_waits_for_evidence_is_counted_once(self):
		"""The paper is taken back: 160 wait, the 60 with them, and never 220."""
		self.month()
		self.approve(self.sheet(keep={POWER: 60}))
		evidence = frappe.get_doc("Loading Evidence", {"company": COMPANY, "docstatus": 1})
		evidence.cancel()
		found = allocation.compute(self.cycle(), *JAN)
		(segment,) = found.segments
		self.assertEqual((flt(segment.pool), flt(segment.kept_on_purpose)), (0, 0))
		self.assertEqual(segment.held, 400)
		self.assertTrue([note for note in found.review if "waits for evidence too" in note], found.review)

	def test_goods_take_the_cost_later(self):
		"""Another 130 of the power is put on goods and proven: 30 is left of the 60, and that is said."""
		self.month()
		self.approve(self.sheet(keep={POWER: 60}))
		self.prove((self.make(130, date="2027-01-12"), 0, 130))
		found = allocation.compute(self.cycle(), *JAN)
		(segment,) = found.segments
		self.assertEqual((segment.loaded, segment.kept_on_purpose, flt(segment.pool)), (370, 30, 0))
		self.assertTrue([n for n in found.review if "30.0 of what" in n or "30 of what" in n], found.review)

	def test_the_ledger_falls(self):
		"""A credit of 120 leaves 40 of the 160: the decision takes no more than there is, and gives nothing back."""
		self.month()
		self.approve(self.sheet(keep={POWER: 60}))
		self.spend(-120, date="2027-01-28")
		(segment,) = allocation.compute(self.cycle(), *JAN).segments
		self.assertEqual((segment.loaded, segment.kept_on_purpose, flt(segment.pool)), (240, 40, 0))

	def test_a_run_over_part_of_the_month(self):
		"""No part of the month takes the 60, whichever half its entries are in."""
		self.spend(100, date="2027-01-05")
		self.spend(100, date="2027-01-25")
		self.approve(self.sheet(keep={POWER: 60}))
		for period in ((JAN[0], "2027-01-15"), ("2027-01-16", JAN[1])):
			found = allocation.compute(self.cycle(), *period)
			self.assertEqual((found.segments[0].kept_on_purpose, found.segments[0].pool), (60, 40))
			self.assertTrue([note for note in found.review if "longer period" in note], found.review)
			self.assertFalse([note for note in found.review if "not free any more" in note])
		(segment,) = allocation.compute(self.cycle(), JAN[0], "2027-02-28").segments
		self.assertEqual((segment.kept_on_purpose, segment.pool), (60, 140))

	def test_a_draft_is_no_decision(self):
		self.month()
		self.sheet(keep={POWER: 60})
		self.assertEqual(self.free(), {POWER: 160})

	def test_a_preview_from_before_the_decision(self):
		self.month()
		run = self.preview(self.cycle())
		self.approve(self.sheet(keep={POWER: 60}))
		self.refused("changed since this preview", run.submit)

	def test_two_sheets_of_one_cost(self):
		self.month()
		self.approve(self.sheet(keep={POWER: 60}))
		more = self.sheet(keep={POWER: 101})
		self.assertIn("only 100", more.problems)
		self.approve(self.sheet(keep={POWER: 100}, reference="Second"))
		self.assertEqual((self.kept(), self.free()), (160, {}))


class TestTheDecision(Retained):
	def test_no_more_than_is_free(self):
		self.month()
		doc = self.sheet(keep={POWER: 161})
		self.assertEqual(doc.status, "Draft")
		self.assertRegex(doc.problems, "161.* is to be retained and only 160.* of it is free .*240")
		self.refused("is to be retained", doc.submit)
		self.assertIn("only", self.sheet(75, 25, keep={POWER: 170}).problems)
		self.assertTrue(self.sheet(100, 25, keep={POWER: 60}).problems)  # 125 of the 100 left

	def test_what_nobody_proved_is_not_retained(self):
		self.spend(400)
		self.make(240, materials=1000)
		self.assertRegex(self.sheet(keep={POWER: 60}).problems, "only 0.* of it is free")

	def test_what_a_row_must_say(self):
		self.month()
		doc = self.sheet(keep={POWER: 60}, save=False)
		doc.append("retained", doc.retained[0].as_dict(no_default_fields=True))
		doc.insert()
		self.assertIn("the same cost as row 1", doc.problems)
		for values, text in (
			({"amount": 0}, "how much|Amount"),
			({"reason": " "}, "say why|reason"),
			({"expense_account": self.name(GROUP)}, "not an expense account"),
			({"source_cost_center": f"{COMPANY} - {self.abbr}"}, "group"),
		):
			with self.apart(**values):
				doc = self.sheet(keep={POWER: 60}, save=False)
				doc.retained[0].update(values)
				try:
					doc.insert()
				except frappe.ValidationError as e:
					self.assertRegex(str(e), text)
				else:
					self.assertRegex(doc.problems, text)

	def test_for_one_month(self):
		self.month()
		doc = self.sheet(keep={POWER: 60}, period=(JAN[0], "2027-02-28"))
		self.assertIn("a sheet for each month", doc.problems)

	def test_another_person_approves_and_releases(self):
		self.month()
		frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 1)
		doc = self.sheet(keep={POWER: 60})
		self.refused("someone else must approve", doc.submit)
		doc.db_set("owner", "Guest")
		doc.reload().submit()
		doc.db_set("owner", "Administrator")
		doc.reload()
		self.refused("someone else must approve", doc.release_retained, doc.retained[0].name, "Found a use")

	def test_only_one_part_is_released(self):
		"""60 of the power and 30 of the wages: the power is free again, the wages, the shares and the run stay."""
		self.month()
		self.spend(100, WAGES)
		doc = self.sheet(75, 25, keep={POWER: 60, WAGES: 30})
		run = self.apply(doc)
		self.assertEqual(self.free(), {WAGES: 70})
		power = doc.retained[0]
		self.refused("Say why", doc.release_retained, power.name, " ")
		self.refused("not retained", doc.release_retained, "nothing", "Found a use")
		doc.release_retained(power.name, "Found a use")
		self.assertEqual(self.free(), {POWER: 60, WAGES: 70})
		doc.reload()
		self.assertEqual(
			(doc.status, doc.docstatus, run.reload().docstatus, run.moved), ("Applied", 1, 1, 100)
		)
		self.assertTrue(doc.retained[0].released_on and doc.retained[0].release_reason)
		self.assertFalse(doc.retained[1].released_on)
		self.refused("not retained", doc.release_retained, power.name, "Again")
		self.refused("reverse it first", doc.cancel)
		run.cancel()
		self.refused("was released", doc.reload().preview)
		doc.reload().cancel()
		self.assertEqual(self.free(), {POWER: 160, WAGES: 100})

	def test_the_shares_wait_for_their_run(self):
		"""Approved and not applied: releasing the 60 would change what the shares are of."""
		self.month()
		doc = self.approve(self.sheet(75, 25, keep={POWER: 60}))
		self.refused("not applied yet", doc.release_retained, doc.retained[0].name, "Found a use")

	def test_an_approved_row_is_not_changed(self):
		self.month()
		doc = self.approve(self.sheet(keep={POWER: 60}))
		for field, value in (("amount", 10), ("released_on", "2027-02-01 10:00:00"), ("reason", "Other")):
			with self.apart(field=field):
				copy = frappe.get_doc(SHEET, doc.name)
				copy.retained[0].set(field, value)
				self.assertRaises(frappe.UpdateAfterSubmitError, copy.save)

	def test_a_new_revision(self):
		"""What was released is not decided again by the copy of the sheet."""
		self.month()
		self.spend(100, WAGES)
		doc = self.approve(self.sheet(keep={POWER: 60, WAGES: 30}))
		doc.release_retained(doc.retained[0].name, "Found a use")
		doc.reload().cancel()
		copy = frappe.copy_doc(doc)
		copy.docstatus, copy.amended_from = 0, doc.name
		copy.insert()
		self.assertEqual([row.expense_account for row in copy.retained], [self.name(WAGES)])
		self.assertEqual(copy.revision, 2)

	def test_the_ledger_is_compared_with_the_approval(self):
		self.month()
		doc = self.approve(self.sheet(keep={POWER: 60}))
		self.assertIs(doc.reconcile()["changed"], False)
		self.spend(25, date="2027-01-29")
		out = doc.reconcile()
		self.assertEqual((out["changed"], out["counts"]["New"], out["difference"]), (True, 1, 25))


class TestTheReports(Retained):
	def test_the_profit_stays_where_it_was(self):
		self.month()
		self.sell(60)
		before = {row["cost_center"]: row["result"] for row in self.after_allocation()[1]}
		self.approve(self.sheet(keep={POWER: 160}))
		columns, rows, notes = self.after_allocation()
		self.assertIn("retained", [column["fieldname"] for column in columns])
		self.assertEqual({row["cost_center"]: row["result"] for row in rows}, before)
		self.assertEqual({row["cost_center"]: row["retained"] for row in rows}[self.name(MAKING)], 160)
		self.assertIn("on purpose", notes)
		answer = self.read(view=epm_v1.AFTER)
		self.assertEqual(
			answer["retained"],
			[
				{
					"document": frappe.db.get_value(SHEET, {"company": COMPANY}),
					"account": self.name(POWER),
					"cost_center": self.name(MAKING),
					"amount": 160,
					"reason": WHY,
				}
			],
		)
		total = sum(row["signed_base_amount"] or 0 for row in answer["rows"])
		self.assertEqual(flt(total, 2), self.ledger())

	def test_the_statement_says_so(self):
		self.month()
		self.sell(60)
		self.apply(self.sheet(75, 25, keep={POWER: 60}))
		read = statement.read(
			{
				"company": COMPANY,
				"from_date": JAN[0],
				"to_date": JAN[1],
				"view": statement.AFTER,
				"columns_by": "Item",
			}
		)
		told = [text for severity, text in read.notes if "on purpose" in text and severity == "INFO"]
		self.assertEqual(len(told), 1, read.notes)
		self.assertIn("60", told[0])

	def after_allocation(self):
		found = cost_after_allocation.execute(
			{"company": COMPANY, "from_date": JAN[0], "to_date": JAN[1], "view": "Cost Centers"}
		)
		return found[0], found[1], found[2]

	def test_the_contract(self):
		"""Two bills of 100 and 300: the 60 is told by their days, 15 and 45, and only inside the dates asked for."""
		self.spend(100, date="2027-01-05")
		self.spend(300, date="2027-01-25")
		doc = self.approve(self.sheet(keep={POWER: 60}))
		rows = allocated_v1.read_allocated(COMPANY, *JAN, [self.name(MAKING)], lock=True)
		self.assertEqual(
			[(row["kind"], row["document"], str(row["posting_date"]), row["amount"]) for row in rows],
			[(SHEET, doc.name, "2027-01-05", 15), (SHEET, doc.name, "2027-01-25", 45)],
		)
		self.assertEqual({row["schema_version"] for row in rows}, {allocated_v1.SCHEMA})
		self.assertEqual(len(allocated_v1.read_allocated(COMPANY, JAN[0], "2027-01-10")), 1)
		self.assertEqual(allocated_v1.read_allocated(COMPANY, *JAN, [self.name(SELLING)]), [])
		doc.release_retained(doc.retained[0].name, "Found a use")
		self.assertEqual(allocated_v1.read_allocated(COMPANY, *JAN), [])


@unittest.skipUnless(importlib.util.find_spec("financial_budget"), "needs Financial Budget on the same bench")
class TestTheTemporaryAllocation(Retained):
	def rules(self, on=1):
		name = frappe.db.get_value("Financial Statement Mapping", {"company": COMPANY})
		doc = (
			frappe.get_doc("Financial Statement Mapping", name)
			if name
			else frappe.get_doc(
				doctype="Financial Statement Mapping", company=COMPANY, template="Manufacturing v1"
			).insert()
		)
		doc.update(
			{
				"enable_temporary_allocation": on,
				"allocation_from_date": JAN[0],
				"allocation_to_date": JAN[1],
				"allocate_actual": 1,
				"allocate_budget": 0,
			}
		)
		doc.set("allocation_rules", [])
		doc.append(
			"allocation_rules",
			{
				"source_cost_center": self.name(MAKING),
				"target_cost_center": self.name(SELLING),
				"allocation_percentage": 100,
			},
		)
		return doc.save()

	def setUp(self):
		super().setUp()
		if "financial_budget" not in frappe.get_installed_apps():
			self.skipTest("Financial Budget is not on this site")

	def test_whichever_is_there_first(self):
		self.month()
		doc = self.approve(self.sheet(keep={POWER: 60}))
		self.refused(doc.name, self.rules)
		doc.reload().cancel()
		self.rules()
		again = self.sheet(keep={POWER: 60}, reference="After the rules")
		self.assertRegex(again.problems, "only 0")
		self.refused("only 0", again.submit)
