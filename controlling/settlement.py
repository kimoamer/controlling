"""What a Production Cost Settlement reads and works out: the cost of a month that belongs to goods, what stock entries
put on them already, and where the difference of every receipt went with the goods. It reads only.

The books are read by the keys of their entries, never by a total: the entries of the ledger, the rows of cost on the
manufacture entries with their approved Loading Evidence, the finished rows, and the stock ledger of every item made.
The arithmetic is in variance.py and has no database.

What it finds against a settlement is of two kinds. `problems`: the figures cannot be relied on, so there is nothing to
approve. `closed`: the figures stand, and posting them is not allowed or not possible now."""

import hashlib
import json
from collections import defaultdict
from fractions import Fraction

import frappe
from frappe import _
from frappe.utils import add_days, cint, cstr, flt, get_datetime, getdate, now_datetime

from controlling import (
	allocation,
	capabilities,
	classification,
	coverage,
	drivers,
	loading,
	permissions,
	production,
	profitability,
	retained,
	variance,
)

SETTLEMENT, POLICY = "Production Cost Settlement", "Production Settlement Policy"
CLAIM, DOCUMENT, LINE = (
	"Production Settlement Claim",
	"Production Settlement Document",
	"Production Settlement Line",
)
RECONCILIATION, JOURNAL = "Stock Reconciliation", "Journal Entry"
QUANTITY, WEIGHT, AMOUNT, KEY_FIGURE = (
	"Produced Quantity",
	"Weight of Each Receipt",
	"Amount of Each Receipt",
	"Key Figure",
)
OWN_VALUES = (WEIGHT, AMOUNT)  # a value for each receipt, entered or imported
PLAIN, POOLED = "No Batches", "Batches of One Value"
SOURCE, BALANCE = "Source", "Balance"  # what a claim holds
EXPENSE, LOADING, MOVEMENT, SALE, STOCK = "Expense", "Loading", "Movement", "Sale", "Stock"  # kinds of line
STOCK_STEP, SOLD_STEP = "Stock", "Sold"
ROWS = 100  # ERPNext puts a reconciliation of more rows in its queue: up to these it is posted while we wait
SHOWN = 10  # names in one message
VERSION = 1

WHY = {
	variance.SHORT: lambda: _("more left the warehouse than it held"),
	variance.NO_WAY: lambda: _("goods that carry a difference were used up, scrapped, counted or issued"),
	variance.NO_SALE: lambda: _("goods came back without a link to a sale of this month"),
	variance.TOO_MANY: lambda: _("more came back than that sale took"),
	variance.NO_SENDER: lambda: _("goods arrived that never left"),
}


def exact(value):
	return Fraction(str(flt(value, 9)))


def names(found):
	found = sorted({cstr(name) for name in found if name})
	more = [_("{0} more").format(len(found) - SHOWN)] if len(found) > SHOWN else []
	return ", ".join([*found[:SHOWN], *more])


def policy_of(company, day):
	"""The approved policy of the company for a month that begins on the day."""
	return frappe.db.get_value(
		POLICY,
		{"company": company, "docstatus": 1, "valid_from": ("<=", day)},
		"name",
		order_by="valid_from desc, creation desc",
	)


def compute(doc, lock=False):
	return Settlement(doc, lock).run()


class Settlement:
	"""The figures of one month of one company. Amounts are whole units of the currency's smallest coin."""

	def __init__(self, doc, lock=False):
		"""lock: the figures are about to be posted, so the stock ledger they rest on may not move meanwhile."""
		self.doc, self.lock, self.company = doc, lock, doc.company
		self.from_date, self.to_date = getdate(doc.from_date), getdate(doc.to_date)
		self.closing = get_datetime(doc.closing_on)
		self.currency = frappe.get_cached_value("Company", self.company, "default_currency")
		self.digits = coverage.currency_precision(self.currency)
		self.found, self.shut, self.notes = [], [], []
		# what is wrong with the values that were entered or imported: rows that fit nowhere, and costs they cannot divide
		self.wrong_rows, self.wrong_shares = [], []
		self.sources, self.receipts, self.balances, self.sales, self.steps = {}, {}, [], [], []
		self.entries, self.costs, self.movements, self.documents = [], [], [], []
		self.route, self.items, self.ledger, self.again = None, [], [], False
		self.left, self.held = (
			{},
			{},
		)  # {place: {source: units}} of the closing stock, {place: (quantity, value)}

	# figures and findings

	def units(self, amount):
		return round(flt(amount, self.digits) * 10**self.digits)

	def money(self, units):
		return flt(float(units) / 10**self.digits, self.digits)

	def fine(self, units):
		"""A part of a coin, as the stock ledger's own decimals show it."""
		return flt(float(units) / 10**self.digits, 9)

	def problem(self, code, text):
		self.found.append((code, text))

	def cannot_divide(self, source, code, text):
		"""The basis does not divide the cost. Where it was entered or imported, it is the table that is wrong."""
		self.problem(code, text)
		if source.basis in OWN_VALUES:
			self.wrong_shares.append(text)

	def close(self, code, text):
		self.shut.append((code, text))

	@property
	def problems(self):
		return list(dict.fromkeys(self.found))

	@property
	def closed(self):
		return list(dict.fromkeys(self.shut))

	def run(self):
		refuse_limited(self.company)
		self.policy = self.read_policy()
		if self.policy:
			self.read_sources()
			self.read_overlaps()
			self.read_costs()
			self.read_receipts()
			self.divide_loading()
			if any(row.generated_from for row in self.doc.basis):
				from controlling.receipt_basis import verify

				verify(self)
			self.read_basis()
			self.divide_cost()
			if not self.found:
				self.follow()
			if not self.found:
				self.value()
				self.plan_documents()
				self.check_posting()
		self.facts = {**self.read_books(), **self.read_result()}
		self.fingerprint = hashlib.sha256(
			json.dumps(self.facts, sort_keys=True, separators=(",", ":"), default=str).encode()
		).hexdigest()
		return self

	def look_again(self, items):
		"""Only the books as they are now, for the items a settlement followed: what it decided is not asked again. Goods made
		since are found among the receipts."""
		refuse_limited(self.company)
		self.again = True
		self.policy = frappe.get_doc(POLICY, self.doc.policy)
		self.read_sources()
		self.read_costs()
		self.read_receipts()
		self.items = sorted(set(items))
		self.ledger = self.read_ledger() if self.items else []
		return self.read_books()

	# what was decided

	def read_policy(self):
		name = self.doc.policy or policy_of(self.company, self.from_date)
		if not name:
			self.problem(
				"POLICY", _("{0} has no approved settlement policy for this month").format(self.company)
			)
			return None
		policy = frappe.get_doc(POLICY, name)
		if (
			policy.docstatus != 1
			or policy.company != self.company
			or getdate(policy.valid_from) > self.from_date
		):
			self.problem(
				"POLICY", _("{0} is not an approved policy of the company for this month").format(name)
			)
			return None
		if name != policy_of(self.company, self.from_date):
			self.problem("POLICY", _("{0} was replaced by a newer policy").format(name))
			return None
		if not cint(frappe.get_cached_value("Company", self.company, "enable_perpetual_inventory")):
			self.problem("PERPETUAL", _("{0} does not keep its stock in the ledger").format(self.company))
		return policy

	def read_sources(self):
		data = coverage.read(
			{
				"company": self.company,
				"from_date": self.from_date,
				"to_date": self.to_date,
				"statement": coverage.PL,
				"mapping": 0,
				"lock": self.lock,
			}
		)
		if data.restricted:
			frappe.throw(
				_("Your permissions do not cover the whole ledger of {0}, so it cannot be settled.").format(
					self.company
				),
				frappe.PermissionError,
			)
		kinds = classification.Policy(self.company)
		own = vouchers_of(self.company)
		self.lines = [line for line in data.lines if (line.voucher_type, line.voucher_no) not in own]
		self.credits = production.loading_credits(self.lines)
		decided = {}
		for row in self.doc.sources:
			key = row.expense_account, row.cost_center
			if key in decided:
				self.problem("TWICE", _("{0} on {1} is listed twice").format(*key))
			decided[key] = row
		listed = {(row.expense_account, row.cost_center): row for row in self.policy.sources}
		for key in decided.keys() - listed.keys():
			self.problem("NOT_IN_POLICY", _("{0} on {1} is not a production cost of the policy").format(*key))
		for key, rule in listed.items():
			row = decided.get(key)
			if row is None:
				# the value of the closing stock is set once: a cost left out now could never be added to it
				self.problem(
					"INCOMPLETE", _("{0} on {1} is of the policy and not in this settlement").format(*key)
				)
				continue
			lines = [
				line
				for line in self.lines
				if (line.account, line.cost_center) == key and line.name not in self.credits
			]
			source = self.sources[key] = frappe._dict(
				key=key,
				rule=rule,
				basis=row.basis or rule.basis,
				key_figure=(row.key_figure or rule.key_figure)
				if (row.basis or rule.basis) == KEY_FIGURE
				else None,
				component=kinds.of(*key, self.to_date).loading_component,
				lines=lines,
				actual=sum(self.units(line.amount) for line in lines),
				period=self.units(row.period_cost),
				reason=cstr(row.period_reason).strip(),
				note=cstr(row.ledger_note).strip(),
				loaded=0,
				differences={},
			)
			source.eligible = source.actual - source.period
			self.check_lines(source)
			if not source.actual and source.component:
				outside = {
					line.cost_center
					for line in self.lines
					if line.account == key[0]
					and line.cost_center
					and (line.account, line.cost_center) not in listed
					and line.name not in self.credits
					and self.units(line.amount) > 0
					and kinds.of(line.account, line.cost_center, line.posting_date).loading_component
					== source.component
				}
				if outside:
					self.notes.append(
						_(
							"{0} on {1} has zero actual cost. Review entries on {2} outside the policy."
						).format(*key, names(outside))
					)
			if source.period and not source.reason:
				self.problem(
					"REASON",
					_("{0} on {1}: say why {2} is a cost of the period").format(
						*key, self.money(source.period)
					),
				)
			if source.period < 0 or source.period > max(source.actual, 0):
				self.problem(
					"PERIOD_COST",
					_(
						"{0} on {1}: the cost of the period is between nothing and the actual cost, {2}"
					).format(*key, self.money(source.actual)),
				)
			elif source.actual < 0:
				self.problem(
					"NEGATIVE_COST",
					_("{0} on {1}: the ledger has {2}, less than nothing").format(
						*key, self.money(source.actual)
					),
				)

	def check_lines(self, source):
		"""Entries whose center, currency or book leaves it open whose cost they are, and credits nobody explained."""
		held = [line for line in source.lines if allocation.HELD & set(line.reasons)]
		if held:
			self.problem(
				"UNPROVEN_ENTRY",
				_(
					"{0} on {1}: the cost center or the amount of an entry is not proven, see Cost Center and Statement Coverage: {2}"
				).format(*source.key, names(line.voucher_no for line in held)),
			)
		if books := {line.finance_book for line in source.lines if line.finance_book}:
			self.problem(
				"FINANCE_BOOK",
				_(
					"{0} on {1} has entries of the finance book {2} alone, and the value of stock is of every book"
				).format(*source.key, names(books)),
			)
		if split := {line.allocated_from for line in source.lines if line.proof == coverage.SPLIT}:
			self.notes.append(
				_("{0} on {1}: a part came from {2} by its Cost Center Allocation").format(
					*source.key, names(split)
				)
			)
		alone = []
		for line in source.lines:
			if self.units(line.amount) >= 0:
				continue
			other = self.other_side(line)
			if other and other.month == coverage.month(line.posting_date):
				self.notes.append(
					_("{0} on {1}: {2} credits {3}, of {4}").format(
						*source.key, line.voucher_no, self.money(-self.units(line.amount)), other.name
					)
				)
			else:
				alone.append(line.voucher_no + (f" ({other.name}, {other.month})" if other else ""))
		if alone and not source.note:
			self.problem(
				"UNEXPLAINED_CREDIT",
				_(
					"{0} on {1}: {2} credits it and names no entry of this month. Say in the row why it belongs to this month."
				).format(*source.key, names(alone)),
			)

	def other_side(self, line):
		"""What a credit takes back: {name, month}, a move from another center in the same voucher included."""
		for other in self.lines:
			if (other.voucher_no, other.account) == (line.voucher_no, line.account) and other.amount > 0:
				return frappe._dict(
					name=f"{line.voucher_no} → {other.cost_center}", month=coverage.month(line.posting_date)
				)
		if line.voucher_type == JOURNAL:
			found = frappe.db.get_value(JOURNAL, line.voucher_no, "reversal_of")
			kind = JOURNAL
			if not found:
				row = frappe.db.get_value(
					"Journal Entry Account",
					{
						"parent": line.voucher_no,
						"account": line.account,
						"cost_center": line.cost_center,
						"reference_name": ("is", "set"),
					},
					["reference_type", "reference_name"],
				)
				kind, found = row or (None, None)
		elif line.voucher_type in ("Purchase Invoice", "Purchase Receipt"):
			kind, found = (
				line.voucher_type,
				frappe.db.get_value(line.voucher_type, line.voucher_no, "return_against"),
			)
		else:
			return None
		if found and frappe.get_meta(kind).has_field("posting_date"):
			return frappe._dict(
				name=found, month=coverage.month(frappe.db.get_value(kind, found, "posting_date"))
			)

	def read_overlaps(self):
		"""The same cost decided about elsewhere: moved by a run, linked to a sale, kept on purpose, divided by Financial
		Budget in its report, or settled already."""
		linked = profitability.reserved_costs(self.lines, self.units)
		temporary = capabilities.temporary_allocation(
			self.company, self.from_date, self.to_date, lock=self.lock
		)
		if temporary.problem:
			self.problem("TEMPORARY", temporary.problem)
		kept = defaultdict(set)
		for row in retained.in_force(self.company, self.from_date, self.to_date, lock=self.lock):
			kept[row.account, row.cost_center].add(row.document)
		for key, source in self.sources.items():
			if runs := {run for line in source.lines if line.runs for run in cstr(line.runs).split(",")}:
				self.problem(
					"ALLOCATED",
					_("{0} on {1} was allocated by {2}. Reverse it first.").format(*key, names(runs)),
				)
			if sold := [line for line in source.lines if linked.get(line.name)]:
				links, references = profitability.cost_sources(sold)
				found = {
					name
					for line in sold
					for link, reference, _part in profitability.cost_parts(
						line, self.units, links, references
					)
					for name in [link.name if link else reference.parent]
				}
				self.problem(
					"LINKED",
					_(
						"{0} on {1}: {2} belongs to a sale by {3}. Take the link away or leave the cost out of the policy."
					).format(*key, names(line.voucher_no for line in sold), names(found)),
				)
			if kept.get(key):
				self.problem(
					"RETAINED",
					_("{0} on {1} is kept on its center by {2}. Release it first.").format(
						*key, names(kept[key])
					),
				)
			if not temporary.problem and any(temporary.covers(line) for line in source.lines):
				self.problem(
					"TEMPORARY",
					_(
						"{0} on {1} is divided by the Temporary Allocation of Financial Budget ({2}). Take it out of its rules first."
					).format(*key, json.loads(temporary.reference)["mapping"]),
				)
		self.check_claims([source_key(self.doc, *key) for key in self.sources])

	def check_claims(self, keys):
		"""A cost, or the value of an item in a warehouse, is settled once in a month, whatever the settlement is called."""
		for claim in frappe.db.sql(
			f"""select parent, first_name, second_name from `tab{CLAIM}` where active_key in %s and parent != %s
			order by active_key{" lock in share mode" if self.lock else ""}""",
			(keys or [""], self.doc.name or ""),
			as_dict=True,
		):
			self.problem(
				"SETTLED",
				_("{0} on {1} is settled by {2}. Open it, or reverse it first.").format(
					claim.first_name, claim.second_name, claim.parent
				),
			)

	# what goods carry already

	def read_costs(self):
		"""Every additional cost of the month's manufacture entries with the paper that says where it was first posted.
		All of them, whatever their account: an unproven one may be of a cost settled here."""
		rows = [
			row
			for row in loading.cost_rows(self.company, self.from_date, self.to_date)
			if self.units(row.amount)
		]
		purposes = dict(
			frappe.get_all(
				"Stock Entry",
				{"name": ("in", list({r.stock_entry for r in rows}) or [""])},
				["name", "purpose"],
				as_list=True,
			)
		)
		if marked := [row for row in rows if row.marked]:
			self.problem(
				"MARKED",
				_(
					"ERPNext itself marked the operating cost of {0}. Only cost proven by a Loading Evidence is settled."
				).format(names(row.stock_entry for row in marked)),
			)
		if other := [row for row in rows if purposes[row.stock_entry] != "Manufacture"]:
			self.problem(
				"REPACK",
				_("{0} put cost on goods in an entry other than Manufacture").format(
					names(r.stock_entry for r in other)
				),
			)
		if unproven := [row for row in rows if not row.marked and row.status != loading.APPROVED]:
			self.problem(
				"UNPROVEN_LOADING",
				_(
					"No approved Loading Evidence says in full where the cost on these goods came from: {0}"
				).format(
					names(
						f"{row.stock_entry} {_('row')} {row.idx} ({flt(row.amount - row.proven, self.digits):g})"
						for row in unproven
					)
				),
			)
		if own := [row for row in unproven if row.loading_account in {key[0] for key in self.sources}]:
			self.problem(
				"LOADING_ACCOUNT",
				_(
					"{0} credits its cost on {1}, which is itself a cost of the policy, so no evidence can tell the two apart. What goods are charged needs an account of its own."
				).format(names(row.stock_entry for row in own), names({row.loading_account for row in own})),
			)
		proof = defaultdict(list)
		for row in loading.approved({row.stock_entry for row in rows}, self.company):
			proof[row.cost_row].append(row)
		components = defaultdict(set)
		for row in rows:
			row.units, row.proof = self.units(row.amount), proof[row.cost_row]
			for paper in row.proof:
				key = paper.account, paper.center
				if key not in self.sources:
					self.problem(
						"NOT_IN_POLICY",
						_(
							"{0} carries {1} of {2} on {3}, which this settlement leaves out. Goods are valued once, with every cost they carry."
						).format(row.stock_entry, flt(paper.amount, self.digits), *key),
					)
				components[key].add(paper.component)
			if sum(self.units(paper.amount) for paper in row.proof) not in (row.units, 0):
				self.problem(
					"UNPROVEN_LOADING",
					_("The evidence of {0} row {1} does not add up to it").format(row.stock_entry, row.idx),
				)
		for key, found in components.items():
			if key in self.sources:
				if len(found) > 1:
					self.problem(
						"COMPONENTS",
						_("{0} on {1} was put on goods as {2}. One cost has one component.").format(
							*key, names(found)
						),
					)
				self.sources[key].component = min(found)
		self.costs = rows
		self.check_credits(rows)

	def check_credits(self, rows):
		"""The ledger took exactly what the rows say off the accounts they name."""
		wanted = defaultdict(int)
		for row in rows if not self.again else ():
			wanted[row.stock_entry, row.loading_account] += row.units
		kinds = coverage.get_accounts(self.company)
		posted = defaultdict(int)
		vouchers = sorted({voucher for voucher, _account in wanted})
		for start in range(0, len(vouchers), coverage.BATCH):
			for voucher, account, amount in frappe.db.sql(
				"""select voucher_no, account, sum(credit - debit) from `tabGL Entry` where voucher_type = 'Stock Entry'
					and voucher_no in %s and is_cancelled = 0 group by voucher_no, account""",
				(vouchers[start : start + coverage.BATCH],),
			):
				posted[voucher, account] = self.units(amount)
		for (voucher, account), units in sorted(wanted.items()):
			if kinds.get(account, {}).get("report_type") != coverage.PL:
				self.problem(
					"LOADING_ACCOUNT",
					_("{0} credits its cost on {1}, which is not an account of profit and loss").format(
						voucher, account
					),
				)
			elif posted[voucher, account] != units:
				self.problem(
					"LOADING_LEDGER",
					_("{0} says {1} was put on goods from {2}, and the ledger has {3}").format(
						voucher, self.money(units), account, self.money(posted[voucher, account])
					),
				)

	def read_receipts(self):
		rows = frappe.db.sql(
			"""select d.name, d.parent stock_entry, s.posting_date, s.work_order, d.item_code, i.item_group, d.t_warehouse warehouse,
				d.transfer_qty qty, d.stock_uom uom, d.basic_amount, d.additional_cost, d.batch_no,
				d.serial_and_batch_bundle bundle
			from `tabStock Entry Detail` d join `tabStock Entry` s on s.name = d.parent join `tabItem` i on i.name = d.item_code
			where s.company = %s and s.docstatus = 1 and s.purpose = 'Manufacture' and s.posting_date between %s and %s
				and d.is_finished_item = 1 and ifnull(d.t_warehouse, '') != ''
			order by s.posting_date, s.posting_time, s.creation, d.idx""",
			(self.company, self.from_date, self.to_date),
			as_dict=True,
		)
		batches = defaultdict(set)
		for bundle, batch in frappe.get_all(
			"Serial and Batch Entry",
			{"parent": ("in", [r.bundle for r in rows if r.bundle] or [""])},
			["parent", "batch_no"],
			as_list=True,
		):
			batches[bundle].add(batch)
		for row in rows:
			row.batches = {row.batch_no, *batches.get(row.bundle, ())} - {None, ""}
			row.weight, row.loaded, row.due, row.difference = {}, defaultdict(int), {}, {}
			row.left_out = set()
			self.receipts[row.name] = row

	def divide_loading(self):
		"""The cost of each row of a manufacture entry on its finished rows, as ERPNext divided it and kept it."""
		of_entry = defaultdict(list)
		for receipt in self.receipts.values():
			of_entry[receipt.stock_entry].append(receipt)
		whole = defaultdict(int)
		for row in self.costs:
			whole[row.stock_entry] += row.units
		values = {
			detail: self.units(value)
			for detail, value in self.in_batches(
				"""select voucher_detail_no, sum(stock_value_difference) from `tabStock Ledger Entry` where voucher_type = 'Stock Entry'
					and voucher_no in %s and is_cancelled = 0 and actual_qty > 0 group by voucher_detail_no""",
				whole,
			)
		}
		wrong = set()
		for voucher, units in whole.items():
			rows = of_entry[voucher]
			if self.units(sum(flt(row.additional_cost) for row in rows)) != units or any(
				flt(row.additional_cost) < 0 for row in rows
			):
				wrong.add(voucher)
				self.problem(
					"LOADING_LEDGER",
					_(
						"{0} has {1} of additional cost, and its finished rows carry {2}. ERPNext divides by the value of the materials, which may be nothing."
					).format(
						voucher,
						self.money(units),
						flt(sum(flt(row.additional_cost) for row in rows), self.digits),
					),
				)
			for row in rows:
				if (
					abs(
						values.get(row.name, 0) - self.units(flt(row.basic_amount) + flt(row.additional_cost))
					)
					> 1
				):
					wrong.add(voucher)
					self.problem(
						"LOADING_LEDGER",
						_("{0}: the stock ledger received {1} at {2}, and the entry says {3}").format(
							voucher,
							row.item_code,
							self.money(values.get(row.name, 0)),
							flt(flt(row.basic_amount) + flt(row.additional_cost), self.digits),
						),
					)
		for row in self.costs:
			if row.stock_entry in wrong:
				continue
			weights = {receipt.name: exact(receipt.additional_cost) for receipt in of_entry[row.stock_entry]}
			row.parts = []
			for paper in row.proof:
				for receipt, units in variance.share(self.units(paper.amount), weights).items():
					key = paper.account, paper.center
					self.receipts[receipt].loaded[key] += units
					row.parts.append((key, receipt, units))
					if key in self.sources:
						self.sources[key].loaded += units

	def in_batches(self, sql, vouchers):
		vouchers = sorted(vouchers)
		for start in range(0, len(vouchers), coverage.BATCH):
			yield from frappe.db.sql(sql, (vouchers[start : start + coverage.BATCH],))

	# what they should carry

	def divide_cost(self):
		for key, source in self.sources.items():
			if source.loaded > 0 and not source.lines:
				# no entry at all is no cost of nothing: entries that come to nothing are entries, and are compared
				self.problem(
					"MISSING_ACTUAL",
					_(
						"{0}, {1}, {2} on {3}: {4} was loaded but no actual expense entry was found. Check the ledger before settlement."
					).format(self.company, self.from_date, *key, self.money(source.loaded)),
				)
				self.check_values(source)
				continue
			if not source.loaded and not source.eligible:
				self.check_values(source)
				continue
			if not source.loaded and not source.rule.capitalize_unloaded:
				self.problem(
					"NOTHING_LOADED",
					_(
						"{0} on {1}: nothing of it was put on goods this month. The policy has to allow that, or the cost belongs to the period."
					).format(*key),
				)
				self.check_values(source)
				continue
			weights = self.weights(source)
			if weights is None or not self.divides(source, weights):
				continue
			loaded = {name: r.loaded.get(key, 0) for name, r in self.receipts.items() if name in weights}
			source.weights, source.differences = (
				weights,
				variance.differences(source.eligible, weights, loaded),
			)
			for name, units in source.differences.items():
				receipt = self.receipts[name]
				receipt.weight[key] = weights[name]
				receipt.difference[key], receipt.due[key] = units, units + loaded[name]
			if source.basis in OWN_VALUES:
				self.show_left_out(source, weights)

	def check_values(self, source):
		"""The values entered or imported for a cost that is not divided now, because nothing of it belongs to goods or because
		something else has to be put right first. What is wrong with them is said all the same: a file of them would take the
		place of a good table, or stand in it and count for nothing. A value nobody entered is asked for only where the
		receipt carries some of the cost."""
		if source.basis not in OWN_VALUES or source.wrong_basis:
			return
		weights = self.given[source.key]
		if (weights or source.loaded) and (source.basis != AMOUNT or self.amounts_fit(source, weights)):
			self.divides(source, weights)

	@staticmethod
	def is_known(source):
		"""Whether the ledger says what belongs to goods. It does not while the entry of a loaded cost is missing, or while the
		cost of the month or its period cost is one that is refused for itself."""
		return source.eligible >= 0 and bool(source.lines or not source.loaded)

	def divides(self, source, weights):
		"""Whether every receipt that carries some of the cost has a value, and there is one at all where it is needed."""
		missing = [r for r in self.receipts.values() if r.loaded.get(source.key) and r.name not in weights]
		if missing:
			text = _(
				"{0} on {1}: the basis leaves out receipts that carry some of it: {2}. Give them a value, nothing included."
			).format(*source.key, names(r.stock_entry for r in missing))
			if self.receipts_of(source).keys() & {r.name for r in missing}:
				self.cannot_divide(source, "BASIS_MISSING", text)
			else:  # goods the cost does not belong to by its rule: no file could give them a value
				self.problem("BASIS_MISSING", text)
			return False
		needed = source.eligible if self.is_known(source) else source.basis != AMOUNT
		if needed and not any(weights.values()):
			self.cannot_divide(
				source, "NO_BASIS", _("{0} on {1}: the basis adds up to nothing").format(*source.key)
			)
			return False
		return True

	def show_left_out(self, source, weights):
		"""The receipts that take nothing of a cost because somebody said so, or left them out: whoever approves sees them."""
		out = [name for name in self.receipts_of(source) if not weights.get(name)]
		for name in out:
			self.receipts[name].left_out.add(source.key)
		if out:
			self.notes.append(
				_("{0} on {1}: these receipts take nothing of it: {2}").format(
					*source.key, names(self.receipts[name].stock_entry for name in out)
				)
			)

	def receipts_of(self, source):
		"""{name: receipt} of the month that the cost may belong to: the goods of its rule, the groups under theirs included.
		The template is made of the same ones."""
		group = source.rule.item_group
		if not group:
			return self.receipts
		left, right = frappe.get_cached_value("Item Group", group, ["lft", "rgt"])
		groups = set(frappe.get_all("Item Group", {"lft": (">=", left), "rgt": ("<=", right)}, pluck="name"))
		return {name: receipt for name, receipt in self.receipts.items() if receipt.item_group in groups}

	def weights(self, source):
		"""{receipt: Fraction}, or None after saying what is wrong with the basis."""
		key, inside = source.key, self.receipts_of(source)
		if not inside:
			self.problem(
				"NO_RECEIPTS",
				_("{0} on {1}: nothing was made this month that it could belong to").format(*key),
			)
			return None
		if source.basis in OWN_VALUES:
			return self.own_weights(source)
		if source.basis == QUANTITY:
			if len({receipt.uom for receipt in inside.values()}) > 1:
				self.problem(
					"UNITS",
					_(
						"{0} on {1}: the goods are counted in {2}, and quantities of different units cannot be added"
					).format(*key, names(receipt.uom for receipt in inside.values())),
				)
				return None
			return {name: exact(receipt.qty) for name, receipt in inside.items()}
		figure = (
			frappe.get_cached_doc("Statistical Key Figure", source.key_figure) if source.key_figure else None
		)
		if not figure or figure.target_type != "Item":
			self.problem("KEY_FIGURE", _("{0} on {1} needs a key figure of items").format(*key))
			return None
		made = defaultdict(Fraction)
		for receipt in inside.values():
			made[receipt.item_code] += exact(receipt.qty)
		found = drivers.read(source.key_figure, self.company, self.from_date, self.to_date, [])
		if found.problem or made.keys() - found.weights.keys() or any(w < 0 for w in found.weights.values()):
			self.problem(
				"KEY_FIGURE",
				found.problem
				or _("{0} on {1}: {2} has no value for {3}").format(
					*key, source.key_figure, names(made.keys() - found.weights.keys())
				),
			)
			return None
		if stray := [item for item, weight in found.weights.items() if weight and item not in made]:
			self.problem(
				"KEY_FIGURE",
				_("{0} on {1}: {2} has values for goods that were not made this month: {3}").format(
					*key, source.key_figure, names(stray)
				),
			)
			return None
		return {
			name: found.weights[r.item_code] * exact(r.qty) / made[r.item_code] for name, r in inside.items()
		}

	def read_basis(self):
		"""Every value entered or imported for a receipt, looked at once and before any cost is divided: which cost it is of,
		and which receipt. A row that fits nowhere stops the settlement, it is never left out."""
		self.given, seen = {key: {} for key in self.sources}, {}
		inside = {}
		self.receipts_by_entry = defaultdict(list)
		for receipt in self.receipts.values():
			self.receipts_by_entry[receipt.stock_entry].append(receipt)
		for row in self.doc.basis:
			key = row.expense_account, row.cost_center
			source = self.sources.get(key)
			if source and source.basis in OWN_VALUES and key not in inside:
				inside[key] = self.receipts_of(source)
			receipt, why = self.receipt_of(row, source, inside.get(key))
			if not why and (key, receipt) in seen:
				why = _("{0} already has a value for {1}, in row {2}").format(
					row.stock_entry, key[0], seen[key, receipt]
				)
			if not why:
				seen[key, receipt] = row.flags.line or row.idx
				self.given[key][receipt] = exact(row.value)
				continue
			text = (_("Line {0}: {1}") if row.flags.line else _("Weights, row {0}: {1}")).format(
				row.flags.line or row.idx, why
			)
			self.wrong_rows.append(text)
			self.problem("BASIS_ROW", text)
			if source:
				source.wrong_basis = True

	def receipt_of(self, row, source, inside):
		"""(receipt, None) the row gives a value to, or (None, why there is none)."""
		if not source:
			return None, _("{0} on {1} is no cost of this settlement").format(
				row.expense_account, row.cost_center
			)
		if source.basis not in OWN_VALUES:
			return None, _("{0} on {1} is divided by {2}, which takes no value of a receipt").format(
				*source.key, _(source.basis)
			)
		if flt(row.value) < 0:
			return None, _("a value is not less than nothing")
		found = [
			receipt.name
			for receipt in self.receipts_by_entry[cstr(row.stock_entry).strip()]
			if receipt.stock_entry == cstr(row.stock_entry).strip()
			and row.stock_entry_row in (None, "", receipt.name)
			and row.item_code in (None, "", receipt.item_code)
			and (not row.batch_no or row.batch_no in receipt.batches)
		]
		if not found:
			return None, _("{0} finds no receipt of this month it may belong to").format(row.stock_entry)
		own = [name for name in found if name in inside]
		if not own:
			return None, _("{0} made none of {1}, the only goods {2} belongs to").format(
				row.stock_entry, source.rule.item_group, source.key[0]
			)
		if len(own) > 1:
			return None, _("{0} fits several rows of the entry: name the item, the batch or the row").format(
				row.stock_entry
			)
		return own[0], None

	def own_weights(self, source):
		"""The values entered or imported for the receipts of the source."""
		if source.wrong_basis:
			return None
		if source.basis == AMOUNT and not self.is_known(source):
			self.check_values(source)
			return None
		out = self.given[source.key]
		return None if source.basis == AMOUNT and not self.amounts_fit(source, out) else out

	def amounts_fit(self, source, amounts):
		"""Whether the amounts are what the ledger can keep, and all of what belongs to goods where that is known."""
		if any(value * 10**self.digits % 1 for value in amounts.values()):
			self.cannot_divide(
				source,
				"BASIS_TOTAL",
				_(
					"{0} on {1}: the amounts of the receipts come to {2}, and one of them has more than the {3} decimals of the currency"
				).format(*source.key, flt(float(sum(amounts.values())), 9), self.digits),
			)
			return False
		total = sum(self.units(float(value)) for value in amounts.values())
		if self.is_known(source) and total != source.eligible:
			self.cannot_divide(
				source,
				"BASIS_TOTAL",
				_("{0} on {1}: the amounts of the receipts come to {2}, and {3} belongs to goods").format(
					*source.key, self.money(total), self.money(source.eligible)
				),
			)
			return False
		return True

	# where it went

	def follow(self):
		"""Take the difference of every receipt along with the goods, through the stock ledger of the items made."""
		self.items = sorted({r.item_code for r in self.receipts.values() if any(r.difference.values())})
		if not self.items:
			self.route = variance.Route({})
			return
		self.check_items()
		self.ledger = self.read_ledger()
		opening, before = self.read_opening()
		self.route = variance.Route(opening)
		self.held = {place: (opening[place], before[place]) for place in opening}
		self.last = {}
		late = [row for row in self.ledger if row.posting_datetime > self.closing]
		if late:
			self.problem(
				"CLOSING",
				_("The goods moved after {0}: {1}. Set a later time.").format(
					frappe.utils.format_datetime(self.closing), names(row.voucher_no for row in late)
				),
			)
		self.check_claims(
			[
				balance_key(self.doc, *place)
				for place in sorted({(r.item_code, r.warehouse) for r in self.ledger})
			]
		)
		self.link_rows()
		self.by_row = {(row.voucher_detail_no, row.item_code): row for row in self.ledger}
		stamps = set()
		for row in self.ledger:
			place, stamp = (row.item_code, row.warehouse), (row.posting_datetime, row.creation)
			if (place, stamp) in stamps:
				self.problem(
					"ORDER",
					_(
						"{0} has the same time as another entry of {1} in {2}, so which came first is not known"
					).format(row.voucher_no, *place),
				)
			stamps.add((place, stamp))
			step = self.step_of(row)
			self.check_entry(row, place, step)
			self.route.follow(step)
			self.last[place] = row
		for why, step in self.route.problems:
			self.problem("ROUTE", _("{0}, {1} in {2}: {3}").format(step.voucher_no, *step.place, WHY[why]()))

	def check_items(self):
		from erpnext.stock.utils import get_valuation_method

		pooled = cint(frappe.db.get_single_value("Stock Settings", "do_not_use_batchwise_valuation"))
		self.kinds = {}
		for item in self.items:
			found = frappe.get_cached_value("Item", item, ["has_batch_no", "has_serial_no"], as_dict=True)
			if (method := get_valuation_method(item)) != "Moving Average":
				self.problem(
					"VALUATION", _("{0} is valued by {1}, not by the moving average").format(item, _(method))
				)
			if found.has_serial_no:
				self.problem(
					"SERIAL", _("{0} has serial numbers, which this version does not settle").format(item)
				)
			if (
				found.has_batch_no
				and not pooled
				and frappe.db.exists("Batch", {"item": item, "use_batchwise_valuation": 1})
			):
				self.problem(
					"BATCHWISE",
					_(
						"The batches of {0} have a value of their own each, which this version does not settle"
					).format(item),
				)
			self.kinds[item] = POOLED if found.has_batch_no else PLAIN

	def read_ledger(self):
		"""The stock ledger of the items in the month, in the order in which ERPNext valued it, without what this settlement
		itself posted: its figures are the same before and after that."""
		own = [name for kind, name in vouchers_of(self.company, self.doc.name) if kind == RECONCILIATION]
		return frappe.db.sql(
			f"""select name, item_code, warehouse, posting_date, posting_datetime, creation, voucher_type, voucher_no, voucher_detail_no,
				actual_qty, qty_after_transaction, stock_value, stock_value_difference, valuation_rate
			from `tabStock Ledger Entry` where item_code in %s and company = %s and is_cancelled = 0
				and posting_date between %s and %s and voucher_no not in %s
			order by posting_datetime, creation, if(actual_qty < 0, 0, 1), name{" lock in share mode" if self.lock else ""}""",
			(self.items, self.company, self.from_date, self.to_date, own or [""]),
			as_dict=True,
		)

	def read_opening(self):
		"""({place: quantity}, {place: value}) of the last entry before the month."""
		opening, value = {}, {}
		for row in frappe.db.sql(
			"""select item_code, warehouse, qty_after_transaction qty, stock_value value from (
				select item_code, warehouse, qty_after_transaction, stock_value, row_number() over (
					partition by item_code, warehouse order by posting_datetime desc, creation desc, name desc) place
				from `tabStock Ledger Entry` where company = %s and is_cancelled = 0 and item_code in %s and posting_date < %s
			) before_it where place = 1""",
			(self.company, self.items, self.from_date),
			as_dict=True,
		):
			opening[row.item_code, row.warehouse] = exact(row.qty)
			value[row.item_code, row.warehouse] = flt(row.value)
		return opening, value

	def link_rows(self):
		"""What the entries of the ledger are of: the purpose of a stock entry, the sale a return takes back."""
		of_kind = defaultdict(set)
		for row in self.ledger:
			of_kind[row.voucher_type].add(row.voucher_no)
		self.purposes = dict(
			self.in_batches(
				"select name, purpose from `tabStock Entry` where name in %s", of_kind["Stock Entry"]
			)
		)
		self.transfers = {
			name
			for (name,) in self.in_batches(
				"""select name from `tabStock Entry Detail` where parent in %s and ifnull(s_warehouse, '') != ''
					and ifnull(t_warehouse, '') != ''""",
				of_kind["Stock Entry"],
			)
		}
		self.sale_rows = {}
		from controlling import channels

		for kind, original in channels.ORIGINAL.items():
			channel = (
				f"d.{channels.FIELD}" if frappe.db.has_column(f"{kind} Item", channels.FIELD) else "null"
			)
			for name, voucher, customer, is_return, against, of, source in self.in_batches(
				f"""select d.name, d.parent, s.customer, s.is_return, s.return_against, d.{original}, {channel}
				from `tab{kind} Item` d join `tab{kind}` s on s.name = d.parent where d.parent in %s""",
				of_kind[kind],
			):
				self.sale_rows[name] = frappe._dict(
					kind=kind,
					voucher=voucher,
					customer=customer,
					is_return=is_return,
					against=against,
					of=of,
					channel=source,
				)

	def step_of(self, row):
		kind, qty, sale = None, exact(row.actual_qty), self.sale_rows.get(row.voucher_detail_no)
		step = frappe._dict(
			place=(row.item_code, row.warehouse),
			qty=abs(qty),
			row=row.voucher_detail_no,
			voucher_no=row.voucher_no,
			entry=row,
		)
		if row.voucher_type == RECONCILIATION:
			kind, step.after = variance.COUNT, exact(row.qty_after_transaction)
		elif sale:
			step.row = (row.voucher_detail_no, row.item_code)
			if sale.is_return:
				kind, step.of = (
					variance.TAKE_BACK,
					(sale.of, row.item_code) if sale.against and sale.of else None,
				)
				if qty <= 0:
					kind = variance.USE
			else:
				kind = variance.SELL if qty < 0 else variance.USE
		elif row.voucher_type == "Stock Entry" and row.voucher_detail_no in self.transfers:
			kind = variance.SEND if qty < 0 else variance.ARRIVE
		elif row.voucher_type == "Stock Entry" and qty > 0 and row.voucher_detail_no in self.receipts:
			kind = variance.MAKE
			step.parts = {
				key: Fraction(units)
				for key, units in self.receipts[row.voucher_detail_no].difference.items()
				if units
			}
		else:
			kind = variance.RECEIVE if qty > 0 else variance.USE
		step.kind = kind
		return step

	def check_entry(self, row, place, step):
		"""The entry goes on from the one before it, and goods left at the average of what was there."""
		qty, value = self.held.get(place, (Fraction(0), 0.0))
		after, moved = exact(row.qty_after_transaction), exact(row.actual_qty)
		if row.voucher_type != RECONCILIATION and qty + moved != after:
			self.problem(
				"LEDGER",
				_("{0}: the stock ledger of {1} in {2} does not go on from the entry before it").format(
					row.voucher_no, *place
				),
			)
		if abs(self.units(flt(row.stock_value) - value) - self.units(row.stock_value_difference)) > 1:
			self.problem(
				"LEDGER",
				_("{0}: the value of {1} in {2} does not go on from the entry before it").format(
					row.voucher_no, *place
				),
			)
		if after < 0:
			self.problem(
				"NEGATIVE_STOCK", _("{0} left {1} in {2} below nothing").format(row.voucher_no, *place)
			)
		if step.kind in (variance.SELL, variance.SEND, variance.USE) and qty > 0:
			cost, average = -flt(row.stock_value_difference), value * float(step.qty / qty)
			if self.units(average) and not self.units(cost):
				self.problem(
					"ZERO_COST",
					_(
						"{0} took {1} of {2} out of {3} at no cost, and the stock there was worth {4}. Its batch may not be named on the row. Correct it in ERPNext first."
					).format(row.voucher_no, flt(float(step.qty)), *place, flt(value, self.digits)),
				)
			elif abs(cost - average) > 10**-self.digits + float(step.qty) * 1e-6:
				self.problem(
					"NOT_AVERAGE",
					_("{0} took {1} out of {2} for {3}, and the average there gives {4}").format(
						row.voucher_no, *place, flt(cost, self.digits), flt(average, self.digits)
					),
				)
		if step.kind == variance.TAKE_BACK and step.of:
			sale = self.by_row.get(step.of)
			if sale and flt(sale.actual_qty):
				cost = flt(sale.stock_value_difference) * float(step.qty) / flt(sale.actual_qty)
				if abs(flt(row.stock_value_difference) - cost) > 10**-self.digits + float(step.qty) * 1e-6:
					self.problem(
						"RETURN_COST",
						_("{0} brought {1} back for {2}, and the sale had taken it for {3}").format(
							row.voucher_no,
							row.item_code,
							flt(row.stock_value_difference, self.digits),
							flt(cost, self.digits),
						),
					)
		self.held[place] = (after, flt(row.stock_value))

	def value(self):
		"""Whole coins of the difference at every end of its way, and the new value of what is left."""
		due = {key: sum(source.differences.values()) for key, source in self.sources.items()}
		try:
			self.ends = variance.settle(due, self.route)
		except ArithmeticError:
			self.problem(
				"ON_THE_WAY",
				_("Goods that carry a difference left a warehouse this month and did not arrive in another"),
			)
			return
		stock, sold = defaultdict(dict), defaultdict(dict)
		for key, found in self.ends.items():
			source = self.sources[key]
			source.sold = source.stock = 0
			for (end, name), units in found.items():
				(sold if end == "Sale" else stock)[name][key] = units
				if end == "Sale":
					source.sold += units
				else:
					source.stock += units
			source.difference = due[key]
			source.pending = due[key] - source.sold - source.stock
			if source.pending:
				self.problem(
					"PENDING",
					_("{0} on {1}: {2} was not followed to its end").format(*key, self.money(source.pending)),
				)
		for (detail, item), parts in sold.items():
			row = self.by_row[detail, item]
			sale = self.sale_rows[detail]
			back = self.route.sold[detail, item].qty
			self.sales.append(
				frappe._dict(
					voucher_type=row.voucher_type,
					voucher_no=row.voucher_no,
					row=detail,
					item_code=item,
					warehouse=row.warehouse,
					posting_date=row.posting_date,
					qty=float(back),
					customer=sale.customer,
					channel=sale.channel,
					parts=parts,
				)
			)
		self.left = {place: parts for place, parts in stock.items()}
		self.sales.sort(key=lambda sale: (str(sale.posting_date), sale.voucher_no, sale.row))
		for place, parts in sorted(stock.items()):
			if units := sum(parts.values()):
				self.balances.append(self.balance(place, parts, units))

	def balance(self, place, parts, units):
		qty, value = self.held[place]
		row = frappe._dict(
			item_code=place[0],
			warehouse=place[1],
			parts=parts,
			treatment=self.kinds[place[0]],
			qty=float(qty),
			value_before=self.units(value),
			difference=units,
			value_after=self.units(value) + units,
			batches=self.batches_of(place) if self.kinds[place[0]] == POOLED else {},
		)
		if qty <= 0:
			self.problem(
				"NO_STOCK", _("{0} in {1} has a difference and nothing is left of it").format(*place)
			)
			return row
		if row.value_after <= 0:
			self.problem(
				"NEGATIVE_VALUE",
				_("{0} in {1} would be worth {2}").format(*place, self.money(row.value_after)),
			)
		row.rate_before = value / float(qty)
		places = 9 if row.treatment == POOLED else rate_places()
		target = Fraction(row.value_after, 10**self.digits)
		rate, reached = variance.rate_for(target, qty, self.digits, places)
		row.rate_after = float(rate)
		if reached != target:
			self.close(
				"RATE_DECIMALS",
				_(
					"{0} in {1}: a rate of {2} decimals gives {3}, not {4}. Set the precision of Valuation Rate in Stock Reconciliation Item to 9."
				).format(*place, places, float(reached), float(target)),
			)
		if row.treatment == POOLED:
			if any(found < 0 for found in row.batches.values()):
				self.problem(
					"NEGATIVE_BATCH",
					_("{0} in {1}: a batch is below nothing: {2}").format(
						*place, names(b for b, q in row.batches.items() if q < 0)
					),
				)
			if old := [
				batch
				for batch, day in frappe.get_all(
					"Batch",
					{"name": ("in", list(row.batches) or [""])},
					["name", "expiry_date"],
					as_list=True,
				)
				if day and getdate(day) < max(getdate(), self.closing.date())
			]:
				self.close(
					"EXPIRED",
					_("{0} in {1}: batches past their expiry date are still in stock: {2}").format(
						*place, names(old)
					),
				)
			if sum(row.batches.values()) != qty:
				self.problem(
					"BATCHES",
					_("{0} in {1}: the batches come to {2}, and the stock is {3}").format(
						*place, float(sum(row.batches.values())), float(qty)
					),
				)
		return row

	def batches_of(self, place):
		"""{batch: quantity at the closing} by the bundles of the entries, and by the entries that name a batch themselves."""
		out = defaultdict(Fraction)
		for batch, qty in frappe.db.sql(
			"""select e.batch_no, sum(e.qty) from `tabSerial and Batch Entry` e
				join `tabStock Ledger Entry` l on l.serial_and_batch_bundle = e.parent
			where l.item_code = %(item)s and l.warehouse = %(warehouse)s and l.is_cancelled = 0 and l.posting_datetime <= %(closing)s
			group by e.batch_no
			union all
			select l.batch_no, sum(l.actual_qty) from `tabStock Ledger Entry` l
			where l.item_code = %(item)s and l.warehouse = %(warehouse)s and l.is_cancelled = 0 and l.posting_datetime <= %(closing)s
				and ifnull(l.batch_no, '') != '' and ifnull(l.serial_and_batch_bundle, '') = ''
			group by l.batch_no""",
			{"item": place[0], "warehouse": place[1], "closing": self.closing},
		):
			out[batch] += exact(qty)
		return {batch: qty for batch, qty in sorted(out.items(), key=lambda pair: cstr(pair[0])) if qty}

	# what will be posted

	def plan_documents(self):
		"""The fewest documents of ERPNext that bring the books there, each with its accounts and its amount."""
		contra = self.policy.contra_account
		for number, start in enumerate(range(0, len(self.balances), ROWS), 1):
			rows = self.balances[start : start + ROWS]
			step = f"{STOCK_STEP} {number}"
			for row in rows:
				row.step = step
			units = sum(row.difference for row in rows)
			self.documents.append(
				self.document(
					step, RECONCILIATION, None, contra, units, len(rows), self.policy.contra_cost_center
				)
			)
		sold = sum(source.sold or 0 for source in self.sources.values())
		if self.policy.reclassify_sold and sold:
			self.documents.append(
				self.document(
					SOLD_STEP,
					JOURNAL,
					self.policy.sold_account,
					contra,
					sold,
					2,
					self.policy.sold_cost_center,
				)
			)

	def document(self, step, kind, debit, credit, units, rows, center):
		"""An account of None is the stock of the warehouses. It gets its words where it is shown: this is approved by one
		person and posted by a worker, and each of them may read another language."""
		if units < 0:
			debit, credit = credit, debit
		return frappe._dict(
			step=step,
			document_type=kind,
			debit_account=debit,
			credit_account=credit,
			units=abs(units),
			rows=rows,
			cost_center=center,
		)

	def check_posting(self):
		"""What stands in the way of figures that are right: of posting them, and of closing the month on them."""
		self.check_policy()
		self.check_time()
		if not self.documents:
			return
		places = [(row.item_code, row.warehouse) for row in self.balances]
		if places:
			self.check_places(places)
		divided = coverage.get_allocations(self.company)
		for _account, center in self.accounts_used():
			if center in divided:
				self.close(
					"CENTER_DIVIDED",
					_("{0} is divided by a Cost Center Allocation, so the entry would not stay on it").format(
						center
					),
				)
		self.check_statement()

	def check_time(self):
		"""Whether the month may be closed now. It is asked as well where no document is needed: a settlement of nothing says
		that the figures of the month are final."""
		if self.closing > now_datetime():
			self.close("FUTURE", _("{0} is not over yet").format(frappe.utils.format_datetime(self.closing)))
		self.check_frozen(self.closing.date())
		self.check_reposts()

	def check_reposts(self):
		if pending := frappe.get_all(
			"Repost Item Valuation",
			{"company": self.company, "docstatus": 1, "status": ("in", ("Queued", "In Progress", "Failed"))},
			["name", "status"],
		):
			self.close(
				"REPOST",
				_("The value of stock is still being worked out: {0}").format(
					names(f"{r.name} ({_(r.status)})" for r in pending)
				),
			)

	def accounts_used(self):
		policy = self.policy
		used = [(policy.contra_account, policy.contra_cost_center)]
		if any(row.step == SOLD_STEP for row in self.documents):
			used.append((policy.sold_account, policy.sold_cost_center))
		return used

	def check_policy(self):
		kinds = {row.treatment for row in self.balances}
		if PLAIN in kinds and not self.policy.post_plain_items:
			self.close("POLICY_CLOSED", _("The policy does not open posting for items without batches"))
		if POOLED in kinds and not self.policy.post_pooled_batches:
			self.close("POLICY_CLOSED", _("The policy does not open posting for items with batches"))
		if not (self.policy.post_plain_items or self.policy.post_pooled_batches):
			self.close("POLICY_CLOSED", _("The policy does not open posting"))

	def check_frozen(self, day):
		accounts = frappe.db.get_single_value("Accounts Settings", "acc_frozen_upto")
		stock = frappe.get_cached_doc("Stock Settings")
		if accounts and getdate(accounts) >= day:
			self.close(
				"FROZEN", _("The accounts are frozen up to {0}").format(frappe.format(accounts, "Date"))
			)
		if stock.stock_frozen_upto and getdate(stock.stock_frozen_upto) >= day:
			self.close(
				"FROZEN",
				_("The stock is frozen up to {0}").format(frappe.format(stock.stock_frozen_upto, "Date")),
			)
		if cint(stock.stock_frozen_upto_days) and day <= getdate(
			add_days(getdate(), -cint(stock.stock_frozen_upto_days))
		):
			self.close(
				"FROZEN", _("Stock older than {0} days is frozen").format(stock.stock_frozen_upto_days)
			)
		field = (
			"period_end_date"
			if frappe.db.has_column("Period Closing Voucher", "period_end_date")
			else "posting_date"
		)
		if closed := frappe.get_all(
			"Period Closing Voucher",
			{"company": self.company, "docstatus": 1, field: (">=", day)},
			pluck="name",
		):
			self.close("FROZEN", _("The year was closed by {0}").format(names(closed)))
		if periods := frappe.db.sql_list(
			"""select distinct p.name from `tabAccounting Period` p join `tabClosed Document` d on d.parent = p.name and d.closed = 1
			where p.company = %s and d.document_type in %s and %s between p.start_date and p.end_date""",
			(self.company, [RECONCILIATION, JOURNAL], day),
		):
			self.close("FROZEN", _("The accounting period {0} is closed").format(names(periods)))

	def check_places(self, places):
		from erpnext.stock import get_warehouse_account_map

		own = [name for kind, name in vouchers_of(self.company, self.doc.name) if kind == RECONCILIATION] or [
			""
		]
		later = frappe.db.sql(
			f"""select distinct voucher_no from `tabStock Ledger Entry` where company = %s and is_cancelled = 0
				and (item_code, warehouse) in %s and posting_datetime > %s and voucher_no not in %s{" lock in share mode" if self.lock else ""}""",
			(self.company, places, self.closing, own),
			pluck=True,
		)
		if later:
			self.close(
				"LATER_MOVEMENT",
				_(
					"The goods moved again after the closing time: {0}. The value of what left would change with it."
				).format(names(later)),
			)
		reserved = frappe.db.sql(
			"""select distinct name, voucher_no from `tabStock Reservation Entry` where docstatus = 1 and (item_code, warehouse) in %s
				and reserved_qty > delivered_qty and status not in ('Delivered', 'Cancelled')""",
			(places,),
		)
		if reserved:
			self.close(
				"RESERVED",
				_("Stock is reserved: {0}. ERPNext does not revalue reserved stock.").format(
					names(f"{name} ({voucher})" for name, voucher in reserved)
				),
			)
		accounts = get_warehouse_account_map(self.company)
		if bare := [
			warehouse for _item, warehouse in places if not (accounts.get(warehouse) or {}).get("account")
		]:
			self.close("WAREHOUSE", _("No stock account for {0}").format(names(bare)))
		for field in frappe.get_all(
			"Inventory Dimension", {"disabled": 0}, "distinct target_fieldname field", pluck="field"
		):
			if frappe.db.has_column("Stock Ledger Entry", field) and frappe.db.exists(
				"Stock Ledger Entry",
				{
					"item_code": ("in", [item for item, _w in places]),
					"company": self.company,
					"is_cancelled": 0,
					field: ("is", "set"),
				},
			):
				self.close(
					"DIMENSION",
					_("The stock is kept by {0}, an inventory dimension this version does not settle").format(
						field
					),
				)

	def check_statement(self):
		"""The report map, which has nothing to do with whether the value of the stock is right."""
		mapping, _why = capabilities.statement_mapping(self.company)
		if not mapping:
			return
		for account, center in self.accounts_used():
			if mapping.resolve(account, center).status != "Mapped":
				self.close(
					"STATEMENT",
					_(
						"The Financial Statement Mapping has no line for {0} on {1}: the entry would stand outside the statement. The value of the stock is not affected by it."
					).format(account, center),
				)

	# what it all rests on

	def read_books(self):
		"""{table: {key: [voucher, ..., figure]}}: the keys and values of everything read, to compare them entry by entry."""
		return {
			"entries": {
				line.name: self.entry_values(line)
				for source in self.sources.values()
				for line in source.lines
			},
			"costs": {
				row.cost_row: [
					row.stock_entry,
					row.loading_account,
					sorted(
						[p.account, p.center, p.component, self.units(p.amount), p.evidence]
						for p in row.proof
					),
					row.units,
				]
				for row in self.costs
			},
			"receipts": {
				name: [
					row.stock_entry,
					row.item_code,
					row.warehouse,
					self.units(flt(row.basic_amount) + flt(row.additional_cost)),
					flt(row.qty, 9),
				]
				for name, row in self.receipts.items()
			},
			"movements": {
				row.name: [
					row.voucher_no,
					row.item_code,
					row.warehouse,
					str(row.posting_datetime),
					flt(row.actual_qty, 9),
					flt(row.stock_value_difference, 9),
				]
				for row in self.ledger
			},
		}

	def read_result(self):
		"""What was decided and what came out of it, as plain text and numbers. With the books it is what an approval is of:
		two readings are the same settlement only when all of it is the same."""
		policy = self.policy
		audit = sorted(
			[
				r.expense_account,
				r.cost_center,
				r.stock_entry,
				r.stock_entry_row,
				r.generated_from,
				r.source_reference,
				r.generation_options,
				flt(r.generated_value, 9),
				self.units(r.adjustment),
				cstr(r.exception_reason),
			]
			for r in self.doc.basis
			if r.generated_from
		)
		return {
			**({"receipt_basis": audit} if audit else {}),
			"version": VERSION,
			"company": self.company,
			"month": [str(self.from_date), str(self.to_date), str(self.closing)],
			"digits": self.digits,
			"policy": policy
			and [
				policy.name,
				policy.contra_account,
				policy.contra_cost_center,
				*((policy.sold_account, policy.sold_cost_center) if policy.reclassify_sold else ()),
			],
			"decisions": [
				[*key, s.basis, s.key_figure, s.period, s.reason, s.note, s.component]
				for key, s in sorted(self.sources.items())
			],
			"shares": {
				name: [
					[*key, str(row.weight[key]), row.due[key], units]
					for key, units in sorted(row.difference.items())
				]
				for name, row in self.receipts.items()
			},
			"sales": [
				[
					s.voucher_no,
					s.row,
					s.item_code,
					s.qty,
					[[*key, units] for key, units in sorted(s.parts.items())],
				]
				for s in self.sales
			],
			"balances": [
				[
					b.item_code,
					b.warehouse,
					b.qty,
					b.value_before,
					b.difference,
					[[batch, float(qty)] for batch, qty in b.batches.items()],
				]
				for b in self.balances
			],
			"documents": [
				[d.step, d.document_type, d.debit_account, d.credit_account, d.units, d.rows]
				for d in self.documents
			],
			"problems": [code for code, _text in self.problems],
		}

	def entry_values(self, line):
		return [
			line.voucher_no,
			line.voucher_type,
			line.account,
			line.cost_center,
			str(line.posting_date),
			self.units(line.amount),
		]


def rate_places():
	"""Decimals the rate of a stock reconciliation keeps, by the settings of the site."""
	doc = frappe.new_doc(RECONCILIATION)
	return cint(doc.append("items", {}).precision("valuation_rate") or 2)


def refuse_limited(company):
	"""The settlement names goods, warehouses and customers of the whole company. Whoever may see only some of them can
	neither make it nor read it."""
	frappe.has_permission("Stock Ledger Entry", "read", throw=True)
	if limits := permissions.limits_of_whole():
		frappe.throw(
			_("Your access is limited by {0}, and a settlement is of the whole company.").format(
				names(_(kind) for kind in limits)
			),
			frappe.PermissionError,
		)
	if company and not frappe.permissions.has_user_permission(frappe.get_cached_doc("Company", company)):
		frappe.throw(_("Not permitted for company {0}").format(company), frappe.PermissionError)


def key_of(*parts):
	"""Names may fill a field each, so the key that is unique in the database is a digest of them."""
	return f"{parts[0][0]}-{hashlib.sha256(json.dumps(parts).encode()).hexdigest()}"


def source_key(doc, account, center):
	return key_of(SOURCE, doc.company, coverage.month(doc.from_date), account, center)


def balance_key(doc, item, warehouse):
	return key_of(BALANCE, doc.company, coverage.month(doc.from_date), item, warehouse)


def vouchers_of(company, settlement=None):
	"""{(document type, name): settlement} of every document a settlement posted, those reversed since included."""
	return {
		(kind, name): parent
		for kind, name, parent in frappe.db.sql(
			f"""select d.document_type, d.document, d.parent from `tab{DOCUMENT}` d join `tab{SETTLEMENT}` s on s.name = d.parent
			where s.company = %s and ifnull(d.document, '') != '' and (%s is null or s.name = %s)""",
			(company, settlement, settlement),
		)
	}
