from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from controlling import production_cost as cost
from controlling import stock_entry_controller


class TestEarlierIssues(TestCase):
	def setUp(self):
		self.charge = frappe._dict(
			detail="one", s_warehouse="WIP", t_warehouse=None, transfer_qty=20, actual_qty=-20,
			stock_value_difference=-200, expense_account="Adjustment", cost_center="Department",
			posting_date="2026-11-03", posting_time="11:00:00",
		)
		self.order = frappe._dict(qty=50, production_item="Goods", company="A", wip_warehouse="WIP")
		self.fg = frappe._dict(item_code="Goods", is_finished_item=1, cost_center="Department",
			expense_account="Adjustment")
		self.doc = SimpleNamespace(
			items=[self.fg], company="A", purpose="Manufacture", work_order="Order", name="Receipt",
			posting_date="2026-11-04", posting_time="11:00:00", fg_completed_qty=50,
			total_outgoing_value=400, total_incoming_value=600, total_additional_costs=0,
			additional_costs=[], docstatus=1, precision=lambda f: 5, controlling_use_consumption=1,
			meta=SimpleNamespace(has_field=lambda f: True),
		)
		self.doc.get = lambda key: getattr(self.doc, key, None)

	def test_earlier_issue_is_used_exactly_once_and_scrap_is_deducted(self):
		cost.check_receipt(self.doc, self.order, [self.charge])
		with patch.object(cost, "issues", return_value=[self.charge]):
			rate = cost.ProductionStockEntry.get_basic_rate_for_manufactured_item
			self.assertEqual(rate(self.doc, 50, 400), 12)
			self.assertEqual(rate(self.doc, 50, 400), 12)
			self.doc.items.append(frappe._dict(is_scrap_item=1, basic_amount=50))
			self.assertEqual(rate(self.doc, 50, 400), 11)
			self.assertEqual(rate(self.doc, 50, 0), 3)

	def test_missing_duplicate_and_cancelled_issue_values_are_not_accepted(self):
		for rows in ([], [self.charge, self.charge], [self.charge.copy().update(actual_qty=None)],
			[self.charge.copy().update(stock_value_difference=0)], [self.charge.copy().update(actual_qty=-10)]):
			with self.assertRaises(frappe.ValidationError):
				cost.prior_value(rows)

	def test_wrong_dimensions_time_or_amount_cannot_be_capitalized(self):
		for invalid in (dict(cost_center="Other"), dict(expense_account="Other"),
			dict(s_warehouse="Other"), dict(posting_date="2026-11-05")):
			with self.assertRaises(frappe.ValidationError):
				cost.check_receipt(self.doc, self.order, [self.charge.copy().update(invalid)])
		self.doc.total_incoming_value = 400
		with self.assertRaises(frappe.ValidationError):
			cost.check_receipt(self.doc, self.order, [self.charge])
		self.doc.total_incoming_value, self.doc.fg_completed_qty = 600, 20
		with self.assertRaises(frappe.ValidationError):
			cost.check_receipt(self.doc, self.order, [self.charge])

	def test_native_costing_and_disabled_policy_never_double_load(self):
		settings = frappe._dict(material_consumption=1, get_rm_cost_from_consumption_entry=1)
		with (
			patch.object(cost, "enabled", return_value=True) as enabled,
			patch.object(frappe, "get_single", return_value=settings),
			patch.object(cost, "lock_order"),
			patch.object(cost, "issues", return_value=[self.charge]) as get,
		):
			cost.prepare(self.doc)
			self.assertEqual(self.doc.controlling_use_consumption, 0)
			get.assert_not_called()
			settings.get_rm_cost_from_consumption_entry = 0
			cost.prepare(self.doc)
			self.assertEqual(self.doc.controlling_use_consumption, 1)
			enabled.return_value = False
			cost.prepare(self.doc)
			self.assertEqual(self.doc.controlling_use_consumption, 0)

	def test_late_issues_or_cancellation_require_reversing_the_receipt(self):
		self.doc.purpose = cost.CONSUME
		with (
			patch.object(cost, "active", return_value=True),
			patch.object(cost, "lock_order", return_value=self.order),
			patch.object(cost, "receipts", return_value=[frappe._dict(controlling_use_consumption=1)]),
		):
			for method in (cost.protect_consumption, cost.verify):
				with self.assertRaises(frappe.ValidationError):
					method(self.doc)

	def test_disabled_company_never_locks_or_loads_consumption(self):
		with (
			patch.object(cost, "enabled", return_value=False),
			patch.object(frappe, "get_single") as settings,
			patch.object(frappe.db, "exists", return_value=None) as lookup,
			patch.object(cost, "lock_order") as lock,
			patch.object(cost, "receipts") as receipts,
			patch.object(cost, "issues") as issues,
		):
			for purpose in (cost.FINISH, cost.CONSUME):
				self.doc.purpose = purpose
				self.doc.controlling_use_consumption = 1
				cost.prepare(self.doc)
				self.assertEqual(self.doc.controlling_use_consumption, 0)
				cost.verify(self.doc)
				cost.protect_consumption(self.doc)
			self.assertEqual(lookup.call_args.args[1]["controlling_use_consumption"], 1)
			self.assertEqual(lookup.call_args.args[1]["company"], "A")
			self.assertEqual(lookup.call_args.args[1]["work_order"], "Order")
			for method in (settings, lock, receipts, issues):
				method.assert_not_called()

	def test_previous_receipt_is_still_protected_and_repriced_after_opt_out(self):
		with (
			patch.object(cost, "enabled", return_value=False),
			patch.object(frappe.db, "exists", return_value="Prior"),
			patch.object(cost, "lock_order") as lock,
			patch.object(cost, "issues", return_value=[self.charge]),
		):
			rate = cost.ProductionStockEntry.get_basic_rate_for_manufactured_item
			self.assertEqual(rate(self.doc, 50, 400), 12)
			with self.assertRaises(frappe.ValidationError):
				cost.verify(self.doc)
			self.doc.purpose = cost.CONSUME
			for method in (cost.verify, cost.protect_consumption):
				with self.assertRaises(frappe.ValidationError):
					method(self.doc)
			lock.assert_not_called()

	def test_unmarked_receipt_always_delegates_to_erpnext(self):
		receipt = object.__new__(cost.ProductionStockEntry)
		with (
			patch.object(cost.ProductionStockEntry, "get", return_value=0),
			patch.object(cost.StockEntry, "get_basic_rate_for_manufactured_item", return_value=8) as native,
			patch.object(cost, "issues") as issues,
		):
			self.assertEqual(receipt.get_basic_rate_for_manufactured_item(50, 400), 8)
			native.assert_called_once_with(50, 400)
			issues.assert_not_called()

	def test_inactive_native_mode_and_unrelated_entries(self):
		with (
			patch.object(cost, "enabled", return_value=True),
			patch.object(frappe, "get_single", return_value=frappe._dict(
				material_consumption=1, get_rm_cost_from_consumption_entry=1)) as settings,
			patch.object(cost, "has_costed_receipt", return_value=False) as history,
			patch.object(cost, "lock_order") as lock,
		):
			cost.prepare(self.doc)
			cost.verify(self.doc)
			history.assert_called_once()
			settings.reset_mock()
			self.doc.purpose = "Material Transfer for Manufacture"
			cost.prepare(self.doc)
			cost.verify(self.doc)
			cost.protect_consumption(self.doc)
			settings.assert_not_called()
			history.assert_called_once()
			lock.assert_not_called()

	def test_controller_selection_does_not_displace_an_existing_app_or_leak_across_sites(self):
		ours = "controlling.stock_entry_controller.StockEntry"
		other = "custom_app.stock.MyStockEntry"
		with (
			patch.object(frappe, "get_hooks") as hooks,
			patch.object(frappe, "get_attr") as resolve,
		):
			hooks.return_value = {"Stock Entry": [other, ours]}
			self.assertIs(stock_entry_controller.StockEntry, resolve.return_value)
			resolve.assert_called_once_with(other)
			hooks.return_value = {"Stock Entry": [ours]}
			self.assertIs(stock_entry_controller.StockEntry, cost.ProductionStockEntry)
			hooks.return_value = {"Stock Entry": [ours, other]}
			self.assertIs(stock_entry_controller.StockEntry, resolve.return_value)

	def test_activation_checks_controller_and_manufacturing_mode_only_on_enabling(self):
		company = frappe._dict(controlling_cost_prior_issues=0, has_value_changed=Mock(return_value=True))
		settings = frappe._dict(material_consumption=1, get_rm_cost_from_consumption_entry=0)
		with (
			patch("frappe.model.base_document.get_controller", return_value=cost.StockEntry) as controller,
			patch.object(frappe, "get_single", return_value=settings),
		):
			cost.validate_company(company)
			controller.assert_not_called()
			company.controlling_cost_prior_issues = 1
			with self.assertRaises(frappe.ValidationError):
				cost.validate_company(company)
			controller.return_value = cost.ProductionStockEntry
			cost.validate_company(company)
			settings.get_rm_cost_from_consumption_entry = 1
			with self.assertRaises(frappe.ValidationError):
				cost.validate_company(company)
			settings.get_rm_cost_from_consumption_entry = settings.material_consumption = 0
			with self.assertRaises(frappe.ValidationError):
				cost.validate_company(company)
			company.has_value_changed.return_value = False
			cost.validate_company(company)
