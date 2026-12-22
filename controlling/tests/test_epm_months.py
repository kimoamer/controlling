"""Loading meets cost of its own calendar month (0.8.0), on in-memory ledgers: the twelve cases of the review of
0.7.2 (verify_monthly_072.py), and what they leave out. The harness is that of test_epm_holds.

A period of two months gives what the two months give when each is approved alone."""

import random
from datetime import date
from typing import ClassVar
from unittest.mock import patch

from controlling import allocation, production
from controlling.tests import test_epm_holds as holds
from controlling.tests.test_epm_review import DEC, NOV, D, line


class Months(holds.AppliedRuns):
	POLICY = holds.TestHistoryByPeriodAndStep.POLICY
	THROUGH = holds.TestHistoryByPeriodAndStep.THROUGH
	HALF = holds.TestHistoryByPeriodAndStep.HALF
	NAMES: ClassVar = {"Salaries": "Labour", "Power": "Electricity"}
	sku = holds.TestHistoryByPeriodAndStep.sku
	read = holds.TestHistoryByPeriodAndStep.read
	blocked = holds.TestHistoryByPeriodAndStep.blocked

	def setUp(self):
		super().setUp()
		self.catalog["Stock Entry"] = []

	def facts(self, result):
		self.assertFalse(result.problems, result.problems)
		return (*self.totals(result)[:3], self.sku(result))


class TestLoadingMeetsItsMonth(Months):
	def power(self, loaded_in, cost_in, amount, account="Power"):
		day = {"11": NOV, "12": DEC}[cost_in]
		return (
			[line(f"E-{cost_in}", 700, account, "Dept", day), line(f"R-{cost_in}", 100, "Rent", "Mid", day)],
			[(f"SE-{loaded_in}", "Electricity", amount)] if loaded_in else [],
		)

	def test_loading_of_one_month_and_cost_of_another(self):
		"""Cases 01 to 05, 09 and 10."""
		middle = {"start": NOV, "end": DEC}
		for loaded_in, cost_in, amount, account, period, expected in (
			("11", "12", 0.02, "Power", self.BOTH, (0, 0, 0, 700)),
			("12", "11", 0.02, "Power", self.BOTH, (0, 0, 0, 700)),
			("11", "12", 400, "Power", self.BOTH, (0, 0, 0, 700)),
			("12", "12", 0.02, "Power", self.BOTH, (0.02, 699.98, 0, 0)),
			(None, "12", 0, "Power", self.BOTH, (0, 0, 0, 700)),
			("11", "12", 400, "Other", self.BOTH, (0, 0, 0, 700)),
			("11", "12", 0.02, "Power", middle, (0, 0, 0, 700)),
		):
			with self.subTest(loaded=loaded_in, cost=cost_in, amount=amount, account=account):
				lines, entries = self.power(loaded_in, cost_in, amount, account)
				result = self.read(lines, entries, period=period, **self.NAMES)
				self.assertEqual(self.facts(result), expected)
				# what no cost of its month met is named: the entry, its component, amount and month
				unmet = [note for note in result.review if "no cost of the month answers for" in note]
				self.assertEqual(len(unmet), int(bool(loaded_in) and loaded_in != cost_in))
				for note in unmet:
					for part in (f"SE-{loaded_in}", "Electricity", str(float(amount)), f"2026-{loaded_in}"):
						self.assertIn(part, note)

	def test_first_approval_of_two_months(self):
		"""Cases 06 and 12: November holds its 500, December gives its 700, together or one after the other."""
		lines = [
			line("E-11", 500, "Power", "Dept"),
			line("E-12", 700, "Power", "Dept", DEC),
			line("R-11", 100, "Rent", "Mid"),
		]
		entries = [("SE-11", "Electricity", 400)]
		both = self.read(lines, entries, **self.NAMES)
		self.assertEqual(self.facts(both), (400, 100, 0, 700))
		self.assertEqual({row.gl_entry for row in both.holds}, {"E-11"})
		november = self.read(lines, entries, period=self.NOVEMBER, **self.NAMES)
		self.assertEqual(self.facts(november), (400, 100, 0, 0))
		run = self.approve(november, **self.NOVEMBER)
		self.assertEqual(self.facts(self.read(lines, entries, [run], **self.NAMES)), (0, 0, 0, 700))

	def test_earlier_run_over_both_months(self):
		"""Cases 07 and 08: what it met of November says nothing of December. A late wage of November waits, and
		one that comes with a new entry of November meets that entry first."""
		lines, entries = (
			[line("W-11", 1000, "Salaries", "Dept"), line("R-11", 300, "Rent", "Mid")],
			[("SE-11", "Labour", 400)],
		)
		december = line("W-12", 700, "Salaries", "Dept", DEC)
		late = line("L-11", 500, "Salaries", "Dept")
		for period in (self.BOTH, self.NOVEMBER):
			with self.subTest(end=period["end"]):
				run = self.approve(self.read(lines, entries, period=period, **self.NAMES), **period)
				alone = self.read([*lines, december], entries, [run], period=self.DECEMBER, **self.NAMES)
				self.assertEqual(self.facts(alone), (0, 0, 0, 700))
				result = self.read([*lines, december, late], entries, [run], **self.NAMES)
				self.assertEqual(self.facts(result), (0, 500, 0, 700))
				result = self.read(
					[*lines, december, late], [*entries, ("SE-11L", "Labour", 120)], [run], **self.NAMES
				)
				self.assertEqual(self.facts(result), (120, 380, 0, 700))

	def test_open_loading_of_an_approved_month(self):
		"""Case 11, then what is left of November meets November's late cost, once."""
		lines, entries = [line("R-11", 100, "Rent", "Mid")], [("SE-11", "Electricity", 0.02)]
		run = self.approve(
			self.read(lines, entries, period=self.NOVEMBER, **self.NAMES), "NOV", **self.NOVEMBER
		)
		lines += [line("E-12", 700, "Power", "Dept", DEC), line("R-12", 100, "Rent", "Mid", DEC)]
		for period in (self.DECEMBER, self.BOTH):
			result = self.read(lines, entries, [run], period=period, **self.NAMES)
			self.assertEqual(self.facts(result), (0, 0, 0, 700))
		self.assertTrue(any("SE-11 0.02" in note for note in result.review), result.review)

	def test_excess_is_used_once_and_only_in_its_month(self):
		lines = [line("W-11", 100, "Salaries", "Dept"), line("R-11", 300, "Rent", "Mid")]
		entries = [("SE-11", "Labour", 400)]
		first = self.read(lines, entries, period=self.NOVEMBER, **self.NAMES)
		self.assertTrue(any("SE-11 300.0" in note for note in first.review), first.review)
		runs = [self.approve(first, "NOV", **self.NOVEMBER)]
		lines += [line("W-12", 700, "Salaries", "Dept", DEC), line("L-11", 500, "Salaries", "Dept")]
		second = self.read(lines, entries, runs, **self.NAMES)
		self.assertEqual(self.facts(second), (300, 200, 0, 700))
		self.assertFalse(any("answers for" in note for note in second.review), second.review)
		runs.append(self.approve(second, "NEXT", **self.BOTH))
		lines += [line("L-11B", 50, "Salaries", "Dept"), line("L-12", 60, "Salaries", "Dept", DEC)]
		self.assertEqual(self.facts(self.read(lines, entries, runs, **self.NAMES)), (0, 50, 0, 60))
		# the entry cancelled: its month cannot be approved, alone or in a longer period; December can
		for period, stopped in ((self.NOVEMBER, True), (self.BOTH, True), (self.DECEMBER, False)):
			for run in runs:
				run.dates = {"SE-11": str(NOV)}
			result = self.read(lines, [], runs, period=period, **self.NAMES)
			self.assertEqual(self.blocked(result, "NOV", "SE-11"), stopped, (period, result.problems))

	def test_the_same_month_of_two_years(self):
		"""Loading of November 2025 is no loading of November 2026."""
		before = NOV.replace(year=2025)
		lines = [line("E", 700, "Power", "Dept"), line("E25", 100, "Power", "Dept", before)]
		entry = holds.operation("SE-25", 400, Electricity=10)
		entry.day = before
		period = {"start": before, "end": NOV}
		result = self.read(lines, [entry], period=period, **self.NAMES)
		self.assertEqual(self.facts(result), (100, 0, 0, 700))
		self.assertTrue(any("2025-11" in note and "SE-25 300.0" in note for note in result.review))
		run = self.approve(result, "YEARS", **period)
		late = line("L", 50, "Power", "Dept")
		result = self.read([*lines, late], [entry], [run], period=period, **self.NAMES)
		self.assertEqual(self.facts(result), (0, 0, 0, 50))

	def test_no_coin_goes_to_another_month(self):
		"""Three entries of one coin, 4 of labour and 6 of electricity: rounded in their month, the coins of
		November are the same with and without December's."""
		november = [holds.operation(f"SE{i}", 0.01, Labour=4, Electricity=6) for i in range(3)]
		december = [holds.operation(f"SE{i}-12", 0.01, Labour=4, Electricity=6) for i in range(2)]
		found = []
		for entries, period in (
			(november, self.NOVEMBER),
			(december, self.DECEMBER),
			(november + december, self.BOTH),
		):
			self.read([line("R", 1, "Rent", "Mid", period["end"])], entries, period=period, **self.NAMES)
			found.append(set(self.calc.loading_read))
		self.assertEqual(found[0] | found[1], found[2])

	def test_two_months_equal_each_alone(self):
		"""Any cost, credits, loading, components, shares and route: the holds of the two months together are the
		sum of each alone, and so is what the items get, within a coin for each step's rounding."""
		draw = random.Random(72)
		for case in range(150):
			policy = draw.choice((self.POLICY, self.THROUGH))
			policy = [step_.copy() for step_ in policy[0]], policy[1]
			policy[0][0].source_percent = pct = draw.choice((100, 100, 50, 37))
			names = {
				"Salaries": "Labour",
				"Power": draw.choice(("Electricity", "Labour", None)),
				"Other": None,
			}
			lines, entries = [], []
			for month, day in (("11", NOV), ("12", DEC)):
				for i in range(draw.randint(1, 4)):
					amount = draw.randint(-20000, 90000) / 100
					lines.append(line(f"L{i}-{month}", amount, draw.choice([*names]), "Dept", day))
				for i in range(draw.randint(0, 2)):
					component = draw.choice(("Labour", "Electricity", None))
					entries.append((f"SE{i}-{month}", component, draw.randint(1, 60000) / 100))
			with self.subTest(case=case, pct=pct, steps=len(policy[0]), names=names):
				totals, given = [], []
				for period, month in ((self.NOVEMBER, "-11"), (self.DECEMBER, "-12"), (self.BOTH, "-1")):
					mine = [e for e in entries if month in e[0]]
					rows = [row.copy() for row in lines]
					result = self.read(rows, mine, policy=policy, period=period, **names)
					totals.append([self.calc.units(x) for x in self.totals(result)[:3]])
					given.append(self.sku(result))
				if len(policy[0]) == 2:
					self.assertEqual([a + b for a, b in zip(*totals[:2], strict=True)], totals[2])
				self.assertAlmostEqual(given[0] + given[1], given[2], delta=0.045)


class TestCreditsOfAMonth(Months):
	def approved(self, policy=None):
		"""One run of both months: November's wages wholly held, December's 700 given."""
		lines = [
			line("W-11", 1000, "Salaries", "Dept"),
			line("W-12", 700, "Salaries", "Dept", DEC),
			line("R-11", 300, "Rent", "Mid"),
		]
		entries = [("SE-11", "Labour", 400)]
		result = self.read(lines, entries, policy=policy, **self.NAMES)
		return lines, entries, result, self.approve(result, "BOTH", **self.BOTH)

	def test_credit_under_one_run_of_two_months(self):
		"""November's credit waits with November's wages though the same run gave December's; December's is not
		held for what the run held of November. Straight, by a share, and through another center."""
		for name, policy, given in (
			("all", self.POLICY, 1),
			("half", self.HALF, 0.5),
			("through", self.THROUGH, 1),
		):
			with self.subTest(policy=name):
				lines, entries, result, run = self.approved(policy)
				self.assertEqual(
					(self.totals(result)[1], self.sku(result)),
					(600 * (given if name == "through" else 1), 700 * given),
				)
				if name == "through":
					self.assertEqual(run.received, [("Dept", "Salaries", "2026-11", 1000)])
				late = line("C-11", -200, "Salaries", "Dept")
				result = self.read([*lines, late], entries, [run], policy, **self.NAMES)
				self.assertEqual((result.moved, self.items(result)), (0, {}))
				self.assertTrue(any("credit -200" in note for note in result.review), result.review)
				late = line("C-12", -200, "Salaries", "Dept", DEC)
				result = self.read([*lines, late], entries, [run], policy, **self.NAMES)
				self.assertEqual((self.sku(result), result.problems), (-200 * given, []))

	def test_received_hold_of_an_older_run(self):
		"""Before 0.8.0 what a run held after a move had no month: it may be any of the run's, so a credit of
		either waits as far as that hold goes."""
		lines, entries, _result, run = self.approved(self.THROUGH)
		run.received = None
		for row in run.rows:
			if not row.gl_entry:
				row.posting_date = self.BOTH["end"]
		late = line("C-12", -200, "Salaries", "Dept", DEC)
		result = self.read([*lines, late], entries, [run], self.THROUGH, **self.NAMES)
		self.assertEqual((result.moved, self.items(result)), (0, {}))


class TestReversedReading(Months):
	"""The workstation changed after a run was approved, and the run was reversed."""

	LINES = (("W-11", 1000, "Salaries", "Dept"), ("R-11", 300, "Rent", "Mid"))

	def again(self, change, read_again=False, **record):
		lines = [line(*row) for row in self.LINES]
		entry = holds.operation("SE-11", 400, Labour=10)
		first = self.read(lines, [entry], period=self.NOVEMBER, **self.NAMES)
		run = self.approve(first, "OLD", **self.NOVEMBER)
		run.update(record)
		entry.update(change)
		self.fx.gl.reversed_runs = [run]
		compute = allocation.compute
		with patch.object(
			allocation, "compute", lambda *args, **options: compute(*args, read_again=read_again, **options)
		):
			result = self.read(
				[line(*row) for row in self.LINES], [entry], period=self.NOVEMBER, **self.NAMES
			)
		return first, result

	def test_read_as_recorded_unless_chosen(self):
		change = {"center": "P1", "hour_rate_labour": 4, "hour_rate_electricity": 6, "workstation": "Press"}
		first, result = self.again(change)
		self.assertEqual(self.facts(result), self.facts(first))
		self.assertEqual(self.facts(result), (400, 600, 0, 0))
		notes = "\n".join(result.review)
		for part in ("SE-11", "Dept, Labour 400.0", "P1, Labour 160.0", "P1, Electricity 240.0", "Press"):
			self.assertIn(part, notes)
		self.assertIn("SKU from 0.0 to 1000.0", notes)
		_first, chosen = self.again(change, read_again=True)
		self.assertEqual(self.facts(chosen), (0, 0, 0, 1000))
		self.assertIn("SKU from 1000.0 to 0.0", "\n".join(chosen.review))
		self.assertNotEqual(chosen.fingerprint, result.fingerprint)

	def test_nothing_changed(self):
		first, result = self.again({})
		self.assertEqual((result.review, result.fingerprint), (first.review, first.fingerprint))

	def test_reading_that_cannot_be_proven(self):
		_first, result = self.again({"center": "P1"}, loading=None)
		self.assertEqual(self.facts(result), (0, 0, 0, 1000))
		self.assertTrue(
			any("OLD" in n and "SE-11" in n and "cannot be proven" in n for n in result.review), result.review
		)

	def test_entry_with_another_amount(self):
		_first, result = self.again({"amount": 500})
		self.assertEqual(self.facts(result), (500, 500, 0, 0))
		self.assertTrue(any("amount is another now" in n for n in result.review), result.review)

	def test_the_last_reversed_run_counts(self):
		"""A run read it with the new workstation by choice, and was reversed too: that is the last reading."""
		runs = [
			D(loading=[("SE", "Dept", "Labour", 1)]),
			D(loading=None),
			D(loading=[("SE", "P1", "Labour", 1), ("SE", "P1", "Rent", 2)]),
		]
		self.assertEqual(allocation.readings(runs), {"SE": runs[2].loading})


class TestNotes(Months):
	def test_credit_for_loading_says_where_and_how(self):
		policy = [step_.copy() for step_ in self.POLICY[0]], self.POLICY[1]
		policy[0][0].title = "Wages to goods"
		credit = line("C", -400, "Salaries", "Dept", voucher_type="Stock Entry", voucher_no="SE-9")
		plain = line("P", -50, "Salaries", "Dept")
		with patch.object(production, "loading_credits", return_value={"C"}):
			result = self.read([line("W", 1000, "Salaries", "Dept"), credit, plain], [], policy=policy)
		self.assertEqual(len(result.problems), 1)
		for part in (
			"-400.0",
			"SE-9",
			"Salaries",
			"Dept",
			"step 1 (Wages to goods)",
			"Set the Account of that step",
		):
			self.assertIn(part, result.problems[0])

	def test_invoice_of_an_earlier_month(self):
		"""Posted in December, dated by the supplier in November: December's cost, and named."""
		bill = {"voucher_type": "Purchase Invoice", "voucher_no": "PI-1"}
		self.catalog["Purchase Invoice"] = [D(name="PI-1", bill_date=date(2026, 11, 28))]
		result = self.read(
			[line("E-12", 700, "Power", "Dept", DEC, **bill)], [("SE-11", "Electricity", 400)], **self.NAMES
		)
		self.assertEqual(self.facts(result), (0, 0, 0, 700))
		self.assertTrue(any("PI-1 (2026-11-28)" in note for note in result.review), result.review)
