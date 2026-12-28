"""The arithmetic of a settlement, without a site: python -m unittest controlling.tests.test_variance

The figures expected here are written out by hand from the example they belong to, never worked out with the code under
test."""

import unittest
from fractions import Fraction
from types import SimpleNamespace

from controlling import variance
from controlling.variance import ARRIVE, COUNT, MAKE, RECEIVE, SELL, SEND, TAKE_BACK, USE, Route

A, B = ("ITEM", "A"), ("ITEM", "B")


def step(kind, qty, place=A, row=None, **more):
	return SimpleNamespace(kind=kind, qty=Fraction(str(qty)), place=place, row=row, **more)


def follow(*steps, opening=0):
	route = Route({A: Fraction(opening)})
	for one in steps:
		route.follow(one)
	return route


def ends(route, due):
	"""{end: amount} of a settlement of one or more sources, all sources together."""
	out = {}
	for found in variance.settle({source: units for source, units in due.items()}, route).values():
		for end, units in found.items():
			out[end] = out.get(end, 0) + units
	return {end: units / 100 for end, units in out.items() if units}


def sold(found):
	return round(sum(amount for (kind, _name), amount in found.items() if kind == "Sale"), 2)


def stock(found, place=None):
	return round(
		sum(amount for (kind, name), amount in found.items() if kind == "Stock" and place in (None, name)), 2
	)


def one_month(actual, *steps, loads=(240,), weights=None, period=0, opening=0):
	"""steps: a MAKE takes the difference of the next receipt."""
	weights = weights or [1] * len(loads)
	found = variance.differences(
		round((actual - period) * 100), dict(enumerate(weights)), {i: v * 100 for i, v in enumerate(loads)}
	)
	receipts = iter(range(len(loads)))
	for one in steps:
		if one.kind == MAKE:
			one.parts = {"gas": Fraction(found[next(receipts)])}
	route = follow(*steps, opening=opening)
	return ends(route, {"gas": sum(found.values())}), found, route


class TestSettlement(unittest.TestCase):
	def test_what_was_sold_and_what_is_left_share_the_difference(self):  # SET-01
		found, _due, _route = one_month(400, step(MAKE, 100), step(SELL, 60, row="s1"))
		self.assertEqual((sold(found), stock(found)), (96, 64))
		found, _due, _route = one_month(80, step(MAKE, 100), step(SELL, 60, row="s1"))
		self.assertEqual((sold(found), stock(found)), (-96, -64))

	def test_a_cost_of_the_period_is_on_no_goods(self):  # SET-03
		found, _due, _route = one_month(400, step(MAKE, 100), step(SELL, 60, row="s1"), period=60)
		self.assertEqual((sold(found), stock(found)), (60, 40))
		found, due, _route = one_month(400, step(MAKE, 100), step(SELL, 60, row="s1"), period=160)
		self.assertEqual((found, due), ({}, {0: 0}))

	def test_goods_sold_before_they_were_made_have_none_of_it(self):  # SET-04
		found, _due, _route = one_month(400, step(SELL, 60, row="s1"), step(MAKE, 100), opening=100)
		self.assertEqual((sold(found), stock(found)), (0, 160))
		found, _due, _route = one_month(400, step(MAKE, 100), step(SELL, 60, row="s1"), opening=100)
		self.assertEqual((sold(found), stock(found)), (48, 112))

	def test_two_receipts_around_a_sale(self):  # SET-04
		found, due, _route = one_month(
			400,
			step(MAKE, 50),
			step(SELL, 40, row="s1"),
			step(MAKE, 50),
			step(SELL, 20, row="s2"),
			loads=(120, 120),
			weights=(160, 240),
		)
		self.assertEqual(due, {0: 4000, 1: 12000})
		self.assertEqual((found["Sale", "s1"], found["Sale", "s2"]), (32, 42.67))
		self.assertEqual((sold(found), stock(found)), (74.67, 85.33))

	def test_a_transfer_takes_its_part_along(self):  # SET-04
		found, _due, _route = one_month(
			400,
			step(MAKE, 100),
			step(SEND, 80, row="t1"),
			step(ARRIVE, 80, B, row="t1"),
			step(SELL, 60, B, row="s1"),
		)
		self.assertEqual((sold(found), stock(found, A), stock(found, B)), (96, 32, 32))

	def test_what_comes_back_brings_the_part_of_its_own_sale(self):  # SET-04
		found, _due, route = one_month(
			400, step(MAKE, 100), step(SELL, 80, row="s1"), step(TAKE_BACK, 20, row="r1", of="s1")
		)
		self.assertEqual((sold(found), stock(found)), (96, 64))
		self.assertEqual([sum(moved.values()) for _step, moved in route.steps], [16000, -12800, 3200])
		_found, _due, route = one_month(
			400, step(MAKE, 100), step(SELL, 80, row="s1"), step(TAKE_BACK, 20, row="r1", of=None)
		)
		self.assertEqual([why for why, _step in route.problems], [variance.NO_SALE])
		_found, _due, route = one_month(
			400, step(MAKE, 100), step(SELL, 10, row="s1"), step(TAKE_BACK, 20, row="r1", of="s1")
		)
		self.assertEqual([why for why, _step in route.problems], [variance.TOO_MANY])

	def test_all_sold_and_none_sold(self):  # SET-05
		found, _due, _route = one_month(400, step(MAKE, 100), step(SELL, 100, row="s1"))
		self.assertEqual((sold(found), stock(found), ("Stock", A) in found), (160, 0, False))
		found, _due, _route = one_month(400, step(MAKE, 100))
		self.assertEqual((sold(found), stock(found)), (0, 160))

	def test_each_receipt_differs_by_its_own_loading(self):  # SET-10
		for actual, own, over_sold, over_stock in (
			(400, {0: 2000, 1: 14000}, 20, 140),
			(240, {0: -6000, 1: 6000}, -60, 60),
		):
			found, due, _route = one_month(
				actual, step(MAKE, 50), step(SELL, 50, row="s1"), step(MAKE, 50), loads=(180, 60)
			)
			self.assertEqual(due, own)
			self.assertEqual((sold(found), stock(found)), (over_sold, over_stock))

	def test_two_warehouses_that_differ_in_opposite_ways(self):  # SET-10
		found, _due, _route = one_month(240, step(MAKE, 50), step(MAKE, 50, B), loads=(180, 60))
		self.assertEqual((stock(found, A), stock(found, B)), (-60, 60))

	def test_two_costs_on_the_same_goods(self):  # SET-11
		gas = variance.differences(40000, {0: 1}, {0: 24000})
		repair = variance.differences(7000, {0: 1}, {0: 2000})
		route = follow(
			step(MAKE, 100, parts={"gas": Fraction(gas[0]), "repair": Fraction(repair[0])}),
			step(SELL, 60, row="s1"),
		)
		found = variance.settle({"gas": 16000, "repair": 5000}, route)
		self.assertEqual(found["gas"], {("Sale", "s1"): 9600, ("Stock", A): 6400})
		self.assertEqual(found["repair"], {("Sale", "s1"): 3000, ("Stock", A): 2000})

	def test_the_last_coin_goes_to_the_larger_part(self):  # SET-12
		for actual, coin in ((240.01, 0.01), (239.99, -0.01)):
			found, _due, _route = one_month(actual, step(MAKE, 100), step(SELL, 60, row="s1"))
			self.assertEqual((sold(found), stock(found)), (coin, 0))
		found, _due, _route = one_month(400, step(MAKE, 100), step(SELL, 60, row="s1"), loads=(0,))
		self.assertEqual((sold(found), stock(found)), (240, 160))

	def test_goods_that_left_in_another_way_stop_it(self):
		for kind, more in ((USE, {}), (COUNT, {"after": 90})):
			_found, _due, route = one_month(400, step(MAKE, 100), step(kind, 10, **more))
			self.assertEqual([why for why, _step in route.problems], [variance.NO_WAY])
			# before there is any difference it is an ordinary entry
			found, _due, route = one_month(400, step(kind, 10, **more), step(MAKE, 100), opening=100)
			self.assertEqual((route.problems, stock(found)), ([], 160))

	def test_more_than_there_is_never_leaves(self):
		_found, _due, route = one_month(400, step(MAKE, 100), step(SELL, 101, row="s1"))
		self.assertEqual([why for why, _step in route.problems], [variance.SHORT])

	def test_what_is_on_its_way_is_not_settled(self):
		with self.assertRaises(ArithmeticError):
			one_month(400, step(MAKE, 100), step(SEND, 80, row="t1"))

	def test_goods_bought_or_received_bring_no_difference(self):
		found, _due, _route = one_month(400, step(MAKE, 100), step(RECEIVE, 100), step(SELL, 100, row="s1"))
		self.assertEqual((sold(found), stock(found)), (80, 80))


class TestRounding(unittest.TestCase):
	def test_whole_units_add_up_whatever_the_signs(self):
		third = Fraction(100, 3)
		self.assertEqual(
			variance.whole(100, {"a": third, "b": third, "c": third}), {"a": 34, "b": 33, "c": 33}
		)
		self.assertEqual(variance.whole(-1, {"a": Fraction(-3, 5), "b": Fraction(-2, 5)}), {"a": -1, "b": 0})
		self.assertEqual(variance.whole(0, {"a": Fraction(1, 2), "b": Fraction(-1, 2)}), {"a": 1, "b": -1})
		self.assertEqual(variance.whole(1, {"a": Fraction(0), "b": Fraction(1)}), {"a": 0, "b": 1})
		with self.assertRaises(ArithmeticError):
			variance.whole(5, {"a": Fraction(1)})

	def test_the_rate_and_what_two_decimals_make_of_it(self):
		self.assertEqual(variance.rate_for(560, 40, 2), (14, 560))
		self.assertEqual(
			variance.rate_for(Fraction("559.99"), 40, 2), (Fraction("13.99975"), Fraction("559.99"))
		)
		self.assertEqual(variance.rate_for(Fraction("559.99"), 40, 2, places=2), (14, 560))


if __name__ == "__main__":
	unittest.main()
