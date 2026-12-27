"""Holds that go with the cost, and what an applied run held (0.7.0), on in-memory ledgers.

Every preview is reconciled by the harness of test_epm_review. An applied run is recorded here the way
Allocation Run stores it: its moved lines, its held lines and the loading those holds answer for."""

import itertools
import random
from collections import defaultdict
from types import MappingProxyType
from unittest.mock import patch

from controlling import allocation, production
from controlling.tests import test_epm_guards as g
from controlling.tests.test_epm_review import CC, DEC, LOADING, NOV, D, Review, line, step, to, unproven

EARLIER = allocation.EARLIER


class Holds(Review):
	def items(self, result):
		out = defaultdict(int)
		for row in result.lines:
			if row.holder_type != CC:
				out[row.holder] += self.calc.units(row.amount)
		return {item: self.calc.money(units) for item, units in sorted(out.items())}

	def branches(self, moves, products, **shares):
		"""Items' cost for every order of independent product steps, which must be one result."""
		found = []
		for order in itertools.permutations(products):
			steps, targets = [], []
			for i, (source, weights) in enumerate(moves, 1):
				steps.append(step(i, source, CC, allocation.LEDGER if source == "Dept" else EARLIER))
				targets += [to(i, target, CC, value) for target, value in weights.items()]
			for i, center in enumerate(order, len(moves) + 1):
				steps.append(step(i, center, take_from=EARLIER, pct=shares.get(center, 100)))
				targets.append(to(i, f"SKU-{center}"))
			found.append(self.items(self.preview(steps, targets)))
			self.assertFalse(self.calc.out.problems)
		self.assertTrue(all(f == found[0] for f in found), found)
		return found[0]


class TestHoldsFollowTheCost(Holds):
	def cost(self, amount=1000, hold=400):
		self.ledger(line("U", amount, "Other", "Dept"), unknown={"Dept": hold})

	def test_seventy_thirty(self):
		self.cost()
		split = [("Dept", {"A": 70, "B": 30})]
		self.assertEqual(self.branches(split, "AB"), {"SKU-A": 420, "SKU-B": 180})
		self.assertEqual(self.branches(split, "AB", B=50), {"SKU-A": 420, "SKU-B": 90})

	def test_smallest_coin(self):
		for amount, hold in ((0.03, 0.01), (0.05, 0.04), (100.01, 33.34), (1000, 400.01)):
			with self.subTest(amount=amount, hold=hold):
				self.cost(amount, hold)
				found = self.branches([("Dept", {"A": 1, "B": 1, "C": 1})], "ABC")
				self.assertAlmostEqual(sum(found.values()), amount - hold, places=2)
				self.assertTrue(all(cost >= 0 for cost in found.values()), found)

	def test_branches_that_merge_again(self):
		self.cost()
		moves = [("Dept", {"A": 70, "B": 30}), ("A", {"Mid": 1}), ("B", {"Mid": 1})]
		self.assertEqual(self.branches(moves, ["Mid"]), {"SKU-Mid": 600})
		# half of A's goes its own way before the merge: 350 with 140 held, and 650 with 260
		moves = [("Dept", {"A": 70, "B": 30}), ("A", {"Mid": 1, "C": 1}), ("B", {"Mid": 1})]
		self.assertEqual(self.branches(moves, ["Mid", "C"]), {"SKU-Mid": 390, "SKU-C": 210})

	def test_cost_returned_by_a_later_step(self):
		self.cost()
		moves = [("Dept", {"A": 1, "B": 1}), ("B", {"A": 1, "C": 1})]
		self.assertEqual(self.branches(moves, "AC"), {"SKU-A": 450, "SKU-C": 150})

	def test_a_share_of_the_source_leaves_its_holds(self):
		self.cost()
		result = self.preview(
			[step(1, "Dept", CC, pct=40), step(2, "Dept"), step(3, "A", take_from=EARLIER)],
			[to(1, "A", CC), to(2, "SKU-Dept"), to(3, "SKU-A")],
		)
		self.assertEqual(self.items(result), {"SKU-A": 240, "SKU-Dept": 360})

	def test_a_branch_that_reaches_no_product_takes_no_hold(self):
		"""Goods carry the loading, so what goes on to them holds it: Admin is an end of its own."""
		self.cost()
		result = self.preview(
			[step(1, "Dept", CC), step(2, "A", take_from=EARLIER)],
			[to(1, "A", CC), to(1, "Admin", CC), to(2, "SKU")],
		)
		self.assertEqual((result.segments[1].unclassified_held, self.items(result)), (400, {"SKU": 100}))
		# more than the branch has room for is said, not dropped
		self.cost(hold=700)
		result = self.preview(
			[step(1, "Dept", CC), step(2, "A", take_from=EARLIER)],
			[to(1, "A", CC), to(1, "Admin", CC), to(2, "SKU")],
		)
		self.assertEqual((result.segments[1].unclassified_held, self.items(result)), (500, {}))
		self.assertTrue(any("200" in note and "no later step" in note for note in result.review))

	def test_any_network_any_order_of_branches(self):
		draw = random.Random(63)
		for case in range(60):
			lines = [
				line(f"L{i}", draw.randint(1, 99999) / 100, account, "Dept")
				for i, account in enumerate(draw.choices(("Salaries", "Power", "Other", "Other B"), k=6))
			]
			self.ledger(
				*lines,
				loading={("Dept", "Labour"): draw.randint(0, 90000) / 100},
				unknown={"Dept": draw.randint(0, 50000) / 100},
				Salaries="Labour",
				Power="Labour",
			)
			weights = {c: draw.randint(1, 9) for c in "ABC"}
			moves = [("Dept", weights), ("C", {"A": draw.randint(1, 9), "Mid": draw.randint(1, 9)})]
			shares = {c: draw.randint(10, 100) for c in ("A", "B", "Mid")}
			with self.subTest(case=case):
				self.branches(moves, ["A", "B", "Mid"], **shares)
				# every branch reaches products, so every coin reserved was left out of them
				self.assertEqual(sum(sum(h.values()) for h in self.calc.reservation.values()), 0)


def operation(voucher, amount, center="Dept", rate=None, **rates):
	"""Operating cost of a stock entry: rates of its workstation today, and the hour rate its order had."""
	row = D(voucher=voucher, amount=amount, center=center, **dict.fromkeys(production.COMPONENTS.values(), 0))
	row.update({production.COMPONENTS[component]: value for component, value in rates.items()})
	row.hour_rate = sum(rates.values()) if rate is None else rate
	return row


class AppliedRuns(Holds):
	"""Of months that are not proven whole, so what is left of a loaded cost is held. Stock entries read by production.loading_rows itself, and runs as Allocation Run stores them. The lines
	are not cut to the period: a test gives the ledger it is to read."""

	NOVEMBER = MappingProxyType({"start": NOV.replace(day=1), "end": NOV.replace(day=30)})
	DECEMBER = MappingProxyType({"start": DEC.replace(day=1), "end": DEC.replace(day=31)})
	BOTH = MappingProxyType({"start": NOV.replace(day=1), "end": DEC.replace(day=31)})
	period = tuple(BOTH.values())
	proven = False
	PRODUCT = ([step(1, "Dept")], [to(1, "SKU")])

	def setUp(self):
		super().setUp()
		if not self.proven:
			unproven(self)
		self.operations = []
		for change in (
			patch.object(
				production,
				"in_batches",
				lambda sql, names, **values: [
					row for row in self.operations if "c.parent voucher" in sql and row.voucher in names
				],
			),
			patch.object(production, "workstation_centers", lambda company: {c: c for c in ("Dept", "P1")}),
		):
			change.start()
			self.addCleanup(change.stop)
		self.fx.loading.side_effect = LOADING

	def books(self, lines, entries, runs=(), **components):
		"""entries: operations, or (stock entry, component or None, amount) loaded by Dept; "-12" in the name is a
		stock entry of December. runs: what `approve` returned."""
		self.operations = [
			e if isinstance(e, dict) else operation(e[0], e[2], **({e[1]: 10} if e[1] else {}))
			for e in entries
		]
		stock = [
			line(v, -1, "Valuation", "Main", day, voucher_type="Stock Entry", voucher_no=v)
			for v, day in sorted(
				{r.voucher: r.day or (DEC if "-12" in r.voucher else NOV) for r in self.operations}.items()
			)
		]
		for run in runs:
			run.setdefault("dates", {})
		for row in lines:
			row.open = row.amount - sum(run.moved.get(row.name, 0) for run in runs)
			row.runs = ",".join(run.name for run in runs if run.moved.get(row.name)) or None
		self.ledger(*lines, *stock, **components)
		holds = defaultdict(float)
		for run in runs:
			for name, amount in run.held.items():
				holds[name] += amount
		rows = [row for run in runs for row in run.rows or ()]
		self.fx.gl.history = D(holds=dict(holds), rows=rows, runs=list(runs)) if runs else None
		return {(sequence, name) for run in runs for sequence, name in run.steps}

	def approve(self, result, name="NOV", start=None, end=None):
		moved, held, recorded = defaultdict(float), defaultdict(float), []
		for row in [*(row for row in result.lines if row.gl_entry), *result.holds]:
			fields = {f: row.get(f) or 0 for f in allocation.FIELDS}
			amount = sum(fields.values())
			recorded.append(
				D(
					allocation_run=name,
					moved=-row.amount,
					met=amount - fields["pending_review"],
					held=amount,
					**{
						k: row.get(k)
						for k in ("sequence", "gl_entry", "posting_date", "origin_cost_center", "account")
					},
				)
			)
			if row.gl_entry and row.amount:
				moved[row.gl_entry] -= row.amount
			elif row.gl_entry:
				held[row.gl_entry] += amount
		rows = self.calc.loading_read or production.loading_rows(self.calc.data.lines, "Demo")
		days = {row.voucher_no: str(row.posting_date) for row in self.calc.data.lines}
		met = self.calc.met_by_voucher(rows)
		# its lines never hold more than its record; less, where a move took a share of the cost
		self.assertLessEqual(round(sum(row.met for row in recorded), 6), round(sum(row[3] for row in met), 6))
		return D(
			name=name,
			from_date=start or NOV.replace(day=1),
			to_date=end or NOV.replace(day=30),
			moved=dict(moved),
			held=dict(held),
			rows=recorded,
			steps={(r.sequence, r.gl_entry) for r in [*result.lines, *result.holds] if r.gl_entry},
			loading_met=met,
			loading=rows,
			dates={row[0]: days[row[0]] for row in met},
			received=self.calc.received_holds(),
		)

	def two_months(self, nov, dec, policy=None, **components):
		"""(December alone, both months after November was applied, November's run) of (lines, entries)."""
		policy = policy or self.PRODUCT
		self.books(*nov, **components)
		run = self.approve(self.preview(*policy))
		self.books(*dec, **components)
		alone = self.preview(*policy)
		expected = (self.totals(alone), self.items(alone))
		prior = self.books(nov[0] + dec[0], nov[1] + dec[1], [run], **components)
		both = self.preview(*policy, prior=prior)
		self.assertEqual((self.totals(both), self.items(both)), expected)
		self.assertFalse(both.problems)
		return alone, both, run


class TestAppliedRunHolds(AppliedRuns):
	"""November applied with its holds recorded; then a period that includes it."""

	def test_wages_wholly_held_in_november(self):
		"""Nothing of November's wages moved, so only its record says they were decided. December's operations
		loaded nothing: its wages are free, and November's loading and pending cost do not hold them."""
		_alone, both, run = self.two_months(
			(
				[line("W-11", 1000, "Salaries", "Dept"), line("R-11", 300, "Rent", "Dept")],
				[("SE-11", "Labour", 400)],
			),
			([line("W-12", 1000, "Salaries", "Dept", DEC)], []),
			Salaries="Labour",
			Rent="Rent",
		)
		self.assertEqual((run.held, run.moved), ({"W-11": 1000}, {"R-11": 300}))
		self.assertEqual((both.segments[0].retained, both.segments[0].allocated), (1000, 1000))

	def test_labour_loading_held_on_another_account(self):
		"""November's labour loading met an unclassified account; December's wages meet their own only."""
		self.two_months(
			([line("O-11", 1000, "Other", "Dept")], [("SE-11", "Labour", 500)]),
			(
				[line("W-12", 1000, "Salaries", "Dept", DEC), line("O-12", 200, "Other", "Dept", DEC)],
				[("SE-12", "Labour", 300), ("SE-12", None, 50)],
			),
			Salaries="Labour",
		)

	def test_through_a_center_and_by_a_share(self):
		split = (
			[
				step(1, "Dept", CC, pct=80),
				step(2, "A", take_from=EARLIER),
				step(3, "B", take_from=EARLIER, pct=50),
			],
			[to(1, "A", CC, 7), to(1, "B", CC, 3), to(2, "SKU-A"), to(3, "SKU-B")],
		)
		for policy in (([step(1, "Dept", pct=50)], [to(1, "SKU")]), split):
			with self.subTest(steps=len(policy[0])):
				self.two_months(
					([line("O-11", 1000, "Other", "Dept")], [("SE-11", None, 900)]),
					([line("P-12", 1000, "Other B", "Dept", DEC)], [("SE-12", None, 100)]),
					policy,
				)

	def test_late_document_reversal_and_again(self):
		nov = [line("O-11", 1000, "Other", "Dept")], [("SE-11", None, 900)]
		self.books(*nov)
		first = self.preview(*self.PRODUCT)
		run = self.approve(first)
		prior = self.books(*nov, [run])
		self.assertEqual(self.preview(*self.PRODUCT, prior=prior).moved, 0)
		# a late cost: November's loading was answered for, 900 of it, so the late cost is free
		late = line("L-11", 500, "Other B", "Dept")
		prior = self.books([*nov[0], late], nov[1], [run])
		self.assertEqual(self.totals(self.preview(*self.PRODUCT, prior=prior)), (0, 0, 0, 500))
		# a late manufacture entry: its loading is new and falls on the late cost
		prior = self.books([*nov[0], late], [*nov[1], ("SE-L", None, 120)], [run])
		self.assertEqual(self.totals(self.preview(*self.PRODUCT, prior=prior)), (0, 0, 120, 380))
		self.books(*nov)  # reversed: nothing of the run counts
		again = self.preview(*self.PRODUCT)
		self.assertEqual((again.moved, again.fingerprint), (first.moved, first.fingerprint))

	def test_late_wages_of_a_month_already_applied(self):
		"""The month's wages are over what its operations loaded; a late wage of it is more of the same and
		waits for review. December's, whose operations loaded nothing, does not."""
		nov = [line("W-11", 1000, "Salaries", "Dept"), line("R", 100, "Rent", "Dept")]
		entries = [("SE-11", "Labour", 400)]
		self.books(nov, entries, Salaries="Labour", Rent="Rent")
		run = self.approve(self.preview(*self.PRODUCT))
		run.from_date, run.to_date = NOV.replace(day=1), NOV.replace(day=30)
		self.assertEqual(run.held, {"W-11": 1000})
		late, dec = line("W-L", 500, "Salaries", "Dept"), line("W-12", 700, "Salaries", "Dept", DEC)
		prior = self.books([*nov, late, dec], entries, [run], Salaries="Labour", Rent="Rent")
		result = self.preview(*self.PRODUCT, prior=prior)
		self.assertEqual(self.totals(result), (0, 500, 0, 700))
		self.assertEqual({r.gl_entry: r.pending_review for r in result.holds}, {"W-L": 500})

	def test_loading_no_cost_met_stays_open(self):
		"""Loading above November's cost was held on nothing: a late cost of that month still meets it."""
		nov = (
			[line("W-11", 100, "Salaries", "Dept"), line("M", 50, "Rent", "Mid")],
			[("SE-11", "Labour", 400)],
		)
		policy = [step(1, "Dept"), step(2, "Mid")], [to(1, "SKU"), to(2, "SKU")]
		self.books(*nov, Salaries="Labour")
		run = self.approve(self.preview(*policy))
		self.assertEqual(run.loading_met, [("SE-11", "Dept", "Labour", 100)])
		prior = self.books([*nov[0], line("W-L", 1000, "Salaries", "Dept")], nov[1], [run], Salaries="Labour")
		self.assertEqual(self.totals(self.preview(*policy, prior=prior)), (300, 700, 0, 0))

	def test_manufacture_entry_cancelled_after_the_run(self):
		"""Its loading is gone, the hold is not: December keeps its own loading and the run is named."""
		nov = [line("O-11", 1000, "Other", "Dept")], [("SE-11", None, 900)]
		self.books(*nov)
		run = self.approve(self.preview(*self.PRODUCT))
		dec = line("O-12", 1000, "Other", "Dept", DEC)
		prior = self.books([*nov[0], dec], [("SE-12", None, 100)], [run])
		result = self.preview(*self.PRODUCT, prior=prior)
		self.assertEqual(self.totals(result), (0, 0, 100, 900))
		self.assertTrue(any("NOV" in note and "SE-11" in note for note in result.problems), result.problems)

	def test_run_without_a_record(self):
		"""Approved before 0.7.0: rebuilt when the amounts it moved prove it, else said. Whatever it held of
		November, December is held for the 100 of its own entry only."""
		nov, dec = line("O-11", 1000, "Other", "Dept"), line("P-12", 1000, "Other B", "Dept", DEC)
		loaded = [("SE-11", None, 900), ("SE-12", None, 100)]
		cases = (
			(100, 100, "in", (0, 0, 100, 900), "rebuilt"),
			(100, 100, "wider", (0, 0, 100, 900), "cannot be proven"),  # it covered more than this period
			(50, 500, "in", (0, 0, 100, 450), None),  # its share explains all it left
			(50, 50, "in", (0, 0, 100, 450), "rebuilt"),
			(100, -500, "in", (0, 0, 100, 900), "cannot be proven"),
		)
		for pct, moved, scope, expected, note in cases:
			with self.subTest(pct=pct, moved=moved, scope=scope):
				run = D(
					name="OLD",
					from_date=NOV.replace(year=2026 if scope == "in" else 2025, day=1),
					to_date=NOV.replace(day=30),
					moved={"O-11": moved},
					held={},
					steps={(1, "O-11")},
				)
				prior = self.books([nov, dec], loaded, [run])
				result = self.preview([step(1, "Dept", pct=pct)], [to(1, "SKU")], prior=prior)
				self.assertEqual(self.totals(result), expected)
				self.assertEqual(
					any(note in n for n in result.review) if note else False, bool(note), result.review
				)
				# a new cost of November itself is still held for all that may be November's
				late = line("L-11", 1000, "Other B", "Dept")
				prior = self.books([nov, dec, late], loaded, [run])
				held = self.preview([step(1, "Dept", pct=pct)], [to(1, "SKU")], prior=prior).holds
				held = sum(row.unclassified_held for row in held if row.gl_entry == "L-11")
				self.assertEqual(held, 0 if note == "rebuilt" else 900)


class TestProvenMonths(AppliedRuns):
	"""Every cost on goods is marked, so what is left of a loaded cost is free (0.12.0): the same months as above."""

	proven = True
	WAGES = MappingProxyType({"Salaries": "Labour", "Rent": "Rent"})

	def november(self):
		return [line("W-11", 1000, "Salaries", "Dept"), line("R-11", 300, "Rent", "Dept")], [
			("SE-11", "Labour", 400)
		]

	def test_wages_with_a_rest(self):
		_alone, both, run = self.two_months(
			self.november(), ([line("W-12", 1000, "Salaries", "Dept", DEC)], []), **self.WAGES
		)
		self.assertEqual((run.held, run.moved), ({"W-11": 400}, {"W-11": 600, "R-11": 300}))
		self.assertEqual(self.totals(both), (0, 0, 0, 1000))

	def test_late_wages(self):
		lines, entries = self.november()
		self.books(lines, entries, **self.WAGES)
		run = self.approve(self.preview(*self.PRODUCT), **self.NOVEMBER)
		prior = self.books([*lines, line("W-L", 500, "Salaries", "Dept")], entries, [run], **self.WAGES)
		result = self.preview(*self.PRODUCT, prior=prior)
		self.assertEqual((self.totals(result), result.unanswered), ((0, 0, 0, 500), []))
		# with more made meanwhile, the late wages meet its loading first
		prior = self.books(
			[*lines, line("W-L", 500, "Salaries", "Dept")],
			[*entries, ("SE-L", "Labour", 120)],
			[run],
			**self.WAGES,
		)
		self.assertEqual(self.totals(self.preview(*self.PRODUCT, prior=prior)), (120, 0, 0, 380))

	def test_goods_made_after_the_run(self):
		lines, entries = self.november()
		self.books(lines, entries, **self.WAGES)
		run = self.approve(self.preview(*self.PRODUCT), **self.NOVEMBER)
		prior = self.books(lines, [*entries, ("SE-L", "Labour", 120)], [run], **self.WAGES)
		result = self.preview(*self.PRODUCT, prior=prior)
		self.assertTrue(result.nothing_to_allocate)
		self.assertEqual(len(result.unanswered), 1)
		self.assertIn("SE-L 120", result.unanswered[0])
		self.books(lines, [*entries, ("SE-L", "Labour", 120)], **self.WAGES)  # reversed and run again
		self.assertEqual(self.totals(self.preview(*self.PRODUCT)), (520, 0, 0, 780))

	def test_a_run_of_an_earlier_version(self):
		"""It held the rest for review. That is its decision, and stands until the run is reversed."""
		lines, entries = self.november()
		self.books(lines, entries, **self.WAGES)
		with patch.object(allocation.Calculation, "proven", return_value=False):
			run = self.approve(self.preview(*self.PRODUCT), **self.NOVEMBER)
		self.assertEqual(run.held, {"W-11": 1000})
		prior = self.books(lines, entries, [run], **self.WAGES)
		result = self.preview(*self.PRODUCT, prior=prior)
		self.assertEqual((result.nothing_to_allocate, result.unanswered), (True, []))
		self.books(lines, entries, **self.WAGES)
		self.assertEqual(self.totals(self.preview(*self.PRODUCT)), (400, 0, 0, 900))

	def test_loading_no_cost_met_stays_open(self):
		lines, entries = [line("W-11", 100, "Salaries", "Dept")], [("SE-11", "Labour", 400)]
		self.books(lines, entries, **self.WAGES)
		run = self.approve(self.preview(*self.PRODUCT), **self.NOVEMBER)
		self.assertEqual(run.loading_met, [("SE-11", "Dept", "Labour", 100)])
		prior = self.books([*lines, line("W-L", 1000, "Salaries", "Dept")], entries, [run], **self.WAGES)
		self.assertEqual(self.totals(self.preview(*self.PRODUCT, prior=prior)), (300, 0, 0, 700))

	def test_credits(self):
		"""In the month, or after its run: the item ends with what one calculation of the whole month gives."""
		for credit, change in ((-200, -200), (-700, -600), (-1000, -600)):
			with self.subTest(credit=credit):
				lines, entries = self.november()
				self.books(lines, entries, **self.WAGES)
				run = self.approve(self.preview(*self.PRODUCT), **self.NOVEMBER)
				late = line("ADJ-L", credit, "Salaries", "Dept")
				self.books([*lines, late], entries, **self.WAGES)
				whole = self.items(self.preview(*self.PRODUCT)).get("SKU", 0)
				prior = self.books([*lines, late], entries, [run], **self.WAGES)
				self.assertEqual(self.items(self.preview(*self.PRODUCT, prior=prior)).get("SKU", 0), change)
				self.assertEqual(whole, 900 + change)

	def test_unknown_loading_holds_the_month(self):
		"""An operation whose components nobody can say: nothing is free of the department, in its month only."""
		lines, entries = self.november()
		lines.append(line("W-12", 1000, "Salaries", "Dept", DEC))
		self.books(lines, [*entries, ("SE-X", None, 50), ("SE-12", "Labour", 400)], **self.WAGES)
		self.assertEqual(self.totals(self.preview(*self.PRODUCT)), (800, 600, 50, 850))

	def test_any_month(self):
		"""Loaded is the same as before. What is free is never more than the cost less all that goods carry, for
		cost whose components were loaded, whatever the order of the steps."""
		draw = random.Random(12)
		accounts = {"Salaries": "Labour", "Power": "Electricity", "Other": None}
		for case in range(80):
			lines = [
				line(f"L{i}", draw.randint(-2000, 99999) / 100, account, "Dept")
				for i, account in enumerate(draw.choices(list(accounts), k=5))
			]
			entries = [
				(f"SE{i}", draw.choice(("Labour", "Electricity")), draw.randint(1, 90000) / 100)
				for i in range(3)
			]
			steps = [step(i, "Dept", account=a) for i, a in enumerate(accounts, 1)]
			targets = [to(i, "SKU") for i in (1, 2, 3)]
			with self.subTest(case=case):
				self.books(lines, entries, **accounts)
				with patch.object(allocation.Calculation, "proven", return_value=False):
					before = [round(x, 2) for x in self.totals(self.preview(steps, targets))]
				after = [round(x, 2) for x in self.totals(self.preview(steps, targets))]
				backwards = [step(4 - s.sequence, "Dept", account=s.account) for s in steps]
				again = self.totals(self.preview(backwards, targets))
				self.assertEqual([round(x, 2) for x in again], after)
				self.assertEqual((after[0], after[2]), (before[0], before[2]))
				self.assertGreaterEqual(after[3], before[3])
				self.assertAlmostEqual(sum(after), sum(before), places=2)
				cost, carried = defaultdict(float), defaultdict(float)
				for row in lines:
					cost[accounts[row.account]] += row.amount
				for _name, component, amount in entries:
					carried[component] += amount
				rest = sum(max(cost[c] - carried[c], 0) for c in carried)
				excess = sum(max(carried[c] - max(cost[c], 0), 0) for c in carried)
				alone = sum(max(cost[c], 0) for c in ("Labour", "Electricity") if c not in carried)
				free = max(rest - max(excess - max(cost[None], 0), 0), 0)
				other = max(max(cost[None], 0) - excess, 0)
				credits = sum(min(cost[c], 0) for c in cost)
				if not credits:
					self.assertAlmostEqual(after[3], free + other + alone, places=2)


class TestNetHolds(AppliedRuns):
	"""Credits that offset cost a run held (the 0.7.0 review): decided with it, whatever is read later."""

	POLICY = ([step(1, "Dept"), step(2, "Mid")], [to(1, "SKU"), to(2, "OTHER")])

	def wages(self, credit=-200, account="Salaries"):
		return [
			line("W-11", 1000, account, "Dept"),
			line("ADJ-11", credit, account, "Dept"),
			line("R-11", 300, "Rent", "Mid"),
		]

	def sku(self, result):
		return self.items(result).get("SKU", 0)

	def december(self, lines, entries, run, policy=None, **components):
		dec = line("W-12", 700, "Salaries", "Dept", DEC)
		prior = self.books([*lines, dec], entries, [run], **components)
		return self.preview(*(policy or self.POLICY), prior=prior)

	def test_net_wages_again_and_with_december(self):
		through = (
			[step(1, "Dept", CC), step(2, "A", take_from=EARLIER), step(3, "Mid")],
			[to(1, "A", CC), to(2, "SKU"), to(3, "OTHER")],
		)
		half = ([step(1, "Dept", pct=50), step(2, "Mid")], self.POLICY[1])
		entries = [("SE-11", "Labour", 400)]
		for policy, december in ((self.POLICY, 700), (through, 700), (half, 350)):
			with self.subTest(steps=len(policy[0]), december=december):
				self.books(self.wages(), entries, Salaries="Labour")
				first = self.preview(*policy)
				self.assertEqual((self.totals(first)[:2], self.sku(first)), ((400, 400), 0))
				run = self.approve(first, **self.NOVEMBER)
				prior = self.books(self.wages(), entries, [run], Salaries="Labour")
				again = self.preview(*policy, prior=prior)
				self.assertEqual((again.moved, again.nothing_to_allocate), (0, True))
				both = self.december(self.wages(), entries, run, policy, Salaries="Labour")
				self.assertEqual((self.sku(both), both.problems), (december, []))
				self.books(self.wages(), entries, Salaries="Labour")  # reversed
				self.assertEqual(self.preview(*policy).fingerprint, first.fingerprint)

	def test_the_credit_is_on_record_and_moves_nothing(self):
		self.books(self.wages(), [("SE-11", "Labour", 400)], Salaries="Labour")
		result = self.preview(*self.POLICY)
		rows = {row.gl_entry: row for row in result.holds}
		self.assertEqual(set(rows), {"W-11", "ADJ-11"})
		self.assertEqual((rows["ADJ-11"].amount, rows["ADJ-11"].source_amount), (0, -200))
		self.assertFalse(any(rows["ADJ-11"].get(field) for field in allocation.FIELDS))
		self.assertEqual({row.gl_entry for row in result.lines if row.gl_entry}, {"R-11"})
		# the part that did move is recorded by its amount alone
		self.books(self.wages(), [("SE-11", None, 300)])
		result = self.preview(*self.POLICY)
		self.assertEqual((self.sku(result), {row.gl_entry for row in result.holds}), (500, {"W-11"}))

	def test_credit_without_loading(self):
		"""The control of the review: nothing held, 800 to the item, and nothing the second time."""
		self.books(self.wages(), [], Salaries="Labour")
		result = self.preview(*self.POLICY)
		self.assertEqual((self.sku(result), result.holds), (800, []))
		run = self.approve(result, **self.NOVEMBER)
		prior = self.books(self.wages(), [], [run], Salaries="Labour")
		self.assertEqual(self.preview(*self.POLICY, prior=prior).moved, 0)

	def test_run_of_0_7_0_that_did_not_record_the_credit(self):
		for account, component, entry in (("Salaries", "Labour", 400), ("Other", None, 800)):
			with self.subTest(account=account):
				lines = self.wages(account=account)
				entries = [("SE-11", component, entry)]
				self.books(lines, entries, Salaries="Labour")
				run = self.approve(self.preview(*self.POLICY), **self.NOVEMBER)
				run.steps.remove((1, "ADJ-11"))
				run.held.pop("ADJ-11")
				run.loading = None
				both = self.december(lines, entries, run, Salaries="Labour")
				self.assertEqual((self.sku(both), both.problems), (700, []))
				self.assertTrue(any("credit -200" in note for note in both.review), both.review)

	def test_late_credit(self):
		"""Posted after the approval: it lowers what products got of the cost, then waits with what was held.
		The item ends with what one calculation of the whole month gives it."""
		cases = (
			("Labour", 400, -200, 0, 0),  # wages wholly held: no product got them
			(None, 0, -200, 1000, -200),  # nothing held: an ordinary credit
			(None, 400, -200, 600, -200),
			(None, 400, -700, 600, -600),
			(None, 1500, -200, 0, 0),
		)
		for component, loaded, credit, first, change in cases:
			with self.subTest(component=component, loaded=loaded, credit=credit):
				entries = [("SE-11", component, loaded)] if loaded else []
				lines = [line("W-11", 1000, "Salaries", "Dept"), line("R-11", 300, "Rent", "Mid")]
				self.books(lines, entries, Salaries=component)
				result = self.preview(*self.POLICY)
				self.assertEqual(self.sku(result), first)
				run = self.approve(result, **self.NOVEMBER)
				late = line("ADJ-L", credit, "Salaries", "Dept")
				self.books([*lines, late], entries, Salaries=component)
				whole = self.sku(self.preview(*self.POLICY))
				prior = self.books([*lines, late], entries, [run], Salaries=component)
				result = self.preview(*self.POLICY, prior=prior)
				self.assertEqual((self.sku(result), first + change), (change, whole))
				# applied too: what waited still waits, what moved is not taken again
				if result.lines:
					second = self.approve(result, "LATE", **self.NOVEMBER)
					prior = self.books([*lines, late], entries, [run, second], Salaries=component)
					self.assertEqual(self.preview(*self.POLICY, prior=prior).moved, 0)

	def test_credit_of_an_account_no_run_held(self):
		"""A recovery account is a credit of its own, and goes to the products as before."""
		self.books(self.wages(), [("SE-11", "Labour", 400)], Salaries="Labour")
		run = self.approve(self.preview(*self.POLICY), **self.NOVEMBER)
		lines = [*self.wages(), line("REF", -50, "Refunds", "Dept")]
		prior = self.books(lines, [("SE-11", "Labour", 400)], [run], Salaries="Labour")
		self.assertEqual(self.sku(self.preview(*self.POLICY, prior=prior)), -50)


class TestLoadingOfEachEntry(AppliedRuns):
	"""Loading a run met is matched with the stock entry it came from, as the run read it."""

	POLICY = ([step(1, "Dept"), step(2, "Mid")], [to(1, "SKU"), to(2, "OTHER")])

	def months(self, before, after, december=(), saved=True, wages=1000):
		"""(December alone, November applied and December) when November's entries are read as `after` now."""
		nov = [line("W-11", wages, "Salaries", "Dept"), line("R-11", 300, "Rent", "Mid")]
		dec = line("W-12", 1000, "Salaries", "Dept", DEC)
		self.books(nov, before, Salaries="Labour", Power="Electricity")
		run = self.approve(self.preview(*self.POLICY))
		if not saved:
			run.loading = None
		self.books([dec], december)
		alone = self.preview(*self.POLICY)
		alone = self.totals(alone), self.items(alone)
		prior = self.books([*nov, dec], [*after, *december], [run])
		both = self.preview(*self.POLICY, prior=prior)
		return alone, (self.totals(both), self.items(both)), both

	def blocked(self, result):
		return [] if result.nothing_to_allocate else result.problems

	def test_workstation_changed_after_november(self):
		"""Its rate, its department, or the parts of the same rate: December keeps its own loading."""
		before = [operation("SE-11", 400, Labour=10)]
		december = [operation("SE-12", 400, Labour=20)]
		for name, after in (
			("rate", operation("SE-11", 400, rate=10, Labour=20)),
			("department", operation("SE-11", 400, "P1", Labour=10)),
			("no department", operation("SE-11", 400, None, Labour=10)),
			("parts", operation("SE-11", 400, Labour=4, Electricity=6)),
			("nothing", before[0]),
		):
			for saved in (True, False):  # a run of 0.7.0 kept no reading; it met all of the entry
				with self.subTest(change=name, saved=saved):
					alone, both, result = self.months(before, [after], december, saved)
					self.assertEqual(both, alone)
					self.assertEqual(alone[0][:2], (400, 600))
					self.assertFalse(self.blocked(result))

	def test_entry_met_in_part(self):
		"""100 of 400 met. The rest is still labour for a run that kept its reading, and November's: December's
		wages are free of it. For a run of 0.7.0 that is not proven, and the approval stops with the entry's
		number."""
		before = [operation("SE-11", 400, Labour=10)]
		after = [operation("SE-11", 400, rate=10, Labour=20)]
		_alone, both, result = self.months(before, after, wages=100)
		self.assertEqual((both[0], self.blocked(result)), ((0, 0, 0, 1000), []))
		self.assertTrue(any("SE-11 300.0" in note and "2026-11" in note for note in result.review))
		_alone, _both, result = self.months(before, after, saved=False, wages=100)
		self.assertTrue(any("NOV" in p and "SE-11" in p for p in result.problems), result.problems)

	def test_entry_with_another_amount_or_cancelled(self):
		before = [operation("SE-11", 400, Labour=10), operation("SE-10", 50, Labour=10)]
		for after, named in (
			([operation("SE-11", 250, Labour=10), before[1]], "SE-11"),
			([before[0]], "SE-10"),
		):
			_alone, _both, result = self.months(before, after, [operation("SE-12", 400, Labour=10)])
			self.assertEqual(len(result.problems), 1)
			self.assertIn(named, result.problems[0])

	def test_small_entries_keep_their_components(self):
		"""Three entries of one coin, 40% labour and 60% electricity: one coin and two, in any order, and a late
		cost finds nothing of them open."""
		for decimals, center in itertools.product((0, 2, 3), ("Dept", "P1")):
			self.fx.precision.return_value = decimals
			coin = 1 / 10**decimals
			entries = [operation(f"SE{i}", coin, center, Labour=4, Electricity=6) for i in range(3)]
			lines = [line("W", 5, "Salaries", center), line("E", 5, "Power", center)]
			lines.append(line("R", 1, "Rent", "Mid"))
			policy = [step(1, center), step(2, "Mid")], self.POLICY[1]
			for order in itertools.permutations(entries):
				with self.subTest(decimals=decimals, center=center, order=[e.voucher for e in order]):
					self.books(lines, order, Salaries="Labour", Power="Electricity")
					run = self.approve(self.preview(*policy))
					met = defaultdict(int)
					for voucher, department, component, amount in run.loading_met:
						self.assertIn((voucher, department, component, amount), run.loading)
						met[component] += round(amount / coin)
					self.assertEqual(met, {"Labour": 1, "Electricity": 2})
					late = line("L", 1, "Other", center)
					for saved in (run.loading, None):
						run.loading = saved
						prior = self.books([*lines, late], order, [run])
						result = self.preview(*policy, prior=prior)
						self.assertEqual((self.items(result), self.blocked(result)), ({"SKU": 1}, []))

	def test_small_entries_of_two_months(self):
		"""November's coins stay as its run read them; December's three are rounded among themselves."""
		entries = [operation(f"SE{i}", 0.01, Labour=4, Electricity=6) for i in range(6)]
		for later in entries[3:]:
			later.day = DEC
		lines = [line("W", 5, "Salaries", "Dept"), line("E", 5, "Power", "Dept"), line("R", 1, "Rent", "Mid")]
		self.books(lines, entries[:3], Salaries="Labour", Power="Electricity")
		first = self.approve(self.preview(*self.POLICY))
		more = [line("W2", 5, "Salaries", "Dept", DEC), line("E2", 5, "Power", "Dept", DEC)]
		lines += [*more, line("R2", 1, "Rent", "Mid", DEC)]
		prior = self.books(lines, entries[::-1], [first])
		result = self.preview(*self.POLICY, prior=prior)
		self.assertEqual((self.totals(result)[:2], self.items(result)), ((0.03, 9.97), {"OTHER": 1}))
		second = self.approve(result, "DEC", **self.DECEMBER)
		for run, vouchers in ((first, "012"), (second, "345")):
			self.assertEqual({row[0] for row in run.loading_met}, {f"SE{i}" for i in vouchers})
			self.assertEqual(
				sorted(row[2] for row in run.loading_met), ["Electricity", "Electricity", "Labour"]
			)
		self.assertEqual([row for row in second.loading if row in first.loading], first.loading)

	def test_one_entry_of_the_same_total(self):
		"""The control of the review: one entry of three coins gives what three entries of one coin give."""
		entries = [operation("SE0", 0.03, Labour=4, Electricity=6)]
		lines = [line("W", 1, "Salaries", "Dept"), line("E", 1, "Power", "Dept"), line("R", 1, "Rent", "Mid")]
		self.books(lines, entries, Salaries="Labour", Power="Electricity")
		run = self.approve(self.preview(*self.POLICY))
		self.assertEqual({row[2]: row[3] for row in run.loading_met}, {"Labour": 0.01, "Electricity": 0.02})
		prior = self.books([*lines, line("L", 1, "Other", "Dept")], entries, [run])
		self.assertEqual(self.items(self.preview(*self.POLICY, prior=prior)), {"SKU": 1})

	def test_run_of_0_7_0_with_a_coin_on_another_entry(self):
		"""What 0.7.0 stored for those three entries: labour got the coin of electricity."""
		entries = [operation(f"SE{i}", 0.01, Labour=4, Electricity=6) for i in range(3)]
		lines = [line("W", 1, "Salaries", "Dept"), line("E", 1, "Power", "Dept")]
		self.books(lines, entries, Salaries="Labour", Power="Electricity")
		run = self.approve(self.preview(*self.PRODUCT))
		run.loading, run.loading_met = (
			None,
			[("SE2", "Dept", "Electricity", 0.01), ("SE1", "Dept", "Labour", 0.02)],
		)
		prior = self.books([*lines, line("W-12", 1, "Salaries", "Dept", DEC)], entries, [run])
		result = self.preview(*self.PRODUCT, prior=prior)
		self.assertFalse(self.blocked(result))
		self.assertLessEqual(sum(self.totals(result)[:1]), 0.01)

	def test_whole_coins(self):
		"""Entries add up to their amounts, components to their totals within a coin, and a part without a
		fraction is not touched; entries in any order give the same."""
		draw = random.Random(70)
		for case in range(300):
			keys = [(c, k) for c in "AB" for k in ("Labour", "Electricity", "Rent", None)]
			cells = {}
			for v in range(draw.randint(1, 12)):
				chosen = draw.sample(keys, draw.randint(1, 5))
				weights = [draw.randint(1, 9) for _ in chosen]
				amount = draw.choice((1, 2, 3, 10, 999))
				cells[f"V{v}"] = {
					k: allocation.Fraction(amount * w, sum(weights))
					for k, w in zip(chosen, weights, strict=True)
				}
			found = production.whole_coins(cells)
			with self.subTest(case=case):
				totals, exact = defaultdict(int), defaultdict(int)
				for voucher, parts in cells.items():
					self.assertEqual(sum(found[voucher].values()), sum(parts.values()))
					for key, part in parts.items():
						self.assertLess(abs(found[voucher][key] - part), 1)
						totals[key] += found[voucher][key]
						exact[key] += part
				for key in totals:
					self.assertLess(abs(totals[key] - exact[key]), 1)
				shuffled = list(cells.items())
				draw.shuffle(shuffled)
				self.assertEqual(production.whole_coins(dict(shuffled)), found)


class TestHistoryByPeriodAndStep(AppliedRuns):
	"""Two approved months, or an approved one read again, each run answering for its own period and lines only
	(the 0.7.1 review)."""

	POLICY = ([step(1, "Dept"), step(2, "Mid")], [to(1, "SKU"), to(2, "OTHER")])
	THROUGH = (
		[step(1, "Dept", CC), step(2, "A", take_from=EARLIER), step(3, "Mid")],
		[to(1, "A", CC), to(2, "SKU"), to(3, "OTHER")],
	)
	HALF = ([step(1, "Dept", pct=50), step(2, "Mid")], POLICY[1])

	def setUp(self):
		super().setUp()
		self.catalog["Stock Entry"] = []

	def sku(self, result):
		return self.items(result).get("SKU", 0)

	def read(self, lines, entries, runs=(), policy=None, period=AppliedRuns.BOTH, **components):
		"""The ledger of a period, and its preview by the cycle after `runs`."""
		self.period = tuple(period.values())
		start, end = self.period
		inside = [row for row in lines if start <= row.posting_date <= end]
		entries = [
			e
			for e in entries
			if (DEC if "-12" in (e.voucher if isinstance(e, dict) else e[0]) else NOV) <= end
		]
		prior = self.books(inside, entries, runs, **components)
		return self.preview(*(policy or self.POLICY), prior=prior)

	def blocked(self, result, *names):
		return any(all(name in problem for name in names) for problem in result.problems)

	# credits

	def approved_months(self, policy, wages=1000, order=("NOV", "DEC"), **components):
		"""(ledger, entries, runs) of November's wages with 400 loaded and December's with none, each month
		approved alone."""
		lines = [
			line("W-11", wages, "Salaries", "Dept"),
			line("R-11", 300, "Rent", "Mid"),
			line("W-12", 700, "Salaries", "Dept", DEC),
			line("R-12", 300, "Rent", "Mid", DEC),
		]
		entries, runs = [("SE-11", "Labour", 400)], {}
		for name, period in (("NOV", self.NOVEMBER), ("DEC", self.DECEMBER)):
			month = [row for row in lines if period["start"] <= row.posting_date <= period["end"]]
			result = self.read(month, entries if name == "NOV" else [], (), policy, period, **components)
			runs[name] = self.approve(result, name, **period)
		return lines, entries, [runs[name] for name in order]

	def test_credit_of_a_month_wholly_held(self):
		"""No product got November's wages, so no product gets their credit, whatever December gave."""
		for policy, order in itertools.product(
			(self.POLICY, self.THROUGH, self.HALF), (("NOV", "DEC"), ("DEC", "NOV"))
		):
			with self.subTest(steps=len(policy[0]), pct=policy[0][0].source_percent, order=order):
				lines, entries, runs = self.approved_months(policy, order=order, Salaries="Labour")
				lines.append(line("ADJ", -200, "Salaries", "Dept"))
				for period in (self.NOVEMBER, self.BOTH):
					result = self.read(lines, entries, runs, policy, period, Salaries="Labour")
					self.assertEqual((result.moved, self.items(result)), (0, {}))
					self.assertTrue(any("credit -200" in note for note in result.review), result.review)

	def test_credit_of_the_month_products_got(self):
		"""The control: the same credit dated December is December's, and lowers what products got of it."""
		lines, entries, runs = self.approved_months(self.POLICY, Salaries="Labour")
		lines.append(line("ADJ", -200, "Salaries", "Dept", DEC))
		for period in (self.DECEMBER, self.BOTH):
			result = self.read(lines, entries, runs, None, period, Salaries="Labour")
			self.assertEqual((self.sku(result), result.review), (-200, []))

	def test_several_credits_of_one_month(self):
		"""600 went to the item in November: three credits of 250 take 600 of it together, in two approvals
		too, and none of December's 700."""
		lines, entries, runs = self.approved_months(self.POLICY)
		self.assertEqual(
			[run.moved.get(name) for run, name in zip(runs, ("W-11", "W-12"), strict=True)], [600, 700]
		)
		for names in itertools.permutations(("X", "Y", "Z")):
			late = [line(name, -250, "Salaries", "Dept") for name in names]
			with self.subTest(names=names):
				together = self.read([*lines, *late], entries, runs)
				self.assertEqual(self.sku(together), -600)
				first = self.read([*lines, *late[:2]], entries, runs)
				self.assertEqual(self.sku(first), -500)
				second = self.approve(first, "LATE", **self.NOVEMBER)
				after = self.read([*lines, *late], entries, [*runs, second])
				self.assertEqual(self.sku(after), -100)
				last = self.approve(after, "LAST", **self.BOTH)
				again = self.read([*lines, *late], entries, [*runs, second, last])
				self.assertEqual((again.moved, again.nothing_to_allocate), (0, True))
				# the second approval reversed: the credits are free again and give the same
				self.assertEqual(self.sku(self.read([*lines, *late], entries, runs)), -600)

	def test_credit_under_overlapping_runs(self):
		"""A run of both months after November's: a November credit belongs to the days both cover, one of
		December to the later run alone. Then without either."""
		lines, entries, (nov, _dec) = self.approved_months(self.POLICY, Salaries="Labour")
		wide = self.approve(self.read(lines, entries, [nov], Salaries="Labour"), "WIDE", **self.BOTH)
		self.assertEqual(wide.moved, {"W-12": 700, "R-12": 300})
		late = line("ADJ", -200, "Salaries", "Dept")
		for runs in ([nov, wide], [wide, nov]):
			self.assertEqual(self.items(self.read([*lines, late], entries, runs, Salaries="Labour")), {})
		# November reversed: all of its wages and the credit are decided together, and 400 + 400 held
		result = self.read([*lines, late], entries, [wide], Salaries="Labour")
		self.assertEqual((self.totals(result)[:2], self.sku(result)), ((400, 400), 0))
		# the later run reversed: December is new, and November's credit still draws on none of it
		result = self.read([*lines, late], entries, [nov], Salaries="Labour")
		self.assertEqual(self.sku(result), 700)

	def test_run_wider_than_the_credit_s_month(self):
		"""One approval of both months: 600 of November's wages went to the item, so November's credit lowers
		them. December's 700 are no room for it, see test_epm_months."""
		lines, entries, _runs = self.approved_months(self.POLICY)
		both = self.approve(self.read(lines, entries), "BOTH", **self.BOTH)
		result = self.read([*lines, line("ADJ", -200, "Salaries", "Dept")], entries, [both])
		self.assertEqual(self.sku(result), -200)

	def test_credits_in_steps_equal_one_calculation(self):
		"""Any amounts, holds, shares and routes: the approvals together give what one reading of November
		gives, within a coin of rounding each, and December's cost is not touched."""
		draw = random.Random(71)
		for case in range(120):
			pct = draw.choice((100, 100, 50, 37))
			policy = draw.choice((self.POLICY, self.THROUGH))
			policy = [step_.copy() for step_ in policy[0]], policy[1]
			policy[0][0].source_percent = pct
			component = draw.choice(("Labour", None))
			wages, loaded = draw.randint(1, 99999) / 100, draw.randint(1, 120000) / 100
			lines = [
				line("W-11", wages, "Salaries", "Dept"),
				line("R-11", 300, "Rent", "Mid"),
				line("W-12", 700, "Salaries", "Dept", DEC),
				line("R-12", 300, "Rent", "Mid", DEC),
			]
			late = [line(f"C{i}", -draw.randint(1, 40000) / 100, "Salaries", "Dept") for i in range(3)]
			entries = [("SE-11", component, loaded)]
			with self.subTest(case=case, pct=pct, component=component, wages=wages, loaded=loaded):
				nov = self.read(lines, entries, (), policy, self.NOVEMBER, Salaries=component)
				runs = [self.approve(nov, **self.NOVEMBER)]
				dec = self.read(lines[2:], [], (), policy, self.DECEMBER, Salaries=component)
				runs.append(self.approve(dec, "DEC", **self.DECEMBER))
				given, shown = self.sku(nov), lines
				for credit in late:
					shown = [*shown, credit]
					result = self.read(shown, entries, runs, policy, Salaries=component)
					given += self.sku(result)
					if result.lines:
						runs.append(self.approve(result, credit.name, **self.BOTH))
				whole = self.sku(
					self.read([*lines[:2], *late], entries, (), policy, self.NOVEMBER, Salaries=component)
				)
				self.assertGreaterEqual(round(given, 2), 0)
				self.assertAlmostEqual(given, max(whole, 0), delta=0.045)

	# lines no step to products takes

	def test_lines_that_cannot_reach_products_use_no_room(self):
		"""600 to the item. A credit the step leaves out, whatever its name, is not taken off the room of one
		it takes."""
		policy = [step(1, "Dept"), step(2, "Mid")], self.POLICY[1]
		policy[0][0].update(leave_out_projects=1, include_ledger_allocated=0)
		lines, entries = [line("U", 1000, "Other", "Dept")], [("SE-11", None, 400)]
		run = self.approve(self.read(lines, entries, (), policy, self.NOVEMBER), **self.NOVEMBER)
		self.assertEqual(run.moved, {"U": 600})
		kinds = {
			"project": {"project": "P"},
			"split by the ledger": {"proof": g.coverage.SPLIT},
			"left out of allocation": {"reasons": [sorted(allocation.HELD)[0]]},
			"temporary allocation": {},
			"ledger's credit for loading": {},
			"decided by another step": {},
		}
		for (kind, fields), name in itertools.product(kinds.items(), ("A", "Z")):
			with self.subTest(kind=kind, name=name):
				other = line(name, -600, "Other", "Dept", **fields)
				good = line("M", -200, "Other", "Dept")
				self.fx.temporary.return_value = D(
					covers=lambda row, name=name: kind == "temporary allocation" and row.name == name
				)
				loaded = {name} if kind == "ledger's credit for loading" else set()
				with patch.object(production, "loading_credits", return_value=loaded):
					found = []
					for extra in ([good], [good, other]):
						self.period = tuple(self.NOVEMBER.values())
						prior = self.books([*lines, *extra], entries, [run])
						if kind == "decided by another step":
							prior.add((1, name))
						result = self.preview(*policy, prior=prior)
						given = {
							row.gl_entry: row.amount
							for row in result.lines
							if row.gl_entry and row.sequence == 1
						}
						found.append(given.get("M"))
				self.assertEqual(found, [200, 200])

	def test_step_that_ends_in_no_product(self):
		"""A step to a center no step takes from again: its share is not room, and its credit is not held."""
		policy = (
			[step(1, "Dept", CC, pct=50), step(2, "Dept"), step(3, "Mid")],
			[to(1, "Admin", CC), to(2, "SKU"), to(3, "OTHER")],
		)
		lines = [line("W-11", 1000, "Salaries", "Dept"), line("R-11", 300, "Rent", "Mid")]
		entries = [("SE-11", None, 300)]
		first = self.read(lines, entries, (), policy, self.NOVEMBER)
		self.assertEqual(self.sku(first), 200)
		run = self.approve(first, **self.NOVEMBER)
		credit = line("ADJ", -600, "Salaries", "Dept")
		result = self.read([*lines, credit], entries, [run], policy, self.NOVEMBER)
		self.assertGreaterEqual(self.sku(first) + self.sku(result), 0)

	# runs of 0.7.0

	COINS = (("SE2", "Dept", "Electricity", 0.01), ("SE1", "Dept", "Labour", 0.02))

	def coins(self, period=AppliedRuns.BOTH, change=None, policy=None):
		"""December's power read with the three entries of one coin 0.7.0 recorded as COINS."""
		entries = [operation(f"SE{i}", 0.01, Labour=4, Electricity=6) for i in range(3)]
		lines = [
			line("W", 1, "Salaries", "Dept"),
			line("E", 1, "Power", "Dept"),
			line("R", 1, "Rent", "Mid"),
		]
		names = {"Salaries": "Labour", "Power": "Electricity"}
		run = self.approve(self.read(lines, entries, (), policy, self.NOVEMBER, **names), **self.NOVEMBER)
		run.update(loading=None, dates={}, loading_met=[*self.COINS])
		if change:
			change(entries, run)
		dec = [line("E-12", 700, "Power", "Dept", DEC), line("R-12", 100, "Rent", "Mid", DEC)]
		return self.read([*lines, *dec], entries, [run], policy, period, **names)

	def test_coins_of_0_7_0_do_not_hold_december(self):
		"""0.03 held and 0.03 on record, one coin of it on the wrong entry: nothing of November is open."""
		result = self.coins()
		self.assertEqual((self.totals(result)[:2], self.sku(result), result.problems), ((0, 0), 700, []))

	def test_coins_of_0_7_0_with_another_rate_now(self):
		def change(entries, run):
			for row in entries:
				row.update(hour_rate_labour=9, hour_rate_electricity=1)

		result = self.coins(change=change)
		self.assertEqual((self.totals(result)[:2], self.sku(result), result.problems), ((0, 0), 700, []))

	def test_coins_of_0_7_0_that_prove_nothing_block(self):
		"""Loading met in part, an entry cancelled, or a coin that has two places to be: the run and the entries
		are named, and what to do."""

		def in_part(entries, run):
			run.loading_met = [("SE1", "Dept", "Labour", 0.02)]
			for row in run.rows:
				row.met = row.met * 2 / 3

		def cancelled(entries, run):
			entries.pop(1)

		def posted_late(entries, run):
			entries.append(operation("SE3", 5, Labour=4, Electricity=6))

		for change, names in (
			(in_part, ("SE0", "SE2")),
			(cancelled, ("SE1",)),
			(posted_late, ("SE0", "SE3")),
		):
			with self.subTest(change=change.__name__):
				result = self.coins(change=change)
				self.assertTrue(self.blocked(result, "NOV", *names), result.problems)
				self.assertTrue(self.blocked(result, "Reverse the run and make it again"))

	def test_coin_no_row_of_0_7_0_has(self):
		"""A coin its lines hold and its record has on no entry."""

		def change(entries, run):
			run.loading_met = [("SE2", "Dept", "Electricity", 0.01), ("SE1", "Dept", "Labour", 0.01)]

		result = self.coins(change=change)
		self.assertEqual((self.totals(result)[:2], self.sku(result), result.problems), ((0, 0), 700, []))

	def test_coin_of_0_7_0_after_the_cost_was_moved(self):
		"""Holds after a move: when they add up to a coin more than the record, it is November's; when a share of
		them stayed behind, the lines cannot say how much was met."""

		def lost(entries, run):
			run.loading_met = [("SE2", "Dept", "Electricity", 0.01), ("SE1", "Dept", "Labour", 0.01)]

		def lost_and_shared(entries, run):
			lost(entries, run)
			for row in run.rows:
				row.met = 0.01 if row.met and row.account == "Power" else 0

		policy = [row.copy() for row in self.THROUGH[0]], self.THROUGH[1]
		policy[0][0].source_percent = 50
		result = self.coins(change=lost, policy=policy)
		self.assertEqual((self.totals(result)[:2], self.sku(result), result.problems), ((0, 0), 350, []))
		result = self.coins(change=lost_and_shared, policy=policy)
		self.assertTrue(self.blocked(result, "NOV", "SE0"), result.problems)

	# a stock entry of the run that this period does not show

	def test_entry_cancelled_and_part_of_the_period_read(self):
		lines = [line("W-11", 1000, "Other", "Dept"), line("W-12", 1000, "Other", "Dept", DEC)]
		entries = [("SE-11", None, 400), ("SE-12", None, 100)]
		both = self.approve(self.read(lines, entries), "BOTH", **self.BOTH)
		self.assertEqual(both.dates, {"SE-11": str(NOV), "SE-12": str(DEC)})
		late = [line("L-11", 80, "Other", "Dept"), line("L-12", 80, "Other", "Dept", DEC)]
		old = both.copy()
		old.dates = {}  # approved before 0.7.2: the dates come from the stock entries
		self.catalog["Stock Entry"] = [
			D(name="SE-11", posting_date=NOV),
			D(name="SE-12", posting_date=DEC),
		]
		for run in (both, old):
			with self.subTest(dates=bool(run.dates)):
				# both are there: each month is whole, and names no entry of the other
				for period, month in ((self.NOVEMBER, "11"), (self.DECEMBER, "12")):
					mine = [e for e in entries if month in e[0]]
					shown = [row for row in [*lines, *late] if month in row.name]
					result = self.read(shown, mine, [run], None, period)
					self.assertEqual((self.sku(result), result.problems), (80, []))
				# November's is cancelled: November is stopped, alone or with December; December is not
				result = self.read([lines[0], late[0]], [], [run], None, self.NOVEMBER)
				self.assertTrue(self.blocked(result, "BOTH", "SE-11"), result.problems)
				self.assertFalse(self.blocked(result, "SE-12"))
				result = self.read([*lines, *late], entries[1:], [run])
				self.assertTrue(self.blocked(result, "BOTH", "SE-11"), result.problems)
				result = self.read([lines[1], late[1]], entries[1:], [run], None, self.DECEMBER)
				self.assertEqual((self.sku(result), result.problems), (80, []))
		# reversed and made again: nothing of the cancelled entry is held
		result = self.read([*lines, *late], entries[1:])
		self.assertEqual(
			(self.totals(result)[2:], self.sku(result), result.problems), ((100, 2060), 2060, [])
		)

	def test_entry_that_no_longer_exists(self):
		"""Deleted, so nothing says its month: whichever period is read, the run is named."""
		lines = [line("W-11", 1000, "Other", "Dept"), line("W-12", 1000, "Other", "Dept", DEC)]
		both = self.approve(self.read(lines, [("SE-11", None, 400)]), "BOTH", **self.BOTH)
		both.dates = {}
		result = self.read(
			[lines[1], line("L-12", 80, "Other", "Dept", DEC)], [], [both], None, self.DECEMBER
		)
		self.assertTrue(self.blocked(result, "BOTH", "SE-11"), result.problems)
