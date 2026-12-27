"""The lines of a statement template in the Advanced Profitability Statement: the page shows what the template says and
the sums stay in effects on profit.

The template is of a school, not of a company that makes goods, and both sides are stand-ins of a few round amounts."""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from controlling import capabilities, coverage
from controlling.api import epm_v1
from controlling.controlling.report.advanced_profitability_statement.advanced_profitability_statement import (
	execute,
)
from controlling.statement import BEFORE, TEMPLATE

YEAR = {"from_date": "2027-01-01", "to_date": "2027-12-31"}
LINES = (  # code, label, type, and what is not zero or empty
	("SCHOOL", "The School", "Heading", {"highlight": 1}),
	("FEES", "Fees", "Mapped", {"indent": 1}),
	("GRANTS", "Grants", "Mapped", {"indent": 1, "detail_only": 1}),
	("INCOME", "All Income", "Total", {"formula": "FEES + GRANTS", "highlight": 1}),
	("FEES_MIX", "Fees of Income", "Ratio", {"ratio": ("FEES", "INCOME")}),
	("WAGES", "Wages", "Mapped", {"indent": 1, "reversed": 1}),
	("RENT", "Rent", "Mapped", {"indent": 1, "reversed": 1, "hide_if_zero": 1}),
	("EXCHANGE", "Exchange Loss", "Mapped", {"indent": 1, "reversed": 1}),
	("COSTS", "All Costs", "Total", {"formula": "WAGES + RENT + EXCHANGE", "reversed": 1}),
	("COSTS_PCT", "Costs of Income", "Ratio", {"ratio": ("COSTS", "INCOME")}),
	("SURPLUS", "Surplus", "Total", {"formula": "INCOME + COSTS", "highlight": 1}),
	("SURPLUS_PCT", "Surplus of Income", "Ratio", {"ratio": ("SURPLUS", "INCOME"), "highlight": 1}),
	("BAZAAR", "Bazaar", "Mapped", {}),
	("BAZAAR_PCT", "Fees of the Bazaar", "Ratio", {"ratio": ("FEES", "BAZAAR")}),
	("NO_LINE_IN", "Income Without a Line", "System", {"system_role": "Unclassified Income"}),
	(
		"NO_LINE_OUT",
		"Expense Without a Line",
		"System",
		{"system_role": "Unclassified Expense", "reversed": 1},
	),
	(
		"RESULT",
		"Result",
		"Total",
		{"formula": "SURPLUS + BAZAAR + NO_LINE_IN + NO_LINE_OUT", "system_role": "Net Result"},
	),
)
PLANNED = {"FEES": 800, "GRANTS": 200, "WAGES": -400, "EXCHANGE": -100}
FOUND = {"FEES": 900, "GRANTS": 150, "WAGES": -480, "EXCHANGE": 30}  # the exchange was a gain


def definition():
	from financial_budget.financial_budget.advanced_statements import statement_template

	lines = []
	for idx, (code, label, kind, more) in enumerate(LINES, 1):
		top, bottom = more.get("ratio", (None, None))
		lines.append(
			frappe._dict(
				idx=idx,
				line_code=code,
				line_label=label,
				line_type=kind,
				display_sign="Reversed" if more.get("reversed") else "Natural",
				numerator_line=top,
				denominator_line=bottom,
				allowed_account_roots=None
				if kind != "Mapped"
				else "Income"
				if code in ("FEES", "GRANTS", "BAZAAR")
				else "Expense",
				**{
					name: more.get(name)
					for name in (
						"indent",
						"detail_only",
						"hide_if_zero",
						"highlight",
						"formula",
						"system_role",
					)
				},
			)
		)
	return statement_template.Definition("A School", 1, lines)


def row(line, amount, center="North", start="2027-03-01"):
	out = dict.fromkeys(epm_v1.ROW)
	account = "Income" if line in ("FEES", "GRANTS", "BAZAAR") else "Expense"
	out.update(
		source_key=f"{line}|{center}|{start}",
		root_key=f"{line}|{center}|{start}",
		layer="POSTING",
		event="OTHER",
		period_start=start,
		account=account,
		original_cost_center=center,
		receiving_cost_center=center,
		statement_line=line,
		signed_base_amount=amount,
	)
	return out


class TemplateCase(FrappeTestCase):
	def setUp(self):
		if "financial_budget" not in frappe.get_installed_apps():
			self.skipTest("Financial Budget is not installed: there is no statement template")
		self.actual = [row(line, amount) for line, amount in FOUND.items()]
		self.plan = [row(line, amount) for line, amount in PLANNED.items()]
		self.last_year = []

		def read_both(company, start, end, **more):
			rows = self.last_year if str(start) < YEAR["from_date"] else self.actual
			return SimpleNamespace(
				rows=rows, after=rows, issues=[], digits=2, data=SimpleNamespace(currency="EGP")
			)

		def released(*args, **more):
			if self.plan is None:
				return None, "nobody planned"
			return {"status": "COMPLETE", "issues": [], "release_id": "R", "rows": self.plan}, None

		accounts = {name: frappe._dict(root_type=name, component=None) for name in ("Income", "Expense")}
		for owner, name, value in (
			(epm_v1, "read_both", read_both),
			(capabilities, "released_plan", released),
			(capabilities, "statement_definition", lambda *a, **k: (definition(), None)),
			(coverage, "get_accounts", lambda company: accounts),
		):
			patcher = patch.object(owner, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def report(self, **filters):
		return execute({"company": "A School", **YEAR, "view": BEFORE, "lines": TEMPLATE, **filters})

	def shown(self, **filters):
		"""{code: row of the page}"""
		return {one["line"]: one for one in self.report(**filters)[1]}


class TestColours(TemplateCase):
	def test_better_or_worse_is_said_by_the_profit(self):
		rows = self.shown()
		found = {code: one["m0_favourable"] for code, one in rows.items()}
		self.assertEqual((found["FEES"], found["INCOME"]), (1, 1))
		self.assertEqual((found["WAGES"], found["EXCHANGE"], found["COSTS"]), (0, 1, 1))
		self.assertEqual((found["SURPLUS"], found["RESULT"]), (1, 1))
		self.actual[2]["signed_base_amount"] = -900
		rows = self.shown()
		self.assertEqual((rows["COSTS"]["m0_favourable"], rows["SURPLUS"]["m0_favourable"]), (0, 0))
		self.actual[2]["signed_base_amount"] = -400  # as planned
		self.assertIsNone(self.shown()["WAGES"]["m0_favourable"])

	def test_a_ratio_takes_no_side(self):
		"""Nothing in a template says whether a higher ratio is better: more cost is not, more margin is."""
		for wages in (-480, -900):
			self.actual[2]["signed_base_amount"] = wages
			rows = self.shown()
			for code in ("FEES_MIX", "COSTS_PCT", "SURPLUS_PCT", "BAZAAR_PCT"):
				self.assertIn("m0_favourable", rows[code])
				self.assertIsNone(rows[code]["m0_favourable"], code)

	def test_without_a_plan_nothing_is_better(self):
		self.plan = None
		self.assertEqual({one["m0_favourable"] for one in self.shown().values()}, {None})
