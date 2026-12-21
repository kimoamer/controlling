"""The seven acceptance cases of the first EPM review (kit CO_EPM_Regression.py), kept in the repository.

They run with the real framework. Only what a site would read is replaced, at the boundary: the ledger lines,
the cost center and account trees, sales rows and links. The figures are the review's own."""

import datetime as dt
from fractions import Fraction
from unittest import TestCase
from unittest.mock import patch

import frappe

from controlling import allocation, capabilities, coverage, drivers, management_lines, profitability
from controlling.controlling.report.sales_profitability.sales_profitability import measure

D = frappe._dict
START, END = dt.date(2026, 3, 1), dt.date(2026, 3, 31)
PERIOD = D(company="Demo", from_date=START, to_date=END)


def catalog(doctype, **kwargs):
	names = {"Cost Center": ["Pool", "A", "B", "C", "D"], "Account": ["Expense", "Asset", "Freight"]}
	return [D(name=n, lft=2 * i, rgt=2 * i + 1, is_group=0) for i, n in enumerate(names.get(doctype, []))]


def entry(name, amount, account="Expense", **overrides):
	line = D(
		name=name,
		amount=amount,
		open=amount,
		account=account,
		cost_center="Pool",
		posting_date=START,
		proof=coverage.ROW,
		reasons=[],
		rows=[],
		voucher_type="Journal Entry",
		voucher_no=name,
	)
	line.update(overrides)
	return line


def run_cycle(lines, *, automatic=False, kind="Cost Center", weights=None):
	method = allocation.DRIVER if automatic else allocation.WEIGHT
	stage = D(
		sequence=1,
		source="Pool",
		source_type="Cost Center",
		take_from=allocation.LEDGER,
		target_type=kind,
		method=method,
		key_figure="Hours",
		leave_out_projects=1,
		source_percent=100,
	)
	if weights is None:
		weights = {} if automatic else {"A": 60, "B": 40}
	targets = [D(target=k, sequence=1, value=v, fixed_amount=0) for k, v in weights.items()]
	cycle = D(name="C1", company="Demo", segments=[stage], targets=targets)
	data = D(currency="EGP", changed_runs=[], lines=lines)
	return allocation.Calculation(cycle, START, END, data).run()


def posted(gl, moves, accounts, load):
	data = D(lines=gl, currency="EGP", changed_runs=[])
	with (
		patch.object(coverage, "read", return_value=data),
		patch.object(coverage, "get_accounts", return_value=accounts),
		patch.object(management_lines, "applied", return_value=(moves, [])),
		patch.object(profitability.Attribution, "load", load),
	):
		return profitability.posted(PERIOD).parts


class TestEPMAcceptance(TestCase):
	def setUp(self):
		for obj, name, options in (
			(frappe, "get_all", {"side_effect": catalog}),
			(frappe, "get_precision", {"return_value": 2}),
			(frappe, "get_cached_value", {"return_value": None}),
			(frappe, "get_meta", {"return_value": D(has_field=lambda key: True)}),
			(
				frappe,
				"get_cached_doc",
				{"return_value": D(name="Hours", source="Approved Readings", unit="Hour")},
			),
			(
				capabilities,
				"temporary_allocation",
				{"return_value": D(covers=lambda line: None, problem=None, reference=None)},
			),
		):
			change = patch.object(obj, name, **options)
			self.addCleanup(change.stop)
			change.start()

	def test_a06_document_difference_stays_on_hold(self):
		"""100,000: 40,000 standard allocation, 20,000 direct, 10,000 disputed: 30,000 to share 60 / 40."""
		disputed = entry("4", 10000)
		coverage.prove_account({"Pool": [disputed]}, [D(name="R", cost_center="Pool", debit=9000)], {})
		disputed.reasons = [coverage.REASON_OF_PROOF[disputed.proof]]
		result = run_cycle(
			[
				entry("1", 40000, proof=coverage.SPLIT),
				entry("2", 20000, project="Direct"),
				entry("3", 30000),
				disputed,
			]
		)
		self.assertEqual((result.moved, [s.amount for s in result.shares]), (30000, [18000, 12000]))
		segment = result.segments[0]
		self.assertEqual((segment.held, segment.direct, segment.ledger_allocated), (10000, 20000, 40000))

	def test_r02_opposite_errors_cannot_prove_rows(self):
		lines = [entry("1", 100), entry("2", -100)]
		source = [D(name=str(n), cost_center="Pool", debit=n) for n in (90, -90)]
		coverage.prove_account({"Pool": lines}, source, {})
		self.assertFalse(
			any(line.proof in (coverage.ROW, coverage.ROWS) for line in lines), [line.proof for line in lines]
		)

	def test_automatic_driver_cannot_return_to_source(self):
		reading = ({"Pool": Fraction(50), "B": Fraction(50)}, None)
		with patch.object(drivers, "read_readings", return_value=reading):
			result = run_cycle([entry("1", 100000)], automatic=True)
		self.assertFalse(any(s.target == "Pool" and s.amount for s in result.shares), result.shares)
		self.assertTrue(result.problems)

	def test_rounding_keeps_positive_cells_nonnegative(self):
		cells = allocation.spread(dict(w=1, x=1, y=1, z=1), dict(A=2, B=2))
		self.assertGreaterEqual(min(cells.values()), 0, cells)

	def test_balance_sheet_does_not_change_profit(self):
		expense = entry("E", 30000)
		run = run_cycle([expense, entry("BS", 50000, "Asset")], kind="Item", weights={"X": 1})
		accounts = {
			"Expense": D(root_type="Expense", report_type=coverage.PL),
			"Asset": D(root_type="Asset", report_type="Balance Sheet"),
		}
		parts = posted([expense], run.lines, accounts, lambda self, lines: None)
		self.assertEqual(measure(parts)["profit"], -30000)

	def test_direct_freight_has_priority(self):
		line = entry(
			"E", 9000, "Freight", voucher_type="Purchase Invoice", rows=[(D(name="PI-R", debit=9000), 100)]
		)
		accounts = {
			"Freight": D(root_type="Expense", report_type=coverage.PL, component=profitability.FREIGHT)
		}

		def load(engine, lines):
			engine.links = {"PI-R": [D(name="L", target_type="Sales Invoice", target="SI", share=100)]}
			engine.references = {}
			row = D(
				dict.fromkeys(profitability.DIMENSIONS),
				doctype="Sales Invoice",
				name="SI-R",
				parent="SI",
				item_code="X",
				customer="Buyer",
				stock_qty=1,
				total_weight=500,
			)
			engine.rows = {("Sales Invoice", "SI"): [row]}

		def items(doctype, **kwargs):
			if doctype == "Item":
				return [D(name=x, item_name=x, item_group="Products") for x in ("X", "Y")]
			return catalog(doctype, **kwargs)

		baseline = posted([line], [], accounts, load)
		self.assertEqual([(p.item_code, p.amount) for p in baseline], [("X", 9000)])
		run = run_cycle([line], kind="Item", weights={"X": 1, "Y": 1})
		with patch.object(frappe, "get_all", items):
			after = posted([line], run.lines, accounts, load)
		self.assertEqual([(p.item_code, p.customer, p.amount) for p in after], [("X", "Buyer", 9000)])

	def test_s05_other_service_does_not_consume_freight(self):
		p = profitability
		sales = p.SalesOfPeriod(D(PERIOD, as_of=END))
		accounts = {"Service": D(component=p.SERVICE, root_type="Expense", report_type=coverage.PL)}
		with patch.object(coverage, "get_accounts", return_value=accounts):
			sales.engine = engine = p.Attribution("Demo", "EGP")
		invoice = D(
			dict.fromkeys(p.DIMENSIONS),
			name="R",
			parent="SI",
			doctype=p.INVOICE,
			posting_date=START,
			total_commission=0,
			customer="Buyer",
			item_code="X",
			stock_qty=1,
			base_net_amount=100000,
		)
		delivery = D(invoice, name="D", parent="DN", doctype=p.DELIVERY, total_weight=500)
		engine.rows = {(p.DELIVERY, "DN"): [delivery], (p.INVOICE, "SI"): [invoice]}
		engine.load_rows = lambda wanted: None
		sales.sales, sales.original, sales.returns = {"R": invoice}, {"R": "R"}, []
		sales.pool_of = {"D": D(delivered=Fraction(1), invoiced={"R": Fraction(1)}, credited=0, returned=0)}
		sales.uninvoiced = 0
		deliveries = p.Deliveries(["DN"])
		deliveries.amount = 8000
		sales.shipments = {"S1": deliveries}
		sales.source_links = [
			D(
				posting_date=START,
				account="Service",
				target_type=p.SHIPMENT,
				target="S1",
				amount=4500,
				covers=100,
			)
		]
		sales.add_estimates()
		self.assertEqual(sum(t.amount for t in engine.parts if t.component == p.FREIGHT), 8000)
