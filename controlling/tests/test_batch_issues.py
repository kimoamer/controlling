from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from controlling import batch_issues as issues


class TestPooledBatches(TestCase):
	def setUp(self):
		self.settings = frappe._dict(
			do_not_use_batchwise_valuation=1, pick_serial_and_batch_based_on="FIFO",
			auto_create_serial_and_batch_bundle_for_outward=1,
		)
		self.row = frappe._dict(name="r1", idx=1, item_code="B", qty=12, stock_qty=24, warehouse="W")
		self.doc = SimpleNamespace(
			doctype="Delivery Note", docstatus=1, company="A", name="D", items=[self.row],
			posting_date="2026-11-13", posting_time="12:00:00", flags=frappe._dict(),
			create_serial_batch_bundle=Mock(),
		)
		self.doc.get = lambda key: getattr(self.doc, key, None)
		for p in (
			patch.object(frappe, "get_cached_value", return_value=1),
			patch.object(frappe, "get_cached_doc", return_value=self.settings),
			patch.object(frappe, "get_precision", return_value=5),
			patch.object(issues, "get_valuation_method", return_value="Moving Average"),
			patch.object(issues, "batch_only", return_value=True),
			patch.object(issues, "get_available_batches", return_value={"B1": 14, "B2": 50}),
		):
			p.start()
			self.addCleanup(p.stop)

	def test_one_line_two_batches_and_repeated_item_use_stock_units(self):
		self.doc.items.append(frappe._dict(name="r2", idx=2, item_code="B", stock_qty=40, warehouse="W"))
		issues.prepare(self.doc)
		first, second = self.doc.create_serial_batch_bundle.call_args_list
		self.assertEqual(first.args[0]["batches"], {"B1": 14, "B2": 10})
		self.assertEqual(first.args[0]["qty"], 24)
		self.assertEqual(second.args[0]["batches"], {"B2": 40})

	def test_manual_split_is_preserved_and_wrong_order_rejected(self):
		self.row.batch_no = "B2"
		with self.assertRaises(frappe.ValidationError):
			issues.prepare(self.doc)
		self.row.stock_qty, self.row.batch_no = 14, "B1"
		self.doc.items.append(frappe._dict(name="r2", item_code="B", stock_qty=10, warehouse="W", batch_no="B2"))
		with patch.object(issues, "get_available_batches", return_value={"B1": 14, "B2": 50}):
			issues.prepare(self.doc)
		self.doc.create_serial_batch_bundle.assert_not_called()

	def test_explicit_bundle_and_unavailable_stock(self):
		self.row.serial_and_batch_bundle = "bundle"
		entries = [frappe._dict(batch_no="B1", qty=-14), frappe._dict(batch_no="B2", qty=-10)]
		with patch.object(frappe, "get_doc", return_value=frappe._dict(entries=entries)):
			issues.prepare(self.doc)
		self.doc.create_serial_batch_bundle.assert_not_called()
		with self.assertRaises(frappe.ValidationError):
			issues.take({"B1": 1}, 2, 5)

	def test_non_stock_invoice_return_draft_and_disabled_company(self):
		self.doc.doctype = "Sales Invoice"
		issues.prepare(self.doc)
		self.doc.update_stock = 1
		self.doc.is_return = 1
		issues.prepare(self.doc)
		self.doc.is_return, self.doc.docstatus = 0, 0
		issues.prepare(self.doc)
		self.doc.docstatus = 1
		with patch.object(frappe, "get_cached_value", return_value=0):
			issues.prepare(self.doc)
		self.doc.create_serial_batch_bundle.assert_not_called()
		issues.prepare(self.doc)
		self.doc.create_serial_batch_bundle.assert_called_once()

	def test_reservation_and_auto_creation_off(self):
		self.row.so_detail = "original"
		with patch.object(frappe.db, "exists", return_value=True):
			with self.assertRaises(frappe.ValidationError):
				issues.prepare(self.doc)
			self.row.batch_no = "B2"
			issues.prepare(self.doc)
		self.row.batch_no = self.row.so_detail = None
		self.settings.auto_create_serial_and_batch_bundle_for_outward = 0
		with self.assertRaises(frappe.ValidationError):
			issues.prepare(self.doc)

	def test_last_issue_must_clear_the_value(self):
		line = frappe._dict(actual_qty=-40, qty_after_transaction=0, stock_value=0, stock_value_difference=-600)
		issues.check_value(line, 0.00002)
		line.stock_value = 75
		with self.assertRaises(frappe.ValidationError):
			issues.check_value(line, 0.00002)

	def test_posted_ledger_must_have_cost_and_quantity(self):
		issues.prepare(self.doc)
		line = frappe._dict(voucher_detail_no="r1", warehouse="W", item_code="B", actual_qty=-24,
			stock_value_difference=-360, qty_after_transaction=40, stock_value=600)
		with patch.object(frappe, "get_all", return_value=[line]) as get:
			issues.check_posting(self.doc)
			for change, value in ((0, 1500), (-900, -243.75), (-300, 660)):
				line.stock_value_difference, line.stock_value = change, value
				with self.assertRaises(frappe.ValidationError):
					issues.check_posting(self.doc)
			get.return_value = []
			with self.assertRaises(frappe.ValidationError):
				issues.check_posting(self.doc)
