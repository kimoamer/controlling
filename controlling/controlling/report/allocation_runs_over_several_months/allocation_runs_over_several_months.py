# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""Applied runs of more than one month whose figures may differ now that loading meets cost of its own month only
(0.8.0). Reads only: an accountant decides which to reverse and make again, one by one."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt, getdate

from controlling import coverage, management_lines
from controlling.controlling.report.cost_center_and_statement_coverage.cost_center_and_statement_coverage import (
	column,
)


def execute(filters=None):
	runs = frappe.get_list(
		"Allocation Run",
		filters={"company": frappe._dict(filters or {}).company, "docstatus": 1},
		fields=["name", "cycle", "from_date", "to_date", "currency", "loading_met"],
		order_by="from_date, name",
		limit_page_length=0,
	)
	runs = {run.name: run for run in runs if coverage.month(run.from_date) != coverage.month(run.to_date)}
	held, pending = defaultdict(float), defaultdict(float)  # {(run, department, month): amount}
	for row in frappe.get_all(
		management_lines.LINE,
		filters={"allocation_run": ("in", [*runs] or [""]), "amount": 0},
		fields=[
			"allocation_run",
			"origin_cost_center",
			"gl_entry",
			"posting_date",
			"loaded",
			"pending_review",
			"unclassified_held",
		],
		limit_page_length=0,
	):
		# cost held after a move is dated at the end of the run, whatever its month
		month = coverage.month(row.posting_date) if row.gl_entry else None
		key = row.allocation_run, row.origin_cost_center, month
		held[key] += row.loaded + row.unclassified_held
		pending[key] += row.pending_review
	data = [row for run in runs.values() if (row := review(run, held, pending))]
	columns = [
		column("run", _("Allocation Run"), "Link", 140, "Allocation Run"),
		column("from_date", _("From Date"), "Date", 110),
		column("to_date", _("To Date"), "Date", 110),
		column("across", _("Held for Another Month"), "Currency", 180, "currency"),
		column("pending", _("Pending in Those Months"), "Currency", 205, "currency"),
		column("why", _("What to Review"), "Data", 480),
		column("cycle", _("Allocation Cycle"), "Link", 180, "Allocation Cycle"),
	]
	return columns, data


def review(run, held, pending):
	management_lines.read_record(run)
	mine = {key[1:]: amount for key, amount in held.items() if key[0] == run.name}
	row = frappe._dict(
		run=run.name, cycle=run.cycle, from_date=run.from_date, to_date=run.to_date, currency=run.currency
	)
	row.across = row.pending = None  # not known: left out, the screen would show 0.00
	if run.loading_met is None:
		row.why = _("Approved before 0.7.0: it kept no record of the loading it held cost for.")
		return row
	if run.received is not None or not run.loading_met:  # approved month by month, or nothing was held
		return None
	unknown = {entry[0] for entry in run.loading_met} - run.dates.keys()
	if unknown:
		for entry in frappe.get_all(
			"Stock Entry", {"name": ("in", sorted(unknown))}, ["name", "posting_date"], limit_page_length=0
		):
			run.dates[entry.name] = getdate(entry.posting_date)
	met = defaultdict(float)
	for voucher, center, _component, amount in run.loading_met:
		if voucher not in run.dates:
			row.why = _("{0} no longer exists, so the month of its loading cannot be said.").format(voucher)
			return row
		met[center, coverage.month(run.dates[voucher])] += amount
	if any(amount and not month for (_center, month), amount in mine.items()):
		row.why = _("It held cost after moving it to another center, and did not record of which month.")
		return row
	over = {key: flt(amount - met[key], 2) for key, amount in mine.items()}
	# a coin of loading may have made a whole month wait without being held on it
	found = [key for key in mine if over[key] > 0 or (pending[(run.name, *key)] and not met[key])]
	if not found:
		return None
	row.across = sum(max(over[key], 0) for key in found)
	row.pending = sum(pending[(run.name, *key)] for key in found)
	row.why = _("Cost of {0} was held for loading of another month.").format(
		", ".join(sorted({month for _center, month in found}))
	)
	return row
