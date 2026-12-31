"""Server-side checks on sales lines and on optional Revenue Budget snapshots."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from controlling import selling_centers as centers


class TestSellingCenters(TestCase):
	def setUp(self):
		self.strict = False
		self.originals = []
		self.items = [
			frappe._dict(name="T", brand="Tea"),
			frappe._dict(name="C", brand="Coffee"),
			frappe._dict(name="N", brand=None),
			frappe._dict(name="U", brand="Other"),
		]
		self.rules = [
			frappe._dict(parent="Tea", selling_cost_center="Sales A"),
			frappe._dict(parent="Coffee", selling_cost_center="Sales A"),
		]
		self.doc = SimpleNamespace(
			doctype="Sales Invoice", company="A", customer="Buyer", flags=frappe._dict(),
			items=[frappe._dict(idx=1, item_code="T", brand="Other", cost_center="Sales A")],
		)
		self.doc.get = lambda key: getattr(self.doc, key, None)
		for p in (
			patch.object(frappe, "get_all", side_effect=self.read),
			patch.object(frappe, "get_cached_value", side_effect=lambda *args: self.strict),
		):
			p.start()
			self.addCleanup(p.stop)

	def read(self, kind, filters, fields):
		if kind == "Item":
			return self.items
		if kind == "Item Default":
			self.assertEqual(filters["company"], "A")
			self.assertEqual(filters["parenttype"], "Brand")
			self.assertEqual(filters["parentfield"], "brand_defaults")
			return self.rules
		self.assertEqual(filters["parent"], "Original")
		return self.originals

	def test_wrong_center_and_row_brand_cannot_override_item(self):
		for kind in ("Sales Order", "Sales Invoice", "POS Invoice", "Delivery Note"):
			self.doc.doctype = kind
			for center in ("Sales B", None):
				self.doc.items[0].cost_center = center
				with self.subTest(kind=kind, center=center), self.assertRaises(frappe.ValidationError):
					centers.validate(self.doc)

	def test_two_brands_can_share_a_center(self):
		self.doc.items.append(frappe._dict(idx=2, item_code="C", cost_center="Sales A"))
		centers.validate(self.doc)
		self.doc.items[1].cost_center = "Sales B"
		with self.assertRaises(frappe.ValidationError):
			centers.validate(self.doc)

	def test_conflicting_defaults_are_not_resolved_by_order(self):
		self.rules.append(frappe._dict(parent="Tea", selling_cost_center="Sales B"))
		with self.assertRaises(frappe.ValidationError):
			centers.validate(self.doc)

	def test_optional_and_required_mapping(self):
		for code in ("N", "U"):
			self.doc.items[0].item_code = code
			self.strict = False
			centers.validate(self.doc)
			self.strict = True
			with self.assertRaises(frappe.ValidationError):
				centers.validate(self.doc)

	def test_return_preserves_the_source_center_after_a_mapping_change(self):
		self.doc.is_return = 1
		self.doc.return_against = "Original"
		self.doc.items[0].sales_invoice_item = "line"
		self.originals = [frappe._dict(name="line", item_code="T", cost_center="Sales A")]
		self.rules[0].selling_cost_center = "Sales B"
		with patch.object(frappe.db, "exists", return_value=True):
			centers.validate(self.doc)
			self.doc.items[0].cost_center = "Sales B"
			with self.assertRaises(frappe.ValidationError):
				centers.validate(self.doc)

	def test_budget_keeps_snapshot_but_checks_replacements(self):
		self.doc.doctype = centers.BUDGET
		row = self.doc.items[0]
		row.product_cost_center = "Old Center"
		self.doc.docstatus = 0
		centers.validate(self.doc)
		self.doc.docstatus = 1
		with self.assertRaises(frappe.ValidationError):
			centers.validate(self.doc)
		self.doc.flags.revision_application = True
		self.doc.supersedes = "Original"
		self.originals = [frappe._dict(name="old", item_code="T", product_cost_center="Old Center")]
		row.previous_row = "old"
		with patch.object(frappe.db, "exists", return_value=True):
			centers.validate(self.doc)
			row.item_code = "C"
			with self.assertRaises(frappe.ValidationError):
				centers.validate(self.doc)

	def test_linked_delivery_return_restores_only_blank_or_default(self):
		self.doc.doctype = "Delivery Note"
		self.doc.is_return = 1
		self.doc.return_against = "Original"
		row = self.doc.items[0]
		row.dn_detail = "source"
		self.originals = [frappe._dict(name="source", item_code="T", cost_center="Historic")]
		with (
			patch.object(frappe.db, "exists", return_value=True),
			patch.object(frappe, "get_cached_value", side_effect=lambda dt, name, field:
				1 if field == "controlling_restore_delivery_center" else "Administrative"),
		):
			for previous in ("", "Administrative", "Historic"):
				row.cost_center = previous
				centers.restore_delivery_centers(self.doc)
				centers.validate(self.doc)
				self.assertEqual(row.cost_center, "Historic")
			row.cost_center = "Other"
			centers.restore_delivery_centers(self.doc)
			with self.assertRaises(frappe.ValidationError):
				centers.validate(self.doc)
			for bad, code in (("source", "C"), ("missing", "T"), (None, "T")):
				row.dn_detail, row.item_code = bad, code
				with self.assertRaises(frappe.ValidationError):
					centers.restore_delivery_centers(self.doc)

	def test_restore_is_opt_in_and_keeps_original_validation(self):
		self.doc.doctype = "Delivery Note"
		self.doc.is_return = 1
		self.doc.return_against = "Original"
		row = self.doc.items[0]
		row.dn_detail = "source"
		row.cost_center = "Administrative"
		self.originals = [frappe._dict(name="source", item_code="T", cost_center="Historic")]
		with patch.object(frappe.db, "exists", return_value=True) as lookup:
			centers.restore_delivery_centers(self.doc)
			lookup.assert_not_called()
			self.assertEqual(row.cost_center, "Administrative")
			with self.assertRaises(frappe.ValidationError):
				centers.validate(self.doc)
			row.cost_center = "Historic"
			centers.validate(self.doc)

	def test_unlinked_delivery_keeps_existing_brand_checks(self):
		self.doc.doctype = "Delivery Note"
		self.doc.is_return = 1
		self.doc.items[0].cost_center = "Wrong"
		centers.restore_delivery_centers(self.doc)
		with self.assertRaises(frappe.ValidationError):
			centers.validate(self.doc)
