"""Exercise the same draft, review and posting methods the desk uses on a disposable ERPNext site."""

import csv
import io
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import flt

from controlling import monthly, receipt_basis, rules, settlement
from controlling.controlling.doctype.loading_evidence.loading_evidence import unproven_rows
from controlling.tests import sales
from controlling.tests import test_loading_compatibility as loading_cases
from controlling.tests import test_monthly as monthly_cases
from controlling.tests import test_settlement as cases
from controlling.tests.settling import CHECKER, MAKER, Factory


class TestShares(monthly_cases.MonthlyCase):
	def test_select_one_entry_and_use_the_pool_once(self):
		self.spend({"Freight": 600, "Office": 70})
		self.spend({"Freight": 400})
		doc = self.sheet()
		before = self.ledger()
		selected = next(r for r in doc.sources if r.cost_center == monthly_cases.center("Freight"))
		preview = doc.preview_shares(
			selected.gl_entry,
			[
				{"cost_center": monthly_cases.center("Herbs"), "basis": "Percent", "value": 60},
				{"cost_center": monthly_cases.center("Dates"), "basis": "Percent", "value": 40},
			],
		)
		self.assertEqual((preview["eligible"], preview["given"], preview["remaining"]), (1000, 1000, 0))
		self.assertFalse(doc.details)
		doc.set("details", preview["rows"])
		doc.save()
		ids = [r.row_id for r in doc.details]
		self.assertEqual(len(set(ids)), 2)
		self.assertTrue(all(row.source_gl_entry == selected.gl_entry for row in doc.details))
		self.assertEqual([r.amount for r in doc.details], [600, 400])
		self.assertEqual(doc.ledger_preview(selected.cost_center, doc.from_date).treatment, "Analytical Only")
		doc.save()
		self.assertEqual(ids, [r.row_id for r in doc.details])
		self.assertEqual(before, self.ledger())
		doc.details[0].source_cost_center = monthly_cases.center("Office")
		with self.assertRaisesRegex(frappe.ValidationError, "does not match"):
			doc.save()

	def test_single_and_ambiguous(self):
		self.spend({"Freight": 100})
		doc = self.sheet()
		doc.append("details", {"cost_center": monthly_cases.center("Dates"), "value": 1, "basis": "Weight"})
		doc.save()
		self.assertTrue(doc.details[0].source_gl_entry)
		self.assertEqual(doc.details[0].amount, 100)
		self.spend({"Office": 200})
		doc.append("details", {"cost_center": monthly_cases.center("Herbs"), "value": 1, "basis": "Weight"})
		with self.assertRaisesRegex(frappe.ValidationError, "Select one"):
			doc.save()

	def test_ids_survive_reimport_and_edit(self):
		self.spend({"Freight": 800})
		file = "expense_account,source_cost_center,cost_center,value\n" + ",".join(
			[monthly_cases.FREIGHT, monthly_cases.center("Freight"), monthly_cases.center("Dates"), "1"]
		)
		first = self.sheet(*monthly.read_file("shares.csv", file))
		other = self.sheet(*monthly.read_file("shares.csv", file[:-1] + "9"))
		self.assertTrue(first.details[0].row_id)
		self.assertEqual(first.details[0].row_id, other.details[0].row_id)


class TestLoading(loading_cases.HandLoading):
	def rule(self, variable=False):
		return (
			frappe.get_doc(
				doctype="Controlling Cost Component",
				title="Utilities",
				company=self.company,
				loading_account=self.name(loading_cases.LOADED),
				valid_from="2027-01-01",
				valid_to="2027-01-31",
				reference="Meter report",
				variable=int(variable),
				sources=[
					dict(
						expense_account=self.name(k),
						cost_center=self.name(loading_cases.MAKING),
						percentage=0 if variable else v,
					)
					for k, v in [
						(loading_cases.POWER, 30),
						(loading_cases.WAGES, 20),
						(loading_cases.GAS, 20),
						(loading_cases.MAINTENANCE, 30),
					]
				],
			)
			.insert()
			.submit()
		)

	def manufacture(self, **fields):
		original = sales.document

		def document(doctype, *args, **kwargs):
			if kwargs.get("stock_entry_type") == "Manufacture":
				kwargs["additional_costs"][0].update(fields)
			return original(doctype, *args, **kwargs)

		with patch.object(sales, "document", document):
			return self.make(1000, center=loading_cases.SELLING)

	def test_fixed(self):
		rule = self.rule()
		entry = self.manufacture(controlling_cost_component=rule.name)
		before = self.books()
		parts = unproven_rows(self.company, *loading_cases.JAN)
		self.assertEqual([p["amount"] for p in parts], [300, 200, 200, 300])
		self.assertEqual({p["cost_center"] for p in parts}, {self.name(loading_cases.MAKING)})
		self.assertTrue(all(p["cost_row"] == entry.additional_costs[0].name for p in parts))
		doc = frappe.get_doc(
			doctype="Loading Evidence",
			company=self.company,
			from_date=loading_cases.JAN[0],
			to_date=loading_cases.JAN[1],
			reference="Meter report",
			rows=parts,
		).insert()
		self.assertEqual(doc.docstatus, 0)
		doc.rows[0].component = "Not an override"
		doc.submit()
		self.assertEqual(doc.rows[0].component, "Electricity")
		self.assertFalse(unproven_rows(self.company, *loading_cases.JAN))
		self.assertEqual(before, self.books())

	def test_variable_and_partial(self):
		rule = self.rule(True)
		entry = self.manufacture(controlling_cost_component=rule.name)
		(row,) = unproven_rows(self.company, *loading_cases.JAN)
		self.assertEqual(len(row["suggested_parts"]), 4)
		self.assertNotIn("expense_account", row)
		self.prove((entry, 0, 390))
		(row,) = unproven_rows(self.company, *loading_cases.JAN)
		self.assertEqual((row["amount"], row["previously_proven"]), (610, 390))
		self.assertRaises(frappe.ValidationError, self.prove, (entry, 0, 610.01))

	def test_explicit_and_missing(self):
		self.manufacture(
			controlling_source_account=self.name(loading_cases.POWER),
			controlling_source_center=self.name(loading_cases.MAKING),
		)
		self.make(200)
		rows = unproven_rows(self.company, *loading_cases.JAN)
		self.assertEqual([r["component"] for r in rows if "component" in r], ["Electricity"])
		self.assertEqual(len([r for r in rows if r.get("issue")]), 1)
		self.assertFalse(unproven_rows(self.company, *loading_cases.FEB))

	def test_conflict(self):
		rule = self.rule()
		with self.assertRaisesRegex(frappe.ValidationError, "conflicts"):
			self.manufacture(
				controlling_cost_component=rule.name,
				controlling_source_account=self.name(loading_cases.POWER),
				controlling_source_center=self.name(loading_cases.MAKING),
			)


class TestSettlement(cases.SettlementCase):
	def generate(self, doc, method=receipt_basis.QUANTITIES, **kwargs):
		names = [r.name for r in doc.sources]
		out = doc.generate_basis(names, method, **kwargs)
		self.assertFalse(out["problems"], out)
		doc.generate_basis(names, method, preview_token=out["token"], **kwargs)
		return out

	def test_amount_and_reversal(self):
		factory = Factory()
		entry = factory.make(qty=50, materials=500, loaded=240)
		factory.make(qty=50, materials=500, loaded=0, day=6)
		factory.spend(400.01)
		factory.prove(entry, 240)
		factory.allow(sources={"Gas Expense": {"basis": settlement.AMOUNT}})
		doc = factory.settle(approve=False)
		before = factory.books()
		out = self.generate(doc)
		self.assertEqual(out["summary"][0]["remaining"], 0)
		self.assertEqual(doc.status, "Ready", doc.problems)
		self.assertEqual(flt(sum(r.adjustment for r in doc.basis), 2), 160.01)
		self.assertEqual(flt(sum(r.value for r in doc.basis), 2), 400.01)
		self.assertEqual(sorted(flt(r.difference, 2) for r in doc.receipts), [80, 80.01])
		self.assertRaises(
			frappe.ValidationError,
			doc.generate_basis,
			[r.name for r in doc.sources],
			receipt_basis.QUANTITIES,
			preview_token=out["token"],
		)
		self.generate(doc)
		self.assertEqual(len(doc.basis), 2)
		self.assertEqual(before, factory.books())
		doc.send_for_review()
		frappe.db.commit()
		doc = factory.submit(doc)
		frappe.db.commit()
		factory.post(doc)
		self.assertEqual((doc.status, factory.stock()), ("Completed", (100, 1400.01)), doc.findings)
		factory.reverse(doc)
		self.assertEqual(factory.stock(), (100, 1240))

	def test_weight_exceptions(self):
		factory = Factory().example(sources={"Gas Expense": {"basis": settlement.WEIGHT}})
		doc = factory.settle(approve=False)
		self.assertTrue(doc.generate_basis([doc.sources[0].name], receipt_basis.HOURS)["problems"])
		self.generate(doc)
		self.assertEqual(doc.basis[0].value, 100)
		doc.basis[0].value = 77
		self.assertRaisesRegex(frappe.ValidationError, "reason", doc.save)
		doc.reload()
		stream = io.StringIO()
		rows = list(csv.reader(io.StringIO(doc.exception_template().lstrip("\ufeff"))))
		rows[1][-2:] = ["35", "Verified meter value"]
		csv.writer(stream).writerows(rows)
		file = frappe.get_doc(
			doctype="File",
			file_name="meter.csv",
			attached_to_doctype=doc.doctype,
			attached_to_name=doc.name,
			content=stream.getvalue(),
			is_private=1,
		).insert()
		doc.import_exceptions(file.file_url)
		row = doc.reload().basis[0]
		self.assertEqual(
			(row.value, row.generated_value, row.exception_reason), (35, 100, "Verified meter value")
		)
		from openpyxl import Workbook

		book, content = Workbook(), io.BytesIO()
		book.active.append(rows[0])
		book.active.append([*rows[1][:-2], 42, "Rechecked meter"])
		book.save(content)
		file = frappe.get_doc(
			doctype="File",
			file_name="corrected.xlsx",
			attached_to_doctype=doc.doctype,
			attached_to_name=doc.name,
			content=content.getvalue(),
			is_private=1,
		).insert()
		doc.import_exceptions(file.file_url)
		row = doc.reload().basis[0]
		self.assertEqual((row.value, row.generated_value, row.exception_reason), (42, 100, "Rechecked meter"))

	def test_approval_on_and_off(self):
		factory = Factory().example()
		other = Factory()
		frappe.db.set_value("Company", factory.company, "controlling_separate_approver", 0)
		self.assertFalse(rules.separate_approver(factory.company))
		self.assertTrue(rules.separate_approver(other.company))
		doc = factory.settle(approve=False)
		doc.send_for_review()
		frappe.db.commit()
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(doc.doctype, doc.name).submit()
		frappe.db.rollback()
		frappe.set_user(CHECKER)
		doc.reload().save()
		doc.send_for_review()
		frappe.db.commit()
		approved = factory.submit(doc)
		frappe.db.commit()
		factory.post(approved)
		self.assertEqual(approved.status, "Completed", approved.findings)
		frappe.db.set_value("Company", factory.company, "controlling_separate_approver", 1)
		frappe.set_user(CHECKER)
		with self.assertRaises(frappe.PermissionError):
			approved.reverse("Check")
		frappe.set_user("Administrator")
		frappe.db.set_value("Company", factory.company, "controlling_separate_approver", 0)
		frappe.db.commit()
		factory.reverse(approved)
		self.assertEqual(approved.status, "Reversed")

	def test_key_figure_for_two_sources_and_stale_reading(self):
		factory = Factory()
		a = factory.make(qty=60, materials=600, loaded=0)
		factory.make(qty=40, materials=400, loaded=0, day=6)
		factory.spend(400)
		factory.spend(100, account="Power Expense")
		factory.allow(
			sources={
				account: {"basis": settlement.WEIGHT, "capitalize_unloaded": 1}
				for account in ("Power Expense", "Gas Expense")
			}
		)
		figure = frappe.get_doc(
			doctype="Statistical Key Figure",
			figure_name=f"Meter {factory.abbr}",
			unit="Hour",
			target_type="Item",
		).insert()
		reading = factory.document(
			"Key Figure Reading",
			submit=False,
			key_figure=figure.name,
			**factory.period,
			reference="Machine clock",
			readings=[dict(target_type="Item", target=factory.item, quantity=25)],
		)
		reading = factory.submit(reading)
		doc = factory.settle(approve=False)
		out = self.generate(doc, receipt_basis.FIGURE, figure=figure.name)
		self.assertEqual(len(out["summary"]), 2)
		self.assertEqual(len(doc.basis), 4)
		self.assertEqual({r.value for r in doc.basis if r.stock_entry == a.name}, {15})
		self.assertEqual({r.value for r in doc.basis if r.stock_entry != a.name}, {10})
		self.assertTrue(all(reading.name in r.source_reference for r in doc.basis))
		frappe.set_user("Administrator")
		reading.reload().cancel()
		doc.reload().save()
		self.assertIn("BASIS_CHANGED", cases.problems(doc))

	def test_job_card_and_work_order(self):
		from controlling.tests import orders

		factory = Factory()
		frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 1)
		stage = orders.workstation(factory.company, "Stage " + factory.abbr, 0, "Factory")
		sales.receive(factory.company, factory.day(1), "_Settle Raw", 100, 10)
		bom = orders.bom(factory.company, factory.item, [("_Settle Raw", 100)], [(stage, 3)])
		order = orders.order(factory.company, bom, 100, date=factory.day(2))
		card = orders.work(order, stage, 2, 100, factory.day(2) + " 09:00:00")
		orders.produce(order, 100, factory.day(3))
		factory.spend(400)
		factory.allow(sources={"Gas Expense": {"basis": settlement.WEIGHT, "capitalize_unloaded": 1}})
		doc = factory.settle(approve=False)
		frappe.set_user("Administrator")
		self.generate(doc, receipt_basis.HOURS)
		self.assertEqual(doc.basis[0].value, 2)
		self.assertIn(card.name, doc.basis[0].source_reference)

	def test_policy_owner_and_rights(self):
		factory = Factory()
		attrs = dict(
			valid_from=factory.day(1),
			contra_account=factory.n("Settlement Contra"),
			contra_cost_center=factory.n("Factory"),
			sources=[
				dict(
					expense_account=factory.n("Gas Expense"),
					cost_center=factory.n("Factory"),
					basis=settlement.QUANTITY,
					reason="Test",
				)
			],
		)
		for flag in [1, 0]:
			frappe.set_user("Administrator")
			frappe.db.set_value("Company", factory.company, "controlling_separate_approver", flag)
			frappe.set_user(MAKER)
			draft = factory.document(settlement.POLICY, submit=False, **attrs)
			with self.assertRaises(frappe.PermissionError):
				draft.submit()
			frappe.set_user(CHECKER)
			draft = factory.document(settlement.POLICY, submit=False, **attrs)
			if flag:
				with self.assertRaisesRegex(frappe.PermissionError, "someone else must approve"):
					draft.submit()
			else:
				draft.submit()
				self.assertEqual(draft.docstatus, 1)

	def test_warning_for_other_center(self):
		factory = Factory()
		factory.spend(400, center="Kitchen")
		factory.allow()
		doc = factory.settle(approve=False)
		self.assertIn(factory.n("Kitchen"), doc.notes)
		self.assertEqual(doc.total_actual, 0)

	def test_direct_credit_is_not_subtracted_twice(self):
		factory = Factory()
		entry = factory.make(account="Gas Expense", loaded=240)
		factory.spend(400)
		factory.allow()
		before = factory.books()
		self.assertEqual(factory.balance("Gas Expense"), 160)
		self.assertEqual(factory.stock(), (100, 1240))
		with self.assertRaisesRegex(frappe.ValidationError, "not the one credited"):
			factory.prove(entry, 240)
		doc = factory.settle(approve=False)
		self.assertEqual(doc.status, "Blocked")
		self.assertIn("LOADING_ACCOUNT", cases.problems(doc))
		self.assertEqual(before, factory.books())


class TestLargeBasis(unittest.TestCase):
	def test_negative_difference_and_conversion(self):
		key = ("Gas", "Plant")
		receipts = {
			name: frappe._dict(
				name=name,
				stock_entry=name,
				qty=qty,
				item_code=name,
				uom=unit,
				batches=set(),
				loaded={key: 10000},
			)
			for name, qty, unit in [("one", 1, "Kg"), ("two", 1000, "Gram")]
		}
		figures = settlement.Settlement.__new__(settlement.Settlement)
		figures.digits = 2
		figures.receipts = receipts
		source = frappe._dict(
			key=key,
			rule=frappe._dict(),
			eligible=15999,
			period=0,
			loaded=20000,
			basis=settlement.AMOUNT,
			lines=[1],
		)
		with patch.object(
			frappe, "get_all", return_value=[frappe._dict(parent="two", conversion_factor=1000)]
		):
			rows = receipt_basis.build_rows(figures, source, receipt_basis.QUANTITIES, unit="Kg")
			self.assertEqual(sorted(figures.units(r["adjustment"]) for r in rows), [-2001, -2000])
			self.assertEqual(sum(figures.units(r["value"]) for r in rows), 15999)
			receipts["one"].loaded[key] = 100
			receipts["two"].loaded[key] = 19900
			with self.assertRaisesRegex(frappe.ValidationError, "reduction exceeds"):
				receipt_basis.build_rows(figures, source, receipt_basis.QUANTITIES, unit="Kg")

	def test_ten_thousand_receipts(self):
		key = ("Gas", "Plant")
		receipts = {
			str(i): frappe._dict(
				name=str(i),
				stock_entry=f"E-{i}",
				qty=i % 9 + 1,
				item_code=f"I-{i % 7}",
				uom="Kg",
				batches=set(),
				loaded={},
			)
			for i in range(10000)
		}
		figures = settlement.Settlement.__new__(settlement.Settlement)
		figures.digits = 2
		figures.receipts = receipts
		source = frappe._dict(
			key=key,
			rule=frappe._dict(capitalize_unloaded=1),
			eligible=1234567,
			period=0,
			loaded=0,
			basis=settlement.AMOUNT,
			lines=[1],
		)
		rows = receipt_basis.build_rows(figures, source, receipt_basis.QUANTITIES)
		self.assertEqual(len({receipt_basis.identity(r) for r in rows}), 10000)
		self.assertEqual(sum(figures.units(r["adjustment"]) for r in rows), 1234567)
		self.assertEqual(rows, receipt_basis.build_rows(figures, source, receipt_basis.QUANTITIES))
		receipts["9"].uom = "Nos"
		self.assertRaises(
			frappe.ValidationError, receipt_basis.build_rows, figures, source, receipt_basis.QUANTITIES
		)
