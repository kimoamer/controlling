# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""The ledger by cost center, the operating cost loaded on goods by department, what applied allocation runs
moved, and the result.

Moves add up to zero, so the totals of the ledger and of the result are the same."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, flt

from controlling import allocation, capabilities, coverage, production, profitability
from controlling.controlling.report.cost_center_and_statement_coverage.cost_center_and_statement_coverage import (
	column,
	money,
)

BY_ACCOUNT, BY_BENEFICIARY = "Cost Centers and Accounts", "Beneficiaries"


def execute(filters=None):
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
	# a run reads the default book. Beside another choice of books it counts only if all it took is shown here, and as
	# a whole: its shares do not say which entry they came from
	data.other_book = set()
	if filters.finance_book or not cint(filters.get("include_default_book_entries", 1)):
		shown = {line.name for line in data.lines}
		data.other_book = {
			line.allocation_run
			for line in lines
			if line.gl_entry
			and line.gl_entry not in shown
			and filters.statement in (None, "", accounts[line.account].report_type)
		}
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
	for account, center, amount in loads:
		totals[key(frappe._dict(account=account, cost_center=center))]["loaded"] += amount
	# net by segment: a segment that only details a center neither gives nor receives for it
	moves = defaultdict(float)
	for line in lines:
		if not filters.statement or accounts[line.account].report_type == filters.statement:
			moves[key(line), line.allocation_run, line.sequence] += line.amount
	for (group, _run, _sequence), amount in moves.items():
		totals[group]["received" if amount > 0 else "given"] += amount

	rows = [
		{
			"cost_center": center,
			"account": account,
			"beneficiary_type": _(kind) if kind else None,
			"beneficiary": name,
			**amounts,
			"result": sum(amounts.values()),
			"currency": data.currency,
		}
		for (center, account, kind, name), amounts in sorted(totals.items())
		# a beneficiary that passed everything on is already counted in those it passed it to
		if any(abs(amount) > 0.00001 for amount in ([sum(amounts.values())] if name else amounts.values()))
	]
	return columns(filters.view, bool(loads)), rows, message(data, cut, bool(loads), unknown)


def columns(view, loaded):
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
	if unknown is None:
		notes.append(_("Operation references are unavailable. Loading remains at the posted center."))
	elif flt(unknown, 2):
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
