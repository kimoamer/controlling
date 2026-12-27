"""Review of the pre-allocation pass (0.6.2), scenarios A to M of the review brief, on in-memory ledgers.

Nothing is written. Every preview is also reconciled: for each original department and account, what the
ledger holds equals what earlier runs moved + what is still in the source + what was left out as loaded,
pending review or held + what reached a center or a product. A reservation is never used twice and loading
used as confirmed never exceeds what the department's operations loaded for that component."""

import copy
from collections import defaultdict
from datetime import date
from unittest import TestCase
from unittest.mock import patch

import frappe

from controlling import allocation, coverage, production
from controlling.tests import test_epm_guards as g

D = frappe._dict
LOADING = production.loading_by_component  # itself, not the fixture's stand-in
CC, ITEM, GROUP = allocation.COST_CENTER, "Item", "Item Group"
FIELDS = ("loaded", "pending_review", "unclassified_held", "allocated")
NOV, DEC = date(2026, 11, 15), date(2026, 12, 15)

CENTERS = {
	"Company": None,
	"Factory": "Company",
	"Dept": "Factory",
	"P1": "Factory",
	"P2": "Factory",
	"Mid": "Company",
	"A": "Company",
	"B": "Company",
	"C": "Company",
	"Admin": "Company",
	"Main": "Company",
}
ACCOUNTS = {
	"Expenses": None,
	"Salaries": "Expenses",
	"Direct Salaries": "Salaries",
	"Indirect Salaries": "Salaries",
	"Power": "Expenses",
	"Rent": "Expenses",
	"Other": "Expenses",
	"Other B": "Expenses",
	"Refunds": "Expenses",
	"Valuation": "Expenses",
}


def tree(parents):
	"""Rows with nested-set bounds for {name: parent}."""
	children = defaultdict(list)
	for name, parent in parents.items():
		children[parent].append(name)
	rows, counter = [], [0]

	def walk(name):
		counter[0] += 1
		left = counter[0]
		for child in sorted(children[name]):
			walk(child)
		counter[0] += 1
		rows.append(
			D(name=name, lft=left, rgt=counter[0], is_group=int(bool(children[name])), company="Demo")
		)

	for root in sorted(children[None]):
		walk(root)
	return rows


def line(name, amount, account, center, posting_date=NOV, **fields):
	return g.entry(
		name,
		amount,
		account=account,
		cost_center=center,
		report_type=coverage.PL,
		posting_date=posting_date,
		**fields,
	)


def step(
	sequence, source, target_type=ITEM, take_from=allocation.LEDGER, account=None, pct=100, source_type=CC
):
	return D(
		sequence=sequence,
		source=source,
		source_type=source_type,
		take_from=take_from,
		target_type=target_type,
		method=allocation.WEIGHT,
		source_percent=pct,
		key_figure=None,
		account=account,
	)


def to(sequence, target, target_type=ITEM, value=1):
	return D(sequence=sequence, target=target, target_type=target_type, value=value, fixed_amount=0)


def unproven(case):
	"""Since 0.12.0 the rest of a loaded cost is free in a month whose cost on goods is all proven. In any other month it
	waits, as it did before in every month: a test of what waits, or of what a run held, is about such a month."""
	change = patch.object(allocation.Calculation, "proven", return_value=False)
	change.start()
	case.addCleanup(change.stop)


class Review(TestCase):
	period = g.START, g.END

	def setUp(self):
		self.fx = g.TestEPMDecisions()
		self.addCleanup(self.fx.doCleanups)
		self.fx.setUp()
		self.fx.components = dict.fromkeys(ACCOUNTS)
		self.catalog = {CC: tree(CENTERS), "Account": tree(ACCOUNTS)}

	def ledger(self, *lines, loading=None, unknown=None, nowhere=0.0, **components):
		self.fx.gl.lines = list(lines)
		self.fx.components.update(components)
		self.fx.loading.return_value = (dict(loading or {}), dict(unknown or {}), nowhere)

	def preview(self, segments, targets, prior=()):
		calcs = []
		run, plan = allocation.Calculation.run, allocation.Calculation.plan_loading

		def keep(calc):
			calcs.append(calc)
			return run(calc)

		def planned(calc):
			plan(calc)
			calc.planned = copy.deepcopy({k: dict(v) for k, v in calc.reservation.items()})

		self.fx.prior.return_value = set(prior)
		policy = D(company="Demo", name="Cycle", segments=segments, targets=targets)
		with (
			patch.object(frappe, "get_all", side_effect=lambda kind, **kw: self.catalog[kind]),
			patch.object(allocation.Calculation, "run", keep),
			patch.object(allocation.Calculation, "plan_loading", planned),
		):
			result = allocation.compute(policy, *self.period)
		self.calc = calcs[0]
		self.reconcile(result)
		return result

	def totals(self, result):
		return tuple(sum(s[f] for s in result.segments) for f in FIELDS)

	def reconcile(self, result):
		"""Original = earlier runs + left in the source + left out + at centers + at products, per origin,
		account and month; each reservation used at most once; confirmed loading within the department's loading."""
		calc = self.calc
		u = calc.units
		left_out = defaultdict(int)
		for key, units in calc.kept.items():
			account, _center, origin, month = calc.group(key)
			left_out[origin, account, month] += units
		book = defaultdict(lambda: defaultdict(int))
		for gl in calc.data.lines:
			k = (gl.cost_center, gl.account, coverage.month(gl.posting_date))
			book[k]["original"] += u(gl.amount)
			book[k]["earlier_runs"] += u(gl.amount) - u(gl.open)
			key = (gl.name, gl.account, gl.cost_center, gl.cost_center)
			book[k]["in_source"] += u(gl.open) - calc.taken[gl.name] - calc.kept[key]
		for (kind, holder), parts in calc.received.items():
			for (account, _center, origin, month), units in parts.items():
				units -= calc.kept["", account, _center, origin, holder, month]
				book[origin, account, month]["at_centers" if kind == CC else "at_products"] += units
		for k, units in left_out.items():
			book[k]["left_out"] += units
		for k, row in book.items():
			parts = ("earlier_runs", "in_source", "left_out", "at_centers", "at_products")
			self.assertEqual(row["original"], sum(row[p] for p in parts), (k, dict(row)))
		planned = getattr(calc, "planned", {}) or {}
		used = defaultdict(int)
		for k, fields in planned.items():
			for field, units in fields.items():
				remaining = calc.reservation.get(k, {}).get(field, 0)
				self.assertGreaterEqual(remaining, 0, (k, field))
				self.assertLessEqual(remaining, units, (k, field))
				used[field] += units - remaining
				self.assertLessEqual(units - remaining, max(0, book[k]["original"]), (k, field))
		for field in FIELDS[:3]:
			# lines an applied run decided about use none of this calculation's reservation
			self.assertEqual(used[field], sum(u(s[field]) for s in result.segments), field)
		self.assertEqual(sum(left_out.values()), sum(used.values()))
		by_component = defaultdict(int)
		for (center, account, month), fields in planned.items():
			by_component[center, calc.component(account, center, month), month] += fields.get("loaded", 0)
		for key, units in by_component.items():
			self.assertLessEqual(units, calc.loading.get(key, 0), key)
		self.assertEqual(result.moved, calc.money(sum(calc.taken.values())))
		self.book = {k: dict(v) for k, v in book.items()}
		self.used = {}  # {(origin, account): units}, of a ledger of one month
		for k, fields in planned.items():
			found = {
				f: units - calc.reservation[k][f]
				for f, units in fields.items()
				if units - calc.reservation[k][f]
			}
			if found:
				self.used[k[:2]] = found

	def orders(self, filters, targets_to=ITEM, target="SKU"):
		"""Independent product steps, one per account filter, in both orders, and one combined step."""
		yield "combined", [step(1, "Dept")], [to(1, target, targets_to)]
		for order in (filters, tuple(reversed(filters))):
			yield (
				order,
				[step(i, "Dept", account=a) for i, a in enumerate(order, 1)],
				[to(i, target, targets_to) for i in range(1, len(order) + 1)],
			)


class TestReviewScenarios(Review):
	def test_a_classified_and_unclassified(self):
		self.ledger(
			line("S", 100000, "Salaries", "Dept"),
			line("O", 30000, "Other", "Dept"),
			loading={("Dept", "Labour"): 40000},
			Salaries="Labour",
		)
		for name, segments, targets in self.orders(("Salaries", "Other")):
			with self.subTest(order=name):
				result = self.preview(segments, targets)
				self.assertEqual(self.totals(result), (40000, 60000, 0, 30000))
				self.assertEqual(sum(self.totals(result)), 130000)
				self.assertFalse(result.problems, result.problems)

	def test_b_all_unclassified(self):
		for loading, unknown in (({("Dept", "Labour"): 40000}, {}), ({}, {"Dept": 40000})):
			self.ledger(
				line("A", 100000, "Other", "Dept"),
				line("B", 80000, "Other B", "Dept"),
				loading=loading,
				unknown=unknown,
			)
			for name, segments, targets in self.orders(("Other", "Other B")):
				with self.subTest(order=name, loading=loading, unknown=unknown):
					result = self.preview(segments, targets)
					self.assertEqual(self.totals(result), (0, 0, 40000, 140000))
					# shared by cost: 100/180 and 80/180 of 40,000
					self.assertEqual(self.used["Dept", "Other"]["unclassified_held"], 2222222)
					self.assertEqual(self.used["Dept", "Other B"]["unclassified_held"], 1777778)

	def test_c_one_component_several_accounts(self):
		self.ledger(
			line("D", 60000, "Direct Salaries", "Dept"),
			line("I", 40000, "Indirect Salaries", "Dept"),
			loading={("Dept", "Labour"): 50000},
			**{"Direct Salaries": "Labour", "Indirect Salaries": "Labour"},
		)
		cases = list(self.orders(("Direct Salaries", "Indirect Salaries")))
		cases.append(("parent filter", [step(1, "Dept", account="Salaries")], [to(1, "SKU")]))
		for name, segments, targets in cases:
			with self.subTest(order=name):
				self.assertEqual(self.totals(self.preview(segments, targets)), (50000, 50000, 0, 0))

	def test_d_components_stay_apart(self):
		"""Labour, machine (Electricity) and overhead (Rent): each loading meets only its own accounts."""
		self.ledger(
			line("W", 50000, "Salaries", "Dept"),
			line("P", 30000, "Power", "Dept"),
			line("R", 20000, "Rent", "Dept"),
			line("M", 10000, "Other", "Dept"),
			loading={("Dept", "Labour"): 60000, ("Dept", "Electricity"): 10000},
			unknown={"Dept": 5000},
			Salaries="Labour",
			Power="Electricity",
			Rent="Rent",
		)
		for name, segments, targets in self.orders(("Salaries", "Power", "Rent", "Other")):
			with self.subTest(order=name):
				result = self.preview(segments, targets)
				# labour 50,000 loaded, its 10,000 over is no machine cost; machine 10,000 loaded, 20,000 waits;
				# rent was loaded by no operation; the unclassified account and the unknown component are held
				self.assertEqual(self.used["Dept", "Salaries"], {"loaded": 5000000})
				self.assertEqual(self.used["Dept", "Power"], {"loaded": 1000000, "pending_review": 2000000})
				self.assertEqual(self.used["Dept", "Other"], {"unclassified_held": 1000000})
				self.assertEqual(self.used["Dept", "Rent"], {"unclassified_held": 500000})
				self.assertEqual(self.totals(result), (60000, 20000, 15000, 15000))
				self.assertTrue(any("component is unknown" in n for n in result.review), result.review)

	def test_e_through_an_intermediate_center(self):
		self.ledger(
			line("S", 100000, "Salaries", "Dept"),
			line("O", 30000, "Other", "Dept"),
			line("MR", 10000, "Rent", "Mid"),
			loading={("Dept", "Labour"): 40000},
			Salaries="Labour",
		)
		result = self.preview(
			[step(1, "Dept", CC), step(2, "Mid", take_from=allocation.BOTH)],
			[to(1, "Mid", CC), to(2, "SKU")],
		)
		transfer, products = result.segments
		self.assertEqual(transfer.allocated, 130000)  # the administrative transfer moves the whole source
		self.assertEqual(
			(products.loaded, products.pending_review, products.unclassified_held, products.allocated),
			(40000, 60000, 0, 40000),
		)
		at_items = defaultdict(float)
		for row in result.lines:
			if row.holder_type == ITEM:
				at_items[row.origin_cost_center, row.account] += row.amount
		self.assertEqual(dict(at_items), {("Dept", "Other"): 30000, ("Mid", "Rent"): 10000})

	def test_f_several_intermediate_stages(self):
		self.ledger(
			line("S", 100000, "Salaries", "A"),
			line("O", 30000, "Other", "A"),
			line("BO", 20000, "Other B", "B"),
			line("CR", 10000, "Rent", "C"),
			loading={("A", "Labour"): 40000},
			Salaries="Labour",
		)
		chain = [
			step(1, "A", CC),
			step(2, "B", CC, allocation.BOTH),
			step(3, "C", GROUP, allocation.BOTH),
			step(4, "Goods", ITEM, allocation.EARLIER, source_type=GROUP),
		]
		targets = [to(1, "B", CC), to(2, "C", CC), to(3, "Goods", GROUP), to(4, "SKU")]
		result = self.preview(chain, targets)
		self.assertEqual([s.allocated for s in result.segments], [130000, 150000, 60000, 60000])
		self.assertEqual(
			(result.segments[2].loaded, result.segments[2].pending_review, result.segments[3].loaded),
			(40000, 60000, 0),
		)
		# half of B moves on: A's cost meets its reservation only as far as it reaches the item group
		chain[1].source_percent = 50
		result = self.preview(chain, targets)
		self.assertEqual(result.segments[1].allocated, 75000)
		products = result.segments[2]
		self.assertEqual(products.loaded + products.pending_review + products.allocated, 75000 + 10000)
		self.assertLessEqual(products.loaded, 40000)

	def test_g_overlapping_account_filters(self):
		self.ledger(
			line("D", 60000, "Direct Salaries", "Dept"),
			line("I", 40000, "Indirect Salaries", "Dept"),
			line("O", 30000, "Other", "Dept"),
			loading={("Dept", "Labour"): 50000},
			**{"Direct Salaries": "Labour", "Indirect Salaries": "Labour"},
		)
		expected = (50000, 50000, 0, 30000)
		self.assertEqual(self.totals(self.preview([step(1, "Dept")], [to(1, "SKU")])), expected)
		overlapping = [
			step(1, "Factory", account="Salaries"),  # a group of centers, a parent account
			step(2, "Dept", account="Direct Salaries"),  # its child: already taken
			step(3, "Dept", account="Other"),
			step(4, "Factory"),  # everything again: nothing is left
		]
		for segments in (overlapping, overlapping[::-1]):
			with self.subTest(first=segments[0].account):
				for i, s in enumerate(segments, 1):
					s.sequence = i
				result = self.preview(segments, [to(i, "SKU") for i in range(1, 5)])
				self.assertEqual(self.totals(result), expected)
				self.assertEqual(result.moved, 30000)

	def test_h_departments_keep_their_own_loading(self):
		self.ledger(
			line("S1", 50000, "Salaries", "P1"),
			line("O1", 20000, "Other", "P1"),
			line("S2", 50000, "Salaries", "P2"),
			line("O2", 20000, "Other", "P2"),
			loading={("P1", "Labour"): 30000, ("P2", "Labour"): 70000},
			Salaries="Labour",
		)
		result = self.preview([step(1, "Factory")], [to(1, "SKU")])
		self.assertEqual(self.used["P1", "Salaries"], {"loaded": 3000000, "pending_review": 2000000})
		self.assertEqual(self.used["P2", "Salaries"], {"loaded": 5000000})
		self.assertEqual(self.used["P2", "Other"], {"unclassified_held": 2000000})
		self.assertNotIn(("P1", "Other"), self.used)
		self.assertEqual(self.totals(result), (80000, 20000, 20000, 20000))

	def test_i_partial_then_the_rest(self):
		self.ledger(
			line("S", 100000, "Salaries", "Dept"),
			line("O", 30001, "Other", "Dept"),
			loading={("Dept", "Labour"): 40000},
			Salaries="Labour",
		)
		result = self.preview(
			[step(1, "Dept", pct=30), step(2, "Dept", pct=100)], [to(1, "SKU-1"), to(2, "SKU-2")]
		)
		first, second = result.segments
		self.assertEqual((first.loaded, first.pending_review), (40000, 60000))
		self.assertEqual((second.loaded, second.pending_review), (0, 0))
		self.assertEqual(first.allocated, 9000.3)
		self.assertEqual(second.allocated, 21000.7)
		self.assertEqual(self.totals(result), (40000, 60000, 0, 30001))

	def test_j_absorption_above_actual_cost(self):
		self.ledger(
			line("S", 30000, "Salaries", "Dept"),
			loading={("Dept", "Labour"): 50000},
			Salaries="Labour",
		)
		result = self.preview([step(1, "Dept")], [to(1, "SKU")])
		self.assertEqual(self.totals(result), (30000, 0, 0, 0))
		self.assertFalse(any(s.allocated < 0 for s in result.segments))
		# the 20,000 loaded above the ledger is named, for reconciliation, not moved anywhere
		self.assertTrue(any("20000" in note.replace(",", "") for note in result.review), result.review)

	def test_k_credits_reversals_and_zero_balances(self):
		self.ledger(
			line("S", 100000, "Salaries", "Dept"),
			line("SR", -20000, "Salaries", "Dept", voucher_no="JE-REV"),  # a reversed journal, in part
			line("O+", 10000, "Other", "Dept"),
			line("O-", -10000, "Other", "Dept"),  # nets to zero
			line("RF", -5000, "Refunds", "Dept"),  # a purchase return credited to cost
			loading={("Dept", "Labour"): 50000},
			Salaries="Labour",
		)
		for name, segments, targets in self.orders(("Salaries", "Other", "Refunds")):
			with self.subTest(order=name):
				result = self.preview(segments, targets)
				# net labour 80,000: 50,000 loaded, 30,000 waits; the credit is kept, with its sign
				self.assertEqual(self.totals(result), (50000, 30000, 0, -5000))
				for fields in self.used.values():
					self.assertTrue(all(units >= 0 for units in fields.values()), self.used)
		# net labour below zero: nothing to reserve, the loading has no cost to meet
		self.ledger(
			line("S", 10000, "Salaries", "Dept"),
			line("SR", -30000, "Salaries", "Dept"),
			loading={("Dept", "Labour"): 5000},
			Salaries="Labour",
		)
		result = self.preview([step(1, "Dept")], [to(1, "SKU")])
		self.assertEqual(self.totals(result), (0, 0, 0, -20000))

	def test_l_periods_and_an_earlier_run(self):
		def month(day, cost, loaded):
			entry = f"SE-{day.month}"
			rows.append((entry, "Dept", None, loaded))
			stock = line(entry, -1, "Valuation", "Main", day, voucher_type="Stock Entry", voucher_no=entry)
			return [line(f"O-{day.month}", cost, "Other", "Dept", day), stock]

		rows = []
		nov, dec = month(NOV, 100000, 90000), month(DEC, 100000, 10000)
		policy = ([step(1, "Dept")], [to(1, "SKU")])
		for change in (
			patch.object(
				production,
				"loading_rows",
				lambda lines, company, saved: [r for r in rows if r[0] in {x.voucher_no for x in lines}],
			),
			patch.object(production, "loading_credits", lambda lines: set()),
		):
			change.start()
			self.addCleanup(change.stop)
		self.fx.loading.side_effect = LOADING
		self.ledger(*nov)
		self.assertEqual(self.totals(self.preview(*policy)), (0, 0, 90000, 10000))
		self.ledger(*dec)
		self.assertEqual(self.totals(self.preview(*policy)), (0, 0, 10000, 90000))
		self.ledger(*nov, *dec)
		self.assertEqual(self.totals(self.preview(*policy)), (0, 0, 100000, 100000))
		# November was applied: 10,000 of its line moved, 90,000 held stays open and belongs to that run
		nov[0].open, nov[0].runs, nov[0].reasons = 90000, "RUN-NOV", ["RUN_CONSUMED"]
		self.ledger(*nov, *dec)
		result = self.preview(*policy, prior={(1, "O-11")})
		self.assertEqual(result.segments[0].retained, 90000)
		# December keeps its own figures: November's loading and held balance do not reach it
		self.assertEqual(self.totals(result), (0, 0, 10000, 90000))

	def test_m_same_inputs_same_fingerprint(self):
		self.ledger(
			line("S", 100000, "Salaries", "Dept"),
			line("O", 30000, "Other", "Dept"),
			loading={("Dept", "Labour"): 40000},
			Salaries="Labour",
		)
		policy = (
			[step(1, "Dept", account="Salaries"), step(2, "Dept", account="Other")],
			[to(1, "X"), to(2, "X")],
		)
		first = self.preview(*copy.deepcopy(policy)).fingerprint
		self.assertEqual(self.preview(*copy.deepcopy(policy)).fingerprint, first)
		self.fx.components["Salaries"] = None  # a classification changed after the preview
		self.assertNotEqual(self.preview(*copy.deepcopy(policy)).fingerprint, first)


class TestReachableCostOnly(Review):
	"""A reservation goes only to cost a step can bring to a product, not to every account a step matches."""

	def test_cost_that_only_reaches_a_center_takes_no_reservation(self):
		# labour of 30,000 reaches the item; 70,000 goes to administration only
		self.ledger(
			line("D", 30000, "Direct Salaries", "Dept"),
			line("I", 70000, "Indirect Salaries", "Dept"),
			line("O", 100000, "Other", "Dept"),
			loading={("Dept", "Labour"): 50000},
			**{"Direct Salaries": "Labour", "Indirect Salaries": "Labour"},
		)
		result = self.preview(
			[
				step(1, "Dept", CC, account="Indirect Salaries"),
				step(2, "Dept", account="Direct Salaries"),
				step(3, "Dept", account="Other"),
			],
			[to(1, "Admin", CC), to(2, "SKU"), to(3, "SKU")],
		)
		admin, direct, other = result.segments
		self.assertEqual(admin.allocated, 70000)
		self.assertEqual((direct.loaded, direct.pending_review), (30000, 0))
		# 20,000 of labour loading met no classified cost that reaches goods: it is held on the other account
		self.assertEqual((other.unclassified_held, other.allocated), (20000, 80000))

	def test_unclassified_cost_of_administration_leaves_the_hold_on_what_reaches_goods(self):
		self.ledger(
			line("Z", 100000, "Other", "Dept"),
			line("W", 80000, "Other B", "Dept"),
			unknown={"Dept": 40000},
		)
		result = self.preview(
			[step(1, "Dept", CC, account="Other"), step(2, "Dept", account="Other B")],
			[to(1, "Admin", CC), to(2, "SKU")],
		)
		self.assertEqual((result.segments[1].unclassified_held, result.segments[1].allocated), (40000, 40000))

	def test_a_center_reached_later_still_counts(self):
		self.ledger(
			line("S", 100000, "Salaries", "Dept"),
			line("O", 30000, "Other", "Dept"),
			loading={("Dept", "Labour"): 40000},
			Salaries="Labour",
		)
		result = self.preview(
			[
				step(1, "Dept", CC),
				step(2, "Mid", CC, allocation.EARLIER),
				step(3, "Admin", take_from=allocation.EARLIER),
			],
			[to(1, "Mid", CC), to(2, "Admin", CC), to(3, "SKU")],
		)
		self.assertEqual(self.totals(result)[:3], (40000, 60000, 0))
		self.assertEqual(result.segments[2].allocated, 30000)
