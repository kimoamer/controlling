"""Management allocation: what one Allocation Cycle moves in one period. Reads only; Allocation Run stores it.

Nothing is posted. Each segment takes a pool out of its source (minus lines) and gives all of it to its
targets (plus lines), so every segment adds up to zero and a center passed through is never counted twice.
Amounts are whole units of the currency's smallest coin: no share is ever a rounded float.
"""

import hashlib
import json
from collections import defaultdict
from fractions import Fraction
from functools import cache
from math import floor

import frappe
from frappe import _
from frappe.utils import flt, getdate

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
# why a step to products leaves cost out, see plan_loading; in the order it is met
FIELDS = ("loaded", "pending_review", "unclassified_held")


def apportion(amount, weights):
	"""Split whole `amount` by {key: weight}: largest remainders first, equal ones in key order."""
	total = sum(weights.values())
	raw = {key: Fraction(amount) * weight / total for key, weight in weights.items()}
	out = {key: floor(value) for key, value in raw.items()}
	left = amount - sum(out.values())
	for key in sorted(raw, key=lambda k: (out[k] - raw[k], str(k)))[:left]:
		out[key] += 1
	return out


def place(holds, rooms):
	"""Share {field: units} over rooms of {destination: capacity}, one room after the other, by capacity.

	{destination: {field: units}}. No destination gets more than its capacity, all fields together."""
	holds, out = dict(holds), defaultdict(lambda: defaultdict(int))
	for room in rooms:
		left = {key: units for key, units in room.items() if units > 0}
		for field in FIELDS:
			units = min(holds.get(field, 0), sum(left.values()))
			if units <= 0:
				continue
			holds[field] -= units
			for key, part in apportion(units, left).items():
				left[key] -= part
				out[key][field] += part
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
			"cycle": cycle.name,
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
		if data.history:
			saved = {}
			for run in reversed(data.history.runs):
				readings = defaultdict(list)
				for row in run.loading or ():
					readings[row[0]].append(row)
				saved.update(readings)
			calc.loading_read = production.loading_rows(data.lines, cycle.company, saved)
			known, unknown, nowhere = production.by_component(calc.leave_out_met(calc.loading_read))
		else:
			known, unknown, nowhere = production.loading_by_component(data.lines, cycle.company)
		calc.loading = {key: calc.units(amount) for key, amount in known.items() if calc.units(amount) > 0}
		calc.loading_unknown = {
			c: calc.units(amount) for c, amount in unknown.items() if calc.units(amount) > 0
		}
		calc.loading_nowhere = None if nowhere is None else calc.units(nowhere)
		calc.credits = production.loading_credits(data.lines)
		accounts = coverage.get_accounts(cycle.company)
		calc.components = {name: account.loading_component for name, account in accounts.items()}
	if data.history or any(line.runs for line in data.lines):
		calc.prior = management_lines.used_by_cycle(cycle.name, from_date, to_date, lock)
	out = calc.run()
	if lock:  # being approved: keep which loading these holds answer for
		out.loading_met, out.loading = [], []
		if calc.met:
			if calc.loading_read is None:
				calc.loading_read = production.loading_rows(data.lines, cycle.company)
			out.loading_met, out.loading = calc.met_by_voucher(calc.loading_read), calc.loading_read
		out.loading_dates = {row[0]: str(calc.dates[row[0]]) for row in out.loading_met}
	return out


class Calculation:
	def __init__(self, cycle, from_date, to_date, data):
		self.cycle, self.from_date, self.to_date, self.data = cycle, from_date, to_date, data
		self.precision = coverage.currency_precision(data.currency)
		self.unit = 10**self.precision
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
		self.tags = {}  # pool key: {field: units} of the reservation the cost there carries, wherever it moves
		# (department, component or None): loading this calculation holds cost for
		self.met = defaultdict(int)
		self.prior = set()  # (step, GL Entry) an applied run of this cycle already decided about
		# (department, component): periods of applied runs that met its loading
		self.answered = defaultdict(list)
		self.held_before = {}  # GL Entry: units an applied run of this cycle held, with the loading they met
		self.late_credits = {}  # GL Entry: units of a credit on cost applied runs held, see find_late_credits
		self.loading_read = None  # rows of production.loading_rows
		self.loading_open = None  # {(department, component, stock entry): units} no applied run held cost for
		self.reserved = {}  # GL Entry: units a sale is directly linked to
		# operating cost already put on goods: {(department, component): units}, {department: units}
		self.loading, self.loading_unknown, self.loading_nowhere = {}, {}, 0
		self.components = {}  # account: the workstation rate component it pays for
		self.credits = set()  # GL Entry: the ledger's credit for operating cost loaded on goods
		self.by_name = {line.name: line for line in data.lines}
		self.dates = {  # stock entry: its date
			line.voucher_no: getdate(line.posting_date)
			for line in data.lines
			if line.voucher_type == "Stock Entry"
		}
		self.received = defaultdict(lambda: defaultdict(int))  # holder: {(account, center, origin): units}
		self.temporary = capabilities.temporary_allocation(cycle.company, from_date, to_date)
		self.out = frappe._dict(segments=[], shares=[], lines=[], problems=[], review=[], holds=[])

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
		if not out.problems:
			for (center, account), holds in sorted(self.reservation.items()):
				if sum(holds.values()):
					out.review.append(
						_(
							"{0}, {1}: {2} goods already carry went with the cost to centers no later step takes on to products. It was not left out of any product."
						).format(center, account, self.money(sum(holds.values())))
					)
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
					out.lines + out.holds,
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
		moved = self.move(segment, pool, shares, allocated) if allocated else {}
		if not problem:
			self.record_unmoved(segment, pool, moved)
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
			(
				"ledger",
				"consumed",
				"held",
				"ledger_allocated",
				"direct",
				"received",
				"retained",
				"temporary",
				*FIELDS,
			),
			0,
		)
		if segment.take_from in (LEDGER, BOTH):
			for line in self.data.lines:
				if not self.covers(segment, line):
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
					# what an applied run of the cycle decided stays its decision, whatever left it there
					before = left
					if (segment.sequence, line.name) not in self.prior:
						before = min(max(left, 0), self.held_before.get(line.name, 0))
						before += self.late_credits.get(line.name, 0)
					totals["retained"] += before
					if left - before:
						pool[key] = left - before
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
			self.leave_out_loaded(segment, pool, totals)
		return pool, totals

	def covers(self, segment, line):
		return self.within(COST_CENTER, segment.source, line.cost_center) and (
			not segment.account or self.within("Account", segment.account, line.account)
		)

	def takes(self, segment, line):
		"""Whether the line is in the step's own pool: not left to the ledger or a project, nor decided by an
		applied run."""
		return (
			segment.take_from in (LEDGER, BOTH)
			and self.covers(segment, line)
			and (line.proof != coverage.SPLIT or segment.include_ledger_allocated)
			and not (line.project and segment.leave_out_projects)
			and (segment.sequence, line.name) not in self.prior
		)

	def leave_out_met(self, rows):
		"""Read what applied runs of the cycle held: their lines, and the loading those holds answer for. The rows
		of loading that is still open, each stock entry matched with itself only."""
		history = self.data.history
		self.held_before = {name: self.units(amount) for name, amount in history.holds.items()}
		read = defaultdict(dict)  # stock entry: {(department, component): units}
		for voucher, center, component, amount in rows or ():
			read[voucher][center, component] = self.units(amount)
		left = {voucher: dict(parts) for voucher, parts in read.items()}
		coins = {}  # run of 0.7.0: units it met that its record puts on no entry, or on one that has no room
		sure = {}  # the same run: whether its lines and this period show all it met
		for run in history.runs:
			met, saved = defaultdict(lambda: defaultdict(int)), defaultdict(dict)
			for voucher, center, component, amount in run.loading_met or ():
				self.answered[center, component].append((getdate(run.from_date), getdate(run.to_date)))
				met[voucher][center, component] += self.units(amount)
			for voucher, center, component, amount in run.loading or ():
				saved[voucher][center, component] = self.units(amount)
			gone, changed = self.gone(run, met.keys() - self.dates.keys()), []
			unsaved = run.loading_met is not None and run.loading is None
			if unsaved and rows is not None:
				known = sum(sum(parts.values()) for parts in met.values())
				held = [row for row in history.rows if row.allocation_run == run.name and row.met]
				coins[run.name] = max(0, sum(self.units(row.met) for row in held) - known)
				# where a move took a share of the cost, the lines hold that share of what the run met
				sure[run.name] = self.inside(run) and all(row.gl_entry for row in held)
			for voucher, parts in sorted(met.items()):
				if voucher not in self.dates or rows is None:
					continue
				if unsaved:
					over = self.match_unsaved(left.get(voucher, {}), parts)
					coins[run.name] += over
					if over > len(run.loading_met):  # more than a coin of rounding for each of its rows
						changed.append(voucher)
				elif read.get(voucher) != saved[voucher]:
					changed.append(voucher)
				else:
					for key, units in parts.items():
						left[voucher][key] -= units
			if gone:
				self.out.problems.append(
					_(
						"{0} held cost for operating cost loaded by {1}, which the ledger of the period no longer has. Reverse the run and make it again to release the hold."
					).format(run.name, ", ".join(gone))
				)
			if changed:
				coins.pop(run.name, None)
				self.out.problems.append(
					_(
						"{0} held cost for operating cost loaded by {1}, whose amount, department or cost components are read differently now and cannot be matched with what the run recorded. Reverse the run and make it again."
					).format(run.name, ", ".join(changed))
				)
		for run in history.runs:  # once every run took its own, what is open is open for all of them
			if run.name in coins:
				self.place_coins(run, coins[run.name], sure[run.name], left)
		if rows is None:
			return None
		self.loading_open = {
			(*key, voucher): u for voucher, parts in left.items() for key, u in parts.items()
		}
		return [
			(voucher, center, component, self.money(units))
			for (center, component, voucher), units in self.loading_open.items()
			if units
		]

	def gone(self, run, missing):
		"""The stock entries the run met that this period should show and does not: cancelled, or deleted. One of
		another month is not missing."""
		dates = {name: getdate(date) for name, date in run.dates.items()}
		unknown = sorted(missing - dates.keys())
		for start in range(0, len(unknown), coverage.BATCH):  # runs approved before 0.7.2
			for entry in frappe.get_all(
				"Stock Entry",
				filters={
					"name": ("in", unknown[start : start + coverage.BATCH]),
					"company": self.cycle.company,
				},
				fields=["name", "posting_date"],
			):
				dates[entry.name] = getdate(entry.posting_date)
		start, end = getdate(self.from_date), getdate(self.to_date)
		return sorted(name for name in missing if name not in dates or start <= dates[name] <= end)

	def match_unsaved(self, left, met):
		"""Take out of an entry's loading what a run of 0.7.0 met: it kept no reading of the whole entry. The units
		that find no room in it, as it is read now."""
		if sum(met.values()) >= sum(left.values()):  # all of it, whatever its component is read as now
			over = sum(met.values()) - sum(left.values())
			left.update(dict.fromkeys(left, 0))
			return over
		over = 0
		for key, units in met.items():
			part = min(units, left.get(key, 0))
			if part:
				left[key] -= part
			over += units - part
		return over

	def place_coins(self, run, coins, sure, left):
		"""A run of 0.7.0 rounded each entry alone and gave the difference to one of them, or to none. Those coins
		were met by entries of its own period: all that is open there, or it cannot be said which."""
		start, end = getdate(run.from_date), getdate(run.to_date)
		open_units = {
			voucher: sum(parts.values())
			for voucher, parts in left.items()
			if start <= self.dates[voucher] <= end and any(parts.values())
		}
		total = sum(open_units.values())
		if not total:
			return
		if coins >= total and self.inside(run):  # else they may be of an entry this period does not show
			for voucher in open_units:
				left[voucher] = dict.fromkeys(left[voucher], 0)
		elif coins or (not sure and total <= len(run.loading_met)):
			self.out.problems.append(
				_(
					"{0} was approved by a version that rounded each stock entry alone, and what it met of {1} cannot be proven to the last coin. Reverse the run and make it again."
				).format(run.name, ", ".join(sorted(open_units)))
			)

	def inside(self, run):
		return str(run.from_date) >= str(self.from_date) and str(run.to_date) <= str(self.to_date)

	def met_by_voucher(self, rows):
		"""[(stock entry, department, component or None, amount)] of the loading this calculation holds cost
		for: the latest entries first, so what is left unmet stays with the period it comes from."""
		open_units = self.loading_open
		if open_units is None:
			open_units = defaultdict(int)
			for voucher, center, component, amount in rows or ():
				open_units[center, component, voucher] += self.units(amount)
		out = []
		for (center, component), units in sorted(self.met.items(), key=str):
			mine = [key for key in open_units if key[:2] == (center, component) and open_units[key] > 0]
			for key in sorted(mine, key=lambda k: (self.dates[k[2]], k[2]), reverse=True):
				part = min(units, open_units[key])
				if part:
					out.append((key[2], center, component, self.money(part)))
				units -= part
			if units:  # never put on another entry, department or component
				frappe.throw(
					_("{0}, {1}: {2} held for operating cost no stock entry of the period loaded.").format(
						center, _(component or "Unknown"), self.money(units)
					)
				)
		return out

	def rebuild_holds(self):
		"""({department: units}, departments in doubt): what runs approved before holds were recorded held.

		A step that took all its lines but the held part, by its percentage, held what that does not explain:
		amount - moved / percentage. It is exact for a line one run and one step took from."""
		history = self.data.history
		found, doubtful = defaultdict(int), set()
		fixed = {t.sequence for t in self.cycle.targets if t.fixed_amount}
		unrecorded = {run.name: run for run in history.runs if run.loading_met is None} if history else {}
		for line in self.data.lines:
			runs = set((line.runs or "").split(",")) - {""}
			if history:
				runs &= unrecorded.keys()
			steps = [s for s in self.cycle.segments if (s.sequence, line.name) in self.prior]
			if not runs or not steps or line.name in self.held_before:
				continue
			amount = self.units(line.amount) - self.reserved.get(line.name, 0)
			moved = self.units(line.amount) - self.units(line.open)
			if amount <= 0 or moved == amount:
				continue
			# a run over more than this period may have held the line for loading this period does not show
			cut = any(run in unrecorded and not self.inside(unrecorded[run]) for run in runs)
			if cut or len(steps) > 1 or "," in line.runs or steps[0].sequence in fixed:
				doubtful.add(line.cost_center)
				continue
			share = Fraction(str(steps[0].source_percent or 100)) / 100
			held = floor(amount - moved / share)
			if held > 1 / share or (share == 1 and held > 0):
				self.held_before[line.name] = held
				found[line.cost_center] += held
		return found, doubtful

	def for_products(self, line):
		"""Whether a step that can bring cost to products takes the line."""
		return not (self.temporary.covers(line) or HELD & set(line.reasons)) and any(
			self.takes(s, line) and self.reaches_products(s, line.account) for s in self.cycle.segments
		)

	def find_late_credits(self):
		"""A credit on an account whose cost applied runs held, posted in their period and not decided by them,
		lowers first what they allocated of the account; the rest lowers what they held, and waits with it. No
		product got that cost, so none gets its credit.

		What they allocated is read step by step, from the lines of the credit's own period: the days every run
		over its date covers. Cost of another month, or of a step that does not take the credit, is no room."""
		history = self.data.history
		if not history:
			return
		steps = sorted(self.cycle.segments, key=lambda s: s.sequence)
		runs = {run.name: (getdate(run.from_date), getdate(run.to_date)) for run in history.runs}
		held = defaultdict(int)  # (run, origin), an origin being (department, account)
		received = defaultdict(int)  # the same: the part held after the cost moved to another center
		moves = defaultdict(list)  # (run, origin, step): [(date, units)]
		for row in history.rows:
			origin = row.origin_cost_center, row.account
			held[row.allocation_run, origin] += self.units(row.held)
			if not row.gl_entry:
				received[row.allocation_run, origin] += self.units(row.held)
			elif row.moved:
				moves[row.allocation_run, origin, row.sequence].append(
					(getdate(row.posting_date), self.units(row.moved))
				)
		for name in self.held_before.keys() - history.holds.keys():  # rebuilt, see rebuild_holds
			line = self.by_name[name]
			for run in line.runs.split(","):
				held[run, (line.cost_center, line.account)] += self.held_before[name]

		@cache
		def allocated(origin, step, over, first, last):
			"""Units of the period the runs moved in the step, but what they held of them after the move."""
			total = 0
			for run in over:
				moved = sum(units for day, units in moves[run, origin, step] if first <= day <= last)
				if to_centers[step]:  # a hold does not say of which month it is: all of it comes off
					moved -= min(max(moved, 0), received[run, origin])
				total += moved
			return total

		to_centers = {step.sequence: step.target_type == COST_CENTER for step in steps}
		decided = {name for _step, name in self.prior}
		used = defaultdict(int)  # (origin, step, first day, last day): units taken by credits of this period
		for line in sorted(self.data.lines, key=lambda line: (str(line.posting_date), line.name)):
			units = self.units(line.open) - self.reserved.get(line.name, 0)
			if units >= 0 or line.name in decided or line.name in self.credits:
				continue
			origin, date = (line.cost_center, line.account), getdate(line.posting_date)
			over = tuple(run for run, (start, end) in runs.items() if start <= date <= end)
			if not any(held[run, origin] > 0 for run in over) or not self.for_products(line):
				continue
			first, last = max(runs[run][0] for run in over), min(runs[run][1] for run in over)
			free, rest, parts = -units, Fraction(1), {}
			for step in steps:
				if not self.takes(step, line):
					continue
				part = rest * Fraction(str(step.source_percent or 100)) / 100
				rest -= part
				if not part or not self.reaches_products(step, line.account):
					continue
				parts[step.sequence] = part
				room = allocated(origin, step.sequence, over, first, last) - sum(
					taken
					for (other, sequence, start, end), taken in used.items()
					if (other, sequence) == (origin, step.sequence) and start <= last and first <= end
				)
				free = min(free, floor(max(room, 0) / part))
			for sequence, part in parts.items():
				used[origin, sequence, first, last] += free * part
			if units + free:
				self.late_credits[line.name] = units + free
				self.out.review.append(
					_(
						"{0}, {1}: the credit {2} of {3} is not in the record of the applied run that held this cost. It waits with the held cost and goes to no product; reverse the run and make it again to count it."
					).format(*origin, self.money(units + free), line.voucher_no)
				)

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

		Lines an applied run of the cycle decided about take no part: their holds are that run's, and so is the
		loading those holds met.

		{(origin, account): {field: units}}, given to the ledger lines by their cost. From there it goes with the
		cost: see carry_holds."""
		self.reservation = defaultdict(lambda: defaultdict(int))
		self.reach = {}  # (step, account): whether it reaches products
		rebuilt, doubtful = self.rebuild_holds()
		self.find_late_credits()
		lines = defaultdict(dict)  # (origin, account): {pool key: units}
		late = defaultdict(dict)  # the same, of a month whose loading for the component an applied run met
		cost = defaultdict(int)  # (origin, account): units a step may bring to a product
		credits = defaultdict(int)
		for line in self.data.lines:
			if not self.for_products(line):
				continue
			if line.name in self.credits:
				credits[line.cost_center, line.account] += self.units(line.open)
				continue
			units = self.units(line.open) - self.reserved.get(line.name, 0)
			units -= min(max(units, 0), self.held_before.get(line.name, 0))
			units -= self.late_credits.get(line.name, 0)
			cost[line.cost_center, line.account] += units
			key = (line.name, line.account, line.cost_center, line.cost_center)
			lines[line.cost_center, line.account][key] = units
			component = self.components.get(line.account)
			if component and any(
				start <= getdate(line.posting_date) <= end
				for start, end in self.answered.get((line.cost_center, component), ())
			):
				late[line.cost_center, line.account][key] = units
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
			spare = {}  # component: loading of the department no classified account absorbed
			for component in sorted({*by_component, *(k for c, k in self.loading if c == center)}):
				names = sorted(by_component.get(component, []))
				total = sum(cost[center, a] for a in names)
				loading = self.loading.get((center, component), 0)
				loaded = min(total, loading)
				spare[component] = loading - loaded
				self.met[center, component] += loaded
				if loading > total:
					review.append(
						_(
							"{0}, {1}: {2} loaded on goods is more than the cost of its accounts that reaches them ({3}). The difference is not allocated; reconcile it with the Production Cost report."
						).format(center, _(component), self.money(loading - total), self.money(total))
					)
				if loading <= 0:
					# its month's loading is spent: like the rest of that cost, it was not absorbed
					pending = {a: min(cost[center, a], sum(late[center, a].values())) for a in names}
					pending = {a: units for a, units in pending.items() if units > 0}
					for account, units in pending.items():
						self.reservation[center, account]["pending_review"] = units
					if pending:
						review.append(
							_(
								"{0}, {1}: {2} pending review. An applied run already met the loading of its period."
							).format(center, _(component), self.money(sum(pending.values())))
						)
					continue
				if not total:
					continue
				share("loaded", loaded, names)
				for account in names:  # the rest of each account, not a second rounding of the same cost
					holds = self.reservation[center, account]
					holds["pending_review"] = cost[center, account] - holds["loaded"]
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
			spare[None] = self.loading_unknown.get(center, 0)  # loading whose component is unknown
			self.explain_earlier(center, spare, rebuilt, doubtful)

			def meet(units, components):
				for component in components:
					part = min(units, spare[component])
					spare[component] -= part
					units -= part
					self.met[center, component] += part

			total = sum(cost[center, a] for a in unclassified)
			held = min(total, sum(spare.values()))
			share("unclassified_held", held, unclassified)
			meet(held, sorted(spare, key=lambda c: (c is None, c or "")))
			for account, units in sorted(self.reservation_of(center, unclassified).items()):
				review.append(
					_(
						"{0}, {1}: {2} held until the account's Loaded Through Operation Rates As is set, since the department's operations loaded cost on goods."
					).format(center, account, self.money(units))
				)
			# loading whose component is unknown, beyond the unclassified accounts, may be any other cost
			free = {a: cost[center, a] - sum(self.reservation[center, a].values()) for a in accounts}
			free = {a: units for a, units in free.items() if units > 0}
			others = min(spare[None], sum(free.values()))
			if others > 0:
				for account, part in apportion(others, free).items():
					self.reservation[center, account]["unclassified_held"] += part
				meet(others, [None])
				review.append(
					_(
						"{0}: {1} held for review, since goods already carry operating cost of this department whose cost component is unknown."
					).format(center, self.money(others))
				)
		for origin, holds in self.reservation.items():
			rest = {key: units for key, units in lines[origin].items() if key not in late[origin]}
			self.tags.update(place(holds, [late[origin], rest]))
		self.met = {key: units for key, units in self.met.items() if units}

	def explain_earlier(self, center, spare, rebuilt, doubtful):
		"""Take out of the department's unmet loading what runs without recorded holds held, if proven. Else the
		new cost answers for all of the loading: more may be held than needed, never less."""
		held = rebuilt.get(center, 0)
		if not held and center not in doubtful:
			return
		if center not in doubtful and held <= sum(spare.values()):
			for component in sorted(spare, key=lambda c: (c is not None, c or "")):
				part = min(held, spare[component])
				spare[component] -= part
				held -= part
			self.out.review.append(
				_(
					"{0}: {1} was held by a run approved before holds were recorded, rebuilt from the amounts it moved. It stays with that run."
				).format(center, self.money(rebuilt[center]))
			)
			return
		self.out.review.append(
			_(
				"{0}: what an earlier run held cannot be proven, since it was approved before holds were recorded and the amounts it moved do not explain it. The new cost is held for all of the loading of the period; to separate them, reverse the run and make it again."
			).format(center)
		)

	def reaches_products(self, segment, account):
		"""Whether what the step moves of the account can reach a step to products: directly, or through later
		steps that take it from the centers it went to. A step with no target rows reaches any later one."""
		key = (segment.sequence, account)
		if key not in self.reach:
			targets = [t.target for t in self.cycle.targets if t.sequence == segment.sequence]
			self.reach[key] = segment.target_type != COST_CENTER or any(
				self.goes_on(target, account, segment.sequence) for target in targets or [None]
			)
		return self.reach[key]

	def goes_on(self, center, account, sequence):
		"""Whether cost of the account received by the center (None: any) at this step can reach products."""
		return any(
			later.sequence > sequence
			and later.take_from in (EARLIER, BOTH)
			and later.source_type == COST_CENTER
			and (not later.account or self.within("Account", later.account, account))
			and (center is None or self.within(COST_CENTER, later.source, center))
			and self.reaches_products(later, account)
			for later in self.cycle.segments
		)

	def reservation_of(self, center, accounts):
		return {
			a: self.reservation[center, a]["unclassified_held"]
			for a in accounts
			if self.reservation[center, a]["unclassified_held"]
		}

	def leave_out_loaded(self, segment, pool, totals):
		"""Take out of a step to products the holds the cost in its pool carries. What is left out stays out for
		the rest of the cycle."""
		for key in sorted(pool, key=str):
			carried = self.tags.get(key)
			if not carried or pool[key] <= 0:
				continue
			taken = {}
			for field in FIELDS:
				take = min(pool[key], carried[field])
				if take <= 0:
					continue
				taken[field] = take
				carried[field] -= take
				self.reservation[key[3], key[1]][field] -= take
				pool[key] -= take
				self.kept[key] += take
				totals[field] += take
				if field != "loaded":
					totals["held"] += take
			if not pool[key]:
				del pool[key]
			if taken:
				row = self.minus_line(segment, key)
				row.update({field: self.money(units) for field, units in taken.items()})
				self.add_line(segment, row, 0, self.out.holds)

	def carry_holds(self, segment, pool, moved, shares, cells):
		"""A move between cost centers takes the holds of the cost with it, in the proportion it splits the cost.

		Only branches that can bring the cost to products count, as long as they have room: goods carry the
		loading, so the hold belongs to what goes on to them. No branch comes first for being earlier."""
		groups = defaultdict(lambda: defaultdict(int))
		goes_on = {
			(target, account): self.goes_on(target, account, segment.sequence)
			for target in shares
			for account in {key[1] for key in moved}
		}
		for key, units in moved.items():
			carried = self.tags.get(key)
			if units <= 0 or not carried or not any(carried.values()):
				continue
			entry, account = key[:2]
			if entry:
				line = self.by_name[entry]
				stays = any(
					s.sequence > segment.sequence
					and self.takes(s, line)
					and self.reaches_products(s, account)
					for s in self.cycle.segments
				)
			else:
				stays = self.goes_on(key[4], account, segment.sequence)
			goes = any(goes_on[target, account] for target in shares)
			rooms = {True: {}, False: {}}
			rooms[goes]["goes"] = units
			rooms[stays]["stays"] = pool[key] - units
			parts = place(carried, [rooms[True], rooms[False]])
			self.tags[key] = parts["stays"]
			for field, part in parts["goes"].items():
				groups[key[1:4]][field] += part
		for group, holds in groups.items():
			account, _center, origin = group
			rooms = {True: {}, False: {}}
			for target in shares:
				rooms[goes_on[target, account]][target] = cells.get((group, target), 0)
			for target, part in place(holds, [rooms[True], rooms[False]]).items():
				carried = self.tags.setdefault(("", account, target, origin, target), defaultdict(int))
				for field, units in part.items():
					carried[field] += units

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
		moved = apportion(allocated, pool)
		for key, units in moved.items():
			if not units:
				continue
			groups[key[1:4]] += units
			line = self.minus_line(segment, key)
			if key[0]:
				self.taken[key[0]] += units
			else:
				self.received[line.holder_type, line.holder][key[1:4]] -= units
			self.add_line(segment, line, -units)
		cells = spread(groups, shares)
		if segment.target_type == COST_CENTER and self.tags:
			self.carry_holds(segment, pool, moved, shares, cells)
		for ((account, center, origin), target), units in cells.items():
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
		return moved

	def record_unmoved(self, segment, pool, moved):
		"""A line of no amount for each ledger line the step counted and nothing moved from: a credit that offset
		what was left of a held line, say. The step decided about both; taken alone later, one of them would be
		a new amount."""
		told = {row.gl_entry for row in self.out.holds if row.sequence == segment.sequence}
		for key in sorted(pool, key=str):
			if key[0] and not moved.get(key) and key[0] not in told:
				self.add_line(segment, self.minus_line(segment, key), 0, self.out.holds)

	def minus_line(self, segment, key):
		"""The source side of a pool key."""
		entry, account, center, origin = key[:4]
		line = frappe._dict(
			account=account,
			cost_center=center,
			origin_cost_center=origin,
			holder_type=COST_CENTER if entry else segment.source_type,
			holder=center if entry else key[4],
		)
		if entry:
			source = self.by_name[entry]
			line.update(gl_entry=entry, posting_date=source.posting_date, source_amount=source.amount)
		return line

	def add_line(self, segment, line, units, lines=None):
		line.update(sequence=segment.sequence, amount=self.money(units))
		line.setdefault("posting_date", self.to_date)
		(self.out.lines if lines is None else lines).append(line)
