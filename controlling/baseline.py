"""The ledger as an approved Monthly Cost Allocation read it, kept with the sheet.

A run knows the entries it moved, so it notices when one of them changes. It cannot notice an entry that was not there.
The approval therefore keeps the key and the values of every entry of its sources, and *Reconcile Ledger* reads the same
sources again: first the two sets of keys are compared, then the values of the entries in both. Entries are never compared
by their total, nor by what is left of them, which the sheet's own run changes.

What the ledger says and how it is read are told apart: an account's settings, a center, a link to a sale or the proof of
what is on goods may change while no entry does."""

import json
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt

from controlling import allocation, classification, coverage, production

VERSION = 1
SHOWN = 200  # entries listed; the counts and the difference are of all of them
NEW, CHANGED, GONE = "New", "Changed", "Gone"
VALUES = (
	"posting_date",
	"account",
	"cost_center",
	"finance_book",
	"project",
	"voucher_type",
	"voucher_no",
	"voucher_detail_no",
	"debit",
	"credit",
)
NAMES = {"account": "Account", "cost_center": "Cost Center"}
SETTINGS = {
	"root_type": "Root Type",
	"required": "Cost Center Policy",
	"is_group": "Is Group",
	"disabled": "Disabled",
	"unassigned": "Treatment in Ledger Coverage",
}


def take(doc, sheet):
	"""What the approval read, as text."""
	return json.dumps({"version": VERSION, "digits": sheet.digits, **read(doc, sheet)}, separators=(",", ":"))


def read(doc, sheet):
	"""{book, sources, entries, reading, settings, classified, loading} of the sources of the sheet as they are now."""
	sources = {(row.expense_account, row.source_cost_center) for row in [*doc.details, *doc.retained]}
	lines = [line for line in sheet.lines if in_sources(line, sources)]
	return {
		"book": frappe.get_cached_value("Company", doc.company, "default_finance_book") or "",
		"sources": sorted(map(list, sources)),
		"entries": {line.name: values(line, sheet.units) for line in lines},
		"reading": {line.name: state for line in lines if (state := reading(line, sheet))},
		"settings": settings(doc.company, lines, sources),
		"classified": classification.cells(
			classification.Policy(doc.company),
			sources | {(line.account, line.cost_center) for line in lines},
			doc.from_date,
			doc.to_date,
		),
		"loading": loading(doc, sheet, sources),
	}


def in_sources(line, sources):
	"""An entry on the center itself, or one that a Cost Center Allocation of it put on another center."""
	return (line.account, line.cost_center) in sources or (
		line.proof == coverage.SPLIT and (line.account, line.allocated_from) in sources
	)


def values(line, units):
	return [
		units(line.get(field)) if field in ("debit", "credit") else cstr(line.get(field)) for field in VALUES
	]


def reading(line, sheet):
	"""What was found out about the entry beside its own values: why it is held, who divided it, what a sale has of it."""
	held = sorted(allocation.HELD & set(line.reasons))
	split = line.allocated_from if line.proof == coverage.SPLIT else None
	linked = sheet.linked.get(line.name, 0)
	return [held, split or "", linked] if held or split or linked else None


def settings(company, lines, sources):
	accounts, centers = coverage.get_accounts(company), coverage.get_cost_centers(company)
	used = (
		("account", accounts, {line.account for line in lines} | {account for account, _center in sources}),
		(
			"cost_center",
			centers,
			{line.cost_center for line in lines} | {center for _account, center in sources},
		),
	)
	return {
		kind: {
			name: {field: tree[name].get(field) or "" for field in SETTINGS if field in tree[name]}
			for name in sorted(filter(None, names))
			if name in tree
		}
		for kind, tree, names in used
	}


def loading(doc, sheet, sources):
	"""[[department, component, account the evidence names, units]] on the goods of the period. Only a step to items asks."""
	if not (any(row.item_code for row in doc.details) or doc.retained):
		return []
	centers = {center for _account, center in sources}
	rows = production.loading_rows(sheet.lines, doc.company)
	named = production.named_accounts({row[0] for row in rows}, doc.company) if rows else {}
	out = defaultdict(int)
	for _voucher, center, component, amount in rows:
		if not center or center in centers:
			out[center or "", component or "", ""] += sheet.units(amount)
	for (_voucher, center, component), accounts in named.items():
		for account, units in accounts.items() if center in centers else ():
			out[center or "", component or "", account] += units
	return sorted([*key, units] for key, units in out.items() if units)


def compare(doc, sheet):
	"""{changed, ledger, rules, rows, counts, entries, difference} of the approval beside the ledger of now."""
	then, now = json.loads(doc.ledger_baseline), read(doc, sheet)
	if then["digits"] != sheet.digits:
		frappe.throw(_("The currency of {0} has other decimals than at the approval.").format(doc.company))
	rename(then, now)
	before, after = then["entries"], now["entries"]
	where = whereabouts(before.keys() - after.keys(), doc)
	rows = [
		*(row(NEW, name, None, after[name], sheet) for name in after.keys() - before.keys()),
		*(row(GONE, name, before[name], None, sheet, where[name]) for name in before.keys() - after.keys()),
		*(
			row(CHANGED, name, before[name], after[name], sheet)
			for name in before.keys() & after.keys()
			if before[name] != after[name]
		),
	]
	rows.sort(key=lambda r: ((NEW, CHANGED, GONE).index(r["kind"]), r["posting_date"], r["entry"]))
	rules = changed_rules(then, now, sheet)
	return {
		"changed": bool(rows or rules),
		"ledger": bool(rows),
		"rules": rules,
		"rows": rows[:SHOWN],
		"counts": {kind: sum(r["kind"] == kind for r in rows) for kind in (NEW, CHANGED, GONE)},
		"entries": len(before),
		"difference": sheet.money(
			sum(net(entry) for entry in after.values()) - sum(map(net, before.values()))
		),
	}


def net(entry):
	return entry[-2] - entry[-1]


def row(kind, name, before, after, sheet, what=None):
	entry = dict(zip(VALUES, after or before, strict=True))
	if kind == CHANGED:
		what = "; ".join(
			_("{0}: {1} at the approval, {2} now").format(
				_(frappe.unscrub(field)),
				*(sheet.money(v) if field in ("debit", "credit") else v or "-" for v in (old, new)),
			)
			for field, old, new in zip(VALUES, before, after, strict=True)
			if old != new
		)
	old, new = net(before) if before else 0, net(after) if after else 0
	return {
		"kind": kind,
		"entry": name,
		**{field: entry[field] for field in VALUES[:-2]},
		"before": sheet.money(old),
		"after": sheet.money(new),
		"difference": sheet.money(new - old),
		"what": what or _("Posted after the approval"),
	}


def whereabouts(names, doc):
	"""{entry of the approval that the sources no longer have: what is known of it}."""
	out, names = dict.fromkeys(names), sorted(names)
	for start in range(0, len(names), coverage.BATCH):
		for found in frappe.get_all(
			"GL Entry",
			filters={"name": ("in", names[start : start + coverage.BATCH])},
			fields=["name", "is_cancelled", "account", "cost_center", "posting_date", "finance_book"],
		):
			out[found.name] = (
				_("Cancelled")
				if found.is_cancelled
				else _("No longer in the sources of the sheet: {0}").format(
					", ".join(
						cstr(found[f])
						for f in ("account", "cost_center", "posting_date", "finance_book")
						if found[f]
					)
				)
			)
	missing = _("No longer in the ledger: reposted under another name, or deleted. It cannot be said which.")
	return {name: what or missing for name, what in out.items()}


def rename(then, now):
	"""An account or a center that has another name since: the entries of the old name all have the new one."""
	for field in NAMES:
		at, new = VALUES.index(field), defaultdict(set)
		for name in then["entries"].keys() & now["entries"].keys():
			new[then["entries"][name][at]].add(now["entries"][name][at])
		names = {
			old: found.pop()
			for old, found in new.items()
			if len(found) == 1 and old not in found and old and not frappe.db.exists(NAMES[field], old)
		}
		if not names:
			continue
		for entry in then["entries"].values():
			entry[at] = names.get(entry[at], entry[at])
		side = 0 if field == "account" else 1
		for source in then["sources"]:
			source[side] = names.get(source[side], source[side])
		then["settings"][field] = {names.get(k, k): v for k, v in then["settings"][field].items()}
		for cell in then["classified"]:
			cell[side] = names.get(cell[side], cell[side])
		for part in then["loading"]:
			at_part = 2 if field == "account" else 0
			part[at_part] = names.get(part[at_part], part[at_part])
		if field == "cost_center":
			for state in then["reading"].values():
				state[1] = names.get(state[1], state[1])


def changed_rules(then, now, sheet):
	"""What reads the same entries differently, in words."""

	def said(value):
		return _("Yes") if value is True or value == 1 else _(cstr(value)) if value else _("not set")

	out = []
	if then["book"] != now["book"]:
		out.append(
			_("The default finance book of the company was {0} and is {1}").format(
				then["book"] or _("not set"), now["book"] or _("not set")
			)
		)
	for kind in NAMES:
		for name, old in then["settings"][kind].items():
			new = now["settings"][kind].get(name, {})
			for field in sorted({*old, *new}):
				if (old.get(field) or "") != (new.get(field) or ""):
					out.append(
						_("{0}, {1}: {2} at the approval, {3} now").format(
							name, _(SETTINGS[field]), said(old.get(field)), said(new.get(field))
						)
					)
	out += changed_classification(then["classified"], now["classified"], said)
	for name in sorted(then["entries"].keys() & now["entries"].keys()):
		old, new = (part["reading"].get(name) or [[], "", 0] for part in (then, now))
		entry = dict(zip(VALUES, now["entries"][name], strict=True))
		if old[2] != new[2]:
			out.append(
				_("{0}: {1} of it was linked to a sale at the approval, {2} now").format(
					entry["voucher_no"], sheet.money(old[2]), sheet.money(new[2])
				)
			)
		if old[:2] != new[:2]:
			out.append(
				_("{0}: read as {1} at the approval, as {2} now").format(
					entry["voucher_no"],
					*(", ".join(filter(None, [*s[0], s[1]])) or _("proven") for s in (old, new)),
				)
			)
	old, new = ({tuple(p[:3]): p[3] for p in part["loading"]} for part in (then, now))
	for key in sorted({*old, *new}):
		if old.get(key) != new.get(key):
			out.append(
				_("{0}: {1} of its cost was on goods at the approval, {2} now").format(
					", ".join(_(part) for part in key if part) or _("no department"),
					sheet.money(old.get(key, 0)),
					sheet.money(new.get(key, 0)),
				)
			)
	return out


def changed_classification(then, now, said):
	"""One line for each account and kind of value, with the cost centers when they do not all change alike."""
	old, new = ({tuple(cell[:3]): cell[3:] for cell in side} for side in (then, now))
	found, centers = defaultdict(set), defaultdict(set)
	for (account, center, month), values in old.items():
		centers[account].add(center)
		today = new.get((account, center, month))
		for before, after, (_field, _own, label) in zip(
			values, today or values, classification.AXES.values(), strict=True
		):
			if (before or None) != (after or None):
				found[account, label, before or "", after or ""].add(center)
	return [
		_("{0}, {1}: {2} at the approval, {3} now").format(
			account if changed == centers[account] else f"{account}, {', '.join(sorted(map(cstr, changed)))}",
			_(label),
			said(before),
			said(after),
		)
		for (account, label, before, after), changed in sorted(found.items())
	]
