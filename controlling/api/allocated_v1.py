"""Which cost of the ledger is already given to somebody here, for an app that divides the same ledger. A contract of its
own, called on the server only: it says no more than is needed to leave that cost alone, and changes nothing."""

import hashlib

import frappe

from controlling import management_lines, retained, settled
from controlling.settlement import SETTLEMENT

SCHEMA = "controlling.allocated.v1"
RUN, LINK, KEPT = "Allocation Run", "Sales Cost Link", retained.SHEET


def read_allocated(company, from_date, to_date, cost_centers=None, lock=False):
	"""[{schema_version, company, kind, document, reference, account, cost_center, posting_date, amount}] of the period,
	by the date and the cost center the cost was posted with.

	kind: Allocation Run, one in effect that moved the cost; Sales Cost Link, a cost that belongs to a sale; Monthly Cost
	Allocation, an approved one that leaves the cost where it is on purpose, by the days the cost was posted on; Production Cost
	Settlement, an approved one that gave the cost to the goods it was spent on, or keeps it for the period. What a run
	only left where it is was given to nobody. document and amount are None for whoever may not read it; reference tells it apart.
	lock: what is committed now, not what this transaction first saw. Whoever locks takes the lock of the Company first."""
	centers = tuple(cost_centers) if cost_centers is not None else None
	if centers == ():
		return []
	share = " lock in share mode" if lock else ""
	values = {"company": company, "from": from_date, "to": to_date, "centers": centers}
	kept = retained.by_day(company, from_date, to_date, centers, lock)
	rows = [
		*moved(values, share),
		*linked(values, share),
		*(frappe._dict(kind=KEPT, **row) for row in kept),
		*(
			frappe._dict(kind=SETTLEMENT, **row)
			for row in settled.by_day(company, from_date, to_date, centers, lock)
		),
	]
	seen = {}
	out = []
	for row in rows:
		key = row.kind, row.document
		if key not in seen:
			seen[key] = bool(frappe.has_permission(row.kind, "read", doc=row.document))
		out.append(
			{
				"schema_version": SCHEMA,
				"company": company,
				**row,
				"document": row.document if seen[key] else None,
				"amount": row.amount if seen[key] else None,
				"reference": hashlib.sha256(row.document.encode()).hexdigest()[:12],
			}
		)
	return out


def moved(values, share):
	# the runs by name, from their lines: see management_lines.history
	where = "and l.origin_cost_center in %(centers)s" if values["centers"] else ""
	rows = frappe.db.sql(
		f"""select l.allocation_run document, l.account, l.origin_cost_center cost_center, l.posting_date,
			sum(-l.amount) amount
		from `tab{management_lines.LINE}` l
		where l.company = %(company)s and l.posting_date between %(from)s and %(to)s
			and ifnull(l.gl_entry, '') != '' and l.amount != 0 {where}
		group by l.allocation_run, l.account, l.origin_cost_center, l.posting_date{share}""",
		values,
		as_dict=True,
	)
	names = {row.document for row in rows}
	applied = names and set(
		frappe.db.sql_list(
			f"select name from `tab{RUN}` where name in %s and docstatus = 1 order by name{share}", (names,)
		)
	)
	return [frappe._dict(kind=RUN, **row) for row in rows if row.document in applied]


def linked(values, share):
	where = (
		"and coalesce(pr.cost_center, p.cost_center, jr.cost_center) in %(centers)s"
		if values["centers"]
		else ""
	)
	return [
		frappe._dict(kind=LINK, **row)
		for row in frappe.db.sql(
			f"""select l.name document, l.account, coalesce(pr.cost_center, p.cost_center, jr.cost_center) cost_center,
				coalesce(p.posting_date, j.posting_date) posting_date, l.amount * l.share / 100 amount
			from `tab{LINK}` l
			left join `tabPurchase Invoice` p on l.source_type = 'Purchase Invoice' and p.name = l.source
			left join `tabPurchase Invoice Item` pr on pr.name = l.source_row and pr.parent = p.name
			left join `tabJournal Entry` j on l.source_type = 'Journal Entry' and j.name = l.source
			left join `tabJournal Entry Account` jr on jr.name = l.source_row and jr.parent = j.name
			where l.company = %(company)s and coalesce(p.docstatus, j.docstatus) = 1
				and coalesce(p.posting_date, j.posting_date) between %(from)s and %(to)s {where}
			order by l.name{share}""",
			values,
			as_dict=True,
		)
	]
