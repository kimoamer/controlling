"""The cost that stock entries put on goods as Additional Costs, and what proves where it came from.

ERPNext marks the cost of an operation on the row itself. A cost a person entered has no mark: it is proven by an
approved Loading Evidence, which names the account and the cost center where it was first posted, or it is not
proven. Nothing is guessed from the name of the account or the text of the row."""

import json

import frappe
from frappe.utils import flt

MARKED, APPROVED, PART, UNPROVEN = "Operation Mark", "Approved Evidence", "Partly Proven", "Not Proven"
MARKS = ("has_operating_cost", "has_corrective_cost")


def marks():
	"""The condition of a row `c` that ERPNext marked, for the columns this version has."""
	meta = frappe.get_meta("Landed Cost Taxes and Charges")
	return " or ".join(f"ifnull(c.{field}, 0) = 1" for field in MARKS if meta.has_field(field)) or "0"


def approved(vouchers, company=None):
	"""Rows of the approved evidence for stock entries that still stand: voucher, cost_row, loading_account, account,
	center, component, amount."""
	names = sorted(vouchers)
	out = []
	for start in range(0, len(names), 1000):
		out += frappe.db.sql(
			"""select r.stock_entry voucher, r.cost_row, c.expense_account loading_account, r.expense_account account,
				r.cost_center center, r.component, r.amount, r.parent evidence
			from `tabLoading Evidence Row` r join `tabStock Entry` s on s.name = r.stock_entry and s.docstatus = 1
			join `tabLanded Cost Taxes and Charges` c on c.name = r.cost_row and c.parent = s.name
			where r.docstatus = 1 and r.stock_entry in %s order by r.stock_entry, r.cost_row, r.idx""",
			(names[start : start + 1000],),
			as_dict=True,
		)
	return out


def cost_rows(company, from_date, to_date):
	"""Every additional cost on goods made in the dates, positive, with its creditor and how it is proven."""
	rows = frappe.db.sql(
		f"""select s.name stock_entry, s.posting_date, s.work_order, c.name cost_row, c.idx, c.description,
			c.expense_account loading_account, c.base_amount amount, ({marks()}) marked,
			(select group_concat(distinct d.item_code) from `tabStock Entry Detail` d
				where d.parent = s.name and d.is_finished_item = 1) item_code,
			(select group_concat(distinct d.batch_no) from `tabStock Entry Detail` d
				where d.parent = s.name and d.is_finished_item = 1) batch_no,
			(select ifnull(sum(r.amount), 0) from `tabLoading Evidence Row` r
				where r.cost_row = c.name and r.docstatus = 1) proven
		from `tabLanded Cost Taxes and Charges` c join `tabStock Entry` s on s.name = c.parent
		where c.parenttype = 'Stock Entry' and s.docstatus = 1 and s.company = %s
			and s.purpose in ('Manufacture', 'Repack') and s.posting_date between %s and %s
		order by s.posting_date, s.name, c.idx""",
		(company, from_date, to_date),
		as_dict=True,
	)
	for row in rows:
		row.amount, row.proven = flt(row.amount), flt(row.proven)
		for field in (
			"item_code",
			"batch_no",
		):  # a link holds one name; an entry that made two items has none
			if (
				row[field]
				and "," in row[field]
				and not frappe.db.exists("Item" if field == "item_code" else "Batch", row[field])
			):
				row[field] = None
		left = row.amount - row.proven
		row.status = (
			MARKED if row.marked else UNPROVEN if not row.proven else PART if left > 0.004 else APPROVED
		)
	return rows


def entries_of(record):
	"""The stock entries whose loading an applied run counted, of its field loading_met."""
	found = json.loads(record or "null")
	if not found:
		return set()
	rows = (found.get("met") or []) + (found.get("loading") or []) if isinstance(found, dict) else found
	return {row[0] for row in rows}
