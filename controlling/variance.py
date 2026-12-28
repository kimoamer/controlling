"""The arithmetic of a settlement of production cost: what each receipt of finished goods should have carried, what it did
carry, and where the difference went with the goods. No database and no document here: whole amounts are in the smallest
unit of the currency, what is on its way is an exact fraction, and only the ends are rounded.

The cost of the month is shared over the receipts first, and only then is what each of them was loaded with taken off. The
difference of the month as a whole says nothing of them: it may be nothing while one receipt lacks what another has too
much of, see differences()."""

from collections import defaultdict
from fractions import Fraction
from math import floor

# what an entry of the stock ledger does to the difference its goods carry
RECEIVE, MAKE, SELL, TAKE_BACK, SEND, ARRIVE, USE, COUNT = (
	"Receive",
	"Make",
	"Sell",
	"Take Back",
	"Send",
	"Arrive",
	"Use",
	"Count",
)
# why goods cannot be followed
SHORT, NO_WAY, NO_SALE, TOO_MANY, NO_SENDER = (
	"More left than there was",
	"Left other than by a sale or a transfer",
	"The sale it returns is not of the period",
	"More came back than was sold",
	"Arrived before it left",
)


def share(units, weights):
	"""Whole units split by {key: weight}: largest remainders first, equal ones in key order. As allocation.apportion."""
	total = sum(weights.values())
	return whole(units, {key: Fraction(units) * weight / total for key, weight in weights.items()})


def whole(units, exact):
	"""{key: whole units} of {key: exact amount} adding up to the units, whatever the signs. A key of nothing stays at
	nothing: no coin is put where there is no difference."""
	out = {key: floor(value) for key, value in exact.items()}
	left = units - sum(out.values())
	broken = sorted(
		(key for key in exact if exact[key] != out[key]), key=lambda k: (out[k] - exact[k], str(k))
	)
	if not 0 <= left <= len(broken):
		raise ArithmeticError("the parts do not add up to the whole")
	for key in broken[:left]:
		out[key] += 1
	return out


def differences(eligible, weights, loaded):
	"""{receipt: units} its goods should carry more, or less, than they do.

	eligible: units of the month's cost that belong to goods. weights: {receipt: weight} of the approved basis, with every
	receipt that was loaded, be it with none. loaded: {receipt: units} the receipts carry of this cost already."""
	due = share(eligible, weights) if any(weights.values()) else dict.fromkeys(weights, 0)
	return {receipt: due.get(receipt, 0) - loaded.get(receipt, 0) for receipt in {*weights, *loaded}}


class Goods:
	"""The stock of an item in a warehouse, at an average of all it holds, and the difference that is in it."""

	def __init__(self, qty=0):
		self.qty = Fraction(qty)
		self.parts = defaultdict(Fraction)  # source: exact units

	@property
	def differs(self):
		return any(self.parts.values())

	def put(self, qty, parts):
		self.qty += qty
		for source, units in parts.items():
			self.parts[source] += units

	def take(self, qty):
		"""The part of every source that goes with this much of the goods; the last of them take all that is left."""
		portion = Fraction(1) if qty == self.qty else Fraction(qty) / self.qty
		out = {source: units * portion for source, units in self.parts.items() if units}
		for source, units in out.items():
			self.parts[source] -= units
		self.qty -= qty
		return out


class Route:
	"""Follows the difference of each receipt with the goods, in the order in which the ledger valued them.

	opening: {place: quantity}, a place being an item in a warehouse. The difference of the period starts at nothing: what
	an earlier settlement did is in the value of the opening stock."""

	def __init__(self, opening):
		self.places = {place: Goods(qty) for place, qty in opening.items()}
		self.sold = {}  # row of a sale: Goods, what left with it less what came back
		self.sent = {}  # row of a transfer: Goods on their way
		self.problems = []  # (why, step)
		self.steps = []  # (step, {source: exact units that moved, positive into the place})

	def at(self, place):
		return self.places.setdefault(place, Goods())

	def follow(self, step):
		"""step: kind, place, qty (always positive), row, and `of`, the row of the sale a return gives back; `parts` of
		what is made; `after`, the quantity a count found."""
		goods, qty = self.at(step.place), Fraction(step.qty)
		if step.kind in (SELL, SEND, USE) and qty > goods.qty:
			return self.fail(SHORT, step)
		if step.kind == MAKE:
			moved = dict(step.parts)
			goods.put(qty, moved)
		elif step.kind == RECEIVE:
			moved = {}
			goods.put(qty, moved)
		elif step.kind == SELL:
			moved = goods.take(qty)
			self.sold.setdefault(step.row, Goods()).put(qty, moved)
			moved = {source: -units for source, units in moved.items()}
		elif step.kind == TAKE_BACK:
			sale = self.sold.get(step.of)
			if sale is None:
				return self.fail(NO_SALE, step)
			if qty > sale.qty:
				return self.fail(TOO_MANY, step)
			moved = sale.take(qty)
			goods.put(qty, moved)
		elif step.kind == SEND:
			moved = goods.take(qty)
			self.sent.setdefault(step.row, Goods()).put(qty, moved)
			moved = {source: -units for source, units in moved.items()}
		elif step.kind == ARRIVE:
			way = self.sent.get(step.row)
			if way is None or qty > way.qty:
				return self.fail(NO_SENDER, step)
			moved = way.take(qty)
			goods.put(qty, moved)
		else:  # used up, scrapped or counted: nothing here says whose the difference would be then
			if goods.differs:
				return self.fail(NO_WAY, step)
			moved = {}
			goods.qty = Fraction(step.after) if step.kind == COUNT else goods.qty - qty
		if any(moved.values()):
			self.steps.append((step, moved))

	def fail(self, why, step):
		self.problems.append((why, step))

	def ends(self):
		"""({source: {end: exact units}}, {source: exact units still on their way}). An end is ("Sale", row) or
		("Stock", place)."""
		out, on_way = defaultdict(dict), defaultdict(Fraction)
		for kind, found in (("Sale", self.sold), ("Stock", self.places)):
			for name, goods in found.items():
				for source, units in goods.parts.items():
					if units:
						out[source][kind, name] = units
		for goods in self.sent.values():
			for source, units in goods.parts.items():
				if units:
					on_way[source] += units
		return out, on_way


def settle(due, route):
	"""{source: {end: whole units}} of {source: units its receipts differ by, together}. Raises ArithmeticError when the
	goods were not all followed: what is lost on the way is never made up for."""
	ends, on_way = route.ends()
	if any(on_way.values()):
		raise ArithmeticError("goods are still on their way")
	return {source: whole(units, ends.get(source, {})) for source, units in due.items()}


def rate_for(value, qty, digits, places=9):
	"""The rate a stock reconciliation is given for the value, and what the ledger makes of it, rounded as ERPNext does:
	the rate to the decimals its field keeps, the value to those of the currency."""
	rate = round(Fraction(value) / Fraction(qty), places)
	return rate, round(Fraction(qty) * rate, digits)
