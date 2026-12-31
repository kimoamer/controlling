"""Value a single final receipt from WIP after separate material issues on early v15."""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, get_time

from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

CONSUME = "Material Consumption for Manufacture"
FINISH = "Manufacture"


def enabled(company):
	return cint(frappe.get_cached_value("Company", company, "controlling_cost_prior_issues"))


def lock_order(doc):
	order = frappe.db.get_value(
		"Work Order", doc.work_order, ["company", "qty", "wip_warehouse", "production_item"],
		as_dict=True, for_update=True,
	)
	if not order or order.company != doc.company:
		frappe.throw(_("Check the work order and company."))
	return order


def receipts(doc):
	return frappe.db.sql(
		"""select name, controlling_use_consumption from `tabStock Entry`
		where work_order=%s and company=%s and purpose='Manufacture' and docstatus=1
		and name != %s for update""",
		(doc.work_order, doc.company, doc.name or ""), as_dict=True,
	)


def issues(doc, *, lock=False):
	# Use live stock values. Draft/cancelled consumption, transfers and other
	# companies or work orders cannot contribute. Missing ledger rows are errors.
	return frappe.db.sql(
		"""select s.name as voucher, s.posting_date, s.posting_time, d.name as detail,
			d.s_warehouse, d.t_warehouse, d.transfer_qty, d.expense_account, d.cost_center,
			l.actual_qty, l.stock_value_difference
		from `tabStock Entry` s
		join `tabStock Entry Detail` d on d.parent=s.name and d.parenttype='Stock Entry'
		left join `tabStock Ledger Entry` l on l.voucher_type='Stock Entry' and l.voucher_no=s.name
			and l.voucher_detail_no=d.name and l.company=s.company and l.is_cancelled=0
			and l.warehouse=d.s_warehouse and l.item_code=d.item_code
		where s.work_order=%s and s.company=%s and s.purpose=%s and s.docstatus=1
		order by s.name, d.idx""" + (" for update" if lock else ""),
		(doc.work_order, doc.company, CONSUME), as_dict=True,
	)


def prior_value(rows):
	seen = set()
	value = 0.0
	for row in rows:
		if (
			row.detail in seen or row.t_warehouse or not row.s_warehouse
			or flt(row.actual_qty) >= 0 or flt(flt(row.actual_qty) + flt(row.transfer_qty), 8)
			or row.stock_value_difference is None or row.stock_value_difference > 0
		):
			frappe.throw(_("Review the quantities and stock ledger of the earlier consumption entries."))
		seen.add(row.detail)
		value -= flt(row.stock_value_difference)
	if not seen or value <= 0:
		frappe.throw(_("No positive stock cost found for earlier consumption."))
	return value


def prepare(doc, method=None):
	# Stamp from server-side data. Never apply a new policy to a historic receipt during a repost.
	doc.controlling_use_consumption = 0
	if not doc.work_order or doc.purpose not in (FINISH, CONSUME):
		return
	if not enabled(doc.company):
		return
	settings = frappe.get_single("Manufacturing Settings")
	if not settings.material_consumption or settings.get_rm_cost_from_consumption_entry:
		return  # ERPNext already has its own full-consumption path.
	submitting = doc.docstatus == 1
	if submitting:
		lock_order(doc)
	if doc.purpose == FINISH and issues(doc, lock=submitting):
		doc.controlling_use_consumption = 1


class ProductionStockEntry(StockEntry):
	def get_basic_rate_for_manufactured_item(self, finished_item_qty, outgoing_items_cost=0):
		if not cint(self.get("controlling_use_consumption")):
			return super().get_basic_rate_for_manufactured_item(finished_item_qty, outgoing_items_cost)
		consumed = prior_value(issues(self))
		scrap = sum(flt(r.basic_amount) for r in self.items if r.is_scrap_item)
		material = flt(outgoing_items_cost) + consumed - scrap
		if material <= 0 or flt(finished_item_qty) <= 0:
			frappe.throw(_("Check the finished quantity, scrap value and material cost."))
		return material / finished_item_qty


def check_receipt(doc, order, rows):
	"""Only an unambiguous final receipt may clear the original adjustment account."""
	finished = [r for r in doc.items if r.is_finished_item]
	precision = doc.precision("fg_completed_qty")
	if (
		len(finished) != 1 or finished[0].item_code != order.production_item
		or flt(flt(doc.fg_completed_qty) - flt(order.qty), precision) or not order.wip_warehouse
		or finished[0].set_basic_rate_manually or finished[0].allow_zero_valuation_rate
	):
		frappe.throw(_("Separate consumption needs one full, automatically valued final receipt from WIP."))
	target = finished[0]
	posting = getdate(doc.posting_date), get_time(doc.posting_time)
	for row in rows:
		if (getdate(row.posting_date), get_time(row.posting_time)) > posting:
			frappe.throw(_("A material consumption entry is later than the final receipt."))
		if (
			row.s_warehouse != order.wip_warehouse or row.expense_account != target.expense_account
			or row.cost_center != target.cost_center
		):
			frappe.throw(_("Check WIP, the adjustment account and cost center against earlier consumption."))
	if any(c.expense_account == target.expense_account for c in doc.additional_costs):
		frappe.throw(_("Do not also enter the earlier material adjustment as an additional cost."))
	expected = flt(doc.total_outgoing_value) + prior_value(rows) + flt(doc.total_additional_costs)
	if flt(flt(doc.total_incoming_value) - expected, doc.precision("total_incoming_value")):
		frappe.throw(_("The finished goods and scrap do not include the full cost of consumed materials."))


def verify(doc, method=None):
	if doc.purpose not in (FINISH, CONSUME) or not doc.work_order:
		return
	if not doc.meta.has_field("controlling_use_consumption"):
		return
	order = lock_order(doc)
	previous = receipts(doc)
	if any(cint(r.controlling_use_consumption) for r in previous):
		frappe.throw(_("Reverse the final manufacture receipt before changing this work order's consumption."))
	if not enabled(doc.company):
		return
	settings = frappe.get_single("Manufacturing Settings")
	if not settings.material_consumption or settings.get_rm_cost_from_consumption_entry:
		return
	if doc.purpose == CONSUME:
		if previous:
			frappe.throw(_("Separate material issues must precede the single final receipt."))
		return
	rows = issues(doc, lock=True)
	if not rows and not doc.controlling_use_consumption:
		return
	if previous or not doc.controlling_use_consumption or not isinstance(doc, ProductionStockEntry):
		frappe.throw(_("Check the prior receipts and the Stock Entry controller before finishing."))
	check_receipt(doc, order, rows)


def protect_consumption(doc, method=None):
	if doc.purpose == CONSUME and doc.work_order and doc.meta.has_field("controlling_use_consumption"):
		lock_order(doc)
		if any(cint(r.controlling_use_consumption) for r in receipts(doc)):
			frappe.throw(_("Cancel the final manufacture receipt before cancelling its material consumption."))
