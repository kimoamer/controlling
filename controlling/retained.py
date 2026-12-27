"""Cost somebody decided to leave on its cost center: an amount of one account and cost center in one month, with the
reason, on an approved Monthly Cost Allocation.

Three things are told apart. What is free and nobody allocated yet is only left over: any cycle may take it. What waits
for evidence is held by the run itself, see allocation.plan_loading. What is kept here on purpose no cycle takes, until
the decision is released or its sheet is cancelled. It moves nothing: the cost stays where it was posted, in every report."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import fmt_money, getdate

from controlling import coverage

SHEET, TABLE, FIELD = "Monthly Cost Allocation", "Monthly Allocation Retention", "retained"


def in_force(company, from_date, to_date, lock=False, leave_out=None):
	"""Decisions of approved sheets that touch the period. leave_out: a sheet whose own rows are read from itself."""
	share = " lock in share mode" if lock else ""
	# whoever saves a sheet with such rows takes the lock of the Company first, so nobody waits here for a draft
	rows = frappe.db.sql(
		f"""select name, parent document, expense_account account, source_cost_center cost_center, amount, reason
		from `tab{TABLE}` where parenttype = %s and docstatus = 1 and released_on is null and parent != %s
		order by parent, idx{share}""",
		(SHEET, leave_out or ""),
		as_dict=True,
	)
	sheets = rows and {
		row.name: row
		for row in frappe.db.sql(
			f"""select name, from_date, to_date from `tab{SHEET}` where name in %s and docstatus = 1
				and company = %s and from_date <= %s and to_date >= %s order by name{share}""",
			(list({row.document for row in rows}), company, to_date, from_date),
			as_dict=True,
		)
	}
	return [
		row.update(from_date=sheets[row.document].from_date, to_date=sheets[row.document].to_date) or row
		for row in rows
		if row.document in sheets
	]


def of_sheet(doc):
	"""The decisions of this sheet as it is, saved or not."""
	return [
		frappe._dict(
			name=row.name,
			document=doc.name,
			account=row.expense_account,
			cost_center=row.source_cost_center,
			amount=row.amount,
			reason=row.reason,
			from_date=doc.from_date,
			to_date=doc.to_date,
		)
		for row in doc.get(FIELD) or []
		if not row.released_on
	]


def place(decisions, lines, free, units):
	"""({GL Entry: units}, [(decision, units it finds no cost for)]).

	free: {GL Entry: units a run could take}. A decision is about an amount of the month, not about an entry, so where it
	sits is found again at every reading: first on what every cycle may take, then on what belongs to a project or was
	divided in the ledger. It never takes more than the cost of the month comes to."""
	free, out, short = dict(free), defaultdict(int), []
	for decision in decisions:
		start, end = getdate(decision.from_date), getdate(decision.to_date)
		own = sorted(
			(
				line
				for line in lines
				if line.name in free
				and (line.account, line.cost_center) == (decision.account, decision.cost_center)
				and start <= getdate(line.posting_date) <= end
			),
			key=lambda line: (
				line.proof == coverage.SPLIT,
				bool(line.project),
				str(line.posting_date),
				line.name,
			),
		)
		net = sum(free[line.name] for line in own)
		sign = -1 if net < 0 else 1
		wanted = units(decision.amount)
		left = placed = min(wanted, abs(net))
		for line in own:
			part = min(left, max(free[line.name] * sign, 0))
			out[line.name] += part * sign
			free[line.name] -= part * sign
			left -= part
		if wanted > placed:
			short.append((decision, wanted - placed))
	return {name: part for name, part in out.items() if part}, short


def by_day(company, from_date, to_date, cost_centers=None, lock=False):
	"""[{document, account, cost_center, posting_date, amount}]: the decisions by the days their cost was posted on, for
	whoever divides the same ledger by date. The amount is shared over the days by their cost."""
	share = " lock in share mode" if lock else ""
	out = []
	for decision in in_force(company, from_date, to_date, lock):
		if cost_centers and decision.cost_center not in cost_centers:
			continue
		days = frappe.db.sql(
			f"""select posting_date, sum(debit - credit) amount from `tabGL Entry` where company = %s and account = %s
				and cost_center = %s and is_cancelled = 0 and posting_date between %s and %s
			group by posting_date having amount != 0 order by posting_date{share}""",
			(company, decision.account, decision.cost_center, decision.from_date, decision.to_date),
			as_dict=True,
		)
		whole = sum(abs(day.amount) for day in days)
		out += [
			frappe._dict(
				document=decision.document,
				account=decision.account,
				cost_center=decision.cost_center,
				posting_date=day.posting_date,
				amount=decision.amount * abs(day.amount) / whole,
			)
			for day in days
			if getdate(from_date) <= getdate(day.posting_date) <= getdate(to_date)
		]
	return out


def of_period(company, from_date, to_date):
	"""The decisions wholly inside the period, for a report of it."""
	return [
		row
		for row in in_force(company, from_date, to_date)
		if getdate(from_date) <= getdate(row.from_date) and getdate(row.to_date) <= getdate(to_date)
	]


def note(rows, currency):
	"""What a report says of them, or None."""
	if not rows:
		return None
	shown = "; ".join(
		_("{0} of {1} on {2} ({3})").format(
			fmt_money(row["amount"], currency=currency), row["account"], row["cost_center"], row["document"]
		)
		for row in rows[:10]
	)
	more = " …" if len(rows) > 10 else ""
	return _("Left on its cost center on purpose, by an approved decision: {0}.").format(shown + more)
