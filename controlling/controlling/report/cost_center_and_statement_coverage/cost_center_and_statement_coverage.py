# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import fmt_money, now_datetime

from controlling import capabilities, coverage, permissions, profitability

ROW_LIMIT = 5000  # shown rows; the measures always use every line


def execute(filters=None):
	permissions.refuse_unnamed(ledger=True)
	filters = frappe._dict(filters or {}, own_customers=1)
	data = coverage.read(filters)
	measures = coverage.measures(data)
	view = {"Accounts": accounts_view, "Lines": lines_view}.get(filters.view, summary_view)
	columns, rows = view(data, measures, filters)
	total = len(rows)
	data.given_twice = capabilities.given_twice_note(filters.company, filters.from_date, filters.to_date)
	return columns, rows[:ROW_LIMIT], message(data, total), None, cards(measures)


def reason_label(code):
	return {
		"CC_MISSING": _("Required cost center is missing"),
		"CC_INVALID": _("Cost center is a group or of another company"),
		"CC_DEFAULT": _("On the default cost center, not a responsible one"),
		"MAP_MISSING": _("Account has no statement line"),
		"MAP_CONFLICT": _("Statement mapping rules conflict"),
		"REF_MISSING": _("No document row found for the amount"),
		"REF_AMOUNT": _("Document rows found, amounts differ"),
		"SPLIT_UNCERTAIN": _("Cost center allocation could not be proven"),
		"FX_MISMATCH": _("Document currency amount does not match"),
		"CC_DISABLED": _("Cost center is disabled today; the date is not kept"),
		"GL_SPLIT_CONFIRMED": _("Split by Cost Center Allocation, proven"),
		"RUN_CONSUMED": _("Moved by an applied allocation run"),
		"SETTLED": _("Given to goods by a Production Cost Settlement"),
	}[code]


def column(fieldname, label, fieldtype="Data", width=120, options=None):
	"""Link only to what every role of the report can read (Account, Cost Center, GL Entry): Frappe refuses the
	whole report for one link to a DocType the user cannot read."""
	return {
		"fieldname": fieldname,
		"label": label,
		"fieldtype": fieldtype,
		"width": width,
		"options": options,
	}


def money(fieldname, label):
	return column(fieldname, label, "Currency", 170, "currency")


def summary_view(data, measures, filters):
	columns = [
		column("label", _("Test or Reason"), width=290),
		column("code", _("Code"), width=150),
		column("lines", _("Ledger Lines"), "Int", 110),
		column("vouchers", _("Vouchers"), "Int", 100),
		money("value", _("Absolute Amount")),
		money("covered_value", _("Covered Amount")),
		column("value_percent", _("Covered % by Amount"), "Percent", 150),
		column("line_percent", _("Covered % by Lines"), "Percent", 150),
		money("main_value", _("Amount by Main Reason")),
		column("currency", _("Currency"), width=90),
	]
	rows = [
		# None keeps a cell blank; a missing key would show as zero
		{**m, "code": "", "main_value": None, "currency": data.currency, "bold": 1}
		for m in [*measures, *profitability.beneficiary_measures(filters, data)]
	]
	for code in coverage.REASONS:
		found = [line for line in data.lines if code in line.reasons]
		if not found or filters.reason not in (None, "", code):
			continue
		part = {"RUN_CONSUMED": "consumed", "SETTLED": "settled"}.get(code, "amount")
		rows.append(
			{
				"label": reason_label(code),
				"code": code,
				"lines": len(found),
				"vouchers": len({(line.voucher_type, line.voucher_no) for line in found}),
				"value": sum(abs(line[part]) for line in found),
				"covered_value": None,
				"main_value": None
				if code in coverage.INFORMATION
				else sum(abs(line.amount) for line in found if line.reasons[0] == code),
				"value_percent": None,
				"line_percent": None,
				"currency": data.currency,
			}
		)
	return columns, rows


def shown(data, filters):
	for line in data.lines:
		if filters.reason and filters.reason not in line.reasons:
			continue
		if filters.proof and filters.proof != line.proof:
			continue
		# a chosen reason is shown whether or not it is something to correct
		if filters.only_exceptions and not filters.reason and not set(line.reasons) - coverage.INFORMATION:
			continue
		yield line


def settled_columns(data):
	"""Only where there is a settlement: the report of any other company is as it was."""
	if not any(line.settlement for line in data.lines):
		return []
	return [
		money("settled", _("Settled on Goods")),
		column("settlement", _("Production Cost Settlement"), width=170),
	]


def accounts_view(data, measures, filters):
	columns = [
		column("account", _("Account"), "Link", 260, "Account"),
		column("cost_center", _("Cost Center"), "Link", 200, "Cost Center"),
		column("statement_line", _("Statement Line"), width=140),
		column("lines", _("Ledger Lines"), "Int", 110),
		money("debit", _("Debit")),
		money("credit", _("Credit")),
		money("amount", _("Net")),
		money("consumed", _("Moved by Allocation Runs")),
		*settled_columns(data)[:1],
		column("reasons", _("Reasons"), width=300),
		column("currency", _("Currency"), width=90),
	]
	groups = defaultdict(list)
	for line in shown(data, filters):
		groups[(line.account, line.cost_center)].append(line)
	rows = []
	for (account, cost_center), lines in sorted(groups.items(), key=lambda g: (g[0][0], g[0][1] or "")):
		codes = {code for line in lines for code in line.reasons}
		rows.append(
			{
				"account": account,
				"cost_center": cost_center,
				"statement_line": lines[0].statement_line,
				"lines": len(lines),
				"debit": sum(line.debit for line in lines),
				"credit": sum(line.credit for line in lines),
				"amount": sum(line.amount for line in lines),
				"consumed": sum(line.consumed for line in lines),
				"settled": sum(line.settled for line in lines),
				"reasons": ", ".join(code for code in coverage.REASONS if code in codes),
				"currency": data.currency,
			}
		)
	return columns, rows


def lines_view(data, measures, filters):
	temporary = capabilities.temporary_allocation(filters.company, filters.from_date, filters.to_date)
	data.temporary_problem = temporary.problem
	columns = [
		column("posting_date", _("Posting Date"), "Date", 110),
		column("account", _("Account"), "Link", 230, "Account"),
		column("cost_center", _("Cost Center"), "Link", 180, "Cost Center"),
		column("voucher_type", _("Voucher Type"), width=130),
		column("voucher_no", _("Voucher No"), "Dynamic Link", 170, "voucher_type"),
		money("debit", _("Debit")),
		money("credit", _("Credit")),
		money("consumed", _("Moved by Allocation Runs")),
		*settled_columns(data),
		money("open", _("Unconsumed Before Eligibility Checks")),
		money("temporary", _("Left to the Temporary Allocation")),
		column("runs", _("Allocation Runs"), width=150),
		column("reasons", _("Reasons"), width=240),
		column("statement_line", _("Statement Line"), width=130),
		column("mapping_rule", _("Mapping Rule"), width=120),
		column("proof", _("Proof"), width=150),
		column("source_rows", _("Document Rows"), "Int", 120),
		column("source_row", _("Document Row ID"), width=130),
		column("item", _("Item"), width=140),
		column("project", _("Project"), width=130),
		column("allocated_from", _("Allocated From"), width=180),
		column("transaction_amount", _("Document Currency Amount"), "Currency", 150, "transaction_currency"),
		column("transaction_currency", _("Document Currency"), width=110),
		column("transaction_exchange_rate", _("Exchange Rate"), "Float", 110),
		column("account_amount", _("Account Currency Amount"), "Currency", 150, "account_currency"),
		column("account_currency", _("Account Currency"), width=110),
		column("name", _("GL Entry"), "Link", 150, "GL Entry"),
		column("currency", _("Currency"), width=90),
	]
	rows = [
		{
			**line,
			"reasons": ", ".join(line.reasons),
			"proof": _(line.proof) if line.proof else None,
			"temporary": line.open if temporary.covers(line) else None,
			"currency": data.currency,
		}
		for line in shown(data, filters)
	]
	return columns, rows


def cards(measures):
	out = []
	for m in measures:
		percent = m.value_percent
		out.append(
			{
				"label": m.label,
				"value": _("Not available") if percent is None else f"{percent:.1f}%",
				"datatype": "Data",
				"indicator": "Grey" if percent is None else "Green" if percent >= 99.995 else "Orange",
			}
		)
	return out


def message(data, total):
	debit, credit = (sum(line[side] for line in data.lines) for side in ("debit", "credit"))
	notes = [
		_("Read {0} ledger lines: debit {1}, credit {2}. Read at {3}.").format(
			len(data.lines),
			fmt_money(debit, currency=data.currency),
			fmt_money(credit, currency=data.currency),
			frappe.format(now_datetime(), {"fieldtype": "Datetime"}),
		)
	]
	if total > ROW_LIMIT:
		notes.append(
			_(
				"Only the first {0} of {1} rows are shown; narrow the filters. The percentages use all lines."
			).format(ROW_LIMIT, total)
		)
	if data.mapping_note:
		notes.append(
			_("Statement lines were not tested: {0}.").format(frappe.utils.escape_html(data.mapping_note))
		)
	if data.mapping_version:
		notes.append(_("Statement mapping version: {0}.").format(data.mapping_version))
	if data.temporary_problem:
		notes.append(frappe.utils.escape_html(data.temporary_problem))
	elif data.given_twice:
		notes.append(data.given_twice)
	if data.cut_runs:
		notes.append(
			_("Not included, their period is only partly inside this one: {0}.").format(
				", ".join(data.cut_runs)
			)
		)
	if data.conflicts:
		notes.append(profitability.conflict_note(data.conflicts))
	if data.changed_runs:
		notes.append(
			_(
				"Ledger lines changed after these allocation runs were applied; reverse and repeat them: {0}."
			).format(", ".join(data.changed_runs))
		)
	if data.restricted:
		notes.append(_("Your user permissions limit this result; it is not the whole company."))
	versions = ", ".join(f"{app} {version}" for app, version in capabilities.versions().items())
	notes.append(_("Versions: {0}; data contract {1}.").format(versions, capabilities.CONTRACT_VERSION))
	return "<br>".join(notes)
