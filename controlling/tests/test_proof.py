"""How a posted amount is proven by document rows. Hand figures, no site data."""

from datetime import date
from unittest import TestCase

import frappe

from controlling import coverage as cov

DAY = date(2026, 3, 10)
RULE = {"Shared": [(date(2026, 1, 1), {"A": 60.0, "B": 40.0})]}


def prove(posted, rows, allocations=None):
	"""{cost center: proof} for posted {center: amount} and rows [(center, amount or None)]."""
	by_center = {cc: [frappe._dict(amount=amount, posting_date=DAY)] for cc, amount in posted.items()}
	rows = [
		frappe._dict(name=f"row{i}", cost_center=cc, debit=amount, item="X")
		for i, (cc, amount) in enumerate(rows)
	]
	cov.prove_account(by_center, rows, allocations or {})
	return {cc: lines[0].proof for cc, lines in by_center.items()}


class TestProof(TestCase):
	def test_direct_rows(self):
		self.assertEqual(
			prove({"A": 70, "B": 30}, [("A", 70), ("B", 10), ("B", 20)]), {"A": cov.ROW, "B": cov.ROWS}
		)

	def test_amount_differs_or_no_row(self):
		self.assertEqual(prove({"A": 70, "B": 30}, [("A", 65)]), {"A": cov.AMOUNT, "B": cov.NONE})

	def test_standard_allocation_is_proven_with_a_direct_part(self):
		# A holds 10 of its own and 60% of the 100 on Shared
		self.assertEqual(
			prove({"A": 70, "B": 40}, [("Shared", 100), ("A", 10)], RULE),
			{"A": cov.SPLIT, "B": cov.SPLIT},
		)

	def test_rule_in_force_does_not_prove_a_split(self):
		# posted before the rule was entered: still on the source, and nothing is allocated again
		self.assertEqual(prove({"Shared": 100}, [("Shared", 100)], RULE), {"Shared": cov.ROW})
		self.assertEqual(prove({"A": 55}, [("Shared", 100)], RULE), {"A": cov.UNCERTAIN})

	def test_rule_starting_later_is_ignored(self):
		later = {"Shared": [(date(2026, 4, 1), {"A": 60.0, "B": 40.0})]}
		self.assertEqual(prove({"A": 60}, [("Shared", 100)], later), {"A": cov.NONE})

	def test_valued_rows_are_proven_by_proportion(self):
		rows = [("Shared", None)]
		self.assertEqual(prove({"A": 60, "B": 40}, rows, RULE), {"A": cov.SPLIT, "B": cov.SPLIT})
		self.assertEqual(prove({"A": 50, "B": 50}, rows, RULE), {"A": cov.UNCERTAIN, "B": cov.UNCERTAIN})

	def test_row_without_cost_center_matches_any(self):
		self.assertEqual(prove({"A": 70}, [(None, None)]), {"A": cov.ROW})

	def test_document_currency(self):
		line = dict(transaction_currency="USD", transaction_exchange_rate=50, amount=1666.5)
		self.assertTrue(cov.currency_differs(frappe._dict(line, transaction_amount=100), "EGP"))
		self.assertFalse(cov.currency_differs(frappe._dict(line, transaction_amount=33.33), "EGP"))
		self.assertFalse(
			cov.currency_differs(
				frappe._dict(line, transaction_amount=100, transaction_currency="EGP"), "EGP"
			)
		)

	def test_measures(self):
		# C01: 100 debit and 100 credit without a required center net to zero but show 200
		lines = [
			frappe._dict(amount=a, required=True, proof=None, reasons=["CC_MISSING"]) for a in (100, -100)
		]
		data = frappe._dict(lines=lines, mapped=False)
		found = {m.code: m for m in cov.measures(data)}
		self.assertEqual((found["cost_center"].value, found["cost_center"].value_percent), (200, 0))
		self.assertIsNone(found["statement"].value_percent)
		lines[1].reasons = []
		found = {m.code: m for m in cov.measures(data)}
		self.assertEqual((found["cost_center"].value_percent, found["cost_center"].line_percent), (50, 50))
