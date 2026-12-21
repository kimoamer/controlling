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
	# cost is allocated, never a balance: ERPNext puts a cost center on cash, stock and opening lines too
	data = coverage.read(
		{
			"company": cycle.company,
			"from_date": from_date,
			"to_date": to_date,
			"lock": lock,
			"mapping": 0,
			"statement": coverage.PL,
		}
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
	if any(s.target_type != COST_CENTER for s in cycle.segments):
		known, unknown, nowhere = production.loading_by_component(data.lines, cycle.company)
		calc.loading = {key: calc.units(amount) for key, amount in known.items() if calc.units(amount) > 0}
		calc.loading_unknown = {
			c: calc.units(amount) for c, amount in unknown.items() if calc.units(amount) > 0
		}
		calc.loading_nowhere = None if nowhere is None else calc.units(nowhere)
		calc.credits = production.loading_credits(data.lines)
		accounts = coverage.get_accounts(cycle.company)
		calc.components = {name: account.loading_component for name, account in accounts.items()}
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
		# pool key: units an earlier step left out as already in goods or held for review; no later step of
		# the cycle may take them, whatever it moves them to
		self.kept = defaultdict(int)
		self.reservation = {}  # (origin, account): {field: units}, see plan_loading
		# {field: units} of the reservation met by lines an applied run of this cycle already took from: what
		# that run left out of them stays theirs, and does not fall on the other lines of the period
		self.earlier = defaultdict(int)
		self.prior = set()  # (step, GL Entry) an applied run of this cycle already took its share of
		self.reserved = {}  # GL Entry: units a sale is directly linked to
		# operating cost already put on goods: {(department, component): units}, {department: units}
		self.loading, self.loading_unknown, self.loading_nowhere = {}, {}, 0
		self.components = {}  # account: the workstation rate component it pays for
		self.credits = set()  # GL Entry: the ledger's credit for operating cost loaded on goods
		self.received = defaultdict(lambda: defaultdict(int))  # holder: {(account, center, origin): units}
		self.temporary = capabilities.temporary_allocation(cycle.company, from_date, to_date)
		self.out = frappe._dict(segments=[], shares=[], lines=[], problems=[], review=[])

	def units(self, amount):
		return round(flt(amount, self.precision) * self.unit)

	def money(self, units):
		return flt(units / self.unit, self.precision)

	def within(self, doctype, top, name):
		a, b = self.trees[doctype].get(top), self.trees[doctype].get(name)
		return bool(a and b and a.lft <= b.lft and b.rgt <= a.rgt)

	def run(self):
		if any(s.target_type != COST_CENTER for s in self.cycle.segments):
			self.plan_loading()
		for segment in sorted(self.cycle.segments, key=lambda s: s.sequence):
			self.run_segment(segment)
		out = self.out
		out.moved = self.money(sum(self.taken.values()))
		out.temporary_allocation = self.temporary.reference
		if self.temporary.problem and any(s.temporary for s in out.segments):
			out.review.append(self.temporary.problem)
		products = any(s.target_type != COST_CENTER for s in self.cycle.segments)
		if products and self.loading_nowhere is None:
			out.review.append(
				_(
					"This ERPNext does not mark operating cost on stock entries: what goods already carry is unknown."
				)
			)
		elif products and self.loading_nowhere:
			out.review.append(
				_("{0} loaded on goods cannot be traced to a department. Review before approval.").format(
					self.money(self.loading_nowhere)
				)
			)
		if self.data.changed_runs:
			out.problems.append(
				_("{0} was applied on ledger lines that changed afterwards; reverse it first").format(
					", ".join(self.data.changed_runs)
				)
			)
		out.nothing_to_allocate = not out.lines and not out.problems
		if out.nothing_to_allocate:
			out.problems.append(self.why_nothing())
		out.fingerprint = hashlib.sha256(
			json.dumps(
				[
					self.cycle.name,
					str(self.from_date),
					str(self.to_date),
					out.segments,
					out.shares,
					out.lines,
					out.review,
					out.temporary_allocation,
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
		row.pool_lines = len(pool)
		available = round(Fraction(sum(pool.values())) * Fraction(str(segment.source_percent or 100)) / 100)
		shares, basis, problem = {}, {}, None
		if available:
			shares, basis, problem = self.shares(segment, available, row)
		if problem:
			shares = {}
			row.problem = problem
			self.out.problems.append(_("Segment {0}: {1}").format(segment.sequence, problem))
		allocated = sum(shares.values())
		totals.update(pool=sum(pool.values()), allocated=allocated)
		totals["remaining"] = totals["pool"] - allocated
		row.update({field: self.money(units) for field, units in totals.items()})
		row.pool_units, row.available_units = totals["pool"], available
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
		pool, retained = {}, {}
		totals = dict.fromkeys(
			(
				"ledger",
				"consumed",
				"held",
				"ledger_allocated",
				"direct",
				"received",
				"retained",
				"temporary",
				"loaded",
				"pending_review",
				"unclassified_held",
			),
			0,
		)
		if segment.take_from in (LEDGER, BOTH):
			for line in self.data.lines:
				if not self.within(COST_CENTER, segment.source, line.cost_center) or (
					segment.account and not self.within("Account", segment.account, line.account)
				):
					continue
				amount = self.units(line.amount)
				key = (line.name, line.account, line.cost_center, line.cost_center)
				left = self.units(line.open) - self.taken[line.name] - self.kept[key]
				totals["ledger"] += amount
				totals["consumed"] += amount - left
				if self.temporary.covers(line):
					totals["temporary"] += left
				elif HELD & set(line.reasons):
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
						retained[key] = left
					elif left:
						pool[key] = left
		if segment.take_from in (EARLIER, BOTH):
			for holder, parts in self.received.items():
				if holder != (segment.source_type, segment.source) and not (
					holder[0] == segment.source_type == COST_CENTER
					and self.within(COST_CENTER, segment.source, holder[1])
				):
					continue
				for (account, center, origin), units in parts.items():
					units -= self.kept["", account, center, origin, holder[1]]
					if units and (not segment.account or self.within("Account", segment.account, account)):
						pool["", account, center, origin, holder[1]] = units
						totals["received"] += units
		if segment.target_type != COST_CENTER:
			self.leave_out_loaded(retained, self.earlier)
			self.leave_out_loaded(pool, totals)
		return pool, totals

	def plan_loading(self):
		"""Decide once, before any step, what of each department's cost goods already carry.

		Ledger lines any step may take are summed by the department they were posted in (their origin) and by
		the component their account is loaded through (labour, say), whatever the order or the account filters
		of the steps. For each component the classified accounts together meet what the operations loaded:
		that much is confirmed loaded, the rest pending review. What loading no classified account absorbed,
		and loading whose component is unknown, may be an account without a component: as much of those is
		held as a separate, precautionary balance that never uses up confirmed loading. Each amount is shared
		over the accounts by their cost, so the result is the same whichever step meets an account first.
		When ERPNext marks no loading at all, every account with a component is pending review.

		{(origin, account): {field: units}}, taken by the steps to products as the cost reaches them."""
		self.reservation = defaultdict(lambda: defaultdict(int))
		self.reach = {}  # (step, account): whether it reaches products
		sources = [s for s in self.cycle.segments if s.take_from in (LEDGER, BOTH)]
		cost = defaultdict(int)  # (origin, account): units a step may bring to a product
		credits = defaultdict(int)
		for line in self.data.lines:
			if self.temporary.covers(line) or HELD & set(line.reasons):
				continue
			if not any(
				self.within(COST_CENTER, s.source, line.cost_center)
				and (not s.account or self.within("Account", s.account, line.account))
				and (line.proof != coverage.SPLIT or s.include_ledger_allocated)
				and not (line.project and s.leave_out_projects)
				and self.reaches_products(s, line.account)
				for s in sources
			):
				continue
			if line.name in self.credits:
				credits[line.cost_center, line.account] += self.units(line.open)
				continue
			cost[line.cost_center, line.account] += self.units(line.open) - self.reserved.get(line.name, 0)
		review = self.out.review
		for (center, account), units in sorted(credits.items()):
			self.out.problems.append(
				_(
					"{0} on {1} in {2} is the ledger's credit for operating cost loaded on goods, and a step to products takes it: the loading would come off the products a second time. Leave {1} out of those steps with an account filter."
				).format(self.money(units), account, center)
			)

		def share(field, units, accounts):
			if units <= 0:
				return
			for account, part in apportion(units, {a: cost[center, a] for a in accounts}).items():
				self.reservation[center, account][field] += part

		for center in sorted({center for center, _account in cost}):
			accounts = [a for (c, a), units in cost.items() if c == center and units > 0]
			by_component = defaultdict(list)
			for account in accounts:
				by_component[self.components.get(account)].append(account)
			unclassified = sorted(by_component.pop(None, []))
			if self.loading_nowhere is None:
				for component, names in sorted(by_component.items()):
					total = sum(cost[center, a] for a in names)
					share("pending_review", total, names)
					review.append(
						_(
							"{0}, {1}: {2} pending review. Its accounts are loaded through operation rates, and this ERPNext does not show what goods already carry."
						).format(center, _(component), self.money(total))
					)
				continue
			spare = 0  # loading of the department no classified account absorbed
			for component in sorted({*by_component, *(k for c, k in self.loading if c == center)}):
				names = sorted(by_component.get(component, []))
				total = sum(cost[center, a] for a in names)
				loading = self.loading.get((center, component), 0)
				loaded = min(total, loading)
				spare += loading - loaded
				if loading > total:
					review.append(
						_(
							"{0}, {1}: {2} loaded on goods is more than the cost of its accounts that reaches them ({3}). The difference is not allocated; reconcile it with the Production Cost report."
						).format(center, _(component), self.money(loading - total), self.money(total))
					)
				if loading <= 0 or not total:
					continue
				share("loaded", loaded, names)
				share("pending_review", total - loaded, names)
				review.append(
					_(
						"{0}, {1}: {2} in the ledger, {3} of it already in the value of goods through operation rates; {4} held for review."
					).format(
						center,
						_(component),
						self.money(total),
						self.money(loaded),
						self.money(total - loaded),
					)
				)
			unknown = self.loading_unknown.get(center, 0)
			total = sum(cost[center, a] for a in unclassified)
			held = min(total, spare + unknown)
			share("unclassified_held", held, unclassified)
			for account, units in sorted(self.reservation_of(center, unclassified).items()):
				review.append(
					_(
						"{0}, {1}: {2} held until the account's Loaded Through Operation Rates As is set, since the department's operations loaded cost on goods."
					).format(center, account, self.money(units))
				)
			# loading whose component is unknown, beyond the unclassified accounts, may be any other cost
			rest = unknown - max(0, held - spare)
			free = {a: cost[center, a] - sum(self.reservation[center, a].values()) for a in accounts}
			free = {a: units for a, units in free.items() if units > 0}
			others = min(rest, sum(free.values()))
			if others > 0:
				for account, part in apportion(others, free).items():
					self.reservation[center, account]["unclassified_held"] += part
				review.append(
					_(
						"{0}: {1} held for review, since goods already carry operating cost of this department whose cost component is unknown."
					).format(center, self.money(others))
				)

	def reaches_products(self, segment, account):
		"""Whether what the step moves of the account can reach a step to products: directly, or through later
		steps that take it from the centers it went to. A step with no target rows reaches any later one."""
		key = (segment.sequence, account)
		if key not in self.reach:
			targets = [t.target for t in self.cycle.targets if t.sequence == segment.sequence]
			self.reach[key] = segment.target_type != COST_CENTER or any(
				later.sequence > segment.sequence
				and later.take_from in (EARLIER, BOTH)
				and later.source_type == COST_CENTER
				and (not later.account or self.within("Account", later.account, account))
				and (not targets or any(self.within(COST_CENTER, later.source, t) for t in targets))
				and self.reaches_products(later, account)
				for later in self.cycle.segments
			)
		return self.reach[key]

	def reservation_of(self, center, accounts):
		return {
			a: self.reservation[center, a]["unclassified_held"]
			for a in accounts
			if self.reservation[center, a]["unclassified_held"]
		}

	def leave_out_loaded(self, pool, totals):
		"""Take out of a step to products what plan_loading reserved for the cost's department and account,
		as far as this step brings it. A reservation is used once: what one step left out, the next does not
		meet again, and what is left out stays out for the rest of the cycle."""
		for key in sorted(pool, key=str):
			if pool[key] <= 0:
				continue
			reservation = self.reservation.get((key[3], key[1]))
			if not reservation:
				continue
			for field in ("loaded", "pending_review", "unclassified_held"):
				take = min(pool[key], reservation[field])
				if take <= 0:
					continue
				reservation[field] -= take
				pool[key] -= take
				self.kept[key] += take
				totals[field] += take
				if field != "loaded" and "held" in totals:
					totals["held"] += take
			if not pool[key]:
				del pool[key]

	def why_nothing(self):
		"""The reason no line moved, never only that there is no amount when there is one."""
		runs = {run for line in self.data.lines if line.runs for run in line.runs.split(",")}
		segments = self.out.segments
		if any(s.retained for s in segments):
			return _(
				"Nothing is left to allocate: this cycle's step already took its share of these ledger lines in {0}."
			).format(", ".join(sorted(runs)) or _("an applied run"))
		if any(s.pool_units and not s.available_units for s in segments):
			return _("The share of the source is smaller than the smallest unit of the currency.")
		if any(s.pool_lines and not s.pool_units for s in segments):
			return _("The source lines add up to zero in this period.")
		if any(s.temporary or s.loaded or s.held or s.direct for s in segments):
			return _("Every amount of the sources is held, direct or split elsewhere; see the steps.")
		if runs:
			return _("Nothing is left to allocate. Applied runs of the period: {0}").format(
				", ".join(sorted(runs))
			)
		return _("The sources have no amount in this period")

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
				row.name
				for row in found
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
