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
from controlling.tests.test_epm_review import CC, DEC, NOV, D, Review, line, step, to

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
	"""Stock entries read by production.loading_rows itself, and runs as Allocation Run stores them."""

	PRODUCT = ([step(1, "Dept")], [to(1, "SKU")])

	def setUp(self):
		super().setUp()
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
		self.fx.loading.side_effect = lambda lines, company: production.by_component(
			production.loading_rows(lines, company)
		)

	def books(self, lines, entries, runs=(), **components):
		"""entries: operations, or (stock entry, component or None, amount) loaded by Dept. runs: what `approve`
		returned."""
		self.operations = [
			e if isinstance(e, dict) else operation(e[0], e[2], **({e[1]: 10} if e[1] else {}))
			for e in entries
		]
		stock = [
			line(v, -1, "Valuation", "Main", voucher_type="Stock Entry", voucher_no=v)
			for v in sorted({row.voucher for row in self.operations})
		]
		for row in lines:
			row.open = row.amount - sum(run.moved.get(row.name, 0) for run in runs)
			row.runs = ",".join(run.name for run in runs if run.moved.get(row.name)) or None
		self.ledger(*lines, *stock, **components)
		holds, received = defaultdict(float), defaultdict(float)
		for run in runs:
			for name, amount in run.held.items():
				holds[name] += amount
			for origin, amount in (run.received or {}).items():
				received[origin] += amount
		self.fx.gl.history = D(holds=dict(holds), received=received, runs=list(runs)) if runs else None
		return {(sequence, name) for run in runs for sequence, name in run.steps}

	def approve(self, result, name="NOV", start=None, end=None):
		moved, held, received = defaultdict(float), defaultdict(float), defaultdict(float)
		for row in result.lines:
			if row.gl_entry:
				moved[row.gl_entry] -= row.amount
		for row in result.holds:
			amount = sum(row.get(f) or 0 for f in allocation.FIELDS)
			if row.gl_entry:
				held[row.gl_entry] += amount
			else:
				received[row.origin_cost_center, row.account] += amount
		rows = self.calc.loading_read or production.loading_rows(self.calc.data.lines, "Demo")
		return D(
			name=name,
			from_date=start or g.START,
			to_date=end or g.END,
			moved=dict(moved),
			held=dict(held),
			received=dict(received),
			steps={(r.sequence, r.gl_entry) for r in [*result.lines, *result.holds] if r.gl_entry},
			loading_met=self.calc.met_by_voucher(rows),
			loading=rows,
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


class TestNetHolds(AppliedRuns):
	"""Credits that offset cost a run held (the 0.7.0 review): decided with it, whatever is read later."""

	POLICY = ([step(1, "Dept"), step(2, "Mid")], [to(1, "SKU"), to(2, "OTHER")])
	NOVEMBER = MappingProxyType({"start": NOV.replace(day=1), "end": NOV.replace(day=30)})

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
		"""100 of 400 met. The rest is still labour for a run that kept its reading; for one of 0.7.0 that is
		not proven, and the approval stops with the entry's number."""
		before = [operation("SE-11", 400, Labour=10)]
		after = [operation("SE-11", 400, rate=10, Labour=20)]
		_alone, both, result = self.months(before, after, wages=100)
		self.assertEqual((both[0][:2], self.blocked(result)), ((300, 700), []))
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
		lines = [line("W", 5, "Salaries", "Dept"), line("E", 5, "Power", "Dept"), line("R", 1, "Rent", "Mid")]
		self.books(lines, entries[:3], Salaries="Labour", Power="Electricity")
		first = self.approve(self.preview(*self.POLICY))
		more = [line("W2", 5, "Salaries", "Dept", DEC), line("E2", 5, "Power", "Dept", DEC)]
		lines += [*more, line("R2", 1, "Rent", "Mid", DEC)]
		prior = self.books(lines, entries[::-1], [first])
		result = self.preview(*self.POLICY, prior=prior)
		self.assertEqual((self.totals(result)[:2], self.items(result)), ((0.03, 9.97), {"OTHER": 1}))
		second = self.approve(result, "DEC")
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
