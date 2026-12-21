"""Deterministic tests of the accounting decisions. Database inputs are replaced at their boundaries."""

from datetime import date
from fractions import Fraction
from random import Random
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from controlling import allocation, capabilities, coverage, drivers, management_lines, production, profitability
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.controlling.report.production_cost import production_cost

D = frappe._dict
START, END = date(2026, 3, 1), date(2026, 3, 31)


def entry(name="GL1", amount=100000, **fields):
	row = D(
		name=name, amount=amount, open=amount, posting_date=START, voucher_type="Journal Entry",
		voucher_no="JE", rows=[], reasons=[], account="Cost", cost_center="Pool", proof=coverage.ROW,
	)
	row.update(fields)
	return row


def cycle(pct=100, kind="Cost Center", method=allocation.WEIGHT):
	step = D(
		source="Pool", source_type=allocation.COST_CENTER, sequence=1, take_from=allocation.LEDGER,
		target_type=kind, method=method, source_percent=pct, key_figure="Hours",
	)
	targets = [D(target=k, sequence=1, value=v, fixed_amount=0) for k, v in (("A", 60), ("B", 40))]
	return D(company="Demo", name="Cycle", segments=[step], targets=targets)


def catalog(doctype, **kwargs):
	names = ["Pool", "A", "B"] if doctype == "Cost Center" else ["Cost"]
	return [D(name=k, is_group=0, lft=2*i, rgt=2*i+1, company="Demo") for i, k in enumerate(names)]


class TestEPMDecisions(TestCase):
	def setUp(self):
		def stub(obj, name, **options):
			change = patch.object(obj, name, create=True, **options)
			self.addCleanup(change.stop)
			return change.start()

		self.gl = D(currency="EGP", lines=[], changed_runs=[], restricted=False)
		stub(coverage, "read", return_value=self.gl)
		stub(capabilities, "temporary_allocation_sources", return_value=set())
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
		db = Mock()
		db.get_value.side_effect = [None, "R1", None, "R1"]
		draft = Mock()
		draft.insert.return_value = D(name="R2")
		with patch.object(frappe, "db", db), patch.object(
			frappe, "has_permission", create=True
		), patch.object(frappe, "get_doc", side_effect=[draft, policy, draft, policy], create=True):
			self.assertEqual(start(policy.name, START, END), "R1")
			draft.insert.assert_not_called()
			self.gl.changed_runs = ["R1"]
			self.assertEqual(start(policy.name, START, END), "R2")
			draft.insert.assert_called_once_with()

	def test_partial_direct_keeps_full_direct_portion(self):
		line = entry(amount=9000, voucher_type="Purchase Invoice", voucher_no="PI",
			rows=[(D(name="row", debit=9000), 100)])
		self.gl.lines = [line]
		link = D(name="L", source="PI", source_type="Purchase Invoice", source_row="row",
			target="S", target_type="Sales Invoice", share=60)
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
			source = entry(amount=1000 * sign, rows=[
				(D(name="a", debit=400 * sign), 100), (D(name="b", debit=600 * sign), 100),
			])
			self.gl.lines = [source]
			self.links.return_value = [D(name="link", source="JE", source_row="b", share=50)]
			r = allocation.compute(cycle(), START, END)
			self.assertEqual((r.segments[0].direct, r.moved), (300 * sign, 700 * sign))
			self.assertEqual(sum(row.amount for row in r.lines), 0)

	def test_authoritative_detail_over_group(self):
		row = entry(amount=100, voucher_detail_no="a",
			rows=[(D(name="a", debit=100), 100), (D(name="b", debit=100), 100)])
		self.gl.lines = [row]
		self.links.return_value = [D(name="link", source="JE", source_row="b", share=100)]
		self.assertEqual(allocation.compute(cycle(), START, END).moved, 100)

	def test_incompatible_historical_run_excluded_as_a_unit(self):
		moves = [
			D(allocation_run="R1", gl_entry="G", amount=-100), D(allocation_run="R1", amount=100),
			D(allocation_run="R2", gl_entry="H", amount=-50), D(allocation_run="R2", amount=50),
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
			op = D(name="OP", hours=120, cost=1200, loaded=0, rate=10, allowed_hours=100,
				standard_rate=10, cost_center="Pool", rework=0)
			order = D(entries=["S1", "S2"], operations=[op], used={}, required={}, replaced={},
				left=0, status="Completed", share=1, into_stock=1120, good=100, stock_net=1120,
				ledger_net=1120, scrap=0)
			rows = [D(parent="S1", amount=400, operating=identified, operation_id="OP" if identified else None),
					D(parent="S2", amount=720, operating=1, operation_id="OP")]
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

	def test_loading_notice_changes_preview_without_guessing_cost_components(self):
		self.gl.lines = [entry()]
		policy = cycle(kind="Item")
		first = allocation.compute(policy, START, END)
		for center in ("Pool", "Goods"):
			self.gl.lines = [entry(), entry("S", -80000, voucher_type="Stock Entry",
				voucher_no="S", account="Load", cost_center=center)]
			policy.segments[0].account = "Cost"
			loading = D(voucher_no="S", account="Load", center="Pool", amount=80000)
			with patch.object(production, "in_batches", return_value=[loading]), patch.object(
				production, "workstation_centers", return_value={"Station": "Pool"}
			):
				second = allocation.compute(policy, START, END)
			self.assertEqual(second.loading_review, {"Pool": 80000})
		self.assertEqual(second.loading_review, {"Pool": 80000})
		self.assertEqual(first.moved, second.moved)
		self.assertNotEqual(first.fingerprint, second.fingerprint)

	def test_reposted_entry_does_not_leave_one_side_in_profit(self):
		self.gl.lines = []
		self.gl.changed_runs = ["Stale"]
		moves = [D(allocation_run="Stale", gl_entry="Cancelled", amount=-400, account="Cost"),
			D(allocation_run="Stale", amount=400, account="Cost", holder_type="Item", holder="A")]
		with patch.object(management_lines, "applied", return_value=(moves, [])), patch.object(
			coverage, "get_accounts", return_value={"Cost": D(report_type=coverage.PL)}
		), patch.object(profitability.Attribution, "load", return_value=None), patch.object(
			frappe, "get_all", return_value=[]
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
