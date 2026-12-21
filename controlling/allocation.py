"""Management allocation: what one Allocation Cycle moves in one period. Reads only; Allocation Run stores it.

Nothing is posted. Each segment takes a pool out of its source (minus lines) and gives all of it to its
targets (plus lines), so every segment adds up to zero and a center passed through is never counted twice.
Amounts are whole units of the currency's smallest coin: no share is ever a rounded float.
"""

import hashlib
import json
from collections import defaultdict
from fractions import Fraction
from math import floor

import frappe
from frappe import _
from frappe.utils import flt

from controlling import capabilities, coverage, drivers

COST_CENTER = "Cost Center"
LEDGER, EARLIER, BOTH = "Ledger", "Earlier Segments", "Ledger and Earlier Segments"
PERCENTAGE, WEIGHT, EQUAL, DRIVER, FIXED = (
	"Percentage",
	"Fixed Weight",
	"Equal Parts",
	"Key Figure",
	"Fixed Amount Only",
)
# not allocated until somebody looks: the amount or its owner is in doubt
HELD = {"CC_INVALID", "SPLIT_UNCERTAIN", "FX_MISMATCH", "REF_AMOUNT"}


def apportion(amount, weights):
	"""Split whole `amount` by {key: weight}: largest remainders first, equal ones in key order."""
	total = sum(weights.values())
	raw = {key: Fraction(amount) * weight / total for key, weight in weights.items()}
	out = {key: floor(value) for key, value in raw.items()}
	left = amount - sum(out.values())
	for key in sorted(raw, key=lambda k: (out[k] - raw[k], str(k)))[:left]:
		out[key] += 1
	return out


def share_out(available, targets, weights):
	"""({target: units}, problem): fixed amounts first, then the rest by weight. Empty weights leave the rest."""
	sign = -1 if available < 0 else 1
	shares = {target: sign * units for target, units in targets.items() if units}
	rest = available - sum(shares.values())
	if rest * sign < 0:
		return {}, _("The fixed amounts are more than the source")
	if weights and rest:
		if min(weights.values()) < 0:
			return {}, _("A target has a negative basis")
		if not sum(weights.values()):
			return {}, _("The basis of all targets together is zero")
		shares.update(apportion(rest, weights))
	return shares, None


def spread(groups, shares):
	"""Distribute contra entries first, then use the remaining integer capacity of each target."""
	out = {}
	left = dict(shares)
	sign = -1 if sum(shares.values()) < 0 else 1
	ordered = sorted(groups, key=lambda g: (groups[g] * sign >= 0, abs(groups[g]), str(g)))
	for group in ordered[:-1]:
		weights = shares if groups[group] * sign < 0 else left
		for target, units in apportion(groups[group], weights).items():
			out[group, target] = units
			left[target] -= units
	out.update({(ordered[-1], target): units for target, units in left.items()})
	return out


def compute(cycle, from_date, to_date, lock=False):
	"""{segments, shares, lines, fingerprint, problems} of the cycle for the period."""
	data = coverage.read(
		{"company": cycle.company, "from_date": from_date, "to_date": to_date, "lock": lock, "mapping": 0}
	)
	if data.restricted:  # a pool computed from part of the ledger would be wrong, not just partial
		frappe.throw(
			_("Your permissions do not cover the whole ledger of {0}, so it cannot be allocated.").format(
				cycle.company
			),
			frappe.PermissionError,
		)
	# Resolve sales commitments once per preview, after verifying the company's scope.
	from controlling import management_lines, production, profitability

	calc = Calculation(cycle, from_date, to_date, data)
	calc.reserved = profitability.reserved_costs(data.lines, calc.units)
	if any(s.target_type in ("Item", "Item Group") for s in cycle.segments):
		identified = defaultdict(float)
		_moves, unknown = production.loaded_by_department(data.lines, cycle.company, identified)
		calc.loading_unverified = unknown is None or bool(unknown)
		for center, amount in identified.items():
			calc.loading[center] = calc.units(amount)
	if any(line.runs for line in data.lines):
		calc.prior = management_lines.used_by_cycle(cycle.name, from_date, to_date, lock)
	return calc.run()


class Calculation:
	def __init__(self, cycle, from_date, to_date, data):
		self.cycle, self.from_date, self.to_date, self.data = cycle, from_date, to_date, data
		precision = frappe.get_precision("GL Entry", "debit", currency=data.currency)
		if precision is None:
			precision = 2
		self.unit = 10**precision
		self.precision = precision
		self.trees = {
			doctype: {
				d.name: d
				for d in frappe.get_all(
					doctype, filters={"company": cycle.company}, fields=["name", "lft", "rgt", "is_group"]
				)
			}
			for doctype in (COST_CENTER, "Account")
		}
		self.taken = defaultdict(int)  # GL Entry: units moved by earlier segments of this calculation
		self.prior = set()
		self.reserved = {}
		self.loading = defaultdict(int)
		self.loading_unverified = False
		self.received = defaultdict(lambda: defaultdict(int))  # holder: {(account, center, origin): units}
		self.temporary = capabilities.temporary_allocation_sources(cycle.company, from_date, to_date)
		self.out = frappe._dict(segments=[], shares=[], lines=[], problems=[])

	def units(self, amount):
		return round(flt(amount, self.precision) * self.unit)

	def money(self, units):
		return flt(units / self.unit, self.precision)

	def within(self, doctype, top, name):
		a, b = self.trees[doctype].get(top), self.trees[doctype].get(name)
		return bool(a and b and a.lft <= b.lft and b.rgt <= a.rgt)

	def run(self):
		for segment in sorted(self.cycle.segments, key=lambda s: s.sequence):
			self.run_segment(segment)
		out = self.out
		out.moved = self.money(sum(self.taken.values()))
		# A workstation credit alone does not identify which expense accounts it absorbed.
		# Surface possible overlap for review, without making a journal or guessing a net charge.
		product_centers = {
			line.cost_center for line in out.lines if line.holder_type in ("Item", "Item Group")
		}
		out.loading_review = {
			center: self.money(self.loading[center])
			for center in sorted(product_centers) if self.loading[center] > 0
		}
		out.loading_unverified = self.loading_unverified and bool(product_centers)
		if self.data.changed_runs:
			out.problems.append(
				_("{0} was applied on ledger lines that changed afterwards; reverse it first").format(
					", ".join(self.data.changed_runs)
				)
			)
		out.nothing_to_allocate = not out.lines and not out.problems
		if out.nothing_to_allocate:
			runs = {run for line in self.data.lines if line.runs for run in line.runs.split(",")}
			out.problems.append(
				_("Nothing is left to allocate. Applied runs of the period: {0}").format(
					", ".join(sorted(runs))
				)
				if runs
				else _("The sources have no amount in this period")
			)
		out.fingerprint = hashlib.sha256(
			json.dumps(
				[
					self.cycle.name,
					str(self.from_date),
					str(self.to_date),
					out.segments,
					out.shares,
					out.lines,
					out.loading_review,
					out.loading_unverified,
				],
				sort_keys=True,
				default=str,
			).encode()
		).hexdigest()[:32]
		return out

	def run_segment(self, segment):
		row = frappe._dict(
			sequence=segment.sequence,
			title=segment.title,
			source_type=segment.source_type,
			source=segment.source,
			cost_center=segment.source if segment.source_type == COST_CENTER else None,
		)
		pool, totals = self.pool(segment)
		available = round(Fraction(sum(pool.values())) * Fraction(str(segment.source_percent or 100)) / 100)
		shares, basis, problem = {}, {}, None
		clash = sorted({key[2] for key in pool if key[0]} & self.temporary)
		if clash:
			problem = _("{0} is still split by the temporary allocation of Financial Budget").format(
				", ".join(clash)
			)
		elif available:
			shares, basis, problem = self.shares(segment, available, row)
		if problem:
			shares = {}
			row.problem = problem
			self.out.problems.append(_("Segment {0}: {1}").format(segment.sequence, problem))
		allocated = sum(shares.values())
		totals.update(pool=sum(pool.values()), allocated=allocated)
		totals["remaining"] = totals["pool"] - allocated
		row.update({field: self.money(units) for field, units in totals.items()})
		self.out.segments.append(row)
		if allocated:
			self.move(segment, pool, shares, allocated)
		for target in sorted({*shares, *basis}):
			units = shares.get(target, 0)
			self.out.shares.append(
				frappe._dict(
					sequence=segment.sequence,
					target_type=segment.target_type,
					target=target,
					cost_center=target if segment.target_type == COST_CENTER else row.cost_center,
					basis=float(basis.get(target) or 0),
					percent=units / allocated * 100 if allocated else 0,
					amount=self.money(units),
				)
			)

	def pool(self, segment):
		"""({(gl entry, account, center, origin): units}, the parts of the source left out and why)."""
		pool = {}
		totals = dict.fromkeys(
			("ledger", "consumed", "held", "ledger_allocated", "direct", "received", "retained"), 0
		)
		if segment.take_from in (LEDGER, BOTH):
			for line in self.data.lines:
				if not self.within(COST_CENTER, segment.source, line.cost_center) or (
					segment.account and not self.within("Account", segment.account, line.account)
				):
					continue
				amount = self.units(line.amount)
				left = self.units(line.open) - self.taken[line.name]
				totals["ledger"] += amount
				totals["consumed"] += amount - left
				if HELD & set(line.reasons):
					totals["held"] += left
				elif line.proof == coverage.SPLIT and not segment.include_ledger_allocated:
					totals["ledger_allocated"] += left
				elif line.project and segment.leave_out_projects:
					totals["direct"] += left
				else:
					direct = self.reserved.get(line.name, 0)
					if direct and (direct * left <= 0 or abs(direct) > abs(left)):
						totals["held"] += left
						self.out.problems.append(
							_("A direct sale overlaps a previous allocation of {0}. Review the run.").format(
								line.name
							)
						)
						continue
					totals["direct"] += direct
					left -= direct
					if left and (segment.sequence, line.name) in self.prior:
						totals["retained"] += left
					elif left:
						pool[line.name, line.account, line.cost_center, line.cost_center] = left
		if segment.take_from in (EARLIER, BOTH):
			for holder, parts in self.received.items():
				if holder != (segment.source_type, segment.source) and not (
					holder[0] == segment.source_type == COST_CENTER
					and self.within(COST_CENTER, segment.source, holder[1])
				):
					continue
				for (account, center, origin), units in parts.items():
					if units and (not segment.account or self.within("Account", segment.account, account)):
						pool["", account, center, origin, holder[1]] = units
						totals["received"] += units
		return pool, totals

	def shares(self, segment, available, row):
		targets = [t for t in self.cycle.targets if t.sequence == segment.sequence]
		fixed = {t.target: self.units(t.fixed_amount) for t in targets}
		open_targets = [t for t in targets if not t.fixed_amount]
		weights, problem = {}, None
		if segment.method in (PERCENTAGE, WEIGHT):
			weights = {t.target: Fraction(str(t.value or 0)) for t in open_targets}
		elif segment.method == EQUAL:
			weights = {t.target: Fraction(1) for t in open_targets}
		elif segment.method == DRIVER and (open_targets or not targets):
			reading = drivers.read(
				segment.key_figure,
				self.cycle.company,
				self.from_date,
				self.to_date,
				[t.target for t in open_targets],
				missing_is_zero=segment.missing_reading == "Count as Zero",
			)
			weights, problem = reading.weights, reading.problem
			if not problem and not targets:
				problem = self.automatic_target_problem(segment, weights)
			row.unit = reading.unit
			row.basis_left_out = float(reading.left_out)
		row.basis_total = float(sum(weights.values()))
		shares = {}
		if not problem:
			shares, problem = share_out(available, fixed, weights)
		return shares, weights, problem

	def automatic_target_problem(self, segment, weights):
		"""Generated targets have no target rows at cycle validation time."""
		kind = segment.target_type
		for previous in self.cycle.segments:
			if previous.sequence > segment.sequence or previous.source_type != kind:
				continue
			for name in weights:
				if name == previous.source or (
					kind == COST_CENTER and self.within(kind, previous.source, name)
				):
					return _("Circular allocation to {0} from the key figure").format(name)
		meta = frappe.get_meta(kind)
		fields = ["name"] + [key for key in ("company", "is_group", "disabled") if meta.has_field(key)]
		names = sorted(weights)
		for start in range(0, len(names), coverage.BATCH):
			batch = names[start : start + coverage.BATCH]
			found = frappe.get_all(kind, filters={"name": ("in", batch)}, fields=fields)
			valid = {
				row.name for row in found
				if not row.get("disabled")
				and (not row.get("company") or row.company == self.cycle.company)
				and not (kind == COST_CENTER and row.get("is_group"))
			}
			if set(batch) - valid:
				return _("The key figure has an invalid beneficiary for this company")

	def move(self, segment, pool, shares, allocated):
		"""Minus lines on the source, one per ledger line, and plus lines on the targets, by account."""
		groups = defaultdict(int)
		by_name = {line.name: line for line in self.data.lines} if any(key[0] for key in pool) else {}
		for key, units in apportion(allocated, pool).items():
			if not units:
				continue
			entry, account, center, origin = key[:4]
			groups[account, center, origin] += units
			line = frappe._dict(
				account=account,
				cost_center=center,
				origin_cost_center=origin,
				holder_type=COST_CENTER if entry else segment.source_type,
				holder=center if entry else key[4],
			)
			if entry:
				self.taken[entry] += units
				line.update(
					gl_entry=entry,
					posting_date=by_name[entry].posting_date,
					source_amount=by_name[entry].amount,
				)
			else:
				self.received[line.holder_type, line.holder][account, center, origin] -= units
			self.add_line(segment, line, -units)
		for ((account, center, origin), target), units in spread(groups, shares).items():
			if not units:
				continue
			# a target that is not a cost center is a detail: the responsible center stays the source's
			if segment.target_type == COST_CENTER:
				center = target
			self.received[segment.target_type, target][account, center, origin] += units
			line = frappe._dict(
				account=account,
				cost_center=center,
				origin_cost_center=origin,
				holder_type=segment.target_type,
				holder=target,
			)
			self.add_line(segment, line, units)

	def add_line(self, segment, line, units):
		line.update(sequence=segment.sequence, amount=self.money(units))
		line.setdefault("posting_date", self.to_date)
		self.out.lines.append(line)
