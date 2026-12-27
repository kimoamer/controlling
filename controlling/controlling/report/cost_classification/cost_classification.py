"""What each cost of the period is by the rules, beside what it is without them. The ledger's amounts, and nothing posted."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint

from controlling import classification, coverage, permissions
from controlling.classification import ACTIVE, AXES

IN_FORCE, PREPARED = "In Force", "Being Prepared"
SAME, OTHER, CONFLICT, UNSAID = "Same", "Different", "Two Rules Disagree", "Not Classified"


def execute(filters=None):
	permissions.refuse_unnamed(ledger=True)
	filters = frappe._dict(filters or {})
	data = coverage.read(
		{
			**{f: filters.get(f) for f in ("company", "from_date", "to_date", "finance_book")},
			"include_default_book_entries": cint(filters.get("include_default_book_entries", 1)),
			"statement": coverage.PL,
			"mapping": 1,
			"own_customers": 1,
		}
	)
	before, by_rules, problems = policies(filters)
	if not by_rules:
		note = _("{0} has no approved version of its classification rules.").format(filters.company)
		return columns(data), [], frappe.utils.escape_html(note)
	cells, lines = defaultdict(float), defaultdict(set)
	for line in data.lines:
		key = line.account, line.cost_center or "", coverage.month(line.posting_date)
		cells[key] += line.amount
		lines[key].add(line.get("statement_line") or "")
	rows = []
	for (account, center, month), amount in sorted(cells.items(), key=lambda c: (c[0][2], c[0][0], c[0][1])):
		old, new = before.of(account, center, month), by_rules.of(account, center, month)
		code, label = by_rules.business(account, center, month)
		found = {axis: by_rules.matches(axis, account, center or None, month) for axis in AXES}
		status = (
			CONFLICT
			if any(tied(axis, rules, by_rules) for axis, rules in found.items())
			else OTHER
			if any((old.get(axis) or None) != (new.get(axis) or None) for axis in AXES)
			else SAME
			if any(new.get(axis) for axis in AXES)
			else UNSAID
		)
		if cint(filters.only_differences) and status in (SAME, UNSAID):
			continue
		why = by_rules.explain(account, center, month)
		rows.append(
			{
				"month": month,
				"account": account,
				"cost_center": center or None,
				"amount": amount,
				"statement_line": ", ".join(sorted(filter(None, lines[account, center, month]))),
				**{f"{axis}_before": _(old.get(axis)) if old.get(axis) else None for axis in AXES},
				**{axis: _(new.get(axis)) if new.get(axis) else None for axis in AXES},
				"business_code": code,
				"business_label": label,
				"status": _(status),
				"different": status in (OTHER, CONFLICT),
				**{f"{axis}_why": why[axis] for axis in AXES},
				"currency": data.currency,
			}
		)
	return columns(data), rows, message(filters, data, before, by_rules, problems)


def policies(filters):
	"""(what is read without these rules, the rules, what is wrong with them)."""
	now = classification.Policy(filters.company)
	if filters.rules == PREPARED:
		rows = classification.collect(filters.company)
		return (
			now,
			classification.Policy(filters.company, rules=rows),
			classification.review(filters.company, rows)[0],
		)
	version = classification.in_force(filters.company)
	if not version:
		return now, None, []
	rules = (
		now if now.active else classification.Policy(filters.company, rules=classification.rules_of(version))
	)
	rules.version = version
	return Plain(rules.accounts), rules, []


class Plain:
	"""The account's own value, for all its cost centers."""

	mode = classification.LEGACY

	def __init__(self, accounts):
		self.accounts = accounts

	def of(self, account, _cost_center, _month):
		return self.accounts[account]


def tied(axis, rules, policy):
	"""Whether the rule that counts and the next one have the same place and say another thing."""
	if len(rules) < 2:
		return False
	one, other = rules[:2]
	return (
		one.kind == other.kind == classification.OF_RULE
		and (one.account, one.cost_center or None) == (other.account, other.cost_center or None)
		and policy.value(axis, [one]) != policy.value(axis, [other])
	)


def columns(data):
	def column(fieldname, label, fieldtype="Data", width=140, options=None, **more):
		return {
			"fieldname": fieldname,
			"label": label,
			"fieldtype": fieldtype,
			"width": width,
			"options": options,
			**more,
		}

	out = [
		column("month", _("Month"), width=90),
		column("account", _("Account"), "Link", 240, "Account"),
		column("cost_center", _("Cost Center"), "Link", 200, "Cost Center"),
		column("amount", _("Amount, Cost Positive"), "Currency", 130, "currency"),
		column("status", _("Compared With Before"), width=130),
	]
	if data.mapped:
		out.append(column("statement_line", _("Statement Line"), width=150))
	for axis, (_field, _own, label) in AXES.items():
		out += [
			column(f"{axis}_before", _("{0}: Before").format(_(label)), width=150),
			column(axis, _("{0}: By the Rules").format(_(label)), width=150),
			column(f"{axis}_why", _("{0}: Why").format(_(label)), width=260),
		]
	return [
		*out,
		column("business_code", _("Classification Code"), width=130),
		column("business_label", _("Classification Label"), width=170),
	]


def message(filters, data, before, by_rules, problems):
	mode = classification.mode_of(filters.company)
	notes = [
		_("The Cost Classification of {0} is {1}.").format(filters.company, _(mode))
		+ " "
		+ (
			_("The reports and the allocation read the rules in force.")
			if mode == ACTIVE
			else _("The reports and the allocation read the values of the accounts, and no rule.")
		)
	]
	if filters.rules == PREPARED:
		notes.append(
			_(
				"The rules shown are those on the accounts now. Nothing reads them before a version is approved."
			)
		)
		if before.mode == ACTIVE:
			notes.append(_("Before: the rules in force, {0}.").format(before.version))
	else:
		notes.append(_("Rules: {0}.").format(by_rules.version))
	if data.mapping_note:
		notes.append(_("There is no comparison with the statement template: {0}.").format(data.mapping_note))
	if data.restricted:
		notes.append(_("Your permissions narrow the ledger, so some of its cost is not here."))
	notes += [_("To resolve before approval: {0}").format(problem) for problem in problems[:10]]
	return "<br>".join(frappe.utils.escape_html(note) for note in notes)
