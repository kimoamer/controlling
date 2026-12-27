# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""The released plan beside the actual result: statement lines down, the members of the chosen dimensions across."""

import json

import frappe
from frappe import _
from frappe.utils import cint, cstr, escape_html, flt, formatdate

from controlling import capabilities, statement
from controlling.controlling.report.cost_center_and_statement_coverage.cost_center_and_statement_coverage import (
	ROW_LIMIT,
	column,
	money,
)
from controlling.statement import ACTUAL, LAST_YEAR, PLAN

SWITCHES = {
	"show_plan": 1,
	"show_actual": 1,
	"show_variance": 1,
	"show_variance_percent": 1,
	"show_last_year": 0,
	"show_stock": 0,
}
QUANTITIES = ("quantity", "stock_quantity")
SIDE_LABELS = {PLAN: "Plan", ACTUAL: "Actual", LAST_YEAR: "Last Year"}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	for name, default in SWITCHES.items():
		filters[name] = default if filters.get(name) is None else cint(filters[name])
	data = statement.read(filters)
	if cint(filters.show_details):
		columns, rows, shown = details(data, filters)
		return columns, rows, message(data, filters, shown), None, []
	columns, fields = statement_columns(data, filters)
	return columns, statement_rows(data, fields), message(data, filters), None, cards(data)


def statement_columns(data, filters):
	"""(columns, [(field prefix, member)]). Each column names its member, for the click that opens its entries."""
	sides = [side for side, switch in ((PLAN, "show_plan"), (ACTUAL, "show_actual")) if filters[switch]]
	kinds = [(side, _(SIDE_LABELS[side])) for side in sides]
	if filters.show_plan and filters.show_variance:
		kinds.append(("variance", _("Variance")))
	if filters.show_plan and filters.show_variance_percent:
		kinds.append(("percent", _("Variance %")))
	if filters.show_last_year:
		kinds.append((LAST_YEAR, _("Last Year")))
	if not data.plan:  # no plan to compare with: the actual alone, and the message says why
		kinds = [kind for kind in kinds if kind[0] in (ACTUAL, LAST_YEAR)] or [(ACTUAL, _("Actual"))]
	columns = [column("label", _("Statement Line"), width=280)]
	fields = []
	for number, member in enumerate(
		sorted(data.members, key=bool)
	):  # the whole first, the others in their order
		name, title = f"m{number}", statement.label(member, data.dimensions)
		fields.append((name, member))
		for kind, text in kinds:
			label = f"{text} · {title}" if len(data.members) > 1 else text
			if kind == "percent":
				one = {**column(f"{name}_{kind}", label, "Percent", 120), "precision": 1}
			else:
				one = {**money(f"{name}_{kind}", label), "width": 170}
			columns.append(
				{**one, "member": [cstr(value) if value is not None else None for value in member]}
			)
	columns.append(column("currency", _("Currency"), width=80))
	return columns, fields


def statement_rows(data, fields):
	rows = []
	lines = [
		line
		for line in data.lines
		if (not line.hidden if data.definition else line.kind != "line" or has_amounts(line))
	]
	for line in lines:
		rows.append(statement_row(line, fields, data))
	if data.bridge:
		title = _("From the Posted Cost Centers to Those Who Have the Result")
		rows.append(statement_row(statement.Line("BRIDGE", title, kind="heading"), fields, data))
		rows += [{**statement_row(line, fields, data), "bridge": 1} for line in data.bridge]
	rows += [{**statement_row(line, fields, data), "stock": 1} for line in data.stock]
	return rows


def has_amounts(line):
	return any(amount for cell in line.cells.values() for amount in cell.values())


def statement_row(line, fields, data):
	"""A row of the page. The amounts of a template's line take its signs here and nowhere else, and the difference is
	that of the amounts shown."""
	of_template = bool(data.definition)
	folded = (
		1 if line.kind == "part" else 0
	)  # of the lines of profitability only a cost over its parts can be folded
	row = {
		"label": line.label,
		"line": line.code,
		"kind": line.kind,
		"indent": line.indent if of_template else folded,
		"depth": line.indent,
		"bold": int(line.bold if of_template else line.kind in ("total", "heading")),
		"currency": None if line.kind in QUANTITIES else data.currency,
	}
	for name, member in fields:
		cell = line.cells.get(member) or {}
		# None, not a missing key: the grid would show a missing amount as zero
		shown = {side: signed(cell.get(side), line.display) for side in (PLAN, ACTUAL, LAST_YEAR)}
		# two ratios have no difference here, as in Financial Budget's own statement
		difference, percent = statement.variance(shown) if line.kind != "ratio" else (None, None)
		row.update({f"{name}_{side}": amount for side, amount in shown.items()})
		row.update({f"{name}_variance": difference, f"{name}_percent": percent})
		row[f"{name}_unplanned"] = int(data.unplanned(line, member))
		# nothing says whether a higher ratio or a higher stock is better
		neutral = not cell or line.kind in ("ratio", "stock", "stock_quantity")
		row[f"{name}_favourable"] = None if neutral else statement.favourable(cell)
	return row


def signed(amount, display):
	return None if amount is None else amount * display + 0.0  # and no negative zero


DETAILS = (
	("line", "Statement Line", "Data", 200),
	("side", "Plan or Actual", "Data", 120),
	("amount", "Effect on Profit", "Currency", 150),
	("period_start", "Month", "Date", 120),
	("posting_date", "Posting Date", "Date", 120),
	("account", "Account", "Link", 220),
	("original_cost_center", "Cost Center in the Ledger", "Link", 200),
	("receiving_cost_center", "Receiving Cost Center", "Link", 180),
	("product_cost_center", "Product Line", "Link", 170),
	("item_code", "Item", "Data", 140),
	("customer", "Customer", "Data", 150),
	("sales_channel", "Sales Channel", "Data", 110),
	("component", "Component", "Data", 130),
	("coverage", "Coverage", "Data", 130),
	("reason", "Reason", "Data", 180),
	("source_doctype", "Source Type", "Data", 130),
	("source_name", "Source", "Data", 170),
	("revision", "Revision", "Data", 90),
	("gl_entry", "GL Entry", "Link", 130),
	("allocation_ref", "Allocation", "Data", 170),
	("source_key", "Source Key", "Data", 260),
	("parent_key", "Parent Key", "Data", 200),
)
LINKS = {
	"account": "Account",
	"original_cost_center": "Cost Center",
	"receiving_cost_center": "Cost Center",
	"product_cost_center": "Cost Center",
	"gl_entry": "GL Entry",
}


def details(data, filters):
	"""(columns, rows, how many there are) behind a cell, or behind the whole statement."""
	columns = [
		money(name, _(label)) if kind == "Currency" else column(name, _(label), kind, width, LINKS.get(name))
		for name, label, kind, width in DETAILS
	]
	columns.append(column("currency", _("Currency"), width=80))
	wanted = codes_of(data, cstr(filters.line).split("|")[0])
	member = [value for value in json.loads(filters.member)] if filters.member else []
	labels = {line.code: line.label for line in data.lines}
	found = [
		row
		for row in data.entries
		if (row.line in wanted if wanted else row.line != statement.QUANTITY)
		and [cstr(value) if value is not None else None for value in row.member[: len(member)]] == member
		and (row.side != PLAN or filters.show_plan)
		and (row.side != LAST_YEAR or filters.show_last_year)
	]
	found.sort(
		key=lambda row: (
			labels[row.line],
			row.side,
			cstr(row.posting_date or row.period_start),
			row.source_key,
		)
	)
	names = [name for name, *_rest in DETAILS]
	rows = []
	for row in found[:ROW_LIMIT]:
		out = {name: row.get(name) for name in names}
		out.update(
			line=labels[row.line],
			side=_(SIDE_LABELS[row.side]),
			coverage=_(frappe.unscrub(row.coverage.lower())) if row.coverage else None,
			component=statement.part_name(row.component) if row.component else None,
			source_doctype=_(row.source_doctype) if row.source_doctype else None,
			document_type=row.source_doctype,
			currency=None if row.line == statement.QUANTITY else data.currency,
		)
		rows.append(out)
	return columns, rows, len(found)


def codes_of(data, code):
	"""The lines that hold the amounts of a line: itself, or what a total adds up."""
	lines = {line.code: line for line in data.lines}
	if code not in lines:
		return set()
	parts = lines[code].parts
	return set().union(*(codes_of(data, part) for part in parts)) if parts else {code}


def cards(data):
	code = data.definition.net if data.definition else statement.NET_RESULT
	cell = next(line for line in data.lines if line.code == code).cells[()]
	difference, _percent = statement.variance(cell)
	values = [(_("Actual Result"), cell[ACTUAL])]
	if data.plan:
		values = [(_("Planned Result"), cell[PLAN]), *values, (_("Variance"), difference)]
	return [
		{
			"label": label,
			"value": value,
			"datatype": "Currency",
			"currency": data.currency,
			"indicator": "Red" if flt(value, 2) < 0 else "Blue",
		}
		for label, value in values
		if value is not None
	]


def message(data, filters, shown=0):
	if data.definition and not cint(filters.show_details):
		notes = [_("Amounts carry the signs of the template.")]
		if data.plan:
			notes.append(
				_("Green is better for the profit than the plan and red is worse; a ratio takes no side.")
			)
		notes.append(
			_(
				"Quantities, the stock of the items and what the cost centers gave each other are with the Profitability Lines."
			)
		)
	else:
		notes = [
			_(
				"Amounts are effects on profit: costs are negative, and a positive variance is better than the plan."
			)
		]
	if data.stock:
		notes.append(
			_("The stock is told for the company and for items. Its variance says only what is more or less.")
		)
	if data.plan:
		notes.append(
			_("Plan: {0}, {1}.").format(data.plan["release_id"], _(data.plan["status"]))
			+ " "
			+ _("N/A means that the plan does not go down to this member; it is not a plan of zero.")
		)
	notes += [text for _severity, text in data.notes]
	if shown > ROW_LIMIT:
		notes.append(
			_("The first {0} of {1} lines are shown. Use the filters to see the rest.").format(
				ROW_LIMIT, shown
			)
		)
	if cint(filters.show_details) and filters.line:
		notes.append(_("Only the entries behind one cell are shown."))
	versions = ", ".join(f"{app} {version}" for app, version in capabilities.versions().items())
	notes.append(_("Versions: {0}; data contract {1}.").format(versions, capabilities.CONTRACT_VERSION))
	return "<br>".join(escape_html(note) for note in notes)
