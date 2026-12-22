"""Extend controlling 0.6.3 scenario L to separate historical holds from an undistributed percentage.

Use the repository's offline fixtures. November and December are disjoint, with the same
cycle, source, component rules and item. No repostings, reversals or revised costs. November
is assumed applied: GL open and step participation come from the first preview. There
are no site writes. The cumulative preview should move only the new December entitlement.
"""

from datetime import date
from unittest import TestCase
from unittest.mock import patch

from controlling import production
from controlling.tests import test_epm_guards as g

LOADING = production.loading_by_component  # itself, not the fixture's stand-in


class TestOverlapHistory(TestCase):
	def check_history(self, *, pct, november_hold, december_hold, december_account):
		case = g.TestLoadedCostAcrossSteps()
		try:
			case.setUp()
			fx = case.fx
			fx.components = {"Other": None, "Other B": None}
			policy = case.policy()
			policy.segments[0].source_percent = pct
			policy.targets = [g.D(sequence=1, target="SKU", target_type="Item", fixed_amount=0, value=100)]
			nov = g.entry(
				"GL-NOV", 100000, account="Other", report_type=g.coverage.PL, posting_date=date(2026, 11, 15)
			)
			dec = g.entry(
				"GL-DEC",
				100000,
				account=december_account,
				report_type=g.coverage.PL,
				posting_date=date(2026, 12, 15),
			)

			fx.loading.side_effect = LOADING

			def preview(rows, loading, prior=()):
				"""loading: {month: amount}, each on a stock entry of its month."""
				stock = [
					g.entry(
						f"GL-SE-{month}",
						-amount,
						account="Other",
						cost_center="A",
						report_type=g.coverage.PL,
						posting_date=date(2026, month, 20),
						voucher_type="Stock Entry",
						voucher_no=f"SE-{month}",
					)
					for month, amount in loading.items()
				]
				operations = [
					g.D(
						dict.fromkeys(production.COMPONENTS.values(), 0),
						voucher=f"SE-{month}",
						amount=amount,
						center="Pool",
						hour_rate=10,
					)
					for month, amount in loading.items()
				]
				fx.gl.lines = [*rows, *stock]
				fx.prior.return_value = set(prior)
				start = date(2026, rows[0].posting_date.month, 1)
				end = date(2026, 12, 31) if rows[-1] is dec else date(2026, 11, 30)
				with (
					patch.object(g, "START", start),
					patch.object(g, "END", end),
					patch.object(production, "workstation_centers", lambda company: {"W": "Pool"}),
					patch.object(
						production,
						"in_batches",
						lambda sql, names, **values: operations if "c.parent voucher" in sql else [],
					),
				):
					result = case.preview(policy)
				self.assertFalse(result.problems, result.problems)
				self.assertEqual(sum(line.amount for line in result.lines), 0)
				return result

			first = preview([nov], {11: november_hold})
			standalone = preview([dec], {12: december_hold})
			self.assertEqual(first.moved, (100000 - november_hold) * pct / 100)
			self.assertEqual(standalone.moved, (100000 - december_hold) * pct / 100)
			self.assertEqual(standalone.segments[0].unclassified_held, december_hold)
			nov.open = nov.amount - first.moved
			nov.runs = "RUN-NOV"
			nov.reasons = ["RUN_CONSUMED"]
			combined = preview([nov, dec], {11: november_hold, 12: december_hold}, [(1, nov.name)])
			self.assertEqual({x.gl_entry for x in combined.lines if x.gl_entry}, {dec.name})
			self.assertEqual(combined.segments[0].retained, nov.open)
			actual = (combined.segments[0].unclassified_held, combined.moved)
			expected = (december_hold, standalone.moved)
			self.assertEqual(
				actual, expected, "December (held, allocated) changed by including applied November"
			)
		finally:
			case.doCleanups()

	def test_control_same_account_full_distribution(self):
		self.check_history(pct=100, november_hold=90000, december_hold=10000, december_account="Other")

	def test_changing_only_the_unclassified_account_preserves_history(self):
		self.check_history(pct=100, november_hold=90000, december_hold=10000, december_account="Other B")

	def test_partial_run_remainder_is_not_a_previous_loading_hold(self):
		self.check_history(pct=50, november_hold=0, december_hold=40000, december_account="Other")
