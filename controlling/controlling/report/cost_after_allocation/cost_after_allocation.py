# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""The ledger by cost center, the operating cost loaded on goods by department, what applied allocation runs
moved, and the result.

Moves add up to zero, so the totals of the ledger and of the result are the same."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

from controlling import (
	allocation,
	capabilities,
	coverage,
	loading,
	permissions,
	production,
	profitability,
	retained,
)
from controlling.controlling.report.cost_center_and_statement_coverage.cost_center_and_statement_coverage import (
	column,
	money,
)

BY_ACCOUNT, BY_BENEFICIARY = "Cost Centers and Accounts", "Beneficiaries"


def execute(filters=None):
	permissions.refuse_unnamed(ledger=True)
	filters = frappe._dict(filters or {})
	data = coverage.read(
		{
			"company": filters.company,
			"from_date": filters.from_date,
			"to_date": filters.to_date,
			"statement": filters.statement,
			"mapping": 0,
			"own_customers": 1,
			"finance_book": filters.finance_book,
			"include_default_book_entries": cint(filters.get("include_default_book_entries", 1)),
		}
	)
	accounts = coverage.get_accounts(filters.company)
	lines, cut, data.conflicts = profitability.reviewed_moves(
		data, (filters.company, filters.from_date, filters.to_date)
	)
	data.other_book = profitability.runs_of_another_book(
		filters,
		[m for m in lines if filters.statement in (None, "", accounts[m.account].report_type)],
		data.lines,
	)
	lines = [line for line in lines if line.allocation_run not in data.other_book]

	def key(line):
		if filters.view == BY_ACCOUNT:
			return line.cost_center or "", line.account, "", ""
		if filters.view == BY_BENEFICIARY:
			detail = line.holder_type and line.holder_type != allocation.COST_CENTER
			return line.cost_center or "", "", *((line.holder_type, line.holder) if detail else ("", ""))
		return line.cost_center or "", "", "", ""

	totals = defaultdict(lambda: {"ledger": 0.0, "loaded": 0.0, "given": 0.0, "received": 0.0})
	for line in data.lines:
		totals[key(line)]["ledger"] += line.amount
	# part of the ledger would move the credit of one department and not of the others
	loads, unknown = (
		([], 0.0) if data.restricted else production.loaded_by_department(data.lines, filters.company)
	)
	if not data.restricted:
		unknown += sum(
			row.left
			for row in loading.unread(data.lines, filters.company, filters.from_date, filters.to_date)
			if not row.marked  # those are counted above
		)
	for account, center, amount in loads:
		totals[key(frappe._dict(account=account, cost_center=center))]["loaded"] += amount
	# net by segment: a segment that only details a center neither gives nor receives for it
	moves = defaultdict(float)
	for line in lines:
		if not filters.statement or accounts[line.account].report_type == filters.statement:
			moves[key(line), line.allocation_run, line.sequence] += line.amount
	for (group, _run, _sequence), amount in moves.items():
		totals[group]["received" if amount > 0 else "given"] += amount

	# part of what is left on the center, not a movement
	data.kept = (
		[] if data.restricted else retained.of_period(filters.company, filters.from_date, filters.to_date)
	)
	kept = defaultdict(float)
	for row in data.kept if filters.statement in (None, "", coverage.PL) else ():
		kept[key(row)] += row.amount
	rows = [
		{
			"cost_center": center,
			"account": account,
			"beneficiary_type": _(kind) if kind else None,
			"beneficiary": name,
			**amounts,
			"result": sum(amounts.values()),
			"retained": kept.get((center, account, kind, name), 0.0),
			"currency": data.currency,
		}
		for (center, account, kind, name), amounts in sorted(totals.items())
		# a beneficiary that passed everything on is already counted in those it passed it to
		if any(abs(amount) > 0.00001 for amount in ([sum(amounts.values())] if name else amounts.values()))
	]
	data.given_twice = capabilities.given_twice_note(filters.company, filters.from_date, filters.to_date)
	return columns(filters.view, bool(loads), bool(kept)), rows, message(data, cut, bool(loads), unknown)


def columns(view, loaded, kept):
	out = [column("cost_center", _("Cost Center"), "Link", 240, "Cost Center")]
	if view == BY_ACCOUNT:
		out.append(column("account", _("Account"), "Link", 260, "Account"))
	if view == BY_BENEFICIARY:
		out += [
			column("beneficiary_type", _("Beneficiary Type"), width=130),
			column("beneficiary", _("Beneficiary"), width=200),
		]
	return [
		*out,
		money("ledger", _("Ledger")),
		*([money("loaded", _("Loaded on Goods"))] if loaded else []),
		money("given", _("Allocated to Others")),
		money("received", _("Received From Others")),
		money("result", _("After Allocation")),
		*([money("retained", _("Of It, Retained on Purpose"))] if kept else []),
		column("currency", _("Currency"), width=90),
	]


def message(data, cut, loaded, unknown):
	notes = [_("Management view: nothing here is posted. Costs are positive, income is negative.")]
	if loaded:
		notes.append(
			_(
				"The cost loaded on goods is shown at the department of each operation. What is left in a department was not charged to goods; a negative amount was charged above its cost."
			)
		)
	if flt(unknown, 2):
		notes.append(
			_("Loaded on goods without a known department, and left where it was posted: {0}.").format(
				frappe.format_value(unknown, {"fieldtype": "Currency", "options": "currency"}, data)
			)
		)
	if cut:
		notes.append(
			_("Not included, their period is only partly inside this one: {0}.").format(", ".join(cut))
		)
	if data.other_book:
		notes.append(
			_("Runs left out because they allocated entries of a finance book not shown here: {0}.").format(
				", ".join(sorted(data.other_book))
			)
		)
	if data.kept:
		notes.append(retained.note(data.kept, data.currency))
	if data.given_twice:
		notes.append(data.given_twice)
	if data.conflicts:
		notes.append(profitability.conflict_note(data.conflicts))
	if data.changed_runs:
		notes.append(
			_(
				"These runs were omitted because their ledger entries changed. Reverse and repeat them. {0}"
			).format(", ".join(data.changed_runs))
		)
	if data.restricted:
		notes.append(_("Your user permissions limit this result; it is not the whole company."))
	versions = ", ".join(f"{app} {version}" for app, version in capabilities.versions().items())
	notes.append(_("Versions: {0}; data contract {1}.").format(versions, capabilities.CONTRACT_VERSION))
	return "<br>".join(notes)
