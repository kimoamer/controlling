"""Deterministic tests of the accounting decisions. Database inputs are replaced at their boundaries."""

import sys
from datetime import date
from fractions import Fraction
from random import Random
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from controlling import (
	allocation,
	capabilities,
	coverage,
	drivers,
	loading,
	management_lines,
	production,
	profitability,
)
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.controlling.report.production_cost import production_cost

D = frappe._dict
START, END = date(2026, 3, 1), date(2026, 3, 31)
CONTRACT = "financial_budget.api.temporary_allocation_v1"
TEMPORARY_ALLOCATION = capabilities.temporary_allocation  # the real one, before setUp replaces it


def entry(name="GL1", amount=100000, **fields):
	row = D(
		name=name,
		amount=amount,
		open=amount,
		posting_date=START,
		voucher_type="Journal Entry",
		voucher_no="JE",
		rows=[],
		reasons=[],
		account="Cost",
		cost_center="Pool",
		proof=coverage.ROW,
	)
	row.update(fields)
	return row


def unproven(amount):
	"""A cost on goods without a mark or evidence, as loading.unread gives it."""
	return D(stock_entry="SE", idx=1, posting_date=START, left=amount, credits=set(), marked=0)


def cycle(pct=100, kind="Cost Center", method=allocation.WEIGHT):
	step = D(
		source="Pool",
		source_type=allocation.COST_CENTER,
		sequence=1,
		take_from=allocation.LEDGER,
		target_type=kind,
		method=method,
		source_percent=pct,
		key_figure="Hours",
	)
	targets = [D(target=k, sequence=1, value=v, fixed_amount=0) for k, v in (("A", 60), ("B", 40))]
	return D(company="Demo", name="Cycle", segments=[step], targets=targets)


def catalog(doctype, **kwargs):
	names = ["Pool", "A", "B"] if doctype == "Cost Center" else ["Cost"]
	return [D(name=k, is_group=0, lft=2 * i, rgt=2 * i + 1, company="Demo") for i, k in enumerate(names)]


class TestEPMDecisions(TestCase):
	def setUp(self):
		# read once before frappe.get_all and get_meta are replaced: flt() rounds by it, and gives 0 when it cannot read it
		frappe.get_system_settings("rounding_method")

		def stub(obj, name, **options):
			change = patch.object(obj, name, create=True, **options)
			self.addCleanup(change.stop)
			return change.start()

		self.gl = D(currency="EGP", lines=[], changed_runs=[], restricted=False)
		stub(coverage, "read", return_value=self.gl)
		self.temporary = stub(
			capabilities,
			"temporary_allocation",
			return_value=D(covers=lambda line: None, problem=None, reference=None),
		)
		self.loading = stub(production, "loading_by_component", return_value=({}, {}, 0.0))
		self.components = {"Cost": None}
		stub(
			coverage,
			"get_accounts",
			side_effect=lambda company: {k: D(loading_component=v) for k, v in self.components.items()},
		)
		stub(frappe, "get_all", side_effect=catalog)
		stub(frappe, "get_meta", return_value=D(has_field=lambda key: True))
		stub(frappe, "get_cached_value", return_value=None)
		self.precision = stub(frappe, "get_precision", return_value=2)
		self.links = stub(profitability, "read_links", return_value=[])
		stub(profitability, "read_journal_references", return_value=[])
		self.prior = stub(management_lines, "used_by_cycle", return_value=set())

	def test_partial_retry_late_document_and_reversal(self):
		policy = cycle(50)
		self.gl.lines = [entry()]
		self.assertEqual(allocation.compute(policy, START, END).moved, 50000)
		self.gl.lines = [entry(open=50000, runs="R1")]
		self.prior.return_value = {(1, "GL1")}
		retry = allocation.compute(policy, START, END, lock=True)
		self.prior.assert_called_with("Cycle", START, END, True)
		self.assertEqual((retry.moved, retry.segments[0].retained), (0, 50000))
		self.gl.lines.append(entry("GL2", 2000))
		late = allocation.compute(policy, START, END)
		self.assertEqual(late.moved, 1000)
		self.assertEqual({r.gl_entry for r in late.lines if r.gl_entry}, {"GL2"})
		self.prior.return_value = set()
		self.gl.lines = [entry()]
		self.assertEqual(allocation.compute(policy, START, END).moved, 50000)

	def test_start_distinguishes_retained_balance_from_blocked_preview(self):
		policy = cycle(50)
		self.gl.lines = [entry(open=50000, runs="R1")]
		self.prior.return_value = {(1, "GL1")}
		db = Mock(**{"sql.return_value": []})
		db.get_value.side_effect = [None, "R1", None, "R1"]
		draft = Mock()
		draft.insert.return_value = D(name="R2")
		with (
			patch.object(frappe, "db", db),
			patch.object(frappe, "has_permission", create=True),
			patch.object(frappe, "get_doc", side_effect=[draft, policy, draft, policy], create=True),
		):
			self.assertEqual(start(policy.name, START, END), "R1")
			draft.insert.assert_not_called()
			self.gl.changed_runs = ["R1"]
			self.assertEqual(start(policy.name, START, END), "R2")
			draft.insert.assert_called_once_with()

	def test_partial_direct_keeps_full_direct_portion(self):
		line = entry(
			amount=9000,
			voucher_type="Purchase Invoice",
			voucher_no="PI",
			rows=[(D(name="row", debit=9000), 100)],
		)
		self.gl.lines = [line]
		link = D(
			name="L",
			source="PI",
			source_type="Purchase Invoice",
			source_row="row",
			target="S",
			target_type="Sales Invoice",
			share=60,
		)
		self.links.return_value = [link]
		result = allocation.compute(cycle(), START, END)
		self.assertEqual((result.segments[0].direct, result.moved), (5400, 3600))
		self.assertEqual([s.amount for s in result.shares], [2160, 1440])
		accounts = {"Cost": D(component=profitability.FREIGHT, report_type=coverage.PL)}
		with patch.object(coverage, "get_accounts", return_value=accounts):
			engine = profitability.Attribution("Demo", "EGP")
		engine.links = {"row": [link]}
		engine.rows[profitability.INVOICE, "S"] = [D(name="SI1", total_weight=10, item_code="A")]
		parts = engine.find(line, 540000)
		self.assertEqual([(row.item_code, amount) for row, amount, _method in parts], [("A", 540000)])
		link.share = 100
		full = allocation.compute(cycle(), START, END)
		self.assertEqual((full.moved, full.segments[0].direct), (0, 9000))

	def test_direct_share_of_merged_source_and_credit(self):
		for sign in (1, -1):
			source = entry(
				amount=1000 * sign,
				rows=[
					(D(name="a", debit=400 * sign), 100),
					(D(name="b", debit=600 * sign), 100),
				],
			)
			self.gl.lines = [source]
			self.links.return_value = [D(name="link", source="JE", source_row="b", share=50)]
			r = allocation.compute(cycle(), START, END)
			self.assertEqual((r.segments[0].direct, r.moved), (300 * sign, 700 * sign))
			self.assertEqual(sum(row.amount for row in r.lines), 0)

	def test_authoritative_detail_over_group(self):
		row = entry(
			amount=100,
			voucher_detail_no="a",
			rows=[(D(name="a", debit=100), 100), (D(name="b", debit=100), 100)],
		)
		self.gl.lines = [row]
		self.links.return_value = [D(name="link", source="JE", source_row="b", share=100)]
		self.assertEqual(allocation.compute(cycle(), START, END).moved, 100)

	def test_incompatible_historical_run_excluded_as_a_unit(self):
		moves = [
			D(allocation_run="R1", gl_entry="G", amount=-100),
			D(allocation_run="R1", amount=100),
			D(allocation_run="R2", gl_entry="H", amount=-50),
			D(allocation_run="R2", amount=50),
		]
		left, conflicts = profitability.reconcile_moves([entry("G", 100)], moves, {"G": 60}, int)
		self.assertEqual((left, conflicts), (moves[2:], ["R1"]))

	def test_fixed_only_driver_never_reuses_fixed_targets(self):
		policy = cycle(method=allocation.DRIVER)
		for target in policy.targets:
			target.fixed_amount, target.value = 10000, 0
		self.gl.lines = [entry()]
		with patch.object(drivers, "read", side_effect=AssertionError("Unexpected driver lookup")):
			r = allocation.compute(policy, START, END)
		self.assertEqual((r.moved, r.segments[0].remaining), (20000, 80000))

	def test_automatic_target_scope(self):
		self.gl.lines = [entry()]
		policy = cycle(method=allocation.DRIVER)
		policy.targets = []
		for target in ("A", "Pool", "Foreign"):
			reading = D(weights={target: Fraction(1)}, unit="hours", left_out=0)
			with patch.object(drivers, "read", return_value=reading):
				r = allocation.compute(policy, START, END)
			self.assertEqual(r.moved, 100000 if target == "A" else 0)
			self.assertEqual(bool(r.problems), target != "A")

	def test_zero_and_three_decimal_currencies(self):
		for digits, value, expected in [(0, 101, [61, 40]), (3, 1.001, [0.601, 0.4])]:
			self.precision.return_value = digits
			self.gl.lines = [entry(amount=value)]
			result = allocation.compute(cycle(), START, END)
			self.assertEqual([r.amount for r in result.shares], expected)

	def test_foreign_zero_amount(self):
		row = D(transaction_currency="USD", transaction_exchange_rate=50, transaction_amount=0, amount=5000)
		self.assertTrue(coverage.currency_differs(row, "EGP"))
		row.transaction_amount = 100
		self.assertFalse(coverage.currency_differs(row, "EGP"))

	def test_direction_preserved_for_known_rows(self):
		lines = [entry("D", 100), entry("C", -100)]
		rows = [D(name=k, debit=v, cost_center="Pool") for k, v in [("a", 100), ("b", -100)]]
		coverage.prove_account({"Pool": lines}, rows, {})
		self.assertEqual([r.source_row for r in lines], ["a", "b"])
		rows[0].debit, rows[1].debit = 90, -90
		coverage.prove_account({"Pool": lines}, rows, {})
		self.assertEqual([r.proof for r in lines], [coverage.AMOUNT, coverage.AMOUNT])

	def test_v05_legacy_and_known_operation(self):
		for identified in (False, True):
			op = D(
				name="OP",
				hours=120,
				cost=1200,
				loaded=0,
				rate=10,
				allowed_hours=100,
				standard_rate=10,
				cost_center="Pool",
				rework=0,
			)
			order = D(
				entries=["S1", "S2"],
				operations=[op],
				used={},
				required={},
				replaced={},
				left=0,
				status="Completed",
				share=1,
				into_stock=1120,
				good=100,
				stock_net=1120,
				ledger_net=1120,
				scrap=0,
			)
			rows = [
				D(parent="S1", amount=400, operating=identified, operation_id="OP" if identified else None),
				D(parent="S2", amount=720, operating=1, operation_id="OP"),
			]
			with patch.object(production, "in_batches", return_value=rows):
				production.add_loading({"order": order})
			production.finish(order)
			self.assertEqual((order.stock_difference, order.ledger_difference), (0, 0))
			if identified:
				self.assertEqual((order.incurred, order.not_loaded, order.variance), (1200, 80, 200))
			else:
				self.assertEqual((order.unidentified, order.not_loaded), (400, 480))
				self.assertNotIn(frappe._("Finished, operating cost not fully loaded"), order.review)
				self.assertEqual((order.incurred, order.in_process, order.variance), (None, None, None))
				data = D(orders=[order], currency="EGP")
				cols, lines, sums = production_cost.orders_view(data)
				self.assertIsNone(production_cost.add_total(cols, lines, sums, data)[-1]["incurred"])
				self.assertTrue(production_cost.cards(data))

	def test_loaded_cost_is_not_allocated_to_products_again(self):
		"""Kit V05: a department's labour of 100,000, 80,000 of it loaded on goods by its operations.

		The patch only noted it; the accounting rule is that the 80,000 is already in the goods' value, sold
		or in stock, so it goes to no product again, and the 20,000 the operations did not load is held for
		review. A component the operations did not load (rent) is allocated as usual."""
		self.components = {"Wages": "Labour", "Rent": "Rent", "Misc": None}
		self.gl.lines = [
			entry("W", 100000, account="Wages"),
			entry("R", 30000, account="Rent"),
			entry("M", 15000, account="Misc"),
		]
		self.loading.return_value = ({("Pool", "Labour"): 80000}, {"Pool": 10000}, 0.0)
		result = allocation.compute(cycle(kind="Item"), START, END)
		step = result.segments[0]
		self.assertEqual((step.loaded, step.held, result.moved), (80000, 30000, 35000))
		self.assertEqual({r.gl_entry: -r.amount for r in result.lines if r.gl_entry}, {"R": 30000, "M": 5000})
		self.assertEqual(len(result.review), 2)
		# to a department nothing is left out: the loading concerns goods only
		self.assertEqual(allocation.compute(cycle(), START, END).moved, 145000)
		# loading of another component takes nothing of the labour or the rent. The 15,000 of the account
		# without a component may be that electricity, so since the follow-up review it is held, not moved.
		self.loading.return_value = ({("Pool", "Electricity"): 80000}, {}, 0.0)
		other = allocation.compute(cycle(kind="Item"), START, END)
		self.assertEqual((other.moved, other.segments[0].held), (130000, 15000))
		# A cost on goods that ERPNext does not mark and nobody proved: 0.6.0 let all 145,000 through with a
		# note. Not knowing what goods carry is not knowing that they carry nothing (0.6.0 follow-up review), so
		# the costs declared as loaded through operation rates (wages, rent) wait; the account without a
		# component goes on.
		self.loading.return_value = ({}, {}, 0.0)
		with patch.object(loading, "unread", return_value=[unproven(80000)]):
			blind = allocation.compute(cycle(kind="Item"), START, END)
		self.assertEqual((blind.moved, blind.segments[0].held), (15000, 130000))
		self.assertTrue(blind.review)

	def test_reposted_entry_does_not_leave_one_side_in_profit(self):
		self.gl.lines = []
		self.gl.changed_runs = ["Stale"]
		moves = [
			D(allocation_run="Stale", gl_entry="Cancelled", amount=-400, account="Cost"),
			D(allocation_run="Stale", amount=400, account="Cost", holder_type="Item", holder="A"),
		]
		with (
			patch.object(management_lines, "applied", return_value=(moves, [])),
			patch.object(coverage, "get_accounts", return_value={"Cost": D(report_type=coverage.PL)}),
			patch.object(profitability.Attribution, "load", return_value=None),
			patch.object(frappe, "get_all", return_value=[]),
		):
			out = profitability.posted(D(company="Demo", from_date=START, to_date=END))
			self.assertEqual(out.parts, [])
			self.assertEqual(out.changed_runs, ["Stale"])
			self.assertEqual(profitability.reviewed_moves(self.gl, ("Demo", START, END))[0], [])

	def test_signed_rounding_conserves_both_axes(self):
		rng = Random(103)
		for _ in range(500):
			groups = {i: rng.randint(-350, 500) for i in range(rng.randint(1, 12))}
			if not sum(groups.values()):
				groups[0] += 1
			weights = {i: rng.randint(1, 20) for i in range(rng.randint(1, 8))}
			shares = allocation.apportion(sum(groups.values()), weights)
			cells = allocation.spread(groups, shares)
			for g, amount in groups.items():
				self.assertEqual(sum(cells[g, t] for t in shares), amount)
				for t in shares:
					self.assertGreaterEqual(cells[g, t] * amount, 0)
			for t, amount in shares.items():
				self.assertEqual(sum(cells[g, t] for g in groups), amount)

	def test_small_shares_and_offsetting_sources_say_why_nothing_moved(self):
		"""A07: a share below one coin, and sources that add up to zero, are not 'no amount'."""
		self.gl.lines = [entry(amount=0.01)]
		tiny = allocation.compute(cycle(50), START, END)
		self.assertEqual((tiny.moved, tiny.nothing_to_allocate), (0, True))
		self.assertIn("smallest unit", tiny.problems[0])
		self.gl.lines = [entry("GL1", 100), entry("GL2", -100)]
		even = allocation.compute(cycle(), START, END)
		self.assertIn("add up to zero", even.problems[0])
		self.gl.lines = [entry(open=50000, runs="R1")]
		self.prior.return_value = {(1, "GL1")}
		kept = allocation.compute(cycle(50), START, END)
		self.assertIn("already took its share", kept.problems[0])

	def test_key_figure_zero_and_missing_readings(self):
		"""A target with a zero reading gets nothing; a missing reading stops the step unless the cycle says
		to count it as zero."""
		self.gl.lines = [entry()]
		policy = cycle(method=allocation.DRIVER)
		with patch.object(
			drivers, "read_readings", return_value=({"A": Fraction(3), "B": Fraction(0)}, None)
		):
			patch_doc = patch.object(
				frappe,
				"get_cached_doc",
				return_value=D(name="Hours", source="Approved Readings", unit="Hour"),
			)
			with patch_doc:
				zero = allocation.compute(policy, START, END)
				self.assertEqual([(s.target, s.amount) for s in zero.shares], [("A", 100000), ("B", 0)])
		with (
			patch.object(drivers, "read_readings", return_value=({"A": Fraction(3)}, None)),
			patch.object(
				frappe,
				"get_cached_doc",
				return_value=D(name="Hours", source="Approved Readings", unit="Hour"),
			),
		):
			stopped = allocation.compute(policy, START, END)
			self.assertEqual((stopped.moved, bool(stopped.problems)), (0, True))
			policy.segments[0].missing_reading = "Count as Zero"
			counted = allocation.compute(policy, START, END)
			self.assertEqual((counted.moved, counted.problems), (100000, []))

	def temporary_rules(self, **fields):
		"""Financial Budget's own rule code, on a mapping whose salaries line of Pool is shared until 15 March."""
		try:
			from financial_budget.financial_budget.advanced_statements import mapping
		except ImportError:
			self.skipTest("Financial Budget is not installed")
		doc = D(
			name="Mapping",
			enable_temporary_allocation=1,
			allocate_actual=1,
			allocate_budget=0,
			allocation_from_date="2026-01-31",
			allocation_to_date="2026-03-15",
			allocation_rules=[
				D(
					idx=1,
					source_cost_center="Pool",
					target_cost_center="A",
					allocation_percentage=100,
					allocation_scope="Specific Report Lines",
					report_line="SALARIES",
				)
			],
		)
		doc.update(fields)
		lines = {"Salary": "SALARIES", "Marketing": "MARKETING"}

		class Mapping:
			def __init__(self, company, doc=None):
				self.accounts = {name: D(root_type="Expense") for name in lines}

			def resolve(self, account, cost_center=None):
				return D(code=lines[account], status="Mapped")

		stack = [
			patch.object(mapping, "get_mapping_doc", return_value=doc),
			patch.object(mapping, "Mapping", Mapping),
			patch.object(
				frappe, "get_installed_apps", return_value=["frappe", "erpnext", "financial_budget"]
			),
		]
		for change in stack:
			change.start()
			self.addCleanup(change.stop)
		return doc

	def before_the_contract(self):
		"""Financial Budget before 0.11.0: its rules are read from inside it."""
		change = patch.dict("sys.modules", {CONTRACT: None})
		change.start()
		self.addCleanup(change.stop)

	def test_temporary_allocation_of_an_older_financial_budget(self):
		self.before_the_contract()
		self.test_temporary_allocation_is_decided_line_by_line()

	def test_temporary_allocation_states_of_an_older_financial_budget(self):
		self.before_the_contract()
		self.test_temporary_allocation_states()

	def test_temporary_allocation_is_decided_line_by_line(self):
		"""A08: the temporary allocation shares Pool's salaries until 15 March. Salaries inside its dates are
		left to it; marketing of the same center, and salaries after the 15th, are allocated."""
		self.temporary_rules()
		found = TEMPORARY_ALLOCATION("Demo", date(2026, 1, 1), date(2026, 3, 31))
		days = {
			"2026-01-30": None,  # the day before it starts
			"2026-01-31": "A",  # last day of a month, its first day
			"2026-02-01": "A",  # first day of the next month
			"2026-03-15": "A",  # its last day
			"2026-03-16": None,
		}
		for day, target in days.items():
			line = D(account="Salary", cost_center="Pool", report_type=coverage.PL, posting_date=day)
			covered = found.covers(line)
			self.assertEqual(covered and covered[0][0], target, day)
		line = D(account="Marketing", cost_center="Pool", report_type=coverage.PL, posting_date="2026-03-10")
		self.assertIsNone(found.covers(line))
		self.assertIsNone(found.covers(D(line, account="Salary", cost_center="B")))
		self.temporary.return_value = found
		self.gl.lines = [
			entry("S1", 40000, account="Salary", posting_date=date(2026, 3, 15)),
			entry("S2", 10000, account="Salary", posting_date=date(2026, 3, 16)),
			entry("M1", 30000, account="Marketing", posting_date=date(2026, 3, 10)),
		]
		for line in self.gl.lines:
			line.report_type = coverage.PL
		result = allocation.compute(cycle(), START, END)
		self.assertEqual((result.segments[0].temporary, result.moved), (40000, 40000))
		self.assertEqual({r.gl_entry for r in result.lines if r.gl_entry}, {"S2", "M1"})
		self.assertEqual(result.temporary_allocation, found.reference)

	def test_temporary_allocation_states(self):
		"""Plan only, not installed, unreadable, and a rule changed after the preview."""
		doc = self.temporary_rules(allocate_actual=0, allocate_budget=1)
		salary = D(account="Salary", cost_center="Pool", report_type=coverage.PL, posting_date="2026-03-01")
		self.assertIsNone(TEMPORARY_ALLOCATION("Demo", START, END).covers(salary))
		doc.allocate_actual = 1
		with patch.object(frappe, "get_installed_apps", return_value=["frappe", "erpnext"]):
			self.assertIsNone(TEMPORARY_ALLOCATION("Demo", START, END).covers(salary))
		before = TEMPORARY_ALLOCATION("Demo", START, END)
		doc.allocation_rules[0].allocation_percentage = 50
		doc.allocation_rules.append(D(doc.allocation_rules[0], idx=2, target_cost_center="B"))
		self.assertNotEqual(TEMPORARY_ALLOCATION("Demo", START, END).reference, before.reference)
		from financial_budget.financial_budget.advanced_statements import mapping

		with (
			patch.object(mapping, "get_mapping_doc", side_effect=RuntimeError("broken")),
			patch.object(frappe, "log_error"),
		):
			unreadable = TEMPORARY_ALLOCATION("Demo", START, END)
		self.assertTrue(unreadable.problem)
		self.assertTrue(unreadable.covers(D(salary, account="Marketing")))
		self.temporary.return_value = unreadable
		self.gl.lines = [entry(report_type=coverage.PL)]
		held = allocation.compute(cycle(), START, END)
		self.assertEqual((held.moved, held.segments[0].temporary), (0, 100000))
		self.assertIn(unreadable.problem, held.review)


class TestLoadedCostAcrossSteps(TestCase):
	"""The 0.6.0 follow-up review (Controlling_060_Followup), with its inputs: wages of 100,000 in Pool, of
	which its operations loaded 80,000 of labour on goods. The cycle is checked by its own validation first."""

	def setUp(self):
		self.fx = TestEPMDecisions()
		self.addCleanup(self.fx.doCleanups)
		self.fx.setUp()
		self.fx.components = {"Wages": "Labour", "Rent": "Rent"}
		self.fx.gl.lines = [entry("W", 100000, account="Wages", report_type=coverage.PL)]
		self.fx.loading.return_value = ({("Pool", "Labour"): 80000}, {}, 0.0)

	def preview(self, policy):
		from controlling.controlling.doctype.allocation_cycle.allocation_cycle import AllocationCycle

		# the cycle's own validation, without building a document: the fixture replaces the meta
		doc = object.__new__(AllocationCycle)
		doc.__dict__.update(
			company=policy.company,
			replaces=None,
			valid_to=None,
			segments=policy.segments,
			targets=policy.targets,
		)

		def lookup(kind, name, fields, **kwargs):
			if fields == "company":
				return policy.company
			if kind == "Item" and isinstance(fields, list):
				return D(name=name, disabled=0, is_group=0)
			row = next(r for r in catalog(kind) if r.name == name)
			return row.lft if fields == "lft" else row

		# only the catalog is replaced; a cold translation cache still reads the installed apps
		with patch.object(frappe, "db", D(get_value=lookup, get_global=frappe.db.get_global)):
			doc.validate()
		return allocation.compute(policy, START, END)

	def policy(self, kind="Item"):
		policy = cycle(kind=kind)
		for target in policy.targets:
			target.target_type = kind
			if kind == "Item":
				target.target = "SKU-" + target.target
		return policy

	def item_step(self, policy, source="Pool", take_from=allocation.LEDGER):
		policy.segments.append(
			D(policy.segments[0], sequence=2, source=source, target_type="Item", take_from=take_from)
		)
		policy.targets.append(D(sequence=2, target_type="Item", target="SKU-C", value=100, fixed_amount=0))

	def months(self):
		"""What waits of the 20,000 no operation loaded: all of it, or nothing in a month whose cost on goods is all
		proven (0.12.0)."""
		for proven, held in ((False, 20000), (True, 0)):
			with (
				self.subTest(proven=proven),
				patch.object(allocation.Calculation, "proven", return_value=proven),
			):
				yield held

	def test_control_single_step_with_other_cost(self):
		self.fx.gl.lines.append(entry("R", 30000, account="Rent"))
		for held in self.months():
			result = self.preview(self.policy())
			step = result.segments[0]
			self.assertEqual((step.loaded, step.held, result.moved), (80000, held, 50000 - held))
			self.assertEqual({r.gl_entry for r in result.lines if r.gl_entry}, {"R"} if held else {"R", "W"})

	def test_same_cost_revisited_by_second_step(self):
		policy = self.policy()
		self.item_step(policy)
		for held in self.months():
			result = self.preview(policy)
			self.assertEqual((result.segments[0].loaded, result.segments[0].held), (80000, held))
			self.assertEqual(result.segments[1].allocated, 0)

	def test_department_then_item_keeps_the_origin(self):
		policy = self.policy("Cost Center")
		policy.targets = [D(sequence=1, target_type="Cost Center", target="A", value=100, fixed_amount=0)]
		self.item_step(policy, "A", allocation.EARLIER)
		for held in self.months():
			result = self.preview(policy)
			# the move to A is a management transfer, allowed; the item step finds what goods already carry
			self.assertEqual(result.segments[0].allocated, 100000)
			self.assertEqual((result.segments[1].loaded, result.segments[1].held), (80000, held))
			self.assertEqual(result.segments[1].allocated, 20000 - held)
			self.assertEqual(result.moved, 100000)  # shown once, not 200,000

	def test_unclassified_account_is_held_and_named(self):
		self.fx.components["Wages"] = None
		result = self.preview(self.policy())
		self.assertEqual((result.segments[0].held, result.moved), (80000, 20000))
		self.assertTrue(any("Wages" in note and "Pool" in note for note in result.review), result.review)

	def test_installed_financial_budget_that_cannot_load(self):
		with (
			patch.object(frappe, "get_installed_apps", return_value=["financial_budget"]),
			patch.dict("sys.modules", {"financial_budget.financial_budget.advanced_statements": None}),
			patch.object(frappe, "log_error", create=True),  # the offline kit's frappe has none
		):
			sys.modules.pop(CONTRACT, None)  # imported before: it is asked for again
			found = TEMPORARY_ALLOCATION("Demo", START, END)
		self.assertTrue(found.problem)
		self.fx.temporary.return_value = found
		result = self.preview(self.policy("Cost Center"))
		self.assertEqual(result.moved, 0)
		self.assertIn(found.problem, result.review)

	def test_no_marks_do_not_clear_the_suspect_cost(self):
		self.fx.loading.return_value = ({}, {}, 0.0)
		with patch.object(loading, "unread", return_value=[unproven(100000)]):
			result = self.preview(self.policy())
		self.assertEqual((result.moved, result.segments[0].held), (0, 100000))
