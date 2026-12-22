"""Holds that go with the cost, and what an applied run held (0.7.0), on in-memory ledgers.

Every preview is reconciled by the harness of test_epm_review. An applied run is recorded here the way
Allocation Run stores it: its moved lines, its held lines and the loading those holds answer for."""

import itertools
import random
from collections import defaultdict

from controlling import allocation
from controlling.tests import test_epm_guards as g
from controlling.tests.test_epm_review import CC, DEC, NOV, D, Review, line, step, to

EARLIER = allocation.EARLIER


class Holds(Review):
	def items(self, result):
		out = defaultdict(int)
		for row in result.lines:
			if row.holder_type != CC:
				out[row.holder] += self.calc.units(row.amount)
		return {item: units / 100 for item, units in sorted(out.items())}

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


class TestAppliedRunHolds(Holds):
	"""November applied with its holds recorded; then a period that includes it."""

	PRODUCT = ([step(1, "Dept")], [to(1, "SKU")])

	def books(self, lines, entries, runs=(), **components):
		"""entries: [(stock entry, component or None, amount)] loaded by Dept. runs: what `approve` returned."""
		self.entries = [(voucher, "Dept", component, amount) for voucher, component, amount in entries]
		known, unknown = defaultdict(float), defaultdict(float)
		for _voucher, center, component, amount in self.entries:
			if component:
				known[center, component] += amount
			else:
				unknown[center] += amount
		stock = [
			line(v, -1, "Valuation", "Main", voucher_type="Stock Entry", voucher_no=v)
			for v in sorted({v for v, *_rest in self.entries})
		]
		for row in lines:
			row.open = row.amount - sum(run.moved.get(row.name, 0) for run in runs)
			row.runs = ",".join(run.name for run in runs if row.name in run.moved) or None
		self.ledger(*lines, *stock, loading=known, unknown=unknown, **components)
		holds = defaultdict(float)
		for run in runs:
			for name, amount in run.held.items():
				holds[name] += amount
		self.fx.gl.history = D(holds=dict(holds), runs=list(runs)) if runs else None
		return {(sequence, name) for run in runs for sequence, name in run.steps}

	def approve(self, result, name="NOV"):
		moved, held = defaultdict(float), defaultdict(float)
		for row in result.lines:
			if row.gl_entry:
				moved[row.gl_entry] -= row.amount
		for row in result.holds:
			if row.gl_entry:
				held[row.gl_entry] += sum(row.get(f) or 0 for f in allocation.FIELDS)
		return D(
			name=name,
			from_date=g.START,
			to_date=g.END,
			moved=dict(moved),
			held=dict(held),
			steps={(r.sequence, r.gl_entry) for r in [*result.lines, *result.holds] if r.gl_entry},
			loading_met=self.calc.met_by_voucher(lambda lines, company: self.entries),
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
		self.assertTrue(any("NOV" in note and "SE-11" in note for note in result.review), result.review)

	def test_run_without_a_record(self):
		"""Approved before 0.7.0: rebuilt when the amounts it moved prove it, else held in full and said."""
		nov, dec = line("O-11", 1000, "Other", "Dept"), line("P-12", 1000, "Other B", "Dept", DEC)
		loaded = [("SE-11", None, 900), ("SE-12", None, 100)]
		cases = (
			(100, 100, g.START, (0, 0, 100, 900), "rebuilt"),
			(100, 100, NOV, (0, 0, 1000, 0), "cannot be proven"),  # it covered more than this period
			(50, 500, g.START, (0, 0, 1000, 0), None),  # its share explains all it left
			(50, 50, g.START, (0, 0, 100, 450), "rebuilt"),
			(100, -500, g.START, (0, 0, 1000, 0), "cannot be proven"),
		)
		for pct, moved, start, expected, note in cases:
			with self.subTest(pct=pct, moved=moved, start=start):
				run = D(
					name="OLD",
					from_date=start,
					to_date=g.END,
					moved={"O-11": moved},
					held={},
					steps={(1, "O-11")},
				)
				run.from_date = g.START if start == g.START else NOV.replace(year=2025)
				prior = self.books([nov, dec], loaded, [run])
				result = self.preview([step(1, "Dept", pct=pct)], [to(1, "SKU")], prior=prior)
				self.assertEqual(self.totals(result), expected)
				self.assertEqual(
					any(note in n for n in result.review) if note else False, bool(note), result.review
				)
