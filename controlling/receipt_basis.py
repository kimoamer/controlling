"""Reproducible draft receipt bases. No posting, implicit approvals or guessed operating rates."""

import json
from collections import defaultdict
from fractions import Fraction

import frappe
from frappe import _
from frappe.utils import cstr, escape_html, flt, getdate

from controlling import drivers, monthly, settlement, variance

QUANTITIES = "Stock Quantity"
HOURS = "Job Card Hours"
FIGURE = "Approved Key Figure"
IDENTITY = ("expense_account", "cost_center", "stock_entry", "stock_entry_row")
AUDIT = ("generation_options", "generated_from", "source_reference", "generated_value", "adjustment")
EXCEPTIONS = (*IDENTITY, "value", "exception_reason")


def identity(row):
	return tuple(row.get(field) for field in IDENTITY)


def protect(doc, before):
	"""Browser/API copies may change values with a reason, never rewrite the server's provenance."""
	previous = {identity(r): r for r in before.basis if r.generated_from} if before else {}
	generated = doc.flags.generated_basis or {}
	for row in doc.basis:
		key = identity(row)
		saved = generated.get(key) or previous.get(key)
		for field in AUDIT:
			row.set(field, saved.get(field) if saved else None)
		if (
			saved
			and settlement.exact(row.value) != settlement.exact(row.generated_value)
			and not cstr(row.exception_reason).strip()
		):
			frappe.throw(
				_("Weights, row {0}: give a reason for changing the generated value").format(row.idx)
			)
	if previous.keys() - {identity(row) for row in doc.basis} - (doc.flags.replacing_basis or set()):
		frappe.throw(_("Regenerate the source instead of deleting individual generated receipts"))


def quantities(receipts, unit):
	units = {r.uom for r in receipts.values()}
	if not unit:
		if len(units) != 1 or not all(units):
			frappe.throw(_("Choose a common unit with a conversion for every item"))
		unit = next(iter(units))
	needed = {r.item_code for r in receipts.values() if r.uom != unit}
	factors = {}
	if needed:
		for row in frappe.get_all(
			"UOM Conversion Detail",
			{"parenttype": "Item", "parent": ("in", sorted(needed)), "uom": unit},
			["parent", "conversion_factor"],
		):
			if row.parent in factors or flt(row.conversion_factor) <= 0:
				frappe.throw(_("Invalid or duplicate conversion for {0}").format(row.parent))
			factors[row.parent] = settlement.exact(row.conversion_factor)
		if missing := needed - factors.keys():
			frappe.throw(_("Missing unit conversion for {0}").format(settlement.names(missing)))
	weights, refs = {}, {}
	for name, r in receipts.items():
		factor = factors.get(r.item_code, 1)
		weights[name] = settlement.exact(r.qty) / factor
		refs[name] = f"{r.qty} {r.uom} / {factor} → {unit}"
	return weights, refs


def split_totals(receipts, totals, refs, by):
	"""Disaggregate an approved item or job total once, by the quantity received within it."""
	made, units = defaultdict(Fraction), defaultdict(set)
	for row in receipts.values():
		key = row[by]
		made[key] += settlement.exact(row.qty)
		units[key].add(row.uom)
	if missing := {k for k in made if not k or totals.get(k, 0) <= 0 or len(units[k]) != 1}:
		frappe.throw(_("Incomplete or incompatible basis for {0}").format(settlement.names(missing)))
	weights, references = {}, {}
	for name, r in receipts.items():
		key = r[by]
		weights[name] = totals[key] * settlement.exact(r.qty) / made[key]
		references[name] = f"{refs[key]} · {totals[key]} x {r.qty}/{made[key]} {r.uom}"
	return weights, references


def key_figure(figures, receipts, name):
	if not name:
		frappe.throw(_("Choose an approved item key figure"))
	figure = frappe.get_doc("Statistical Key Figure", name)
	figure.check_permission("read")
	if figure.source != drivers.READINGS or figure.target_type != "Item":
		frappe.throw(_("Choose an approved item key figure"))
	items = sorted({r.item_code for r in receipts.values()})
	out = drivers.read(name, figures.company, figures.from_date, figures.to_date, items)
	if out.problem:
		frappe.throw(out.problem)
	references = defaultdict(set)
	for row in drivers.readings_of(figure, figures.company, figures.from_date, figures.to_date):
		if figure.aggregation != drivers.IN_FORCE or row.from_date <= figures.to_date <= row.to_date:
			references[row.target].add(row.name)
	used = set().union(*(references[item] for item in items))
	check_readable("Key Figure Reading", used)
	refs = {k: f"{name} ({out.unit}) · {', '.join(sorted(references[k]))}" for k in items}
	return split_totals(receipts, out.weights, refs, "item_code")


def check_readable(doctype, names):
	if (
		names
		and set(frappe.get_list(doctype, {"name": ("in", sorted(names))}, pluck="name", limit_page_length=0))
		!= names
	):
		frappe.throw(
			_("The basis requires access to every {0} used").format(_(doctype)), frappe.PermissionError
		)


def hours(figures, receipts):
	"""Accept complete, submitted operations only. Never charge an entire order to one of several months."""
	orders = {r.work_order for r in receipts.values()}
	if not all(orders):
		frappe.throw(_("Every receipt needs a Work Order for Job Card hours"))
	check_readable("Work Order", orders)
	made = defaultdict(Fraction)
	for r in receipts.values():
		made[r.work_order] += settlement.exact(r.qty)
	ops = frappe.db.sql(
		"""select w.name wo, w.production_item, w.produced_qty, o.name op, o.status, o.completed_qty,
		o.actual_operation_time from `tabWork Order` w join `tabWork Order Operation` o on o.parent=w.name
		where w.company=%s and w.docstatus=1 and w.status='Completed' and w.name in %s""",
		(figures.company, sorted(orders)),
		as_dict=True,
	)
	cards = frappe.get_all(
		"Job Card",
		{"company": figures.company, "docstatus": 1, "work_order": ("in", sorted(orders))},
		[
			"name",
			"work_order",
			"operation_id",
			"posting_date",
			"total_time_in_mins",
			"total_completed_qty",
			"production_item",
		],
	)
	check_readable("Job Card", {r.name for r in cards})
	by_op, expected = defaultdict(list), {(r.wo, r.op) for r in ops}
	for card in cards:
		key = card.work_order, card.operation_id
		if (
			key not in expected
			or not card.posting_date
			or not figures.from_date <= getdate(card.posting_date) <= figures.to_date
			or flt(card.total_time_in_mins) <= 0
			or flt(card.total_completed_qty) <= 0
		):
			frappe.throw(_("Incomplete or out-of-period Job Card {0}").format(card.name))
		by_op[key].append(card)
	totals, refs = defaultdict(Fraction), defaultdict(list)
	items = {(r.work_order, r.item_code) for r in receipts.values()}
	for op in ops:
		found = by_op[op.wo, op.op]
		minutes = sum(settlement.exact(r.total_time_in_mins) for r in found)
		if (
			not found
			or op.status != "Completed"
			or (op.wo, op.production_item) not in items
			or any(r.production_item != op.production_item for r in found)
			or made[op.wo] != settlement.exact(op.produced_qty)
			or sum(settlement.exact(r.total_completed_qty) for r in found)
			!= settlement.exact(op.completed_qty)
			or settlement.exact(op.completed_qty) != made[op.wo]
			or abs(minutes - settlement.exact(op.actual_operation_time)) > Fraction(1, 1000)
		):
			frappe.throw(_("Job Cards do not cover all operations and receipts of {0}").format(op.wo))
		totals[op.wo] += minutes / 60
		refs[op.wo].extend(r.name for r in found)
	return split_totals(
		receipts, totals, {k: f"{k} · {', '.join(sorted(v))}" for k, v in refs.items()}, "work_order"
	)


def build_rows(figures, source, method, unit=None, figure=None):
	inside = figures.receipts_of(source)
	if not inside or any(settlement.exact(r.qty) <= 0 for r in inside.values()):
		frappe.throw(_("No complete positive receipt quantities for this source"))
	if (
		not figures.is_known(source)
		or source.period < 0
		or (not source.loaded and not source.rule.capitalize_unloaded and source.eligible)
	):
		frappe.throw(_("Check the actual cost, loading evidence and settlement policy first"))
	if any(r.loaded.get(source.key) and name not in inside for name, r in figures.receipts.items()):
		frappe.throw(_("A loaded receipt is outside the eligible item group"))
	if method == QUANTITIES:
		weights, refs = quantities(inside, unit)
	elif method == FIGURE:
		weights, refs = key_figure(figures, inside, figure)
	elif method == HOURS:
		weights, refs = hours(figures, inside)
	else:
		frappe.throw(_("Choose a supported data source"))
	if not weights or any(w <= 0 for w in weights.values()):
		frappe.throw(_("Missing or zero basis"))
	difference = source.eligible - source.loaded
	amounts = source.basis == settlement.AMOUNT
	if amounts:
		# The saved amount is the gross entitlement. ERPNext's existing engine subtracts loading once.
		deltas = variance.share(difference, weights)
	else:
		weights = {k: settlement.exact(float(w)) for k, w in weights.items()}
		if not all(weights.values()):
			frappe.throw(_("A weight would round to zero"))
		deltas = variance.differences(
			source.eligible, weights, {k: r.loaded.get(source.key, 0) for k, r in inside.items()}
		)
	options = json.dumps(
		[source.basis, unit if method == QUANTITIES else None, figure if method == FIGURE else None]
	)
	rows = []
	for name, r in inside.items():
		due = r.loaded.get(source.key, 0) + deltas[name]
		if due < 0:
			frappe.throw(
				_("The reduction exceeds the amount loaded on {0}. Review the basis.").format(r.stock_entry)
			)
		value = figures.money(due) if amounts else float(weights[name])
		rows.append(
			dict(
				expense_account=source.key[0],
				cost_center=source.key[1],
				stock_entry=r.stock_entry,
				stock_entry_row=name,
				item_code=r.item_code,
				batch_no=min(r.batches, default=""),
				value=value,
				generated_value=value,
				generated_from=method,
				generation_options=options,
				source_reference=refs[name],
				adjustment=figures.money(deltas[name]),
			)
		)
	return rows


def verify(figures):
	"""A cancelled reading, a changed conversion or another receipt requires a fresh preview."""
	grouped = defaultdict(list)
	for row in figures.doc.basis:
		if row.generated_from:
			grouped[row.expense_account, row.cost_center].append(row)
	for key, rows in grouped.items():
		source = figures.sources.get(key)
		if not source:
			continue
		first = rows[0]
		basis, unit, figure = json.loads(first.generation_options)
		stale = _("The generated basis for {0} on {1} changed. Preview it again.").format(*key)
		if basis != source.basis:
			figures.problem("BASIS_CHANGED", stale)
			continue
		try:
			current = build_rows(figures, source, first.generated_from, unit, figure)
		except frappe.ValidationError as error:
			frappe.clear_last_message()
			figures.problem("BASIS_CHANGED", f"{stale} {error}")
			continue
		expected = {identity(r): r for r in current}
		if len(rows) != len(expected) or any(
			identity(r) not in expected or any(r.get(k) != expected[identity(r)][k] for k in AUDIT)
			for r in rows
		):
			figures.problem("BASIS_CHANGED", stale)


def generate(doc, sources, method, unit=None, figure=None, preview_token=None):
	doc.check_permission("write")
	doc.check_draft()
	if doc.status == "Under Review" or doc.is_new():
		frappe.throw(_("Save an editable draft first"))
	if isinstance(sources, str):
		sources = frappe.parse_json(sources)
	if not isinstance(sources, list) or not sources or len(set(sources)) != len(sources):
		frappe.throw(_("Choose at least one source without duplicates"))
	# Only saved decisions can be previewed and applied. Never trust the client for policy, amounts or audit data.
	saved = frappe.get_doc(doc.doctype, doc.name)
	saved.check_permission("write")
	saved.check_draft()
	if saved.status == "Under Review" or cstr(saved.modified) != cstr(doc.modified):
		frappe.throw(_("Save an editable draft first"))
	figures = settlement.Settlement(saved)
	settlement.refuse_limited(saved.company)
	figures.policy = figures.read_policy()
	if figures.policy:
		figures.read_sources()
		figures.read_overlaps()
		figures.read_costs()
		figures.read_receipts()
		figures.divide_loading()
	problems = [reason for _code, reason in figures.problems]
	options = {r.name: (r.expense_account, r.cost_center) for r in saved.sources}
	if set(sources) - options.keys():
		frappe.throw(_("Choose a source of this settlement"))
	keys = {options[name] for name in sources}
	rows, summary = [], []
	if not problems:
		for key in sorted(keys):
			source = figures.sources[key]
			if source.basis not in settlement.OWN_VALUES:
				frappe.throw(_("This source takes no receipt values"))
			try:
				added = build_rows(figures, source, method, unit, figure)
			except frappe.ValidationError as error:
				frappe.clear_last_message()
				problems.append(f"{key[0]} · {key[1]} — {error}")
				continue
			rows.extend(added)
			total = sum(figures.units(r["adjustment"]) for r in added)
			summary.append(
				dict(
					account=key[0],
					center=key[1],
					receipts=len(added),
					eligible=figures.money(source.eligible),
					loaded=figures.money(source.loaded),
					difference=figures.money(total),
					values=flt(sum(r["value"] for r in added), 9),
					remaining=figures.money(source.eligible - source.loaded - total),
				)
			)
	old = [r for r in saved.basis if (r.expense_account, r.cost_center) in keys]
	token = monthly.digest([saved.name, str(saved.modified), summary, rows]) if not problems else None
	result = dict(summary=summary, problems=problems, replace=len(old), token=token, sample=rows[:10])
	if not preview_token:
		return result
	if not token or token != preview_token:
		frappe.throw(_("The preview changed. Generate a new preview first."))
	saved.flags.replacing_basis = {identity(r) for r in old}
	saved.flags.generated_basis = {identity(r): r for r in rows}
	saved.basis = [r for r in saved.basis if (r.expense_account, r.cost_center) not in keys]
	for row in rows:
		saved.append("basis", row)
	for i, r in enumerate(saved.basis, 1):
		r.idx = i
	saved.save()
	doc.reload()
	return result


def apply_exceptions(doc, file):
	rows = monthly.read_whole_file(
		file.file_name, file.get_content(), "Production Settlement Basis", EXCEPTIONS, EXCEPTIONS, ("value",)
	)
	available = {identity(r): r for r in doc.basis if r.generated_from}
	seen, changed = set(), []
	try:
		for line, values in rows:
			key = identity(values)
			if key in seen or key not in available:
				frappe.throw(_("Line {0}: duplicate or unknown generated receipt").format(line))
			seen.add(key)
			row = available[key]
			changed.append((row, row.value, row.exception_reason))
			row.value, row.exception_reason = values["value"], values["exception_reason"]
		figures = settlement.compute(doc)
		if figures.wrong_rows or figures.wrong_shares:
			frappe.throw("<br>".join(map(escape_html, [*figures.wrong_rows, *figures.wrong_shares])))
		doc.save()
	except Exception:
		for row, value, reason in changed:
			row.value, row.exception_reason = value, reason
		raise
	return len(changed)
