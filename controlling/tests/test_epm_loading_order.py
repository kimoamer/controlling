"""Proposed EPM acceptance tests for kimoamer/controlling 0.6.1, commit 3939c3a.

Copy this file to controlling/tests/test_epm_loading_order.py in a test checkout.
Run with the project's test site using
    bench --site <test-site> run-tests --module controlling.tests.test_epm_loading_order

These unit tests use the project's existing 0.6.1 fixture for in-memory ledger inputs.
No records are written. The tested steps are independent, have disjoint account
filters, and target the same item at 100%. No general reordering of the cycle is
permitted or required. The example's only possible loading is 400 of Labour.
The unclassified expense is otherwise eligible for allocation.
"""

from unittest import TestCase
from unittest.mock import patch

import frappe

from controlling.tests import test_epm_guards as g
from controlling.tests.test_epm_review import unproven


class TestEPMLoadingOrder(TestCase):
	"""In a month that is not proven whole; see the class below for one that is."""

	proven = False

	def preview(self, wages, other, order):
		case = g.TestLoadedCostAcrossSteps()
		try:
			case.setUp()
			if not self.proven:
				unproven(case)
			case.fx.components = {"Wages": wages, "Other": other}
			case.fx.gl.lines = [
				g.entry("GL-W", 1000, account="Wages", report_type=g.coverage.PL),
				g.entry("GL-O", 800, account="Other", report_type=g.coverage.PL),
			]
			case.fx.loading.return_value = ({("Pool", "Labour"): 400}, {}, 0.0)
			original_catalog = g.catalog

			def catalog(kind, **kwargs):
				if kind != "Account":
					return original_catalog(kind, **kwargs)
				return [
					g.D(name=k, is_group=0, lft=2 * i + 1, rgt=2 * i + 2, company="Demo")
					for i, k in enumerate(("Wages", "Other"))
				]

			policy = case.policy()
			first = policy.segments[0]
			policy.segments = [g.D(first, sequence=i, account=account) for i, account in enumerate(order, 1)]
			policy.targets = [
				g.D(sequence=s.sequence, target_type="Item", target="SKU", value=100, fixed_amount=0)
				for s in policy.segments
			]
			with patch.object(frappe, "get_all", side_effect=catalog), patch.object(g, "catalog", catalog):
				result = case.preview(policy)
			amounts = tuple(
				sum(step[field] for step in result.segments) for field in ("loaded", "held", "allocated")
			)
			self.assertEqual(sum(amounts), 1800, "Every source amount must be explained exactly once")
			if amounts[2]:
				self.assertFalse(result.problems, result.problems)
			self.assertEqual(result.moved, amounts[2])
			return amounts
		finally:
			case.doCleanups()

	def check_orders(self, wages, other, expected):
		# One combined eligibility pass, then two independent filters in both orders.
		for order in ((None,), ("Wages", "Other"), ("Other", "Wages")):
			with self.subTest(order=order, classifications=(wages, other)):
				self.assertEqual(
					self.preview(wages, other, order),
					expected,
					"Values are (already loaded, held for review, allocated to item)",
				)

	def test_control_unrelated_rent_can_move(self):
		self.check_orders("Labour", "Rent", (400, 600, 800))

	def test_confirmed_labour_precedes_unclassified_suspicion(self):
		self.check_orders("Labour", None, (400, 600, 800))

	def test_unclassified_suspicion_is_reserved_only_once(self):
		self.check_orders(None, None, (0, 400, 1400))

	def test_one_component_variance_stays_pending_across_steps(self):
		self.check_orders("Labour", "Labour", (400, 1400, 0))


class TestProvenMonth(TestCase):
	"""Since 0.12.0: every cost on goods of the month is proven, so what is left of a loaded cost is allocated."""

	def test_the_rest_of_a_loaded_cost_is_free(self):
		case = TestEPMLoadingOrder()
		case.proven = True
		case.check_orders("Labour", "Rent", (400, 0, 1400))
		case.check_orders("Labour", None, (400, 0, 1400))
		case.check_orders("Labour", "Labour", (400, 0, 1400))
		# whose cost the 400 is, is still not known where no account has the component
		case.check_orders(None, None, (0, 400, 1400))
