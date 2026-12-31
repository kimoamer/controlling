from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from controlling import batch_issues as issues


class TestPooledBatches(TestCase):
	def setUp(self):
		self.options = {"controlling_guard_batch_issues": 1, "controlling_batch_picking": issues.STRICT}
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
			patch.object(frappe, "get_cached_value", side_effect=lambda dt, company, key: self.options.get(key)),
			patch.object(frappe, "get_cached_doc", return_value=self.settings),
			patch.object(frappe, "get_precision", return_value=5),
			patch.object(issues, "get_valuation_method", return_value="Moving Average"),
			patch.object(issues, "batch_only", return_value=True),
			patch.object(issues, "get_available_batches", return_value={"B1": 14, "B2": 50}),
		):
			p.start()
			self.addCleanup(p.stop)

	def test_missing_or_off_settings_leave_posting_to_erpnext(self):
		with patch.object(frappe, "get_all") as ledger, patch.object(frappe, "get_cached_doc") as stock:
			for mode in (None, "ERPNext", "Unknown"):
				self.doc.flags.controlling_batch_issues = {"stale": 123}
				self.options = {"controlling_batch_picking": mode}
				issues.prepare(self.doc)
				issues.check_posting(self.doc)
				self.assertNotIn("controlling_batch_issues", self.doc.flags)
			stock.assert_not_called()
			ledger.assert_not_called()
			self.doc.create_serial_batch_bundle.assert_not_called()

	def test_check_only_does_not_enforce_order_or_touch_reservations(self):
		self.options = {"controlling_guard_batch_issues": 1}
		self.row.batch_no, self.row.so_detail = "B2", "SO row"
		with (
			patch.object(frappe.db, "exists") as reserved,
			patch.object(issues, "get_available_batches") as available,
			patch.object(frappe, "get_all", return_value=[]),
		):
			issues.prepare(self.doc)
			self.assertEqual(self.row.batch_no, "B2")
			self.doc.create_serial_batch_bundle.assert_not_called()
			available.assert_not_called()
			reserved.assert_not_called()
			with self.assertRaises(frappe.ValidationError):
				issues.check_posting(self.doc)

	def test_auto_only_can_pick_without_a_ledger_check(self):
		self.options = {"controlling_batch_picking": issues.AUTO}
		with patch.object(frappe, "get_all") as ledger:
			issues.prepare(self.doc)
			issues.check_posting(self.doc)
			self.doc.create_serial_batch_bundle.assert_called_once()
			ledger.assert_not_called()

	def test_auto_only_leaves_mixed_rows_pick_lists_and_reservations_alone(self):
		self.options["controlling_batch_picking"] = issues.AUTO
		with patch.object(frappe.db, "exists", return_value=True) as reserved:
			for preset in ({"batch_no": "B2"}, {"serial_and_batch_bundle": "manual"},
				{"pick_list_item": "PL"}, {"so_detail": "SO row"}):
				second = self.row.copy().update(name="r2", idx=2).update(preset)
				self.doc.items = [self.row, second]
				issues.prepare(self.doc)
				self.assertEqual(len(self.doc.flags.controlling_batch_issues), 2)
			self.assertEqual(reserved.call_args.args[1]["voucher_detail_no"], "SO row")
		issues.get_available_batches.assert_not_called()
		self.doc.create_serial_batch_bundle.assert_not_called()

	def test_auto_only_respects_disabled_auto_creation_and_separate_warehouses(self):
		self.options["controlling_batch_picking"] = issues.AUTO
		self.settings.auto_create_serial_and_batch_bundle_for_outward = 0
		issues.prepare(self.doc)
		self.doc.create_serial_batch_bundle.assert_not_called()
		self.settings.auto_create_serial_and_batch_bundle_for_outward = 1
		self.doc.items.append(self.row.copy().update(name="r2", idx=2, warehouse="Other", batch_no="B2"))
		issues.prepare(self.doc)
		self.doc.create_serial_batch_bundle.assert_called_once()
		self.assertEqual(self.doc.create_serial_batch_bundle.call_args.args[0]["warehouse"], "W")

	def test_settings_are_isolated_per_company(self):
		with patch.object(frappe, "get_cached_value",
			side_effect=lambda dt, name, field: self.options.get(field) if name == "A" else None):
			issues.prepare(self.doc)
			self.assertTrue(self.doc.flags.controlling_batch_issues)
			self.doc.company = "B"
			issues.prepare(self.doc)
			self.assertNotIn("controlling_batch_issues", self.doc.flags)
			self.doc.create_serial_batch_bundle.assert_called_once()

	def test_auto_only_still_checks_zero_cost_on_a_manual_batch(self):
		self.options["controlling_batch_picking"] = issues.AUTO
		self.row.batch_no = "B2"
		issues.prepare(self.doc)
		self.doc.create_serial_batch_bundle.assert_not_called()
		line = frappe._dict(voucher_detail_no="r1", warehouse="W", item_code="B", actual_qty=-24,
			stock_value_difference=0, qty_after_transaction=40, stock_value=960)
		with patch.object(frappe, "get_all", return_value=[line]), self.assertRaises(frappe.ValidationError):
			issues.check_posting(self.doc)

	def test_non_pooled_stock_is_untouched_in_both_picking_modes(self):
		for mode in (issues.AUTO, issues.STRICT):
			self.options["controlling_batch_picking"] = mode
			self.settings.do_not_use_batchwise_valuation = 0
			issues.prepare(self.doc)
			self.assertNotIn("controlling_batch_issues", self.doc.flags)
			self.settings.do_not_use_batchwise_valuation = 1
			with patch.object(issues, "get_valuation_method", return_value="FIFO"):
				issues.prepare(self.doc)
			self.assertNotIn("controlling_batch_issues", self.doc.flags)
		self.doc.create_serial_batch_bundle.assert_not_called()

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
