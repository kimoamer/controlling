"""The cost that stock entries put on goods as Additional Costs, and what proves where it came from.

ERPNext marks the cost of an operation on the row itself. A cost a person entered has no mark: it is proven by an
approved Loading Evidence, which names the account and the cost center where it was first posted, or it is not
proven. Nothing is guessed from the name of the account or the text of the row."""

import json
from collections import defaultdict

import frappe
from frappe.utils import flt

MARKED, APPROVED, PART, UNPROVEN = "Operation Mark", "Approved Evidence", "Partly Proven", "Not Proven"
MARKS = ("has_operating_cost", "has_corrective_cost")


def has(field):
	"""Whether the additional costs of this ERPNext have the column. v15.62.0 has neither has_operating_cost nor
	operation_id; what a person proved is read all the same."""
	return frappe.db.has_column("Landed Cost Taxes and Charges", field)


def marks():
	"""The condition of a row `c` that ERPNext marked, for the columns this version has."""
	return " or ".join(f"ifnull(c.{field}, 0) = 1" for field in MARKS if has(field)) or "0"


def approved(vouchers, company=None):
	"""Rows of the approved evidence for stock entries that still stand, of the company alone when one is given:
	voucher, cost_row, loading_account, account, center, component, amount. A cost ERPNext marked proves itself, so no
	evidence is read for it."""
	names = sorted(vouchers)
	out = []
	for start in range(0, len(names), 1000):
		out += frappe.db.sql(
			f"""select r.stock_entry voucher, r.cost_row, c.expense_account loading_account, r.expense_account account,
				r.cost_center center, r.component, r.amount, r.parent evidence
			from `tabLoading Evidence Row` r join `tabStock Entry` s on s.name = r.stock_entry and s.docstatus = 1
			join `tabLanded Cost Taxes and Charges` c on c.name = r.cost_row and c.parent = s.name
			where r.docstatus = 1 and r.stock_entry in %(names)s and not ({marks()})
				and (%(company)s is null or s.company = %(company)s)
			order by r.stock_entry, r.cost_row, r.idx""",
			{"names": names[start : start + 1000], "company": company},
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


def unread(lines, company, from_date, to_date):
	"""The rows of cost_rows, credited on one of the ledger lines, that nobody can say the origin of: a cost a person
	entered that no evidence proves in full, or one ERPNext marked in a version that does not tell its operation.
	`left` is how much of the row that is, `credits` the names of the lines."""
	posted = defaultdict(set)
	for line in lines:
		if line.voucher_type == "Stock Entry":
			posted[line.voucher_no, line.account].add(line.name)
	out = []
	for row in cost_rows(company, from_date, to_date) if posted else ():
		row.left = row.amount - row.proven
		row.credits = posted.get((row.stock_entry, row.loading_account))
		if row.credits and row.left > 0.004 and not (row.marked and has("operation_id")):
			out.append(row)
	return out


def entries_of(record):
	"""The stock entries whose loading an applied run counted, of its field loading_met."""
	found = json.loads(record or "null")
	if not found:
		return set()
	rows = (found.get("met") or []) + (found.get("loading") or []) if isinstance(found, dict) else found
	return {row[0] for row in rows}
