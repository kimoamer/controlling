"""Optional early batch selection and independent ledger checks on pooled v15 sales."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

from erpnext.stock.doctype.batch.batch import get_available_batches
from erpnext.stock.utils import get_valuation_method

AUTO = "Auto Only"
STRICT = "Enforce Picking Order"


def take(stock, qty, precision):
	"""Consume an ordered, document-local copy of ERPNext's unreserved stock."""
	need = flt(qty, precision)
	chosen = {}
	for batch, balance in stock.items():
		if need <= 0:
			break
		part = min(need, flt(balance, precision))
		if part > 0:
			chosen[batch] = part
			stock[batch] = flt(balance - part, precision)
			need = flt(need - part, precision)
	if need > 0 or not chosen:
		frappe.throw(_("Insufficient available batches. Review the warehouse, posting time and reservations."))
	return chosen


def sale_to_check(doc):
	if doc.docstatus != 1 or cint(doc.get("is_return")) or not doc.company:
		return False
	return doc.doctype == "Delivery Note" or (doc.doctype == "Sales Invoice" and cint(doc.get("update_stock")))


def issue_rows(doc):
	items = {r.name: r for r in doc.items}
	for row in [*doc.items, *(doc.get("packed_items") or [])]:
		parent = items.get(row.get("parent_detail_docname")) or row
		qty = flt(row.qty if row is not parent else row.stock_qty)
		warehouse = row.get("warehouse") or parent.get("warehouse")
		if qty > 0 and warehouse and row.item_code and not row.get("target_warehouse"):
			yield row, parent, qty, warehouse


def batch_only(code):
	item = frappe.get_cached_value("Item", code, ["is_stock_item", "has_batch_no", "has_serial_no"], as_dict=True)
	return item and item.is_stock_item and item.has_batch_no and not item.has_serial_no


def prepare(doc, method=None):
	# on_update on submit: voucher and line IDs exist, but ERPNext has not yet made SLEs.
	doc.flags.pop("controlling_batch_issues", None)
	if not sale_to_check(doc):
		return
	check = cint(frappe.get_cached_value("Company", doc.company, "controlling_guard_batch_issues"))
	mode = frappe.get_cached_value("Company", doc.company, "controlling_batch_picking")
	pick = mode in (AUTO, STRICT)
	if not check and not pick:
		return
	settings = frappe.get_cached_doc("Stock Settings")
	if not settings.do_not_use_batchwise_valuation:
		return

	watch = defaultdict(float)
	groups = defaultdict(list)
	for row, parent, qty, warehouse in issue_rows(doc):
		code = row.item_code
		if not batch_only(code) or get_valuation_method(code) != "Moving Average":
			continue
		if check:
			watch[(parent.name, code, warehouse)] += qty
		if pick:
			groups[(code, warehouse)].append((row, parent, qty))
	for (code, warehouse), lines in groups.items():
		pick_batches(doc, settings, mode, code, warehouse, lines)
	if watch:
		doc.flags.controlling_batch_issues = dict(watch)


def assigned(parent, code, warehouse):
	if parent.get("pick_list_item"):
		return True
	detail = parent.get("so_detail") or parent.get("sales_order_item")
	return detail and frappe.db.exists("Stock Reservation Entry", {
		"docstatus": 1, "item_code": code, "warehouse": warehouse,
		"voucher_type": "Sales Order", "voucher_detail_no": detail,
		"reservation_based_on": "Serial and Batch", "status": ("not in", ["Delivered", "Cancelled"]),
	})


def pick_batches(doc, settings, mode, code, warehouse, lines):
	auto = settings.auto_create_serial_and_batch_bundle_for_outward
	if mode == AUTO and not auto:
		return
	candidates = []
	for row, parent, qty in lines:
		fixed = row.get("serial_and_batch_bundle") or row.get("batch_no")
		# Leave the whole item/warehouse to ERPNext for mixed assignments. An early
		# pick on an empty line must not consume a later row's explicit batch.
		if mode == AUTO and fixed:
			return
		if assigned(parent, code, warehouse):
			if mode == AUTO:
				return
			if not fixed:
				frappe.throw(_("Row {0}: select the assigned batches before submission.").format(row.idx))
			continue
		candidates.append((row, parent, qty, fixed))
	if not candidates:
		return

	precision = frappe.get_precision("Stock Ledger Entry", "actual_qty")
	stock = get_available_batches(frappe._dict(
		item_code=code, warehouse=warehouse, posting_date=doc.posting_date,
		posting_time=doc.posting_time, based_on=settings.pick_serial_and_batch_based_on, qty=0,
	))
	for row, parent, qty, fixed in candidates:
		chosen = take(stock, qty, precision)
		if fixed:
			check_choice(row, chosen, qty, precision)
			continue
		if not auto:
			frappe.throw(_("Row {0}: select a batch or bundle before submission.").format(row.idx))
		# Supply stock units, even if the sales UOM differs. Never write ledger values.
		doc.create_serial_batch_bundle({
			"voucher_type": doc.doctype, "voucher_no": doc.name, "voucher_detail_no": parent.name,
			"item_code": code, "warehouse": warehouse, "company": doc.company, "qty": qty,
			"posting_date": doc.posting_date, "posting_time": doc.posting_time,
			"type_of_transaction": "Outward", "batches": chosen, "do_not_submit": True,
		}, row)


def check_choice(row, chosen, qty, precision):
	if row.get("serial_and_batch_bundle"):
		assigned = defaultdict(float)
		for entry in frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle).entries:
			assigned[entry.batch_no] += abs(flt(entry.qty))
		actual = {batch: flt(q, precision) for batch, q in assigned.items()}
	else:
		actual = {row.batch_no: flt(qty, precision)}
	if actual != chosen:
		frappe.throw(
			_("Row {0}: selected batches differ from the stock picking order. "
				"Review available batches or split the line by batch.").format(row.idx)
		)


def check_posting(doc, method=None):
	"""Still inside the submit transaction: raising here rolls back both stock and GL."""
	watch = doc.flags.get("controlling_batch_issues")
	if not watch:
		return
	issued = defaultdict(float)
	digits = frappe.get_precision("Stock Ledger Entry", "stock_value_difference")
	tolerance = 2 * 10 ** -(digits if digits is not None else 2)
	for sle in frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": doc.doctype, "voucher_no": doc.name, "is_cancelled": 0, "actual_qty": ("<", 0)},
		fields=["voucher_detail_no", "item_code", "warehouse", "actual_qty", "stock_value_difference",
			"qty_after_transaction", "stock_value"],
	):
		key = (sle.voucher_detail_no, sle.item_code, sle.warehouse)
		if key in watch:
			check_value(sle, tolerance)
			issued[key] -= flt(sle.actual_qty)
	precision = frappe.get_precision("Stock Ledger Entry", "actual_qty")
	if any(flt(issued[key] - qty, precision) for key, qty in watch.items()):
		frappe.throw(_("The submitted batch quantities do not match the stock ledger."))


def check_value(sle, tolerance):
	"""A pooled issue must preserve the average of the stock left on hand."""
	change = flt(sle.stock_value_difference)
	remaining = flt(sle.qty_after_transaction)
	balance = flt(sle.stock_value)
	if change >= 0 or balance < -tolerance:
		frappe.throw(_("A pooled batch issue has no cost or leaves negative stock value. Review valuation."))
	if remaining < 0 or (remaining == 0 and abs(balance) > tolerance):
		frappe.throw(_("Review the remaining quantity and value after this pooled batch issue."))
	previous_qty = remaining - flt(sle.actual_qty)
	if remaining > 0 and previous_qty > 0:
		expected = (balance - change) * flt(sle.actual_qty) / previous_qty
		if abs(change - expected) > tolerance:
			frappe.throw(_("This issue would change the pooled average rate. Review batch costs before posting."))
