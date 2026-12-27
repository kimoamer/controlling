"""Additional accounting checks for controlling 0.6.2 (8e2abbf).

The tests use the repo's own 0.6.2 fixtures and AllocationCycle.validate, without
a live site. A and B are independent branches, not consecutive operations on a
common balance. There is no evidence in these fixtures favoring either branch.
"""

from unittest import TestCase
from unittest.mock import patch

import frappe

from controlling.tests import test_epm_guards as g
from controlling.tests.test_epm_review import unproven


class TestEPMLoadingPaths(TestCase):
	def preview(self, lines, components, *, load=400, order="", pct_b=100, prior=False, proven=True):
		case = g.TestLoadedCostAcrossSteps()
		try:
			case.setUp()
			if not proven:
				unproven(case)
			case.fx.gl.lines = lines
			case.fx.components = components
			case.fx.loading.return_value = ({("Pool", "Labour"): load}, {}, 0.0)
			if prior:
				case.fx.prior.return_value = {(1, "EXCLUDED")}
			if order:
				p = case.policy("Cost Center")
				for target in p.targets:
					target.value = 50
				for i, center in enumerate(order, 2):
					p.segments.append(
						g.D(
							p.segments[0],
							sequence=i,
							source=center,
							take_from=g.allocation.EARLIER,
							target_type="Item",
							source_percent=pct_b if center == "B" else 100,
						)
					)
					p.targets.append(
						g.D(
							sequence=i,
							target_type="Item",
							target="SKU-" + center,
							value=100,
							fixed_amount=0,
						)
					)
			else:
				p = case.policy()
				p.segments[0].leave_out_projects = 1
				p.segments[0].include_ledger_allocated = 0
				p.targets = [g.D(sequence=1, target_type="Item", target="SKU", value=100, fixed_amount=0)]
			old = g.catalog

			def catalog(kind, **kwargs):
				if kind != "Account":
					return old(kind, **kwargs)
				return [
					g.D(name=k, is_group=0, lft=2 * i + 1, rgt=2 * i + 2, company="Demo")
					for i, k in enumerate(sorted(components))
				]

			with patch.object(frappe, "get_all", side_effect=catalog), patch.object(g, "catalog", catalog):
				return case.preview(p)
		finally:
			case.doCleanups()

	def branch(self, order, pct_b=100, load=400):
		result = self.preview(
			[g.entry("U", 1000, account="Misc", report_type=g.coverage.PL)],
			{"Misc": None},
			order=order,
			pct_b=pct_b,
			load=load,
		)
		self.assertFalse(result.problems, result.problems)
		self.assertEqual(result.segments[0].allocated, 1000)
		self.assertEqual(sum(s.unclassified_held for s in result.segments[1:]), load)
		# The originating center transfer is counted only once. Inspect item lines directly.
		return tuple(
			round(sum(r.amount for r in result.lines if r.holder_type == "Item" and r.holder == target), 2)
			for target in ("SKU-A", "SKU-B")
		)

	def test_control_no_loading(self):
		self.assertEqual([self.branch(o, load=0) for o in ("AB", "BA")], [(500, 500)] * 2)

	def test_equal_split_keeps_item_costs_invariant(self):
		actual = [self.branch(o) for o in ("AB", "BA")]
		self.assertEqual(actual, [(300, 300)] * 2, "Pairs are (SKU-A, SKU-B) in AB and BA order")

	def test_percentages_follow_each_branch_hold(self):
		actual = [self.branch(o, pct_b=50) for o in ("AB", "BA")]
		self.assertEqual(actual, [(300, 150)] * 2, "Apply source percent after the branch hold")

	def eligible(self, extra=None, prior=False):
		lines = [g.entry("U", 800, account="Misc", report_type=g.coverage.PL)]
		if extra is not None:
			lines.append(
				g.entry(
					"EXCLUDED", 2000 if prior else 1000, account="Other", report_type=g.coverage.PL, **extra
				)
			)
		result = self.preview(lines, {"Misc": None, "Other": None}, prior=prior)
		self.assertFalse(result.problems, result.problems)
		s = result.segments[0]
		self.assertEqual((s.unclassified_held, s.pool, s.allocated), (400, 400, 400))
		return s

	def test_control_only_eligible_cost(self):
		self.eligible()

	def test_ineligible_project_cannot_absorb_hold(self):
		self.assertEqual(self.eligible({"project": "P"}).direct, 1000)

	def test_ineligible_ledger_split_cannot_absorb_hold(self):
		self.assertEqual(self.eligible({"proof": g.coverage.SPLIT}).ledger_allocated, 1000)

	def test_prior_step_retained_balance_cannot_absorb_hold(self):
		self.assertEqual(self.eligible({"runs": "R1", "open": 1000}, prior=True).retained, 1000)

	def test_no_penny_from_independent_rounding(self):
		lines = [g.entry(n, 500, account=n, report_type=g.coverage.PL) for n in ("W1", "W2")]
		# the rest waits, or is free where the month's cost on goods is all proven
		for proven, rest in ((False, (599.99, 0, 0)), (True, (0, 599.99, 599.99))):
			with self.subTest(proven=proven):
				s = self.preview(
					lines, {"W1": "Labour", "W2": "Labour"}, load=400.01, proven=proven
				).segments[0]
				self.assertEqual((s.loaded, s.pending_review, s.pool, s.allocated), (400.01, *rest))
