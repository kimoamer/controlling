"""The lines of a statement template in the Advanced Profitability Statement: the page shows what the template says and
the sums stay in effects on profit.

The template is of a school, not of a company that makes goods, and both sides are stand-ins of a few round amounts."""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import capabilities, coverage, statement
from controlling.api import epm_v1
from controlling.controlling.report.advanced_profitability_statement.advanced_profitability_statement import (
	execute,
)
from controlling.statement import ACTUAL, AFTER, BEFORE, PLAN, TEMPLATE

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


def quantity(pieces):
	return {**row(None, None), "layer": "DRIVER", "event": "SALES_QTY", "qty": pieces, "uom": "Nos"}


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
				rows=rows,
				after=rows,
				issues_of=lambda view: [],
				retained=lambda: [],
				digits=2,
				data=SimpleNamespace(currency="EGP"),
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


class TestDisplay(TemplateCase):
	def test_the_signs_of_the_template(self):
		"""A cost is positive where the template says Reversed, the gain on an exchange loss is negative, and the
		difference is that of the amounts shown."""
		self.last_year = [row("WAGES", -300, start="2026-03-01")]
		rows = self.shown(show_last_year=1)
		sides = ("plan", "actual", "variance", "percent", "last_year")
		found = {code: tuple(one[f"m0_{side}"] for side in sides) for code, one in rows.items()}
		self.assertEqual(found["FEES"], (800, 900, 100, 12.5, 0))
		self.assertEqual(found["WAGES"], (400, 480, 80, 20, 300))
		self.assertEqual(found["EXCHANGE"], (100, -30, -130, -130, 0))
		self.assertEqual(found["COSTS"], (500, 450, -50, -10, 300))
		self.assertEqual(found["SURPLUS"], (500, 600, 100, 20, -300))
		self.assertEqual(found["RESULT"], (500, 600, 100, 20, -300))
		self.assertEqual(
			{code: rows[code]["m0_favourable"] for code in ("WAGES", "EXCHANGE", "COSTS")},
			{"WAGES": 0, "EXCHANGE": 1, "COSTS": 1},
		)
		self.assertFalse([one for one in rows.values() if str(one["m0_actual"]) == "-0.0"])

	def test_the_sums_and_the_entries_keep_the_effect_on_profit(self):
		data = statement.read(
			{"company": "A School", **YEAR, "view": BEFORE, "lines": TEMPLATE, "show_plan": 1}
		)
		cells = {line.code: line.cells.get(()) for line in data.lines}
		self.assertEqual(
			(cells["WAGES"][ACTUAL], cells["COSTS"][ACTUAL], cells["RESULT"][PLAN]), (-480, -450, 500)
		)
		_columns, _rows, _message, _chart, cards = self.report()
		self.assertEqual([card["value"] for card in cards], [500, 600, 100])
		behind = self.report(show_details=1, line="COSTS", member="[]")[1]
		self.assertEqual(sum(one["amount"] for one in behind if one["side"] == "Actual"), -450)

	def test_the_rows_of_the_template(self):
		"""In its order and with its marks. A line for the details has no row and counts in its total, where its entries
		open. An ordinary line of nothing stays."""
		self.actual.append(quantity(7))
		for view in (BEFORE, AFTER):
			for columns_by in ("", "Cost Center"):
				rows = self.report(view=view, columns_by=columns_by, show_stock=1)[1]
				hidden = ("GRANTS", "RENT", "NO_LINE_IN", "NO_LINE_OUT")
				self.assertEqual(
					[one["line"] for one in rows], [code for code, *_rest in LINES if code not in hidden]
				)
		by_code = {one["line"]: one for one in rows}
		self.assertEqual(by_code["INCOME"]["m0_actual"], 1050)
		self.assertEqual(
			{code for code, one in by_code.items() if one["bold"]},
			{"SCHOOL", "INCOME", "SURPLUS", "SURPLUS_PCT"},
		)
		self.assertEqual(
			{code for code, one in by_code.items() if one["indent"]}, {"FEES", "WAGES", "EXCHANGE"}
		)
		self.assertEqual((by_code["BAZAAR"]["m0_plan"], by_code["BAZAAR"]["m0_actual"]), (0, 0))
		behind = self.report(show_details=1, line="INCOME", member="[]")[1]
		self.assertEqual({one["line"] for one in behind}, {"Fees", "Grants"})

	def test_a_line_that_hides_at_zero(self):
		"""It hides only when every column and every side has nothing: not when one center owes what another has."""
		self.actual += [row("RENT", -70), row("RENT", 70, "South"), row("LOST", -5), row("LOST", 5, "South")]
		self.assertFalse({"RENT", "NO_LINE_OUT"} & set(self.shown()))
		rows = self.shown(columns_by="Cost Center")
		self.assertEqual([rows["RENT"][f"m{n}_actual"] for n in range(3)], [0, 70, -70])
		self.assertEqual([rows["NO_LINE_OUT"][f"m{n}_actual"] for n in range(3)], [0, 5, -5])
		self.actual = self.actual[:4]
		self.last_year = [row("RENT", -30, start="2026-03-01")]
		self.assertNotIn("RENT", self.shown())
		self.assertEqual(self.shown(show_last_year=1)["RENT"]["m0_last_year"], 30)
		self.plan.append(row("RENT", -20))
		self.assertEqual(self.shown()["RENT"]["m0_variance"], -20)

	def test_ratios(self):
		"""Of the amounts shown, with no difference between two of them. Nothing to divide by is not a missing plan."""
		rows = self.shown()
		found = {
			code: (rows[code]["m0_plan"], flt(rows[code]["m0_actual"], 2))
			for code in ("FEES_MIX", "COSTS_PCT", "SURPLUS_PCT")
		}
		self.assertEqual(
			found, {"FEES_MIX": (80, 85.71), "COSTS_PCT": (50, 42.86), "SURPLUS_PCT": (50, 57.14)}
		)
		for code in (*found, "BAZAAR_PCT"):
			self.assertIsNone(rows[code]["m0_variance"], code)
			self.assertIsNone(rows[code]["m0_percent"], code)
		self.assertEqual((rows["BAZAAR_PCT"]["m0_plan"], rows["BAZAAR_PCT"]["m0_actual"]), (None, None))
		self.assertFalse(rows["BAZAAR_PCT"]["m0_unplanned"])
		self.assertFalse(rows["COSTS_PCT"]["m0_unplanned"])
		rows = self.shown(columns_by="Item")  # a dimension that the plan does not name
		self.assertTrue(rows["COSTS_PCT"]["m1_unplanned"])
		self.assertIsNone(rows["WAGES"]["m1_plan"])
		self.assertFalse(rows["COSTS_PCT"]["m0_unplanned"])

	def test_what_the_message_says(self):
		self.assertIn("signs of the template", self.report()[2])
		self.assertNotIn("costs are negative", self.report()[2])
		self.assertIn("costs are negative", self.report(show_details=1)[2])

	def test_the_lines_of_profitability_stay_as_they_are(self):
		self.actual.append(quantity(7))
		_columns, rows, message, _chart, _cards = self.report(lines="", view=AFTER, columns_by="Cost Center")
		by_code = {one["line"]: one for one in rows}
		self.assertEqual(by_code["OTHER_EXPENSE"]["m0_actual"], -450)
		self.assertTrue({"QUANTITY", "BRIDGE", "NET_RESULT"} <= set(by_code))
		self.assertNotIn("COMMISSION", by_code)
		self.assertTrue(by_code["NET_RESULT"]["bold"])
		self.assertIn("costs are negative", message)


def kept(rules, later=()):
	"""The statement a release was published with, as Financial Budget gives it: the line of each account then."""
	return SimpleNamespace(
		definition=definition(),
		is_later=lambda account, center=None: account in later or center in later,
		resolve=lambda account, center=None: frappe._dict(
			code=None if account in later or center in later else rules.get(account)
		),
	)


class TestAsPublished(TemplateCase):
	"""The company moved an account to another line after the release. The plan and the actual are both on the lines of
	the release, or both on those of today, and never one of each."""

	def setUp(self):
		super().setUp()
		self.mapping = kept({"Income": "FEES", "Expense": "WAGES"})
		self.why = None
		self.plan = [row("FEES", 800), row("WAGES", -400)]
		self.actual = [row("GRANTS", 900), row("RENT", -480)]  # the lines of today's rules
		today = kept({"Income": "GRANTS", "Expense": "RENT"})
		for name, value in (
			("published_classification", lambda company, release: (self.mapping, self.why)),
			("statement_mapping", lambda company: (today, None)),
		):
			patcher = patch.object(capabilities, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def amounts(self, **filters):
		return {
			code: (one["m0_plan"], one["m0_actual"])
			for code, one in self.shown(**filters).items()
			if one["kind"] == "line" and (one["m0_plan"] or one["m0_actual"])
		}

	def test_both_sides_on_the_lines_of_the_release(self):
		self.last_year = [row("RENT", -300, start="2026-03-01")]
		self.assertEqual(self.amounts(), {"FEES": (800, 900), "WAGES": (400, 480)})
		self.assertEqual(self.shown(show_last_year=1)["WAGES"]["m0_last_year"], 300)
		self.assertIn("as published by R", self.report()[2])
		self.assertEqual(
			[one["statement_line"] for one in self.actual], ["GRANTS", "RENT"]
		)  # nothing is written

	def test_both_sides_on_the_lines_of_today(self):
		found = self.report(classification="Current")
		by_code = {one["line"]: one for one in found[1]}
		self.assertEqual((by_code["RENT"]["m0_plan"], by_code["RENT"]["m0_actual"]), (400, 480))
		self.assertEqual((by_code["INCOME"]["m0_plan"], by_code["RESULT"]["m0_plan"]), (800, 400))
		for said in ("Income, North: FEES → GRANTS, 800.0", "Expense, North: WAGES → RENT, -400.0"):
			self.assertIn(said, found[2].replace("&gt;", ">"))

	def test_what_was_made_after_the_release(self):
		self.mapping = kept({"Income": "FEES", "Expense": "WAGES"}, later=("Expense",))
		rows = self.shown()
		self.assertEqual((rows["WAGES"]["m0_actual"], rows["NO_LINE_OUT"]["m0_actual"]), (0, 480))
		self.assertIn("Made after the plan was approved", self.report()[2])

	def test_a_release_that_kept_nothing(self):
		"""As it was always read: the plan on its own lines and the actual on those of today, and it is said."""
		self.mapping = None
		self.assertEqual(self.amounts()["WAGES"], (400, 0))
		self.why = "an older version"
		self.assertIn("an older version", self.report()[2])

	def test_only_with_the_plan_and_its_own_template(self):
		self.assertNotIn("as published", self.report(show_plan=0)[2])
		self.assertEqual(self.amounts(template="Another")["WAGES"], (400, 0))
		self.assertIn("Another", self.report(template="Another")[2])
		self.assertNotIn("as published", self.report(lines="")[2])


class TestOfFinancialBudget(FrappeTestCase):
	def test_a_version_without_it_and_a_reader_without_rights(self):
		if "financial_budget" not in frappe.get_installed_apps():
			self.skipTest("Financial Budget is not installed: there is no statement template")
		with patch.dict("sys.modules", {"financial_budget.api.classification_v1": None}):
			found, reason = capabilities.published_classification("A School", "R")
		self.assertIsNone(found)
		self.assertIn("version of Financial Budget", reason)
		found, reason = capabilities.published_classification("A School", "R")
		self.assertIsNone(found)
		self.assertTrue(reason)
		with patch.object(frappe, "get_installed_apps", return_value=["frappe", "erpnext"]):
			self.assertEqual(
				capabilities.published_classification("A School", "R"),
				(None, "Financial Budget is not installed"),
			)
