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
from frappe.utils import flt, get_last_day, getdate

from controlling import capabilities, channels, classification, coverage, drivers, retained

COST_CENTER = "Cost Center"
LEDGER, EARLIER, BOTH = "Ledger", "Earlier Segments", "Ledger and Earlier Segments"
PERCENTAGE, WEIGHT, EQUAL, DRIVER, FIXED = (
	"Percentage",
	"Fixed Weight",
	"Equal Parts",
	"Key Figure",
	"Fixed Amount Only",
)
# whose customers an item's share is divided among: blank and "All Company Sales" are the same
SOURCE_SALES, CHANNEL_SALES = "Source Cost Center Sales", "Sales Channel"
# not allocated until somebody looks: the amount or its owner is in doubt
HELD = {"CC_INVALID", "SPLIT_UNCERTAIN", "FX_MISMATCH", "REF_AMOUNT"}
# why a step to products leaves cost out, see plan_loading; in the order it is met
FIELDS = ("loaded", "pending_review", "unclassified_held")
SHOWN = 20  # documents a note names, the largest first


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


def compute(cycle, from_date, to_date, lock=False, read_again=False, decisions=None):
	"""{segments, shares, lines, fingerprint, problems} of the cycle for the period.

	Loading a reversed run of the cycle read is read as it recorded it. read_again: with the workstations of
	today, where they say something else. Either way the review names what differs, and by how much.

	decisions: the cost retained on purpose, for a sheet that is not approved yet; else what is in force, see retained."""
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
	from controlling import loading, management_lines, production, profitability

	policy = classification.Policy(cycle.company, lock)
	calc = Calculation(cycle, from_date, to_date, data, lock, policy)
	reserved = profitability.reserved_costs(data.lines, calc.units)
	if decisions is None:
		decisions = retained.in_force(cycle.company, from_date, to_date, lock)
	products = any(s.target_type != COST_CENTER for s in cycle.segments)
	# what a settlement valued is on the goods at the cost of the month: no other cost answers for that loading
	lines = [line for line in data.lines if not (line.settlement and line.voucher_type == "Stock Entry")]
	prior = set()
	if data.history or any(line.runs for line in data.lines):
		prior = management_lines.used_by_cycle(cycle.name, from_date, to_date, lock)
	if products:
		unread = loading.unread(lines, cycle.company, from_date, to_date)
		# a cost nobody proved is on the goods all the same
		loaded = production.loading_credits(lines).union(*(row.credits for row in unread))

	def calculate(calc, saved):
		calc.reserved, calc.prior, calc.decisions = reserved, prior, decisions
		if products:
			calc.credits, calc.unread = loaded, unread
			rows = production.loading_rows(lines, cycle.company, saved)
			named = production.named_accounts({row[0] for row in rows}, cycle.company) if rows else {}
			calc.read_loading(rows, named)
		return calc.run()

	applied = readings(reversed(data.history.runs if data.history else ()))
	recorded = readings(data.reversed_runs or ()) if products else {}
	recorded = {voucher: rows for voucher, rows in recorded.items() if voucher not in applied}
	changes = production.reading_changes(lines, cycle.company, recorded) if recorded else {}
	today = {voucher: rows for voucher, rows in recorded.items() if voucher not in changes}
	then, now = {**recorded, **applied}, {**today, **applied}
	out = calculate(calc, now if read_again else then)
	if changes:
		other = calculate(
			Calculation(cycle, from_date, to_date, data, lock, policy), then if read_again else now
		)
		out.review += explain_changes(changes, out, other, read_again)
	if products:
		out.review += calc.unproven_readings(data.reversed_runs or (), then)
	out.fingerprint = calc.fingerprint()
	if lock:  # being approved: keep which loading these holds answer for
		out.loading_met, out.loading = [], calc.loading_read or []
		out.loading_accounts = []
		if calc.met:
			out.loading_met = calc.met_by_voucher(calc.loading_read, out.loading_accounts)
		out.loading_dates = {row[0]: str(calc.dates[row[0]]) for row in out.loading_met}
		out.loading_received = calc.received_holds()
		decided = {(line.account, line.origin_cost_center) for line in out.lines + out.holds}
		out.classification = classification.record(policy, decided, from_date, to_date)
	return out


def readings(runs):
	"""{stock entry: its rows of loading, as the last of the runs that read it recorded them}."""
	out = {}
	for run in runs:
		rows = defaultdict(list)
		for row in run.loading or ():
			rows[row[0]].append(row)
		out.update(rows)
	return out


def explain_changes(changes, out, other, read_again):
	"""Notes on entries a reversed run read otherwise than the workstations of today say: department, rate and
	components, then what the choice between the two readings does to the figures."""

	def parts(rows):
		return ", ".join(
			f"{center or _('no department')}, {_(component or 'Unknown')} {amount}"
			for center, component, amount in rows
		)

	notes = []
	for voucher, change in list(changes.items())[:SHOWN]:
		rates = "; ".join(
			_("{0}: {1} an hour on the order, {2} now ({3})").format(
				workstation,
				charged,
				sum(rate.values()),
				", ".join(f"{_(k)} {v}" for k, v in rate.items() if v),
			)
			for workstation, charged, rate in change.rates
		)
		note = _("{0}: a reversed run read its loading as {1}; it reads now as {2}.")
		if change.gone:
			note = _(
				"{0}: a reversed run read its loading as {1}. The entry's amount is another now, or its evidence, so that reading cannot be used again; it reads now as {2}."
			)
		note = note.format(voucher, parts(change.then), parts(change.now))
		notes.append(f"{note} {rates}." if rates else note)
	if len(changes) > SHOWN:
		notes.append(_("{0} more").format(len(changes) - SHOWN))

	def figures(result):
		found = {
			_("Loaded"): sum(s.loaded for s in result.segments),
			_("Pending Review"): sum(s.pending_review for s in result.segments),
			_("Unclassified Held"): sum(s.unclassified_held for s in result.segments),
			_("Moved"): result.moved,
		}
		for share in result.shares:
			found[share.target] = found.get(share.target, 0) + share.amount
		return found

	mine, others = figures(out), figures(other)
	effect = ", ".join(
		# words, not an arrow: between two numbers an arrow points backwards in Arabic
		_("{0} from {1} to {2}").format(name, flt(mine.get(name), 9), flt(others.get(name), 9))
		for name in {**mine, **others}
		if flt(mine.get(name), 9) != flt(others.get(name), 9)
	)
	if read_again:
		note = _("This preview uses the reading of today, as chosen. With the recorded reading: {0}.")
	else:
		note = _(
			"This preview uses the recorded reading. With the reading of today: {0}. To use that one, tick Read Loading Again With Today's Workstations; the run keeps the choice and this note."
		)
	return [*notes, note.format(effect or _("the same figures"))]


class Calculation:
	def __init__(self, cycle, from_date, to_date, data, lock=False, policy=None):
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
		self.reservation = {}  # (origin, account, month): {field: units}, see plan_loading
		self.tags = {}  # pool key: {field: units} of the reservation the cost there carries, wherever it moves
		# (department, component or None, month): loading this calculation holds cost for
		self.met = defaultdict(int)
		# the part of it held on the account its evidence names: (department, component, account, month)
		self.met_named = defaultdict(int)
		self.prior = set()  # (step, GL Entry) an applied run of this cycle already decided about
		# (department, component, month): periods of applied runs that met its loading of that month
		self.answered = defaultdict(list)
		self.held_before = {}  # GL Entry: units an applied run of this cycle held, with the loading they met
		self.late_credits = {}  # GL Entry: units of a credit on cost applied runs held, see find_late_credits
		self.loading_read = None  # rows of production.loading_rows
		self.loading_open = None  # {(department, component, stock entry): units} no applied run held cost for
		# the same: {account, or None where nothing says it: units}, see name_accounts
		self.open_accounts = {}
		# {(department, month): {(component, account): units}} of the open loading whose evidence names the account
		self.named = defaultdict(lambda: defaultdict(int))
		self.reserved = {}  # GL Entry: units a sale is directly linked to
		self.on_purpose = {}  # GL Entry: units somebody decided to leave on the cost center, see retained
		self.decisions, self.short = [], []
		# operating cost already put on goods, by the month of its stock entry:
		# {(department, component, month): units}, {(department, month): units}
		self.loading, self.loading_unknown, self.loading_nowhere = {}, {}, 0
		# (department, or None where it is not known, month) of loading whose component or department nobody says
		self.vague = set()
		# what an account is on a cost center in a month
		self.policy = policy or classification.Policy(cycle.company, lock)
		self.credits = set()  # GL Entry: the ledger's credit for operating cost loaded on goods
		self.unread = []  # rows of loading.unread: cost on goods that nobody can say the origin of
		self.by_name = {line.name: line for line in data.lines}
		self.dates = {  # stock entry: its date
			line.voucher_no: getdate(line.posting_date)
			for line in data.lines
			if line.voucher_type == "Stock Entry"
		}
		# holder: {(account, center, origin, month of the ledger line): units}
		self.received = defaultdict(lambda: defaultdict(int))
		self.settlements = set()  # the Production Cost Settlements that hold cost the steps take from
		self.temporary = capabilities.temporary_allocation(cycle.company, from_date, to_date, lock)
		self.sales = None  # sales invoice rows of the period, read when a step divides items among customers
		self.out = frappe._dict(
			segments=[],
			shares=[],
			customer_shares=[],
			lines=[],
			problems=[],
			review=[],
			holds=[],
			unanswered=[],
		)

	def units(self, amount):
		return round(flt(amount, self.precision) * self.unit)

	def money(self, units):
		return flt(units / self.unit, self.precision)

	def within(self, doctype, top, name):
		a, b = self.trees[doctype].get(top), self.trees[doctype].get(name)
		return bool(a and b and a.lft <= b.lft and b.rgt <= a.rgt)

	def where(self, center, month):
		"""The center in a note, with the month when the period has more than one."""
		one = coverage.month(self.from_date) == coverage.month(self.to_date)
		return center if one else f"{month}, {center}"

	def component(self, account, center, when):
		"""The workstation rate component the cost of the account on this center pays for."""
		return self.policy.of(account, center, when).loading_component

	def group(self, key):
		"""(account, center, origin, month) of a pool key."""
		return (*key[1:4], coverage.month(self.by_name[key[0]].posting_date) if key[0] else key[5])

	def run(self):
		self.check_classification()
		if any(s.target_type != COST_CENTER for s in self.cycle.segments):
			self.plan_loading()
		else:
			self.keep_on_purpose()
		for segment in sorted(self.cycle.segments, key=lambda s: s.sequence):
			self.run_segment(segment)
		out = self.out
		self.explain_kept()
		if not out.problems:
			for (center, account, month), holds in sorted(self.reservation.items()):
				if sum(holds.values()):
					out.review.append(
						_(
							"{0}, {1}: {2} goods already carry went with the cost to centers no later step takes on to products. It was not left out of any product."
						).format(self.where(center, month), account, self.money(sum(holds.values())))
					)
		if self.settlements:
			out.review.append(self.explain_settled())
		out.moved = self.money(sum(self.taken.values()))
		out.temporary_allocation = self.temporary.reference
		if self.temporary.problem and any(s.temporary for s in out.segments):
			out.review.append(self.temporary.problem)
		products = any(s.target_type != COST_CENTER for s in self.cycle.segments)
		if products and self.loading_nowhere:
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
		return out

	def origins(self):
		"""(account, cost center) of the ledger's cost that a step of the cycle asks for."""
		return {
			(line.account, line.cost_center)
			for line in self.data.lines
			if any(s.take_from in (LEDGER, BOTH) and self.covers(s, line) for s in self.cycle.segments)
		}

	def classified(self):
		return classification.cells(self.policy, self.origins(), self.from_date, self.to_date)

	def check_classification(self):
		"""What a run gives is dated at its end, so a cost is one thing over the whole period of the run."""
		if not self.policy.active or coverage.month(self.from_date) == coverage.month(self.to_date):
			return
		values = defaultdict(set)
		for account, center, _month, *said in self.classified():
			values[account, center].add(tuple(said))
		changed = sorted(
			f"{account}, {center}" for (account, center), said in values.items() if len(said) > 1
		)
		if changed:
			more = [_("{0} more").format(len(changed) - SHOWN)] if len(changed) > SHOWN else []
			self.out.problems.append(
				_(
					"The classification of these costs changes inside the period, so allocate its months one by one: {0}."
				).format("; ".join([*changed[:SHOWN], *more]))
			)

	def fingerprint(self):
		out = self.out
		return hashlib.sha256(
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
					# only when there are any: a preview made before they existed keeps its fingerprint
					*([out.customer_shares] if out.customer_shares else []),
					# the rules this preview read, in a company that has them
					*([self.classified()] if self.policy.active else []),
				],
				sort_keys=True,
				default=str,
			).encode()
		).hexdigest()[:32]

	def run_segment(self, segment):
		row = frappe._dict(
			sequence=segment.sequence,
			title=segment.title,
			source_type=segment.source_type,
			source=segment.source,
			cost_center=segment.source if segment.source_type == COST_CENTER else None,
		)
		if self.scope(segment):  # only then, so a preview made before the setting keeps its fingerprint
			row.customer_allocation_scope = self.scope(segment)
		if segment.get("sales_channel"):
			row.sales_channel = segment.sales_channel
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
		"""({(gl entry, account, center, origin): units}, the parts of the source left out and why). What came
		from earlier steps has no gl entry, and its holder and month after the origin."""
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
				settled = self.units(line.settled)
				totals["ledger"] += amount
				totals["consumed"] += amount - left - settled
				if line.settlement:
					totals["settled"] = totals.get("settled", 0) + settled
					self.settlements.add(line.settlement)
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
					if kept := self.on_purpose.get(line.name, 0):
						totals["kept_on_purpose"] = totals.get("kept_on_purpose", 0) + kept
						left -= kept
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
				for (account, center, origin, month), units in parts.items():
					key = ("", account, center, origin, holder[1], month)
					units -= self.kept[key]
					if units and (not segment.account or self.within("Account", segment.account, account)):
						pool[key] = units
						totals["received"] += units
		if segment.target_type != COST_CENTER:
			self.leave_out_loaded(segment, pool, totals)
		return pool, totals

	def left(self, line):
		"""Units of the line that no run moved, no sale has and nobody decided to leave where they are."""
		return self.units(line.open) - self.reserved.get(line.name, 0) - self.on_purpose.get(line.name, 0)

	def keep_on_purpose(self):
		"""Set apart what was decided to stay on its cost center, out of what goods and earlier holds leave of each line.

		After plan_loading, so nothing is taken out twice: a cost on goods or waiting for evidence is counted there."""
		if not self.decisions:
			return
		free, waits = {}, defaultdict(int)
		for line in self.data.lines:
			if self.temporary.covers(line) or HELD & set(line.reasons) or line.name in self.credits:
				continue
			units = self.left(line)
			units -= min(max(units, 0), self.held_before.get(line.name, 0)) + self.late_credits.get(
				line.name, 0
			)
			holds = self.tags.get((line.name, line.account, line.cost_center, line.cost_center)) or {}
			free[line.name] = units - sum(holds.values())
			waits[line.account, line.cost_center, coverage.month(line.posting_date)] += sum(
				units for field, units in holds.items() if field != "loaded"
			)
		self.on_purpose, short = retained.place(self.decisions, self.data.lines, free, self.units)
		for decision, units in short:
			key = decision.account, decision.cost_center, coverage.month(decision.from_date)
			waiting = min(units, max(waits[key], 0))
			waits[key] -= waiting
			whole = getdate(self.from_date) <= getdate(decision.from_date) and getdate(
				decision.to_date
			) <= getdate(self.to_date)
			self.short.append((decision, waiting, units - waiting if whole else 0))

	def explain_kept(self):
		"""Name the decisions about the cost the steps take from, and what the ledger has no such free cost for now."""

		def tell(text, decision, units):
			if units and any(self.covers(segment, decision) for segment in self.cycle.segments):
				self.out.review.append(
					text.format(
						self.where(decision.cost_center, coverage.month(decision.from_date)),
						decision.account,
						self.money(units),
						decision.document or _("this sheet"),
					)
				)

		for decision in self.decisions:
			tell(
				_("{0}, {1}: {2} is retained on purpose by {3} and goes to nobody."),
				decision,
				self.units(decision.amount),
			)
			if getdate(decision.from_date) < getdate(self.from_date) or getdate(decision.to_date) > getdate(
				self.to_date
			):
				tell(
					_(
						"{0}, {1}: the decision of {3} is about a longer period than this run, so all of it ({2}) is left out here. Run the whole month to allocate the rest."
					),
					decision,
					self.units(decision.amount),
				)
		for decision, waiting, gone in self.short:
			tell(
				_(
					"{0}, {1}: {2} of what {3} retains waits for evidence too, and is counted with the held cost."
				),
				decision,
				waiting,
			)
			tell(
				_(
					"{0}, {1}: {2} of what {3} retains is not free any more: the ledger, the cost on goods or another allocation changed. Review the decision."
				),
				decision,
				gone,
			)

	def explain_settled(self):
		return _(
			"{0} gave cost of these sources to the goods it was spent on, so it is not allocated again. Of a cost it kept for the period, what was released there may be."
		).format(", ".join(sorted(self.settlements)))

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

	def read_loading(self, rows, named=None):
		"""Sum the open loading by department, component and the month of its stock entry. named: see
		production.named_accounts."""
		from controlling import production

		self.loading_read = rows
		for voucher, center, component, _amount in rows or ():
			if not center or not component:
				self.vague.add((center or None, coverage.month(self.dates[voucher])))
		if self.data.history:
			rows = self.leave_out_met(rows)
		months = defaultdict(list)
		for row in rows or ():
			months[coverage.month(self.dates[row[0]])].append(row)
		for month in sorted({coverage.month(line.posting_date) for line in self.data.lines}):
			known, unknown, nowhere = production.loading_by_component(months[month])
			for (center, component), amount in known.items():
				if self.units(amount) > 0:
					self.loading[center, component, month] = self.units(amount)
			for center, amount in unknown.items():
				if self.units(amount) > 0:
					self.loading_unknown[center, month] = self.units(amount)
					self.vague.add((center, month))
			self.loading_nowhere += self.units(nowhere)
			if nowhere:
				self.vague.add((None, month))
		self.name_accounts(named or {})

	def name_accounts(self, named):
		"""Say of the open loading which of it is on the account its evidence names, and which nobody says it of.

		What an applied run met of an account is in its record. A run that recorded none (before 0.12.0) may have met
		any of them: only what must be left of an account, had the run met all it could of it, is still called its own."""
		recorded, unsaid = defaultdict(int), defaultdict(int)
		for run in self.data.history.runs if named and self.data.history else ():
			for voucher, center, component, account, amount in run.accounts or ():
				recorded[center, component, voucher, account] += self.units(amount)
			for voucher, center, component, amount in run.loading_met or () if run.accounts is None else ():
				unsaid[center, component, voucher] += self.units(amount)
		for key, units in self.open_units(self.loading_read).items():
			center, component, voucher = key
			if units <= 0 or not center or not component:
				continue
			parts = {
				account: part - recorded[(*key, account)] - unsaid[key]
				for account, part in named.get((voucher, center, component), {}).items()
			}
			parts = {account: part for account, part in parts.items() if part > 0}
			# a coin of rounding, or a part the cost of another account was held for
			if sum(parts.values()) > units:
				parts = apportion(units, parts)
			month = coverage.month(self.dates[voucher])
			for account, part in parts.items():
				self.named[center, month][component, account] += part
			self.open_accounts[key] = {**parts, None: units - sum(parts.values())}

	def received_holds(self):
		"""[(origin, account, month, amount)] held of cost after a step moved it to another center: its lines are
		dated at the end of the run, so only this says the month."""
		out = defaultdict(int)
		for key, units in self.kept.items():
			if not key[0] and units:
				account, _center, origin, month = self.group(key)
				out[origin, account, month] += units
		return [(*key, self.money(units)) for key, units in sorted(out.items())]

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
				met[voucher][center, component] += self.units(amount)
			for voucher, center, component, amount in run.loading or ():
				saved[voucher][center, component] = self.units(amount)
			dates = self.met_dates(run, met)
			# an entry nobody can date is among the gone below, and nothing is approved over it
			for voucher in met.keys() & dates.keys():
				for center, component in met[voucher]:
					self.answered[center, component, coverage.month(dates[voucher])].append(
						(getdate(run.from_date), getdate(run.to_date))
					)
			gone, changed = self.gone(met.keys() - self.dates.keys(), dates), []
			unsaved = run.loading_met is not None and run.loading is None
			if unsaved:
				known = sum(sum(parts.values()) for parts in met.values())
				held = [row for row in history.rows if row.allocation_run == run.name and row.met]
				coins[run.name] = max(0, sum(self.units(row.met) for row in held) - known)
				# where a move took a share of the cost, the lines hold that share of what the run met
				sure[run.name] = self.inside(run) and all(row.gl_entry for row in held)
			for voucher, parts in sorted(met.items()):
				if voucher not in self.dates:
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
		self.loading_open = {
			(*key, voucher): u for voucher, parts in left.items() for key, u in parts.items()
		}
		return [
			(voucher, center, component, self.money(units))
			for (center, component, voucher), units in self.loading_open.items()
			if units
		]

	def met_dates(self, run, met):
		"""{stock entry: posting date} of the loading the run met, but of entries that no longer exist."""
		dates = {**self.dates, **{name: getdate(date) for name, date in run.dates.items()}}
		unknown = sorted(met.keys() - dates.keys())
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
		return dates

	def gone(self, missing, dates):
		"""The stock entries a run met that this period should show and does not: cancelled, or deleted. One of
		another month is not missing."""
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

	def met_by_voucher(self, rows, accounts=None):
		"""[(stock entry, department, component or None, amount)] of the loading this calculation holds cost
		for, each month's cost with its own entries: the latest first, so what is left unmet stays with the
		period it comes from. accounts: a list that gets (stock entry, department, component, account, amount) of the
		part held on the account the evidence of the entry names."""
		mine = defaultdict(list)
		open_units = self.open_units(rows)
		for key, units in open_units.items():
			if units > 0:
				mine[(*key[:2], coverage.month(self.dates[key[2]]))].append(key)
		out = []
		for (center, component, month), units in sorted(self.met.items(), key=str):
			entries = sorted(
				mine[center, component, month], key=lambda k: (self.dates[k[2]], k[2]), reverse=True
			)
			parts = self.met_by_account(center, component, month, entries)
			units -= sum(sum(part.values()) for part in parts.values())
			for key in entries:
				if accounts is not None:
					accounts += [
						(key[2], center, component, account, self.money(part))
						for account, part in sorted(parts[key].items())
						if part
					]
				named = sum(parts[key].values())
				rest = min(units, open_units[key] - named)
				units -= rest
				part = named + rest
				if part:
					out.append((key[2], center, component, self.money(part)))
			if units:  # never put on another entry, department or component
				frappe.throw(
					_("{0}, {1}: {2} held for operating cost no stock entry of the period loaded.").format(
						self.where(center, month), _(component or "Unknown"), self.money(units)
					)
				)
		return out

	def met_by_account(self, center, component, month, entries):
		"""{open_units key: {account: units}} of the loading met on the account its evidence names, latest entry first."""
		out = {key: {} for key in entries}
		accounts = sorted(a for c, k, a, m in self.met_named if (c, k, m) == (center, component, month))
		for account in accounts:
			units = self.met_named[center, component, account, month]
			for key in entries:
				part = min(units, self.open_accounts.get(key, {}).get(account, 0))
				if part:
					out[key][account] = part
				units -= part
		return out

	def open_units(self, rows):
		"""{(department, component, stock entry): units} of the loading no applied run held cost for."""
		if self.loading_open is not None:
			return self.loading_open
		out = defaultdict(int)
		for voucher, center, component, amount in rows or ():
			out[center, component, voucher] += self.units(amount)
		return out

	def explain_unmet(self):
		"""Name the stock entries whose loading no cost of their month answers for, in the departments a step
		takes cost from. It stays where it is: not held on another month, not written off."""
		rows = self.loading_read
		met = defaultdict(int)
		for voucher, center, component, amount in self.met_by_voucher(rows) if rows else ():
			met[center, component, voucher] += self.units(amount)
		unmet = defaultdict(list)
		for (center, component, voucher), units in self.open_units(rows).items():
			units -= met[center, component, voucher]
			month = coverage.month(self.dates[voucher])
			for account, part in self.open_accounts.get((center, component, voucher), {}).items():
				# the ledger has this cost, on an account no step takes to products
				part = min(part, units, self.elsewhere.get((center, component, account, month), 0))
				if part > 0:
					self.elsewhere[center, component, account, month] -= part
					units -= part
			if (
				units > 0
				and (center, month) not in self.doubtful
				and any(
					s.take_from in (LEDGER, BOTH) and self.within(COST_CENTER, s.source, center)
					for s in self.cycle.segments
				)
			):
				unmet[month, center, component].append((self.dates[voucher], voucher, units))
		for (month, center, component), rows in sorted(unmet.items(), key=str):
			earlier, entries = self.earlier[center, component, month], []
			for _date, voucher, units in sorted(rows, reverse=True):
				part = min(earlier, units)
				earlier -= part
				if units > part:
					entries.append((part - units, voucher))
			if not entries:
				continue
			names = [f"{voucher} {self.money(-units)}" for units, voucher in sorted(entries)]
			if len(names) > SHOWN:
				names[SHOWN:] = [_("{0} more").format(len(names) - SHOWN)]
			self.out.unanswered.append(
				_(
					"{0}, {1}, {2}: {3} loaded on goods that no cost of the month answers for: {4}. It stays in its month for review, and no other month is held for it."
				).format(
					month,
					center,
					_(component or "Unknown"),
					self.money(-sum(units for units, _voucher in entries)),
					", ".join(names),
				)
			)
		self.out.review += self.out.unanswered

	def unproven_readings(self, runs, recorded):
		"""Notes on reversed runs that kept no reading of an entry of theirs that is still in the period."""
		out = []
		for run in runs:
			if run.loading is not None:
				continue
			start, end = getdate(run.from_date), getdate(run.to_date)
			entries = sorted({row[0] for row in self.loading_read or ()} - recorded.keys())
			entries = [voucher for voucher in entries if start <= self.dates[voucher] <= end]
			if entries:
				names = entries[:SHOWN]
				if len(entries) > SHOWN:
					names.append(_("{0} more").format(len(entries) - SHOWN))
				out.append(
					_(
						"{0} is reversed and kept no reading of the loading of {1}. Whether their workstations had another department or rate then cannot be proven; they are read with the workstations of today."
					).format(run.name, ", ".join(names))
				)
		return out

	def rebuild_holds(self):
		"""({(department, month): units}, those in doubt): what runs approved before holds were recorded held.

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
			moved = self.units(line.amount) - self.units(line.open) - self.units(line.settled)
			if amount <= 0 or moved == amount:
				continue
			# a run over more than this period may have held the line for loading this period does not show
			cut = any(run in unrecorded and not self.inside(unrecorded[run]) for run in runs)
			if cut or len(steps) > 1 or "," in line.runs or steps[0].sequence in fixed:
				doubtful.add((line.cost_center, coverage.month(line.posting_date)))
				continue
			share = Fraction(str(steps[0].source_percent or 100)) / 100
			held = floor(amount - moved / share)
			if held > 1 / share or (share == 1 and held > 0):
				self.held_before[line.name] = held
				found[line.cost_center, coverage.month(line.posting_date)] += held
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

		What they allocated is read step by step, from the lines of the credit's own month, on the days every run
		over its date covers. Cost of another month, or of a step that does not take the credit, is no room, and
		what they held of another month does not hold it."""
		history = self.data.history
		if not history:
			return
		steps = sorted(self.cycle.segments, key=lambda s: s.sequence)
		runs = {run.name: (getdate(run.from_date), getdate(run.to_date)) for run in history.runs}
		held = defaultdict(int)  # (run, origin), an origin being (department, account, month)
		received = defaultdict(int)  # the same: the part held after the cost moved to another center
		moves = defaultdict(list)  # (run, origin, step): [(date, units)]

		def hold_received(run, center, account, month, amount):
			held[run, (center, account, month)] += self.units(amount)
			received[run, (center, account, month)] += self.units(amount)

		recorded = {run.name for run in history.runs if run.received is not None}
		for run in history.runs:
			for row in run.received or ():
				hold_received(run.name, *row)
		for row in history.rows:
			month = coverage.month(row.posting_date)
			origin = row.origin_cost_center, row.account, month
			if not row.gl_entry:
				if row.allocation_run not in recorded:  # approved before 0.8.0: dated at the end of the run
					one = coverage.month(runs[row.allocation_run][0]) == month
					hold_received(row.allocation_run, *origin[:2], month if one else None, row.held)
				continue
			held[row.allocation_run, origin] += self.units(row.held)
			if row.moved:
				moves[row.allocation_run, origin, row.sequence].append(
					(getdate(row.posting_date), self.units(row.moved))
				)
		for name in self.held_before.keys() - history.holds.keys():  # rebuilt, see rebuild_holds
			line = self.by_name[name]
			for run in line.runs.split(","):
				origin = line.cost_center, line.account, coverage.month(line.posting_date)
				held[run, origin] += self.held_before[name]

		def of_month(units, run, origin):
			"""What the run held of the month, with what it does not say the month of."""
			return units[run, origin] + units[run, (*origin[:2], None)]

		@cache
		def allocated(origin, step, over, first, last):
			"""Units of the period the runs moved in the step, but what they held of them after the move."""
			total = 0
			for run in over:
				moved = sum(units for day, units in moves[run, origin, step] if first <= day <= last)
				if to_centers[step]:
					moved -= min(max(moved, 0), of_month(received, run, origin))
				total += moved
			return total

		to_centers = {step.sequence: step.target_type == COST_CENTER for step in steps}
		decided = {name for _step, name in self.prior}
		used = defaultdict(int)  # (origin, step, first day, last day): units taken by credits of this period
		for line in sorted(self.data.lines, key=lambda line: (str(line.posting_date), line.name)):
			units = self.left(line)
			if units >= 0 or line.name in decided or line.name in self.credits:
				continue
			origin = line.cost_center, line.account, coverage.month(line.posting_date)
			date = getdate(line.posting_date)
			over = tuple(run for run, (start, end) in runs.items() if start <= date <= end)
			if not any(of_month(held, run, origin) > 0 for run in over) or not self.for_products(line):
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
					).format(*origin[:2], self.money(units + free), line.voucher_no)
				)

	def proven(self, center, month):
		"""Whether all that goods of the month took of the department's cost is known: the run has the whole month, every
		cost on goods of the month is marked by ERPNext or proven by evidence, and the department's is of a known
		component. Then what is left of the cost is on no goods, and is an expense of the month."""
		first = getdate(f"{month}-01")
		return (
			getdate(self.from_date) <= first
			and get_last_day(first) <= getdate(self.to_date)
			and not self.vague & {(center, month), (None, month)}
			and not any(coverage.month(row.posting_date) == month for row in self.unread)
		)

	def plan_loading(self):
		"""Decide once, before any step, what of each department's cost goods already carry.

		Ledger lines any step may take are summed by the department they were posted in (their origin), by their
		calendar month, and by the component their account is loaded through (labour, say), whatever the order or
		the account filters of the steps. Loading whose evidence names the account is met by that account alone,
		whatever component it has now: what it has no cost for is of no other account. For each component the
		classified accounts together meet the other loading: that much is confirmed loaded. The rest is free where
		the month is proven and pending review where it is not, see proven; in a proven month as much of it waits as
		goods carry over the cost of the accounts it came from. What loading no account absorbed, and loading whose
		component is unknown, may be an account without a component: as much of those is held as a separate,
		precautionary balance that never uses up confirmed loading. Each amount is shared over the accounts by their
		cost, so the result is the same whichever step meets an account first. In a month with cost on goods that
		nobody can say the origin of, the rest waits too, see hold_unread.

		Loading meets cost of the month of its stock entry only, whatever the period of the run: one approval of
		two months holds what an approval of each would. What a month does not meet stays in it, see
		explain_unmet. The shares and fixed amounts of the steps are still those of the whole period.

		Lines an applied run of the cycle decided about take no part: their holds are that run's, and so is the
		loading those holds met.

		{(origin, account, month): {field: units}}, given to the ledger lines by their cost. From there it goes with the
		cost: see carry_holds."""
		self.reservation = defaultdict(lambda: defaultdict(int))
		self.reach = {}  # (step, account): whether it reaches products
		rebuilt, doubtful = self.rebuild_holds()
		self.find_late_credits()
		lines = defaultdict(dict)  # (origin, account, month): {pool key: units}
		late = defaultdict(dict)  # the same, of a month whose loading for the component an applied run met
		cost = defaultdict(int)  # (origin, account, month): units a step may bring to a product
		credits = defaultdict(list)
		invoices = {}  # purchase invoice: month it is posted in
		# (department, account, month): units in the ledger that no step may bring to a product and no run gave away
		apart = defaultdict(int)
		for line in self.data.lines:
			if not self.for_products(line):
				if self.loading and line.name not in self.credits:
					left = self.left(line)
					apart[line.cost_center, line.account, coverage.month(line.posting_date)] += max(
						0, left - self.held_before.get(line.name, 0)
					)
				continue
			if line.name in self.credits:
				credits[line.cost_center, line.account].append(line)
				continue
			units = self.left(line)
			units -= min(max(units, 0), self.held_before.get(line.name, 0))
			units -= self.late_credits.get(line.name, 0)
			month = coverage.month(line.posting_date)
			origin = line.cost_center, line.account, month
			cost[origin] += units
			key = (line.name, line.account, line.cost_center, line.cost_center)
			lines[origin][key] = units
			component = self.component(line.account, line.cost_center, month)
			if component and any(
				start <= getdate(line.posting_date) <= end
				for start, end in self.answered.get((line.cost_center, component, month), ())
			):
				late[origin][key] = units
			if component and line.voucher_type == "Purchase Invoice":
				invoices[line.voucher_no] = month
		review = self.out.review
		for (center, account), found in sorted(credits.items()):
			steps = [
				f"{s.sequence} ({s.title})" if s.title else str(s.sequence)
				for s in sorted(self.cycle.segments, key=lambda s: s.sequence)
				if any(self.takes(s, line) for line in found) and self.reaches_products(s, account)
			]
			entries = sorted({line.voucher_no for line in found})
			if len(entries) > SHOWN:
				entries[SHOWN:] = [_("{0} more").format(len(entries) - SHOWN)]
			self.out.problems.append(
				_(
					"{0} on {1} in {2}, from {3}, is the ledger's credit for operating cost loaded on goods, and step {4} takes it: the loading would come off the products a second time. Set the Account of that step to one that does not include {1}, or its source to a center that does not include {2}. Other credits are not affected."
				).format(
					self.money(sum(self.units(line.open) for line in found)),
					account,
					center,
					", ".join(entries),
					", ".join(steps),
				)
			)

		def share(field, units, room):
			"""room: {account: units of its cost that may be held}"""
			if units <= 0:
				return
			for account, part in apportion(units, room).items():
				self.reservation[center, account, month][field] += part

		self.earlier = defaultdict(int)  # as self.met: loading runs without a record held cost for
		self.elsewhere = {}  # as self.met_named: loading of an account no step takes, whose cost is in the ledger

		def outside(component, account, units):
			part = min(units, apart[center, account, month])
			apart[center, account, month] -= part
			self.elsewhere[center, component, account, month] = part
			return part

		self.doubtful = doubtful
		months = {(center, month) for center, _account, month in cost} | rebuilt.keys() | doubtful
		for center, month in sorted(months):
			where = self.where(center, month)
			accounts = [a for (c, a, m), units in cost.items() if (c, m) == (center, month) and units > 0]
			by_component = defaultdict(list)
			for account in accounts:
				by_component[self.component(account, center, month)].append(account)
			unclassified = sorted(by_component.pop(None, []))
			spare = defaultdict(int)  # component: loading of the department no account absorbed
			on_goods = defaultdict(int)  # account: units of its cost already met
			known = defaultdict(int)  # component: units of its loading whose account the evidence names
			# units on goods over the ledger's cost of the accounts they came from: named by evidence, and by component
			over, excess = 0, 0
			proven = (center, month) not in doubtful and self.proven(center, month)
			loaded_on = []  # accounts of the components the department loaded
			for (component, account), units in sorted(self.named[center, month].items()):
				known[component] += units
				total = cost.get((center, account, month), 0)
				part = min(units, max(total - on_goods[account], 0))
				on_goods[account] += part
				self.reservation[center, account, month]["loaded"] += part
				self.met[center, component, month] += part
				self.met_named[center, component, account, month] += part
				# the note of the component does not say which of its accounts, or is of another component
				if part and by_component.get(component) != [account]:
					review.append(
						_("{0}, {1}: approved evidence says {2} of this account is on goods already.").format(
							where, account, self.money(part)
						)
					)
				left = units - part - outside(component, account, units - part)
				if left:
					over += left
					review.append(
						_(
							"{0}, {1}: approved evidence says {2} of this account is on goods, {3} more than its cost of the month. Reconcile the evidence with the ledger."
						).format(where, account, self.money(units), self.money(left))
					)
			for component in sorted(
				{*by_component, *(k for c, k, m in self.loading if (c, m) == (center, month))}
			):
				names = sorted(by_component.get(component, []))
				total = sum(cost[center, a, month] for a in names)
				loading = self.loading.get((center, component, month), 0)
				room = {a: cost[center, a, month] - on_goods[a] for a in names}
				unnamed = loading - known[component]
				loaded = min(sum(room.values()), unnamed)
				spare[component] += unnamed - loaded
				self.met[center, component, month] += loaded
				if loading:
					loaded_on += names
				if unnamed > loaded:
					of = {
						a
						for c, a, m in list(apart)
						if (c, m) == (center, month) and self.component(a, center, month) == component
					}
					excess += max(0, unnamed - loaded - sum(apart[center, a, month] for a in of))
					review.append(
						_(
							"{0}, {1}: {2} loaded on goods is more than the cost of its accounts that reaches them ({3}). The difference is not allocated; reconcile it with the Production Cost report."
						).format(where, _(component), self.money(unnamed - loaded), self.money(total))
					)
				loaded += sum(on_goods[a] for a in names)
				if not loading and not loaded:
					# its month's loading is spent: like the rest of that cost, it was not absorbed
					pending = {
						a: min(cost[center, a, month], sum(late[center, a, month].values())) for a in names
					}
					pending = {a: units for a, units in pending.items() if units > 0}
					if pending and proven:
						review.append(
							_(
								"{0}, {1}: {2} came after an applied run met the loading of its period. Every cost on goods of the month is proven, so it is allocated."
							).format(where, _(component), self.money(sum(pending.values())))
						)
						continue
					for account, units in pending.items():
						self.reservation[center, account, month]["pending_review"] = units
					if pending:
						review.append(
							_(
								"{0}, {1}: {2} pending review. An applied run already met the loading of its period."
							).format(where, _(component), self.money(sum(pending.values())))
						)
					continue
				if not total:
					continue
				share("loaded", loaded - sum(on_goods[a] for a in names), room)
				if proven and total > loaded:
					review.append(
						_(
							"{0}, {1}: {2} in the ledger, {3} of it already in the value of goods. Every cost on goods of the month is proven, so the rest, {4}, is an expense of the month and may be allocated."
						).format(
							where,
							_(component),
							self.money(total),
							self.money(loaded),
							self.money(total - loaded),
						)
					)
					continue
				for account in names:  # the rest of each account, not a second rounding of the same cost
					holds = self.reservation[center, account, month]
					holds["pending_review"] = cost[center, account, month] - holds["loaded"]
				review.append(
					_(
						"{0}, {1}: {2} in the ledger, {3} of it already in the value of goods through operation rates; {4} held for review."
					).format(
						where,
						_(component),
						self.money(total),
						self.money(loaded),
						self.money(total - loaded),
					)
				)
			spare[None] = self.loading_unknown.get((center, month), 0)  # loading whose component is unknown
			self.explain_earlier(center, month, spare, rebuilt, doubtful)

			def meet(units, components):
				for component in components:
					part = min(units, spare[component])
					spare[component] -= part
					units -= part
					self.met[center, component, month] += part

			room = {a: cost[center, a, month] - on_goods[a] for a in unclassified}
			held = min(sum(room.values()), sum(spare.values()))
			over += max(0, excess - held)
			share("unclassified_held", held, room)
			meet(held, sorted(spare, key=lambda c: (c is None, c or "")))
			for account, units in sorted(self.reservation_of(center, unclassified, month).items()):
				review.append(
					_(
						"{0}, {1}: {2} held until the account's Loaded Through Operation Rates As is set, since the department's operations loaded cost on goods."
					).format(where, account, self.money(units))
				)
			# loading whose component is unknown, beyond the unclassified accounts, may be any other cost
			free = {
				a: cost[center, a, month] - sum(self.reservation[center, a, month].values()) for a in accounts
			}
			free = {a: units for a, units in free.items() if units > 0}
			others = min(spare[None], sum(free.values()))
			if others > 0:
				for account, part in apportion(others, free).items():
					self.reservation[center, account, month]["unclassified_held"] += part
				meet(others, [None])
				review.append(
					_(
						"{0}: {1} held for review, since goods already carry operating cost of this department whose cost component is unknown."
					).format(where, self.money(others))
				)
			# goods carry no more than was spent: as much other cost waits, and answers for no loading
			waits = 0
			for accounts in (loaded_on, unclassified):
				free = {
					a: cost[center, a, month] - sum(self.reservation[center, a, month].values())
					for a in accounts
				}
				wait = min(over - waits, sum(free.values()))
				share("pending_review", wait, free)
				waits += wait
			if waits:
				review.append(
					_(
						"{0}: {1} held for review, since goods carry more than the ledger's cost of the accounts it came from."
					).format(where, self.money(waits))
				)
		for center, month in sorted(self.named.keys() - months):
			for (component, account), units in sorted(self.named[center, month].items()):
				outside(component, account, units)
		self.hold_unread(cost)
		for origin, holds in self.reservation.items():
			rest = {key: units for key, units in lines[origin].items() if key not in late[origin]}
			self.tags.update(place(holds, [late[origin], rest]))
		self.keep_on_purpose()
		self.explain_late_invoices(invoices)
		self.met = {key: units for key, units in self.met.items() if units}
		self.explain_unmet()

	def hold_unread(self, cost):
		"""Hold the cost that may be on goods already, where nobody can say what the goods carry: in the month of the
		stock entry, all that is left of the accounts loaded on goods, whatever their department. The others are free,
		but for what the ledger's whole cost of those accounts, less the loading that is known, is short of it."""
		months = defaultdict(list)
		for row in self.unread:
			months[coverage.month(row.posting_date)].append(row)
		room = defaultdict(int)
		for line in self.data.lines if months else ():
			if self.component(line.account, line.cost_center, line.posting_date):
				room[coverage.month(line.posting_date)] += self.units(line.amount)
		for row in self.loading_read or ():
			room[coverage.month(self.dates[row[0]])] -= self.units(row[3])
		for month, rows in sorted(months.items()):
			classified, others = {}, {}
			for (center, account, of), units in cost.items():
				units -= sum(self.reservation[center, account, of].values())
				if of == month and units > 0:
					(classified if self.component(account, center, of) else others)[
						center, account, month
					] = units
			whole = sum(self.units(row.left) for row in rows)
			short = max(whole - max(room[month], 0), 0)
			held = {**classified, **apportion(min(short, sum(others.values())), others)}
			for origin, units in held.items():
				self.reservation[origin]["pending_review"] += units
			if not sum(held.values()):
				continue
			names = [
				f"{row.stock_entry} {row.left:g}"
				for row in sorted(rows, key=lambda r: (-r.left, r.stock_entry, r.idx))
			]
			if len(names) > SHOWN:
				names[SHOWN:] = [_("{0} more").format(len(names) - SHOWN)]
			self.out.review.append(
				_(
					"{0}: {1} put on goods has no proof of the account and the department it came from: {2}. {3} that may be on goods already is held for review."
				).format(month, self.money(whole), ", ".join(names), self.money(sum(held.values())))
			)
			if any(not row.marked for row in rows):
				self.out.review.append(_("Approve a Loading Evidence for it, then preview again."))
			if any(row.marked for row in rows):
				self.out.review.append(
					_(
						"This ERPNext marks a corrective cost without its operation, and no evidence can be given for a marked cost: {0}."
					).format(", ".join(sorted({row.stock_entry for row in rows if row.marked})[:SHOWN]))
				)

	def explain_late_invoices(self, invoices):
		"""Name the invoices whose supplier dated them in a month before the one they are posted in. They count
		in the month of posting: nothing here settles them with the loading of another month."""
		names, late = sorted(invoices), []
		for start in range(0, len(names), coverage.BATCH):
			for row in frappe.get_all(
				"Purchase Invoice",
				filters={"name": ("in", names[start : start + coverage.BATCH])},
				fields=["name", "bill_date"],
			):
				if row.bill_date and coverage.month(row.bill_date) < invoices[row.name]:
					late.append(f"{row.name} ({row.bill_date})")
		if late:
			more = [_("{0} more").format(len(late) - SHOWN)] if len(late) > SHOWN else []
			self.out.review.append(
				_(
					"Dated by the supplier in an earlier month than they are posted in: {0}. They are counted in the month of posting, and nothing is taken for them from the loading of an earlier month; review whether they are cost of that month."
				).format(", ".join([*sorted(late)[:SHOWN], *more]))
			)

	def explain_earlier(self, center, month, spare, rebuilt, doubtful):
		"""Take out of the department's unmet loading what runs without recorded holds held, if proven. Else the
		new cost answers for all of the loading: more may be held than needed, never less."""
		held = rebuilt.get((center, month), 0)
		if not held and (center, month) not in doubtful:
			return
		if (center, month) not in doubtful and held <= sum(spare.values()):
			for component in sorted(spare, key=lambda c: (c is not None, c or "")):
				part = min(held, spare[component])
				spare[component] -= part
				self.earlier[center, component, month] += part
				held -= part
			self.out.review.append(
				_(
					"{0}: {1} was held by a run approved before holds were recorded, rebuilt from the amounts it moved. It stays with that run."
				).format(self.where(center, month), self.money(rebuilt[center, month]))
			)
			return
		self.out.review.append(
			_(
				"{0}: what an earlier run held cannot be proven, since it was approved before holds were recorded and the amounts it moved do not explain it. The new cost of the month is held for all of its loading; to separate them, reverse the run and make it again."
			).format(self.where(center, month))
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

	def reservation_of(self, center, accounts, month):
		return {
			a: self.reservation[center, a, month]["unclassified_held"]
			for a in accounts
			if self.reservation[center, a, month]["unclassified_held"]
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
				account, _center, origin, month = self.group(key)
				self.reservation[origin, account, month][field] -= take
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
				groups[self.group(key)][field] += part
		for group, holds in groups.items():
			account, _center, origin, month = group
			rooms = {True: {}, False: {}}
			for target in shares:
				rooms[goes_on[target, account]][target] = cells.get((group, target), 0)
			for target, part in place(holds, [rooms[True], rooms[False]]).items():
				carried = self.tags.setdefault(("", account, target, origin, target, month), defaultdict(int))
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
		if self.settlements:
			return self.explain_settled()
		if any(s.temporary or s.loaded or s.held or s.direct or s.kept_on_purpose for s in segments):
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
			group = self.group(key)
			groups[group] += units
			line = self.minus_line(segment, key)
			if key[0]:
				self.taken[key[0]] += units
			else:
				self.received[line.holder_type, line.holder][group] -= units
			self.add_line(segment, line, -units)
		cells = spread(groups, shares)
		if segment.target_type == COST_CENTER and self.tags:
			self.carry_holds(segment, pool, moved, shares, cells)
		customers = self.divide_items(segment, shares, cells) if segment.get("customer_basis") else {}
		for (group, target), units in cells.items():
			if not units:
				continue
			account, center, origin, month = group
			# a target that is not a cost center is a detail: the responsible center stays the source's
			if segment.target_type == COST_CENTER:
				center = target
			self.received[segment.target_type, target][account, center, origin, month] += units
			for customer, part in customers.get((group, target), {None: units}).items():
				if not part:
					continue
				line = frappe._dict(
					account=account,
					cost_center=center,
					origin_cost_center=origin,
					holder_type=segment.target_type,
					holder=target,
				)
				if customer:
					line.customer = customer
				if segment.get("sales_channel"):
					line.sales_channel = segment.sales_channel
				self.add_line(segment, line, part)
		return moved

	def divide_items(self, segment, shares, cells):
		"""{(group, item): {customer: units}}: each item's share over the customers who bought it. The item keeps
		its share: this only says which part of it is whose. An item nobody bought is left as it is."""
		weights = self.customers_of(segment, {item for item, units in shares.items() if units})
		out, groups = {}, defaultdict(dict)
		for (group, item), units in cells.items():
			if units:
				groups[item][group] = units
		# shortcut: a row for each item and customer on the run; keep only the lines if a run has many thousands
		for item, units in sorted(shares.items()):
			if not units:
				continue
			bought = weights.get(item)
			if bought:
				parts = apportion(units, bought)
				for (group, customer), part in spread(groups[item], parts).items():
					out.setdefault((group, item), {})[customer] = part
			else:
				parts, bought = {None: units}, {}
			for customer, part in sorted(parts.items(), key=lambda p: str(p[0])):
				self.out.customer_shares.append(
					frappe._dict(
						sequence=segment.sequence,
						item=item,
						customer=customer,
						basis=float(bought.get(customer, 0)),
						percent=part / units * 100,
						amount=self.money(part),
					)
				)
		return out

	def scope(self, segment):
		"""Whose sales decide the customers of the segment's items, when not those of the whole company."""
		scope = segment.get("customer_basis") and segment.get("customer_allocation_scope")
		return scope if scope in (SOURCE_SALES, CHANNEL_SALES) else None

	def customers_of(self, segment, items):
		"""{item: {customer: weight}} of the submitted sales invoices of the period, less what came back; of the
		segment's channel only, when it has one."""
		from controlling.profitability import INVOICE, sales_rows

		if segment.customer_basis == DRIVER:  # the evidence itself names them
			named = drivers.read_customers(
				segment.key_figure, self.cycle.company, self.from_date, self.to_date
			)
			return {item: bought for item, bought in named.items() if item in items and sum(bought.values())}
		if self.sales is None:
			names = drivers.every_document(
				INVOICE,
				[
					["docstatus", "=", 1],
					["company", "=", self.cycle.company],
					["is_opening", "!=", "Yes"],
					["posting_date", ">=", self.from_date],
					["posting_date", "<=", self.to_date],
				],
				_("the share of each customer"),
			)
			self.sales = sales_rows(INVOICE, "p.name", names)
		field = "stock_qty" if segment.customer_basis == "Quantity" else "base_net_amount"
		rows, unproven = [row for row in self.sales if row.item_code in items], set()
		if self.scope(segment) == SOURCE_SALES:
			rows, unproven = self.sold_on(segment, rows, field)
		elif self.scope(segment) == CHANNEL_SALES:
			rows, unproven = self.sold_through(segment, rows, field)
		found = defaultdict(lambda: defaultdict(Fraction))
		for row in rows:
			found[row.item_code][row.customer] += drivers.exact(row[field])
		returned = sorted(f"{i} / {c}" for i, bought in found.items() for c, net in bought.items() if net < 0)
		if returned:
			self.review_some(
				_(
					"Segment {0}: more came back than was sold in the period, so these customers take none of the item: {1}."
				),
				segment,
				returned,
			)
		found = {i: {c: max(net, Fraction(0)) for c, net in bought.items()} for i, bought in found.items()}
		found = {item: bought for item, bought in found.items() if sum(bought.values())}
		if unsold := sorted(items - unproven - set(found)):
			self.review_some(
				_(
					"Segment {0}: no customer bought these items in the period, less what came back. Their share stays without a customer: {1}."
				),
				segment,
				unsold,
			)
		return found

	def sold_on(self, segment, rows, field):
		"""(the rows sold on the segment's cost center or one under it, items a row of which has no usable center).

		The center is the one of the sale's own row, never of the invoice's head or of the expense. A return is of
		the channel it was sold in, whatever center it names itself. An item with a row nobody can place is not
		divided at all: its customers' parts would all be wrong."""
		top, inside = segment.source, []
		left_out, unproven, moved = defaultdict(Fraction), defaultdict(set), set()
		for row in rows:
			center = row.original_cost_center or row.sales_cost_center
			if center not in self.trees[COST_CENTER]:
				if row[field]:
					unproven[row.item_code].add(row.parent)
				continue
			sold_here = self.within(COST_CENTER, top, center)
			if row.sales_cost_center and sold_here != self.within(COST_CENTER, top, row.sales_cost_center):
				moved.add(row.parent)
			if sold_here:
				inside.append(row)
			else:
				left_out[row.item_code] += drivers.exact(row[field])
		self.out.review.append(
			_(
				"Segment {0}: each item is divided among its customers by {1}, of the sales on {2} and the cost centers under it only."
			).format(segment.sequence, _(segment.customer_basis), top)
		)
		for note, names in (
			(
				_("Segment {0}: sold on other cost centers, and not counted: {1}."),
				[f"{item} {float(weight):,.2f}" for item, weight in left_out.items()],
			),
			(
				_(
					"Segment {0}: these returns name another cost center than their sale, and count where it was sold: {1}."
				),
				moved,
			),
			(
				_(
					"Segment {0}: these sales have no cost center of the company, so nobody can say whose the item is in this channel. Its share stays without a customer: {1}."
				),
				[f"{item} ({', '.join(sorted(found)[:SHOWN])})" for item, found in unproven.items()],
			),
		):
			if names:
				self.review_some(note, segment, sorted(names))
		return [row for row in inside if row.item_code not in unproven], set(unproven)

	def sold_through(self, segment, rows, field):
		"""(the rows that name the segment's sales channel, items a row of which names none).

		A return is of the channel of its sale. An item with a row nobody can place is not divided at all: its
		customers' parts would all be wrong."""
		inside, left_out, unproven, moved = [], defaultdict(Fraction), defaultdict(set), set()
		for row in rows:
			if not row[field]:
				continue
			if row.returned_row and row.own_channel != row.sales_channel:
				moved.add(row.parent)
			if not row.sales_channel:
				unproven[row.item_code].add(row.parent)
			elif row.sales_channel == segment.sales_channel:
				inside.append(row)
			else:
				left_out[row.item_code] += drivers.exact(row[field])
		covered = channels.coverage(rows, field)
		self.out.review.append(
			_(
				"Segment {0}: each item is divided among its customers by {1}, of the sales through {2} only. {3} of {4} rows name their channel."
			).format(
				segment.sequence,
				_(segment.customer_basis),
				segment.sales_channel,
				covered.named,
				covered.rows,
			)
		)
		for note, names in (
			(
				_("Segment {0}: sold through other channels, and not counted: {1}."),
				[f"{item} {float(weight):,.2f}" for item, weight in left_out.items()],
			),
			(
				_(
					"Segment {0}: these returns name another channel than their sale, and count where it was sold: {1}."
				),
				moved,
			),
			(
				_(
					"Segment {0}: these sales name no channel, so nobody can say whose the item is in this one. Its share stays without a customer: {1}."
				),
				[f"{item} ({', '.join(sorted(found)[:SHOWN])})" for item, found in unproven.items()],
			),
		):
			if names:
				self.review_some(note, segment, sorted(names))
		return [row for row in inside if row.item_code not in unproven], set(unproven)

	def review_some(self, note, segment, names):
		more = [_("{0} more").format(len(names) - SHOWN)] if len(names) > SHOWN else []
		self.out.review.append(note.format(segment.sequence, ", ".join([*names[:SHOWN], *more])))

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
