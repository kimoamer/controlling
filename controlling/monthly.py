"""One sheet for the allocation of a month: the expenses the ledger holds, the shares a file proves, and the documents
the allocation needs. The sheet posts nothing and has no allocation of its own: it prepares key figures, a reading and
a cycle, and the Allocation Run does the rest by its own rules.

What may be shared of each source is not calculated here: a trial of the run says it, with everything the run leaves
out (already allocated, linked to a sale, loaded on goods, in doubt)."""

import csv
import hashlib
import io
import math
import re
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
from itertools import chain

import frappe
from frappe import _
from frappe.utils import cint, cstr, escape_html, flt, getdate, now_datetime

from controlling import allocation, classification, coverage, profitability, retained, rules
from controlling.allocation import COST_CENTER, DRIVER, EQUAL, LEDGER, apportion

SHEET = "Monthly Cost Allocation"
READING, CYCLE, FIGURE, RUN = (
	"Key Figure Reading",
	"Allocation Cycle",
	"Statistical Key Figure",
	"Allocation Run",
)
SPLIT_RULE = "Cost Center Allocation"
WEIGHT, PERCENT, AMOUNT = "Weight", "Percent", "Amount"
NEW, REUSED = "New", "Reused"
TITLE = "Monthly allocation"  # of the cycles made here; not translated, it is searched for
SHOWN = 2000  # ledger entries kept on the sheet; the checks count them all
COLUMNS = (
	"row_id",
	"expense_account",
	"source_cost_center",
	"cost_center",
	"item_code",
	"customer",
	"sales_channel",
	"basis",
	"uom",
	"quantity",
	"tariff",
	"value",
	"evidence",
)
NUMBERS = ("quantity", "tariff", "value")
STATES = {"Draft": 0, "Submitted": 1, "Cancelled": 2}


def calculate(doc, lock=False):
	"""Fill the shares, the checks and the notes of the sheet. Reads only."""
	return Sheet(doc, lock).run()


class Sheet:
	def __init__(self, doc, lock=False):
		"""lock: the sheet is being approved, so what others committed meanwhile counts."""
		self.doc, self.lock = doc, lock
		self.digits = coverage.currency_precision(
			frappe.get_cached_value("Company", doc.company, "default_currency")
		)
		self.problems, self.notes, self.parts, self.checks = [], [], [], []

	def units(self, amount):
		return round(flt(amount, self.digits) * 10**self.digits)

	def money(self, units):
		return flt(units / 10**self.digits, self.digits)

	def run(self):
		self.lines = self.read_ledger()
		self.groups = defaultdict(list)
		self.bind_sources()
		for row in self.doc.details:
			row.amount = 0
			self.groups[row.expense_account, row.source_cost_center].append(row)
		self.kept = {
			(row.expense_account, row.source_cost_center): row
			for row in self.doc.get(retained.FIELD) or []
			if not row.released_on
		}
		self.check_rows()
		self.check_retained()
		if (self.groups or self.kept) and not self.problems:
			self.divide()
			self.prove_sales()
		return self

	# the ledger

	def read_ledger(self, book=None):
		"""book: the finance book to read beside the entries of none, when it is not the default one of today."""
		data = coverage.read(
			{
				"company": self.doc.company,
				"from_date": self.doc.from_date,
				"to_date": self.doc.to_date,
				"statement": coverage.PL,
				"mapping": 0,
				"lock": self.lock,
				**({} if book is None else {"finance_book": book, "include_default_book_entries": 0}),
			}
		)
		if data.restricted:
			frappe.throw(
				_("Your permissions do not cover the whole ledger of {0}, so it cannot be allocated.").format(
					self.doc.company
				),
				frappe.PermissionError,
			)
		self.linked = profitability.reserved_costs(data.lines, self.units)
		return data.lines

	def sources(self):
		"""The expense entries the filters ask for and those of the sources in the file."""
		doc, accounts = self.doc, coverage.get_accounts(self.doc.company)
		centers = coverage.get_cost_centers(self.doc.company)

		def within(tree, top, name):
			top, inner = tree.get(top), tree.get(name)
			return bool(top and inner and top.lft <= inner.lft <= top.rgt)

		out = []
		for line in self.lines:
			if accounts[line.account].root_type != "Expense":
				continue
			asked = (not doc.account or within(accounts, doc.account, line.account)) and (
				not doc.cost_center or within(centers, doc.cost_center, line.cost_center)
			)
			if (
				not asked
				and (line.account, line.cost_center) not in self.groups
				and (line.account, line.cost_center) not in self.kept
			):
				continue
			linked = self.linked.get(line.name, 0)
			held = allocation.HELD & set(line.reasons)
			out.append(
				{
					**{
						f: line.get(f)
						for f in (
							"posting_date",
							"account",
							"cost_center",
							"voucher_type",
							"voucher_no",
							"voucher_detail_no",
							"project",
							"amount",
						)
					},
					"gl_entry": line.name,
					"moved": flt(line.amount - line.open - line.settled, self.digits),
					"linked": self.money(linked),
					"settled": flt(line.settled, self.digits),
					"open_amount": self.money(self.units(line.open) - linked),
					"status": "Held for Review"
					if held
					else "Divided in the Ledger"
					if line.proof == coverage.SPLIT
					else "Settled"
					if line.settlement and not self.units(line.open + line.consumed)
					else "Allocated"
					if not self.units(line.open)
					else "Linked to a Sale"
					if linked
					else "Project"
					if line.project and doc.leave_out_projects
					else "Still Open",
				}
			)
		return out

	# the file

	def bind_sources(self):
		"""One GL name pins a selection, never a second pool. Old fully specified files remain valid."""
		if not self.doc.details:
			return
		requested = {row.source_gl_entry for row in self.doc.details if row.source_gl_entry}
		by_entry = (
			{line.name: (line.account, line.cost_center) for line in self.lines if line.name in requested}
			if requested
			else {}
		)
		options = None
		for row in self.doc.details:
			key = row.expense_account, row.source_cost_center
			if row.source_gl_entry:
				found = by_entry.get(row.source_gl_entry)
				if not found or any(
					asked and asked != actual for asked, actual in zip(key, found, strict=True)
				):
					frappe.throw(
						_("Row {0}: the selected ledger entry does not match this source").format(row.idx)
					)
				row.expense_account, row.source_cost_center = found
			elif not all(key):
				if options is None:
					self.kept = {}
					options = {
						(r["account"], r["cost_center"]): r["gl_entry"]
						for r in self.sources()
						if r["cost_center"] and r["open_amount"]
					}
				if len(options) != 1:
					frappe.throw(_("Select one expense source before adding shares"))
				pair, entry = next(iter(options.items()))
				if any(asked and asked != actual for asked, actual in zip(key, pair, strict=True)):
					frappe.throw(
						_("Row {0}: the selected ledger entry does not match this source").format(row.idx)
					)
				row.expense_account, row.source_cost_center = pair
				row.source_gl_entry = entry
			if not cstr(row.row_id).strip():
				# Stable when a file is re-sorted or the share value changes. Never replace a supplied ID.
				row.row_id = (
					"S-"
					+ digest(
						[
							row.expense_account,
							row.source_cost_center,
							row.item_code or row.cost_center,
							row.customer or "",
							row.sales_channel or "",
						]
					)[:16]
				)

	def check_rows(self):
		seen, same = {}, {}
		accounts = coverage.get_accounts(self.doc.company)
		groups = set(
			frappe.get_all("Account", {"company": self.doc.company, "is_group": 1}, pluck="name", limit=0)
		)
		for row in self.doc.details:
			where = _("Row {0} ({1})").format(row.idx, row.row_id)
			problem = self.problems.append
			if row.row_id in seen:
				problem(_("{0}: row {1} has the same Row ID").format(where, seen[row.row_id]))
			seen[row.row_id] = row.idx
			account = accounts.get(row.expense_account)
			if not account or account.root_type != "Expense" or row.expense_account in groups:
				problem(
					_("{0}: {1} is not an expense account of {2}").format(
						where, row.expense_account, self.doc.company
					)
				)
			targets = [
				(COST_CENTER, row.source_cost_center),
				(COST_CENTER, row.cost_center),
				("Item", row.item_code),
				("Customer", row.customer),
				("Sales Channel", row.sales_channel),
			]
			for doctype, name in targets:
				if name:
					try:
						rules.check_target(doctype, name, self.doc.company, where)
					except frappe.ValidationError as e:
						frappe.clear_last_message()
						problem(str(e))
			if not row.item_code and not row.cost_center:
				problem(_("{0}: say who takes the share, a cost center or an item").format(where))
			if (row.customer or row.sales_channel) and not row.item_code:
				problem(_("{0}: a customer or a sales channel needs an item").format(where))
			if not row.item_code and row.cost_center == row.source_cost_center:
				problem(_("{0}: the source would receive its own cost").format(where))
			if row.tariff:
				weight = flt(flt(row.quantity) * flt(row.tariff), 9)
				if row.basis != WEIGHT or (row.value and abs(flt(row.value) - weight) > 1e-6):
					problem(_("{0}: the weight is not quantity times tariff").format(where))
				row.value = weight
			if flt(row.value) < 0:
				problem(_("{0}: the value is negative").format(where))
			key = (
				row.expense_account,
				row.source_cost_center,
				row.item_code or row.cost_center,
				row.customer or None,
				row.sales_channel or None,
			)
			if key in same:
				problem(_("{0} gives to the same one as row {1}").format(where, same[key]))
			same[key] = row.idx
		for (account, center), rows in self.groups.items():
			for field, text in (("basis", _("bases")), ("uom", _("units"))):
				if len({row.get(field) or None for row in rows}) > 1:
					self.problems.append(
						_("{0}, {1}: the rows have different {2}, which cannot be compared").format(
							account, center, text
						)
					)

	def check_retained(self):
		"""The rows of the cost to be left where it is. Whether there is so much of it, check_room says."""
		rows = [row for row in self.doc.get(retained.FIELD) or [] if not row.released_on]
		if not rows:
			return
		problem, seen = self.problems.append, {}
		if coverage.month(self.doc.from_date) != coverage.month(self.doc.to_date):
			problem(_("Cost is retained by the month: make a sheet for each month."))
		accounts = coverage.get_accounts(self.doc.company)
		for row in rows:
			where = _("Retained row {0}").format(row.idx)
			key = row.expense_account, row.source_cost_center
			if key in seen:
				problem(_("{0} is about the same cost as row {1}").format(where, seen[key]))
			seen[key] = row.idx
			account = accounts.get(row.expense_account)
			if (
				not account
				or account.root_type != "Expense"
				or frappe.db.get_value("Account", row.expense_account, "is_group")
			):
				problem(
					_("{0}: {1} is not an expense account of {2}").format(
						where, row.expense_account, self.doc.company
					)
				)
			if row.source_cost_center:
				try:
					rules.check_target(COST_CENTER, row.source_cost_center, self.doc.company, where)
				except frappe.ValidationError as e:
					frappe.clear_last_message()
					problem(str(e))
			if self.units(row.amount) <= 0:
				problem(_("{0}: say how much to retain").format(where))
			if not cstr(row.reason).strip():
				problem(_("{0}: say why").format(where))

	# the shares

	def divide(self):
		splits = {
			key: found
			for key, rows in self.groups.items()
			if (found := self.split_in_ledger(*key)) and not any(row.item_code for row in rows)
		}
		plain = {key: rows for key, rows in self.groups.items() if key not in splits}
		moves = {key: self.differences(key, posted) for key, posted in splits.items()}
		if self.kept and not self.check_room():
			return
		self.trial(plain, moves)
		for key, rows in plain.items():
			self.divide_source(key, rows)
		for key in self.kept.keys() - plain.keys():
			if pool := self.pools.get(key):
				self.add_check(key, pool, 0, "Analytical Only")
		for key, found in moves.items():
			self.move_differences(key, splits[key], found)

	def split_in_ledger(self, account, main):
		"""{center: units} a Cost Center Allocation of the main center gave each, when nothing is left on it."""
		posted = defaultdict(int)
		for line in self.lines:
			if line.account != account:
				continue
			if line.cost_center == main:
				return None
			if line.proof == coverage.SPLIT and line.allocated_from == main:
				posted[line.cost_center] += self.units(line.amount)
		return dict(posted)

	def differences(self, key, posted):
		"""[(from, to, units)] between what the ledger gave each center and what the file proves."""
		rows, total = self.groups[key], sum(posted.values())
		proven = self.shares_of(key, rows, total)
		if proven is None:
			return []
		for row in rows:
			row.amount = self.money(proven[row.idx])
		by_center = defaultdict(int, {center: -units for center, units in posted.items()})
		for row in rows:
			by_center[row.cost_center] += proven[row.idx]
		sign = 1 if total >= 0 else -1
		over = [[c, -u * sign] for c, u in sorted(by_center.items()) if u * sign < 0]
		under = [[c, u * sign] for c, u in sorted(by_center.items()) if u * sign > 0]
		moves = []
		while over and under:
			units = min(over[0][1], under[0][1])
			moves.append((over[0][0], under[0][0], units * sign))
			for side in (over, under):
				side[0][1] -= units
				if not side[0][1]:
					side.pop(0)
		return moves

	def shares_of(self, key, rows, eligible):
		"""{row number: units} of the source, or None with a problem."""
		values = {row.idx: Fraction(str(flt(row.value))) for row in rows}
		total, name = sum(values.values()), ", ".join(key)
		if not total:
			return self.problems.append(_("{0}: the file gives nothing to anyone").format(name))
		if rows[0].basis == AMOUNT:
			sign = -1 if eligible < 0 else 1
			given = {idx: sign * self.units(value) for idx, value in values.items()}
			if sum(given.values()) * sign > eligible * sign:
				return self.problems.append(
					_("{0}: the file gives {1}, more than the {2} that may be shared").format(
						name, self.money(abs(sum(given.values()))), self.money(abs(eligible))
					)
				)
			return given
		if rows[0].basis == PERCENT:
			if total > 100:
				return self.problems.append(
					_("{0}: the percentages total {1}, more than 100").format(name, float(total))
				)
			eligible = round(eligible * total / 100)
		return apportion(eligible, values)

	def check_room(self):
		"""Whether the cost to be retained is free: not on goods, not waiting for evidence, not given to anyone. It is asked
		as a step to items would find it, whoever gets the rest, for only that step looks at what goods carry."""
		keys = [(*key, True, cint(self.doc.include_ledger_allocated)) for key in sorted(self.kept)]
		others = retained.in_force(
			self.doc.company, self.doc.from_date, self.doc.to_date, self.lock, leave_out=self.doc.name
		)
		before = len(self.problems)
		for key, pool in zip(keys, self.compute(keys, others).segments, strict=True):
			asked = self.units(self.kept[key[:2]].amount)
			if asked > abs(pool.pool_units):
				self.problems.append(
					_("{0}: {1} is to be retained and only {2} of it is free").format(
						", ".join(key[:2]), self.money(asked), self.money(abs(pool.pool_units))
					)
					+ (
						" " + _("({0} on goods, {1} held until it is proven)").format(pool.loaded, pool.held)
						if pool.loaded or pool.held
						else ""
					)
					+ self.where(key)
				)
		return len(self.problems) == before

	def where(self, key):
		"""What a settlement holds of a source, and which, for whoever is told that it is not free."""
		held = [
			line
			for line in self.lines
			if line.settlement and (line.account, line.cost_center) == tuple(key[:2])
		]
		if not held:
			return ""
		return " " + _("({0} settled by {1})").format(
			self.money(sum(self.units(line.settled) for line in held)),
			", ".join(sorted({line.settlement for line in held})),
		)

	def compute(self, keys, decisions):
		"""The run's own figures of these sources: [(account, center, to items, with what the ledger divided)]."""
		cycle = frappe.get_doc(
			doctype=CYCLE,
			company=self.doc.company,
			valid_from=self.doc.from_date,
			segments=[
				self.segment(
					number,
					account,
					center,
					"Item" if items else COST_CENTER,
					included,
					method=EQUAL,
					title=center,
				)
				for number, (account, center, items, included) in enumerate(keys, 1)
			],
		)
		return allocation.compute(
			cycle, self.doc.from_date, self.doc.to_date, lock=self.lock, decisions=decisions
		)

	def trial(self, plain, moves):
		"""{(account, center): the run's own figures of the source}, from a cycle that is never saved."""
		self.pools = {}
		keys = [
			(
				account,
				center,
				bool(any(row.item_code for row in rows)),
				cint(self.doc.include_ledger_allocated),
			)
			for (account, center), rows in plain.items()
		]
		keys += [
			(*key, True, cint(self.doc.include_ledger_allocated))
			for key in sorted(self.kept.keys() - plain.keys())
		]
		keys += [
			(account, center, False, 1)
			for (account, _main), found in moves.items()
			for center in sorted({move[0] for move in found})
		]
		twice = {key[:2] for key in keys if sum(key[:2] == other[:2] for other in keys) > 1}
		for account, center in sorted(twice):
			self.problems.append(
				_("{0}, {1} is a source of the file and also receives a part of another one").format(
					account, center
				)
			)
		if twice or not keys:
			return
		others = retained.in_force(
			self.doc.company, self.doc.from_date, self.doc.to_date, self.lock, leave_out=self.doc.name
		)
		result = self.compute(keys, others + retained.of_sheet(self.doc))
		for key, row in zip(keys, result.segments, strict=True):
			self.pools[key[:2]] = row
		self.notes += [note for note in result.review if note not in self.notes]
		if not result.nothing_to_allocate:  # which this trial always is, unless something is wrong
			self.problems += result.problems

	def segment(self, number, account, center, kind, included, **values):
		return {
			"sequence": number,
			"take_from": LEDGER,
			"source_type": COST_CENTER,
			"source": center,
			"account": account,
			"source_percent": 100,
			"target_type": kind,
			"missing_reading": "Stop the Segment",
			"include_ledger_allocated": cint(included),
			"leave_out_projects": cint(self.doc.leave_out_projects),
			**values,
		}

	def divide_source(self, key, rows):
		pool = self.pools.get(key)
		if pool is None:
			return
		eligible = pool.pool_units
		given = self.shares_of(key, rows, eligible) if eligible else None
		if not eligible:
			self.problems.append(
				_("{0}: nothing in the period is open to share").format(", ".join(key)) + self.where(key)
				if pool.ledger
				else _("{0}: the ledger has no such cost in the period").format(", ".join(key))
			)
		total = sum(given.values()) if given else 0
		self.add_check(key, pool, total, "Analytical Only")
		if not total:
			return
		# one step for each kind of beneficiary and channel: the weights of one never touch another's. Then the
		# beneficiaries of the step, then the customers of each item: the order in which the run divides, so both
		# round alike.
		parts = defaultdict(lambda: defaultdict(list))
		for row in rows:
			parts[bool(row.item_code), row.sales_channel or ""][row.item_code or row.cost_center].append(row)
		weight = {row.idx: Fraction(str(flt(row.value))) for row in rows}
		by_idx = {row.idx: row for row in rows}

		def weigh(members):
			return sum(weight[row.idx] for row in members)

		sizes = apportion(total, {part: weigh(chain(*found.values())) for part, found in parts.items()})
		left = eligible
		for part, units in sorted(sizes.items()):
			if not units:
				continue
			for target, share in apportion(units, {t: weigh(m) for t, m in parts[part].items()}).items():
				members = parts[part][target]
				if weigh(members):
					for row, own in self.by_customer(share, members, weight).items():
						by_idx[row].amount = self.money(own)
			members = list(chain(*parts[part].values()))
			self.add_part(key, members, units, left, *part, self.doc.include_ledger_allocated)
			left -= units

	def by_customer(self, units, rows, weight):
		"""{row number: units}, by the customer's name as the run does."""
		names = {row.customer or "": row.idx for row in rows}
		return {
			names[name]: part
			for name, part in apportion(units, {name: weight[idx] for name, idx in names.items()}).items()
		}

	def move_differences(self, key, posted, moves):
		account, main = key
		for center, units in sorted(posted.items()):
			out = sum(u for source, _to, u in moves if source == center)
			into = sum(u for _source, to, u in moves if to == center)
			self.checks.append(
				{
					"account": account,
					"cost_center": center,
					"treatment": "Divided in the Ledger",
					"ledger": self.money(units),
					"eligible": self.money(units),
					"given": self.money(out),
					"remaining": self.money(units - out),
					"note": _("{0} is the share the file proves; the ledger of {1} gave {2}").format(
						self.money(units - out + into), main, self.money(units)
					),
				}
			)
		left = {}
		for source, target, units in moves:
			pool = self.pools.get((account, source))
			if pool is None:
				return
			room = left.setdefault(source, pool.pool_units)
			if abs(units) > abs(room):
				self.problems.append(
					_("{0}, {1}: only {2} is still open of the {3} to move to {4}").format(
						account, source, self.money(room), self.money(units), target
					)
				)
				return
			row = frappe._dict(cost_center=target, value=self.money(abs(units)), amount=self.money(units))
			self.add_part((account, source), [row], units, room, False, "", 1)
			left[source] = room - units

	def add_part(self, key, rows, units, room, items, channel, included):
		percent = 100 if units == room else float(round(Fraction(units * 100, room), 9))
		if round(Fraction(room) * Fraction(str(percent)) / 100) != units:
			self.problems.append(
				_("{0}: this share of the source is too fine to be exact").format(", ".join(key))
			)
		named = any(row.customer for row in rows)
		self.parts.append(
			frappe._dict(
				account=key[0],
				center=key[1],
				kind="Item" if items else COST_CENTER,
				channel=channel or None,
				percent=percent,
				units=units,
				included=cint(included),
				customer_basis=(DRIVER if named else self.doc.customer_basis or None) if items else None,
				uom=rows[0].get("uom") or None,
				rows=[
					(row.item_code or row.cost_center, row.customer or None, flt(row.value)) for row in rows
				],
				amounts=[(row.item_code or row.cost_center, self.units(row.amount)) for row in rows],
			)
		)

	def add_check(self, key, pool, given, treatment):
		ledger, moved, eligible = pool.ledger, pool.consumed, self.money(pool.pool_units)
		linked, loaded, held = pool.direct, pool.loaded, pool.held
		kept, settled = flt(pool.kept_on_purpose), flt(pool.settled)
		self.checks.append(
			{
				"account": key[0],
				"cost_center": key[1],
				"treatment": treatment,
				"ledger": ledger,
				"moved": moved,
				"linked": linked,
				"loaded": loaded,
				"held": held,
				"settled": settled,
				"retained": kept,
				"other": flt(
					ledger - moved - linked - settled - loaded - held - kept - eligible, self.digits
				),
				"eligible": eligible,
				"given": self.money(given),
				"remaining": self.money(pool.pool_units - given),
			}
		)

	def prove_sales(self):
		"""Say which items and customers of the file no sale of the period supports. A note, not a refusal: a cost
		may be paid for goods sold earlier."""
		rows = [row for row in self.doc.details if row.item_code]
		if not rows:
			return
		sold = profitability.sales_rows(
			profitability.INVOICE,
			"p.name",
			frappe.get_all(
				profitability.INVOICE,
				{
					"company": self.doc.company,
					"docstatus": 1,
					"posting_date": ("between", [self.doc.from_date, self.doc.to_date]),
				},
				pluck="name",
				limit=0,
			),
		)
		found = [
			(r.item_code, r.customer, r.sales_channel, r.original_cost_center or r.sales_cost_center)
			for r in sold
		]
		missing = []
		for row in rows:
			wanted = (row.item_code, row.customer, row.sales_channel, row.cost_center)
			if not any(all(not w or w == h for w, h in zip(wanted, have, strict=True)) for have in found):
				missing.append(f"{row.row_id} ({', '.join(filter(None, wanted))})")
		if missing:
			self.notes.append(
				_(
					"No sale of the period has the item, customer, channel and cost center of these rows: {0}"
				).format(", ".join(missing[:20]) + (" …" if len(missing) > 20 else ""))
			)

	def classified(self):
		"""What the rules in force say of the sources, in a company that has them."""
		policy = classification.Policy(self.doc.company)
		if not policy.active:
			return []
		sources = {(part.account, part.center) for part in self.parts} | self.kept.keys()
		return [classification.cells(policy, sources, self.doc.from_date, self.doc.to_date)]

	def fingerprint(self):
		sources = {(part.account, part.center) for part in self.parts} | self.kept.keys()
		return digest(
			[
				self.doc.company,
				cstr(getdate(self.doc.from_date)),
				cstr(getdate(self.doc.to_date)),
				cint(self.doc.leave_out_projects),
				cint(self.doc.include_ledger_allocated),
				self.doc.customer_basis or "",
				sorted(
					[part.account, part.center, part.kind, part.channel or "", part.percent, part.rows]
					for part in self.parts
				),
				sorted(
					[line.name, self.units(line.amount), self.units(line.open)]
					for line in self.lines
					if (line.account, line.cost_center) in sources
				),
				*(
					[sorted([*key, self.units(row.amount), row.reason] for key, row in self.kept.items())]
					if self.kept
					else []
				),
				*self.classified(),
			]
		)


def digest(value):
	return hashlib.sha256(frappe.as_json(value, indent=None).encode()).hexdigest()[:32]


# the documents


def prepare(doc, sheet):
	"""Drafts of the readings and the cycle, or the ones that already say the same. Doing it again changes nothing."""
	segments = []
	for number, part in enumerate(sheet.parts, 1):
		figure = figure_of(doc, part)
		reading_of(doc, part, figure)
		segments.append(
			sheet.segment(
				number,
				part.account,
				part.center,
				part.kind,
				part.included,
				title=" · ".join(filter(None, (part.account, part.center, part.channel)))[:140],
				method=DRIVER,
				key_figure=figure,
				source_percent=part.percent,
				sales_channel=part.channel,
				customer_basis=part.customer_basis,
				customer_allocation_scope=allocation.CHANNEL_SALES
				if part.channel and part.customer_basis and part.customer_basis != DRIVER
				else None,
			)
		)
	cycle_of(doc, segments)


def record(doc, role, doctype, name, state):
	for row in doc.documents:
		if (row.document_type, row.document) == (doctype, name):
			break
	else:
		row = doc.append(
			"documents",
			{
				"role": role,
				"document_type": doctype,
				"document": name,
				"state": state,
				"recorded_on": now_datetime(),
			},
		)
	row.status = state_of(doctype, name)


def state_of(doctype, name):
	docstatus = frappe.db.get_value(doctype, name, "docstatus")
	if doctype == FIGURE:
		return "Active"
	return next((state for state, number in STATES.items() if number == docstatus), None)


def figure_of(doc, part):
	"""The key figure of this source, kind of beneficiary, channel and unit. The next months use the same."""
	unit = part.uom or frappe.db.get_single_value("Stock Settings", "stock_uom") or "Nos"
	abbr = frappe.get_cached_value("Company", doc.company, "abbr")
	name = " · ".join(
		filter(
			None,
			(
				part.account.removesuffix(f" - {abbr}"),
				part.center.removesuffix(f" - {abbr}"),
				part.channel,
				part.kind,
				unit,
				abbr,
			),
		)
	)[:140]
	wanted = {
		"unit": unit,
		"target_type": part.kind,
		"source": "Approved Readings",
		"aggregation": "Total of the Period",
		"sales_channel": part.channel,
	}
	found = frappe.db.get_value(FIGURE, name, list(wanted), as_dict=True)
	if found and any((found[f] or None) != v for f, v in wanted.items()):
		frappe.throw(_("The key figure {0} exists with other settings").format(name))
	if not found:
		frappe.get_doc(doctype=FIGURE, figure_name=name, **wanted).insert()
	record(doc, "Key Figure", FIGURE, name, REUSED if found else NEW)
	return name


def values_of(rows):
	return sorted((r[0], r[1] or "", flt(r[2], 9)) for r in rows)


def reading_of(doc, part, figure):
	values = [
		{"target_type": part.kind, "target": target, "customer": customer, "quantity": value}
		for target, customer, value in part.rows
	]
	ours = {row.document for row in doc.documents if row.document_type == READING and row.state == NEW}
	same = {"company": doc.company, "key_figure": figure, "from_date": doc.from_date, "to_date": doc.to_date}
	for name, docstatus in frappe.get_all(
		READING, {**same, "docstatus": ("<", 2)}, ["name", "docstatus"], as_list=True
	):
		found = frappe.get_doc(READING, name)
		equal = values_of((r.target, r.customer, r.quantity) for r in found.readings) == values_of(part.rows)
		if equal and (docstatus == 1 or name in ours):
			return record(doc, "Reading", READING, name, NEW if name in ours else REUSED)
		if name in ours and docstatus == 0:  # the file changed since: our own draft follows it
			found.set("readings", values)
			found.save()
			return record(doc, "Reading", READING, name, NEW)
	reading = frappe.get_doc(
		doctype=READING, **same, reference=f"{doc.name} · {doc.reference}"[:140], readings=values
	).insert()
	record(doc, "Reading", READING, reading.name, NEW)


SIGNATURE = (
	"take_from",
	"source_type",
	"source",
	"account",
	"source_percent",
	"method",
	"key_figure",
	"target_type",
	"customer_basis",
	"customer_allocation_scope",
	"sales_channel",
	"missing_reading",
	"include_ledger_allocated",
	"leave_out_projects",
)


def signature(segments):
	return [
		[cstr(s.get(f) or "") if f != "source_percent" else flt(s.get(f), 9) for f in SIGNATURE]
		for s in segments
	]


def cycle_of(doc, segments):
	"""An approved cycle that says exactly this and holds for the dates, our own draft, or a new one."""
	wanted = signature(segments)
	ours = {row.document for row in doc.documents if row.document_type == CYCLE and row.state == NEW}
	start, end = getdate(doc.from_date), getdate(doc.to_date)
	for name in frappe.get_all(
		CYCLE,
		{
			"company": doc.company,
			"docstatus": ("<", 2),
			"title": ("like", f"{TITLE}%"),
			"valid_from": ("<=", start),
		},
		pluck="name",
		order_by="creation desc",
		limit=100,
	):
		found = frappe.get_doc(CYCLE, name)
		mine = name in ours
		if found.docstatus == 0 and not mine:
			continue  # somebody else's draft
		if found.valid_to and getdate(found.valid_to) < end:
			continue
		same = not found.targets and signature(sorted(found.segments, key=lambda s: s.sequence)) == wanted
		if same:
			return record(doc, "Cycle", CYCLE, name, NEW if mine else REUSED)
		if mine and found.docstatus == 0:
			found.set("segments", segments)
			found.valid_to = valid_to(segments, end)
			found.save()
			return record(doc, "Cycle", CYCLE, name, NEW)
	cycle = frappe.get_doc(
		doctype=CYCLE,
		title=f"{TITLE} {doc.name}",
		company=doc.company,
		valid_from=start,
		valid_to=valid_to(segments, end),
		description=doc.reference,
		segments=segments,
	).insert()
	record(doc, "Cycle", CYCLE, cycle.name, NEW)


def valid_to(segments, end):
	"""A part of a source that came from this month's amounts holds for this month only."""
	return None if all(flt(s["source_percent"]) == 100 for s in segments) else end


def document(doc, doctype):
	return next((row.document for row in doc.documents if row.document_type == doctype), None)


def compare(sheet, run):
	"""What the run gives beside what the sheet promised, for each step and beneficiary."""
	got = defaultdict(int)
	for row in run.shares:
		got[row.sequence, row.target] += sheet.units(row.amount)
	out = []
	for number, part in enumerate(sheet.parts, 1):
		promised = defaultdict(int)
		for target, units in part.amounts:
			promised[target] += units
		for target, units in sorted(promised.items()):
			if got[number, target] != units:
				out.append(
					_("{0}, {1}: {2} takes {3} in the run and {4} in the sheet").format(
						part.account,
						part.center,
						target,
						sheet.money(got[number, target]),
						sheet.money(units),
					)
				)
	return out


def follow(run):
	"""Called by a run that was applied or reversed: its sheet says so."""
	for name in frappe.get_all(
		"Monthly Allocation Document",
		{"document_type": RUN, "document": run.name, "parenttype": SHEET, "docstatus": 1},
		pluck="parent",
	):
		status = "Applied" if run.docstatus == 1 else "Reversed"
		frappe.db.set_value(SHEET, name, "status", status)
		frappe.db.set_value(
			"Monthly Allocation Document",
			{"parent": name, "document": run.name},
			"status",
			state_of(RUN, run.name) if run.docstatus == 1 else "Cancelled",
		)


# a division in the ledger itself, before anything is posted


def center_split(doc, center, valid_from, every_cost=False, submit=False, preview=False):
	"""{treatment, document, message}: ERPNext's own Cost Center Allocation for a center of the file.

	It divides every cost of the center from its date on, whatever the account, so it is made only when nothing is
	posted there yet, all rows of the center agree and somebody says that they hold for the accounts the file does not
	name. A rule that already says the same is used again."""
	rows = [row for row in doc.details if row.source_cost_center == center]
	if not rows or any(row.item_code for row in rows):
		frappe.throw(_("The file must divide {0} between cost centers only").format(center))
	policies = {}
	for row in rows:
		policies.setdefault(row.expense_account, []).append(row)
	percents = {}
	for account, members in policies.items():
		if any(row.basis == AMOUNT for row in members):
			frappe.throw(_("{0}: an amount is not a policy; give a weight or a percentage").format(account))
		total = sum(Fraction(str(flt(row.value))) for row in members)
		if not total or (members[0].basis == PERCENT and total != 100):
			frappe.throw(_("{0}: the percentages must total 100").format(account))
		units = apportion(
			100 * 10**3, {row.cost_center: Fraction(str(flt(row.value))) for row in members if flt(row.value)}
		)
		percents[account] = {name: part / 10**3 for name, part in units.items()}
	if len({tuple(sorted(p.items())) for p in percents.values()}) > 1:
		frappe.throw(
			_(
				"The accounts of {0} are divided in different ways: {1}. A Cost Center Allocation divides them all alike, so this can only be allocated after posting."
			).format(center, ", ".join(sorted(percents))),
			title=_("Different policies"),
		)
	wanted = next(iter(percents.values()))
	valid_from = getdate(valid_from)
	if not preview:
		one_rule_at_a_time(center)
	current = frappe.get_all(
		SPLIT_RULE,
		{
			"company": doc.company,
			"main_cost_center": center,
			"docstatus": 1,
			"valid_from": ("<=", valid_from),
		},
		pluck="name",
		order_by="valid_from desc, creation desc",
		limit=1,
	)
	if current:
		rule = frappe.get_doc(SPLIT_RULE, current[0])
		if {r.cost_center: flt(r.percentage, 3) for r in rule.allocation_percentages} == wanted:
			return frappe._dict(treatment="Reused", document=rule.name, state=REUSED)
	posted = frappe.db.count(
		"GL Entry",
		{
			"company": doc.company,
			"cost_center": center,
			"is_cancelled": 0,
			"posting_date": (">=", valid_from),
		},
	)
	if posted:
		return frappe._dict(
			treatment="Analytical Only",
			message=_(
				"{0} already has {1} entries on or after {2}. The ledger stays as it is; allocate the difference with this sheet."
			).format(center, posted, frappe.format(valid_from, "Date")),
		)
	if preview:
		return frappe._dict(treatment="Before posting only", percentages=wanted)
	draft = frappe.db.get_value(
		SPLIT_RULE,
		{"company": doc.company, "main_cost_center": center, "docstatus": 0},
		["name", "owner"],
		as_dict=True,
	)
	if draft:
		frappe.throw(
			_("{0} by {1} is an open draft for this center. Approve or delete it first.").format(
				draft.name, frappe.utils.get_fullname(draft.owner)
			)
		)
	if not cint(every_cost):
		others = frappe.get_all(
			"GL Entry",
			{
				"company": doc.company,
				"cost_center": center,
				"is_cancelled": 0,
				"account": ("not in", list(policies)),
			},
			pluck="account",
			distinct=True,
			limit=10,
		)
		frappe.throw(
			_(
				"The rule would divide every cost of {0}. Confirm that these percentages hold for all of them."
			).format(center)
			+ (
				"<br>"
				+ _("Accounts used there before that the file does not name: {0}").format(", ".join(others))
				if others
				else ""
			)
		)
	rule = frappe.get_doc(
		doctype=SPLIT_RULE,
		company=doc.company,
		main_cost_center=center,
		valid_from=valid_from,
		allocation_percentages=[
			{"cost_center": name, "percentage": percent}
			for name, percent in sorted(wanted.items())
			if percent
		],
	).insert()
	if cint(submit):
		rule.submit()
	return frappe._dict(treatment="Created", document=rule.name, state=NEW)


def one_rule_at_a_time(center):
	"""Whoever approves a division of this center, here or on ERPNext's own form, waits for the other. A rule made while
	this request waited is not in what it sees, so it stops. A draft locked by somebody else is being approved now and
	waits for this one: it is left out instead of waited for, and that is a change too."""
	frappe.db.get_value(COST_CENTER, center, "name", for_update=True)
	rules_now = {"main_cost_center": center, "docstatus": ("<", 2)}
	seen, now = (
		set(frappe.db.get_values(SPLIT_RULE, rules_now, ["name", "docstatus"], **latest))
		for latest in ({}, {"for_update": True, "skip_locked": True})
	)
	if seen != now:
		frappe.throw(
			_("The division of {0} changed while this was waiting. Reload and try again.").format(center),
			frappe.TimestampMismatchError,
		)


def before_split_rule(doc, method=None):
	"""Cost Center Allocation, when it is approved, on its own form too."""
	one_rule_at_a_time(doc.main_cost_center)


# the file


NEEDED = ("expense_account", "source_cost_center", "value")


def read_cells(name, content):
	"""Every line of a CSV or Excel file as its cells, the empty ones included."""
	if name.lower().endswith((".xlsx", ".xlsm")):
		from frappe.utils.xlsxutils import read_xlsx_file_from_attached_file

		return read_xlsx_file_from_attached_file(fcontent=content)
	if isinstance(content, bytes):
		try:
			content = content.decode("utf-8-sig")
		except UnicodeDecodeError:
			frappe.throw(_("Save the file as Excel or as CSV UTF-8"))
	text = content.lstrip("\ufeff")
	first = text.split("\n", 1)[0]
	return list(csv.reader(io.StringIO(text), delimiter=max(",;\t", key=first.count)))


def is_filled(cells):
	return any(cstr(value).strip() for value in cells)


def read_heads(cells, doctype, columns, needed):
	"""The field each cell of the first line names, in English or in the user's language, or None."""
	fields = {df.fieldname: df for df in frappe.get_meta(doctype).fields}
	known = {}
	for field in columns:
		for text in (field, fields[field].label, _(fields[field].label)):
			known[cstr(text).strip().lower()] = field
	heads = [known.get(cstr(value).strip().lower()) for value in cells]
	missing = [f for f in needed if f not in heads]
	if "value" in missing and "quantity" in heads and "tariff" in heads:
		missing.remove("value")
	if missing:
		frappe.throw(_("The file has no column {0}").format(", ".join(_(fields[f].label) for f in missing)))
	twice = {h for h in heads if h and heads.count(h) > 1}
	if twice:
		frappe.throw(_("The file has the column {0} twice").format(", ".join(sorted(twice))))
	return heads


def as_text(value):
	"""A code that Excel took for a number has no decimals."""
	text = cstr(value).strip()
	return text.removesuffix(".0") if isinstance(value, float) else text


def read_file(name, content, doctype="Monthly Allocation Detail", columns=None, needed=NEEDED, numbers=None):
	"""Rows of a CSV or Excel file whose first row names the columns, in English or in the user's language."""
	columns, numbers = columns or COLUMNS, numbers or NUMBERS
	table = [cells for cells in read_cells(name, content) if is_filled(cells)]
	if len(table) < 2:
		frappe.throw(_("The file has no rows"))
	heads = read_heads(table[0], doctype, columns, needed)
	out = []
	for number, values in enumerate(table[1:], 2):
		row = {}
		for field, value in zip(heads, values, strict=False):
			text = cstr(value).strip()
			if not field or not text:
				continue
			if field in numbers:
				try:
					row[field] = float(value if isinstance(value, int | float) else text.replace(",", ""))
				except ValueError:
					frappe.throw(_("Line {0}: {1} is not a number").format(number, text))
			else:
				row[field] = as_text(value)
		out.append(row)
	return out


def read_whole_file(name, content, doctype, columns, needed, numbers):
	"""[(line in the file, row)] where nothing is guessed, for what ends in the ledger: a number that may be read in two ways,
	or that is not there, refuses the file, and so does a line that has more or fewer cells than the first one."""
	lines = [(line, cells) for line, cells in enumerate(read_cells(name, content), 1) if is_filled(cells)]
	if len(lines) < 2:
		frappe.throw(_("The file has no rows"))
	first = lines[0][1]
	heads = read_heads(first, doctype, columns, needed)
	labels = {df.fieldname: df.label for df in frappe.get_meta(doctype).fields}
	# what stands under a heading nobody knows would be left out, and the rest of its line taken for the whole of it
	unknown = [
		cstr(title).strip()
		for place, title in enumerate(first)
		if cstr(title).strip()
		and not heads[place]
		and any(cstr(cells[place]).strip() for _line, cells in lines[1:] if place < len(cells))
	]
	if unknown:
		frappe.throw(
			_(
				"The file has values under {0}, which is no column of this table. Correct the heading, or take the column out. The columns are: {1}."
			).format(
				", ".join(escape_html(title[:SHOWN_OF_TEXT]) for title in unknown),
				", ".join(_(labels[field]) for field in columns),
			)
		)
	out, written = [], defaultdict(list)
	for line, cells in lines[1:]:
		if len(cells) != len(first) or any(
			cstr(cell).strip() for head, cell in zip(first, cells, strict=True) if not cstr(head).strip()
		):
			frappe.throw(
				_(
					"Line {0}: its cells do not fit the columns of the first line. A comma in a number parts it in two: write 0.5, not 0,5."
				).format(line)
			)
		row = {}
		for field, value in zip(heads, cells, strict=True):
			if field in numbers:
				where = _("Line {0}").format(line)
				written[field].append((where, as_written(value, where)))
			elif field and (text := as_text(value)):
				row[field] = text
			elif field in needed:
				frappe.throw(_("Line {0}: {1} is missing").format(line, _(labels[field])))
		out.append((line, row))
	for field, found in written.items():
		for (_line, row), number in zip(out, as_kept(found), strict=True):
			row[field] = number
	return out


PLAIN_NUMBER = re.compile(r"[0-9]+(\.[0-9]+)?")
DECIMALS, TOO_LARGE = 9, 10**12  # what a Float field keeps in the database
SHOWN_OF_TEXT = 60
SHOWN_LOST = 10


def plain_numbers(found):
	"""The numbers of [(where, value)], for a table or a file: each as it was written, or none of them."""
	return as_kept([(where, as_written(value, where)) for where, value in found])


def as_written(value, where):
	"""The number that was written, zero included, when there is only one way to read it. Frappe leaves commas out of a text
	and takes for zero what is no number: here either would change what goods cost, and the total would still be right."""
	text = cstr(value).strip()
	if not text:
		frappe.throw(_("{0}: there is no value. Write 0 for a receipt that takes nothing.").format(where))
	number = None
	if isinstance(value, float):
		if math.isfinite(value) and value >= 0:
			number = Decimal(repr(value))
			if number != Decimal(repr(round(value, DECIMALS))):
				# a sum in a sheet may end in ...0004, behind the fifteen digits that Excel itself shows
				number = Decimal(f"{value:.15g}")
	elif PLAIN_NUMBER.fullmatch(text):
		number = Decimal(text)
	if number is None:
		frappe.throw(
			_(
				"{0}: {1} is no number that can be read in only one way. Write it as 1234.5, with a point before the decimals and nothing between the thousands, and not less than 0."
			).format(where, escape_html(text[:SHOWN_OF_TEXT]))
		)
	if number >= TOO_LARGE:
		frappe.throw(_("{0}: {1} is too large to be kept").format(where, escape_html(text[:SHOWN_OF_TEXT])))
	return number


def as_kept(written):
	"""The numbers of [(where, Decimal)] as the database keeps them. Where that is another number the proportion between the
	values would change without a word: all of them are named, with whole numbers in the same proportion."""
	kept = [round(float(number), DECIMALS) for _where, number in written]
	lost = [
		(where, number)
		for (where, number), now in zip(written, kept, strict=True)
		if number != Decimal(repr(now))
	]
	if not lost:
		return kept
	times = 10 ** max(-number.normalize().as_tuple().exponent for _where, number in lost)
	fits = max(number for _where, number in written) * times < TOO_LARGE
	shown = [
		f"{where}: {as_text_of(number)}" + (f" → {as_text_of(number * times)}" if fits else "")
		for where, number in lost[:SHOWN_LOST]
	]
	if len(lost) > SHOWN_LOST:
		shown.append(_("{0} more").format(len(lost) - SHOWN_LOST))
	advice = (
		_(
			"Weights count only beside each other: multiply every weight of the same cost by {0}, as shown here. An amount has the decimals of the currency."
		).format(f"{times:,}")
		if fits
		else _(
			"Weights count only beside each other: write whole numbers in the same proportion for the same cost. An amount has the decimals of the currency."
		)
	)
	frappe.throw(
		"<br>".join(
			[
				_("A value is kept with {0} decimals, and these would become others:").format(DECIMALS),
				*shown,
				advice,
			]
		)
	)


def as_text_of(number):
	"""All its digits, not 1.4E-9."""
	return f"{number.normalize():f}"


def template(sources):
	"""A CSV with the columns, and a line to fill for each source of the period."""
	return write_rows(
		COLUMNS,
		[
			{
				"row_id": f"R{number:03}",
				"expense_account": account,
				"source_cost_center": center,
				"basis": WEIGHT,
			}
			for number, (account, center) in enumerate(sources, 1)
		],
	)


def write_rows(columns, rows):
	text = io.StringIO()
	writer = csv.DictWriter(text, columns, restval="")
	writer.writeheader()
	writer.writerows(rows)
	return "\ufeff" + text.getvalue()
