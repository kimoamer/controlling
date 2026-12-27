"""The released plan beside the actual result, by the lines of a statement and by the dimensions chosen.

Both sides come as rows of the contract epm.v1, which carry the effect on profit: income positive, cost negative. So
every column adds up, and a positive difference is always better than the plan.

An amount is put on a line by its account and cost center, the same way on both sides. A plan is compared only as far
down as it goes: a member the plan does not name has no plan (None), which is not a plan of zero.

The lines of a statement template keep these signs here. `Line.display` is what the page multiplies by, once."""

from collections import defaultdict
from dataclasses import dataclass, field

import frappe
from frappe import _
from frappe.utils import add_years, cint, flt, formatdate, getdate

from controlling import capabilities, classification, permissions, profitability, retained, stock
from controlling.api import epm_v1

BEFORE, AFTER, DETAILED = "Original Cost Centers", "After Allocation", "Detailed Cost Breakdown"
MANAGEMENT, TEMPLATE = "Profitability Lines", "Financial Statement Template"
# the lines of a template: those the plan was published with, or those of today
PUBLISHED, CURRENT = "As Published", "Current"
PLAN, ACTUAL, LAST_YEAR = SIDES = ("plan", "actual", "last_year")
DIMENSIONS = {  # choice: field of a row; a cost center depends on the view
	"Cost Center": "center",
	"Cost Center Group": "center_group",
	"Product Line": "product_cost_center",
	"Item": "item_code",
	"Item Group": "item_group",
	"Brand": "brand",
	"Customer": "customer",
	"Customer Group": "customer_group",
	"Territory": "territory",
	"Sales Channel": "sales_channel",
}
CHOICES = {name: choice for choice, name in DIMENSIONS.items()}
CENTERS = ("center", "center_group")
PERIODS = ("Monthly", "Quarterly")
OTHERS = "\uffff others"  # the members too many to have columns of their own; sorts after them
WIDTH = {1: (40,), 2: (12, 8)}  # members of each dimension that get columns

GROSS, DISCOUNT, COMMERCIAL, RETURNS, OTHER_SALES = (
	"GROSS_SALES",
	"LINE_DISCOUNT",
	"COMMERCIAL_DISCOUNT",
	"RETURNS",
	"OTHER_SALES",
)
SALES, COGS, FREIGHT, COMMISSION, SERVICE = "SALES", "COGS", "FREIGHT", "COMMISSION", "SERVICE"
FACTORY, ADMINISTRATION, OTHER_INCOME, OTHER_EXPENSE = (
	"FACTORY",
	"ADMINISTRATION",
	"OTHER_INCOME",
	"OTHER_EXPENSE",
)
NET_RESULT = "NET_RESULT"
LINES = (  # code, label, codes it adds up
	(GROSS, "Sales Before Discount", ()),
	(DISCOUNT, "Discounts on Invoices", ()),
	(COMMERCIAL, "Commercial Discounts", ()),
	(RETURNS, "Returned Sales", ()),
	(OTHER_SALES, "Sales Without Invoice Rows", ()),
	("NET_SALES", "Net Sales", (GROSS, DISCOUNT, COMMERCIAL, RETURNS, OTHER_SALES)),
	(COGS, "Cost of Goods Sold", ()),
	("GROSS_PROFIT", "Gross Profit", ("NET_SALES", COGS)),
	(FREIGHT, "Freight", ()),
	(COMMISSION, "Commission", ()),
	(SERVICE, "Other Cost to Serve", ()),
	("CONTRIBUTION", "Profit Before Administration", ("GROSS_PROFIT", FREIGHT, COMMISSION, SERVICE)),
	(FACTORY, "Factory Cost Less Loaded on Goods", ()),
	(ADMINISTRATION, "Administration and Overhead", ()),
	("OPERATING", "Operating Profit", ("CONTRIBUTION", FACTORY, ADMINISTRATION)),
	(OTHER_INCOME, "Other Income", ()),
	(OTHER_EXPENSE, "Other Expenses", ()),
	(NET_RESULT, "Net Result of the Ledger", ("OPERATING", OTHER_INCOME, OTHER_EXPENSE)),
)
OF_COMPONENT = {  # the accountant's own setting of the account
	profitability.SALES: SALES,
	profitability.COGS: COGS,
	profitability.FREIGHT: FREIGHT,
	profitability.COMMISSION: COMMISSION,
	profitability.SERVICE: SERVICE,
	profitability.OTHER: ADMINISTRATION,
}
OF_SALE = {  # the events of the contract that say which line of the sales it is
	"SALES_GROSS": GROSS,
	"LINE_DISCOUNT": DISCOUNT,
	"COMMERCIAL_DISCOUNT": COMMERCIAL,
	"SALES_RETURN": RETURNS,
}
OF_EVENT = {
	**dict.fromkeys((*OF_SALE, "SALES_OTHER"), SALES),
	"COGS": COGS,
	"COGS_SALE": COGS,
	"FACTORY_EXPENSE": FACTORY,
	"ABSORPTION": FACTORY,
	"SETTLEMENT": FACTORY,
	"ADMINISTRATION": ADMINISTRATION,
}
OF_COST = {
	"FREIGHT": FREIGHT,
	"COMMISSION": COMMISSION,
}  # a selling cost of any other kind is a cost to serve
NAMES = {code: name for name, code in epm_v1.CODES.items() if code}
BRIDGE = (  # code, label, codes it adds up
	("BEFORE", "Result Where It Was Posted", ()),
	("OUT", "Given to Others", ()),
	("LEFT", "Left After Giving", ("BEFORE", "OUT")),
	("IN", "Received From Others", ()),
	("AFTER", "Result After Allocation", ("LEFT", "IN")),
)
NOT_DETAILED = "UNIDENTIFIED"
QUANTITY = "QUANTITY"
STOCK = (  # code, label, the event of the contract that has it
	("STOCK_OPENING", "Opening Stock", "OPENING_STOCK"),
	("STOCK_PRODUCTION", "Production", "PRODUCTION"),
	("STOCK_SOLD", "Goods Sold", None),
	("STOCK_SETTLED", "Settled Production Cost", "STOCK_SETTLEMENT"),
	("STOCK_OTHER", "Purchases and Other Movements", None),
	("STOCK_CLOSING", "Closing Stock", "CLOSING_STOCK"),
)
OF_ITEM = ("item_code", "item_group", "brand", "product_cost_center")  # dimensions a stock can be told by
UNDECIDED = "UNALLOCATED"  # of a cost the plan started to give to items: what nobody has said yet
OPENING = "OPENING"  # stock of an earlier time whose parts the plan does not know
BRIDGED = tuple(code for code, _label, parts in BRIDGE if not parts)


@dataclass
class Line:
	code: str
	label: str
	parts: tuple = ()  # codes it adds up; empty for one that holds amounts
	kind: str = "line"  # line, total, heading, ratio, part, quantity
	indent: int = 0
	ratio: tuple = ()  # numerator, denominator
	display: int = 1  # -1 where the template shows a cost as a positive amount
	bold: bool = False  # as the template says
	hidden: bool = (
		False  # the template gives it no row; it counts in its totals and its entries open from them
	)
	cells: dict = field(default_factory=dict)  # member: {side: amount or None}


def read(filters):
	"""lines: Line, each with its cells by member; members: tuples of values, the empty one is the whole; bridge:
	Lines; entries: the rows behind them, with `line` and `member`; notes: [(severity, text)]; plan, reason."""
	return Statement(frappe._dict(filters)).run()


class Statement:
	def __init__(self, filters):
		self.filters = f = filters
		f.view = f.view or AFTER
		if f.view not in (BEFORE, AFTER, DETAILED):
			frappe.throw(_("Unknown view {0}").format(f.view))
		if getdate(f.from_date) > getdate(f.to_date):
			frappe.throw(_("From Date must be on or before To Date"))
		self.book = {
			"finance_book": f.finance_book or None,
			"include_default_book_entries": cint(
				1 if f.include_default_book_entries is None else f.include_default_book_entries
			),
		}
		if f.classification and f.classification not in (PUBLISHED, CURRENT):
			frappe.throw(_("Unknown classification {0}").format(f.classification))
		self.notes, self.entries, self.stock_rows, self.stock = [], [], [], []
		self.of_today = []  # what is said of today's mapping, which is not always the one that is shown
		self.fixed = [
			(name, f[name]) for name in ("customer", "item_code", "sales_channel", "center") if f.get(name)
		]
		self.by = []
		for choice in (f.columns_by, f.then_by):
			if choice and choice not in DIMENSIONS:
				frappe.throw(_("Unknown dimension {0}").format(choice))
			if choice and DIMENSIONS[choice] not in self.by:
				self.by.append(DIMENSIONS[choice])
		self.dimensions = [*([] if f.periodicity not in PERIODS else ["period"]), *self.by]

	def run(self):
		permissions.refuse_unnamed()
		f = self.filters
		self.policy = classification.Policy(f.company)
		self.accounts = self.policy.accounts
		self.groups = dict(
			frappe.get_all(
				"Cost Center", {"company": f.company}, ["name", "parent_cost_center"], as_list=True, limit=0
			)
		)
		actual = self.read_actual(ACTUAL, f.from_date, f.to_date)
		self.currency, self.digits = actual.data.currency, actual.digits
		self.read_plan()
		if cint(f.show_last_year):
			self.read_actual(LAST_YEAR, add_years(f.from_date, -1), add_years(f.to_date, -1))
		self.define()
		self.place()
		self.fold()
		self.add_up()
		if cint(f.show_stock) and not self.definition:
			self.add_stock()
		return self

	def note(self, severity, text):
		if (severity, text) not in self.notes:
			self.notes.append((severity, text))

	# the two sides

	def read_actual(self, side, start, end):
		f = self.filters
		reader = epm_v1.read_both(
			f.company,
			start,
			end,
			**self.book,
			components=side == ACTUAL and f.view == DETAILED,
			stocks=side == ACTUAL and cint(f.show_stock),
		)
		rows = reader.rows if f.view == BEFORE else reader.after
		self.add(side, rows, reader.rows)
		for issue in reader.issues_of(epm_v1.ORIGINAL if f.view == BEFORE else epm_v1.AFTER):
			text = issue["message"]
			if side == LAST_YEAR:
				text = _("Last year: {0}").format(text)
			if issue["code"] in ("NO_MAPPING", "UNMAPPED"):
				self.of_today.append((issue["severity"], text))
			else:
				self.note(issue["severity"], text)
		if side == ACTUAL and f.view != BEFORE:
			told = retained.note(reader.retained(), reader.data.currency)
			if told:  # part of what no item or customer has, and no failure to find one
				self.note("INFO", told)
		return reader

	def read_plan(self):
		f = self.filters
		self.plan = self.reason = None
		if not cint(f.show_plan):
			return
		plan, reason = capabilities.released_plan(
			f.company, f.from_date, f.to_date, f.release or None, view=epm_v1.ORIGINAL, **self.book
		)
		originals = plan["rows"] if plan else None
		if (
			plan and f.view != BEFORE
		):  # what the answer after allocation says holds for its rows, also that it has none
			plan, reason = capabilities.released_plan(
				f.company, f.from_date, f.to_date, plan["release_id"], view=epm_v1.AFTER, **self.book
			)
		if plan and any(issue["code"] == "FINANCE_BOOK" for issue in plan["issues"]):
			reason, plan = next(i["message"] for i in plan["issues"] if i["code"] == "FINANCE_BOOK"), None
		if plan and plan["status"] == "CONFLICT":
			errors = [i["message"] for i in plan["issues"] if i["severity"] == epm_v1.ERROR]
			reason, plan = " ".join(errors), None
		if not plan:
			self.reason = reason
			return self.note("WARNING", _("There is no comparison with the plan: {0}").format(reason))
		self.plan = plan
		self.add(PLAN, plan["rows"], originals)
		for issue in plan["issues"]:
			self.note(issue["severity"], _("Plan: {0}").format(issue["message"]))

	def add(self, side, rows, originals):
		"""The amounts of a side, each once, with the parts of the cost of goods sold and of the factory's cost; and the
		quantities sold, on a line of their own."""
		view = self.filters.view
		detailed = view == DETAILED
		explained = defaultdict(list)
		for row in originals:
			if detailed and row["layer"] == epm_v1.COMPONENT and row["event"] == "COGS_COMPONENT":
				explained[row["parent_key"]].append(row)
		for row in rows:
			if row["layer"] == epm_v1.DRIVER:
				if row["event"] == "SALES_QTY" and row["qty"]:
					entry = frappe._dict(row, side=side, amount=flt(row["qty"]), line=QUANTITY)
					self.entries.append(
						entry.update(
							original_cost_center=entry.original_cost_center or entry.product_cost_center
						)
					)
				elif row["event"] in stock.EVENTS and side in (PLAN, ACTUAL):
					self.stock_rows.append(frappe._dict(row, side=side))
				continue
			if not row["signed_base_amount"] or (
				self.filters.view == BEFORE and row["layer"] != epm_v1.POSTING
			):
				continue
			self.entries.append(frappe._dict(row, side=side, amount=flt(row["signed_base_amount"])))
			if detailed and row["event"] in ("COGS", "COGS_SALE"):
				self.entries[-1].parts = [
					(
						NOT_DETAILED if r["component"] == OPENING else r["component"],
						flt(r["signed_base_amount"]),
					)
					for r in explained.get(row["source_key"]) or explained.get(row["root_key"]) or ()
				]
			elif view != AFTER and self.filters.lines != TEMPLATE and self.is_factory(row):
				self.entries[-1].parts = [(row["component"], flt(row["signed_base_amount"]))]

	@staticmethod
	def is_factory(row):
		return row["event"] in ("FACTORY_EXPENSE", "ABSORPTION", "RETAINED") and (
			row["component"] or ""
		).endswith(("_EXPENSE", "_ABSORBED"))

	# the lines

	def define(self):
		"""What line each account belongs to, the same for both sides."""
		self.definition = None
		if self.filters.lines == TEMPLATE:
			published = self.classify()
			self.definition, reason = published or capabilities.statement_definition(
				self.filters.company, self.filters.template
			)
			for severity, text in () if published else self.of_today:
				self.note(severity, text)
			if not self.definition:
				self.note(
					"WARNING",
					_("The lines are those of profitability, there is no statement template: {0}").format(
						reason
					),
				)
		if self.definition:
			self.lines = [
				Line(
					row.line_code,
					self.definition.label(row.line_code),
					kind=row.kind if row.kind in ("total", "heading", "ratio") else "line",
					indent=row.indent,
					ratio=(row.numerator_line, row.denominator_line) if row.kind == "ratio" else (),
					display=1 if row.kind == "ratio" else row.display,  # its amounts have their signs already
					bold=bool(row.highlight),
				)
				for row in self.definition.rows
			]
			totals = dict(self.definition.totals)
			for line in self.lines:
				line.parts = tuple(totals.get(line.code, ()))
			self.order = [code for code, _parts in self.definition.totals]
			self.entries = [
				row for row in self.entries if row.line != QUANTITY
			]  # no template has a line for it
			return
		self.lines = [
			Line(code, _(label), parts, "total" if parts else "line", 0 if parts else 1)
			for code, label, parts in LINES
		]
		self.order = [line.code for line in self.lines if line.parts]
		# what the plan knows of a cell or an account is asked first, then what the actual knows
		self.known = {side: (defaultdict(set), defaultdict(set)) for side in (PLAN, ACTUAL)}
		self.commercial = set()
		for row in self.entries:
			if row.side not in self.known:
				continue
			line = self.line_of_event(row)
			if row.event == "COMMERCIAL_DISCOUNT" and row.side == PLAN:
				self.commercial.add(row.account)
			if line:
				cells, accounts = self.known[row.side]
				cells[row.account, row.original_cost_center].add(line)
				accounts[row.account].add(line)

	def classify(self):
		"""Beside a plan, both sides are put on the lines the plan was published with, or both on those of today. The
		rows read are not changed anywhere else. (definition, None) of the published statement, or None."""
		f = self.filters
		if not self.plan:
			return None
		release = self.plan["release_id"]
		if f.classification == CURRENT:
			self.classify_plan_today(release)
			return None
		published, reason = capabilities.published_classification(f.company, release)
		if published and f.template and f.template != published.definition.name:
			published, reason = (
				None,
				_("{0} was published with another template than {1}").format(release, f.template),
			)
		if reason:
			self.note(
				"WARNING",
				_("The actual amounts are on the lines of today's mapping: {0}").format(reason),
			)
		if not published:
			return None
		later = set()
		for row in self.entries:
			if row.side == PLAN or not row.account:
				continue
			row.statement_line = published.resolve(row.account, row.original_cost_center).code
			if published.is_later(row.account, row.original_cost_center):
				later.add(f"{row.account}, {row.original_cost_center or _('no cost center')}")
		self.note("INFO", _("The plan and the actual are on the lines as published by {0}.").format(release))
		if later:
			self.note(
				"WARNING",
				_("Made after the plan was approved, so without a line in it: {0}").format(first(later)),
			)
		return published.definition, None

	def classify_plan_today(self, release):
		mapping, reason = capabilities.statement_mapping(self.filters.company)
		if not mapping:
			return self.note("WARNING", _("The plan stays on the lines of its release: {0}").format(reason))
		moved = defaultdict(float)
		for row in self.entries:
			if row.side != PLAN or not row.account:
				continue
			code = mapping.resolve(row.account, row.original_cost_center).code
			if code != row.statement_line:
				center = row.original_cost_center or _("no cost center")
				moved[f"{row.account}, {center}: {row.statement_line} → {code}"] += row.amount
				row.statement_line = code
		self.note(
			"WARNING",
			_("Today's classification, not the one {0} was published with.").format(release)
			+ " "
			+ (
				_("These amounts of the plan are on another line than when it was published: {0}").format(
					first({f"{key}, {flt(amount, self.digits)}" for key, amount in moved.items()})
				)
				if moved
				else _("No amount of the plan changed its line.")
			),
		)

	def line_of_event(self, row):
		component = row.component or ""
		if row.event == "RETAINED" and component.endswith("_EXPENSE"):
			return FACTORY  # of a factory cost: what was kept out of the stock
		if row.event in ("SELLING_EXPENSE", "SELLING_SHARE", "RETAINED"):
			return OF_COST.get(component, SERVICE)
		return OF_EVENT.get(row.event)

	def line_of(self, row):
		if self.definition:
			code = row.statement_line
			if code in self.definition.by_code and code in self.definition.amount_codes:
				return code
			account = self.accounts.get(row.account)
			return self.definition.unclassified[
				"Income" if account and account.root_type == "Income" else "Expense"
			]
		line = self.class_of(
			row.account, row.original_cost_center, row.period_start or self.filters.from_date
		)
		if line != SALES:
			return line
		if row.event in OF_SALE:
			return OF_SALE[row.event]
		return COMMERCIAL if row.account in self.commercial else OTHER_SALES

	def class_of(self, account, center, when):
		key = account, center, str(when)[:7]
		known = self.classes.get(key)
		if known:
			return known
		details = self.policy.of(account, center, when) if account in self.accounts else frappe._dict()
		line = OF_COMPONENT.get(details.component)
		for side in (PLAN, ACTUAL):
			cells, accounts = self.known[side]
			for found in (cells.get((account, center)), accounts.get(account)):
				if not line and found and len(found) == 1:
					line = next(iter(found))
		if not line:
			line = (
				COGS
				if details.account_type == profitability.COGS
				else FACTORY
				if details.loading_component
				else OTHER_INCOME
				if details.root_type == "Income"
				else OTHER_EXPENSE
			)
			if line in (OTHER_INCOME, OTHER_EXPENSE):
				self.unsaid.add(account)
		self.classes[key] = line
		return line

	# the members

	def place(self):
		"""The line and the member of each amount. Amounts of other members than the ones asked for are left out."""
		self.classes, self.unsaid = {}, set()
		kept = []
		center = "original_cost_center" if self.filters.view == BEFORE else "receiving_cost_center"
		self.owned = {name for name in ("period", *CENTERS)}
		for row in self.entries:
			row.line = row.line or self.line_of(row)
			row.center = row[center] or row.original_cost_center
			row.center_group = self.groups.get(row.center)
			if self.dimensions and self.dimensions[0] == "period":
				row.period = self.period(row)
			if row.side == PLAN:
				self.owned |= {name for name in DIMENSIONS.values() if row.get(name)}
			if all(
				row.get(name) == value or (row.side == PLAN and not row.get(name))
				for name, value in self.fixed
			):
				kept.append(row)
		self.entries = kept
		if self.unsaid:
			names = sorted(self.unsaid)
			self.note(
				"INFO",
				_(
					"The Profitability Component of these accounts is blank, so they are under Other Income or Other Expenses, below the operating profit: {0}"
				).format(", ".join(names[:10]) + (" …" if len(names) > 10 else "")),
			)
		if self.plan:
			for name in [*(name for name, _value in self.fixed), *self.by]:
				if name not in self.owned:
					self.note(
						"WARNING",
						_("The plan does not say the {0}: it is compared in the totals only").format(
							_(CHOICES[name])
						),
					)

	def period(self, row):
		month = getdate(row.period_start)
		if row.side == LAST_YEAR:
			month = getdate(add_years(month, 1))
		if self.filters.periodicity == "Quarterly":
			month = month.replace(month=(month.month - 1) // 3 * 3 + 1)
		return month

	def fold(self):
		"""A dimension with too many members keeps the largest; the rest share one member."""
		self.large = {}
		for number, name in enumerate(self.by):
			sizes = defaultdict(float)
			for row in self.entries:
				if row.get(name) and row.line != QUANTITY:
					sizes[row[name]] += abs(row.amount)
			width = WIDTH[len(self.by)][number]
			if len(sizes) <= width:
				continue
			self.large[name] = set(sorted(sizes, key=lambda value: (-sizes[value], value))[: width - 1])
			self.note(
				"INFO",
				_("{0} members of {1} share the column Others. The totals have them all.").format(
					len(sizes) - width + 1, _(CHOICES[name])
				),
			)

	def keys(self, row, center=None):
		"""The members an amount belongs to: its own and the ones that hold it, up to the whole. center: instead of
		the row's own."""
		values = []
		for name in self.dimensions:
			value = row.get(name) or None
			if center and name in CENTERS:
				value = center if name == "center" else self.groups.get(center)
			if value and name in self.large and value not in self.large[name]:
				value = OTHERS
			values.append(value)
		return [tuple(values[:size]) for size in range(len(values) + 1)]

	def add_up(self):
		sums = {side: defaultdict(lambda: defaultdict(float)) for side in SIDES}
		opened = defaultdict(lambda: {side: defaultdict(float) for side in SIDES})
		# line: planned members with a value the plan does not say; None for one of the members asked for
		self.partly = defaultdict(set)
		self.undecided = defaultdict(set)  # line: where a cost of the plan was given to items only in part
		bridged = self.filters.view != BEFORE and set(self.by) & set(CENTERS) and not self.definition
		units = defaultdict(set)
		opened_lines = {row.line for row in self.entries if row.parts}
		for row in self.entries:
			keys = self.keys(row)
			row.member = keys[-1]
			if row.side == PLAN and any(not row.get(name) for name, _value in self.fixed):
				# the plan does not say whether it is of the member asked for, so it is not in that member's sums
				for code in (row.line, *BRIDGED):
					self.partly[code].add(None)
				if self.is_undecided(row):
					self.undecided[row.line].add(None)
				continue
			for key in keys:
				sums[row.side][row.line][key] += row.amount
				if row.side == PLAN and None in key:
					self.partly[row.line].add(key)
					if self.is_undecided(row):
						self.undecided[row.line].add(key)
			if row.line == QUANTITY:
				for key in keys:
					units[key].add(row.uom)
				continue
			if row.line in opened_lines:
				self.open_cost(row, keys, opened)
			if bridged:
				for before, after in zip(self.keys(row, row.original_cost_center), keys, strict=True):
					sums[row.side]["BEFORE"][before] += row.amount
					if before != after:
						sums[row.side]["OUT"][before] -= row.amount
						sums[row.side]["IN"][after] += row.amount
		self.members = self.sort(
			{key for side in sums.values() for line in side.values() for key in line} | {()}
		)
		if not self.definition:
			self.lines.insert(0, Line(QUANTITY, _("Net Quantity"), kind="quantity"))
		self.fill(self.lines, sums)
		if not self.definition:
			self.leave_mixed_units(units)
		self.total_up(self.lines, self.order)
		self.insert_parts(opened)
		if self.definition:
			self.hide()
		self.bridge = []
		if bridged:
			self.bridge = [
				Line(code, _(label), parts, "total" if parts else "line", 0 if parts else 1)
				for code, label, parts in BRIDGE
			]
			self.fill(self.bridge, sums)
			self.total_up(self.bridge, [line.code for line in self.bridge if line.parts])

	def hide(self):
		"""The lines that the template gives no row, as in Financial Budget's own statement: one for the details only,
		and one that hides at zero when no member and no side has anything on it."""
		for line in self.lines:
			row = self.definition.by_code[line.code.split("|")[0]]
			if row.kind in ("heading", "ratio"):
				continue
			line.hidden = bool(row.detail_only) or (
				bool(row.line_type == "System" or row.hide_if_zero)
				and not any(amount for cell in line.cells.values() for amount in cell.values())
			)

	def unplanned(self, line, member):
		"""Whether the plan does not say this member. A ratio can also be empty for having nothing to divide by."""
		codes = line.ratio or (line.code,)
		lines = [one for one in self.lines if one.code in codes] or [line]
		return any(one.cells.get(member) and one.cells[member][PLAN] is None for one in lines)

	def leave_mixed_units(self, units):
		"""Boxes and kilograms have no sum."""
		mixed = [member for member in self.members if len(units[member]) > 1]
		for member in mixed:
			self.lines[0].cells[member] = dict.fromkeys(SIDES)
		if mixed:
			self.note("INFO", _("Quantities of items with different stock units are not added up"))

	def add_stock(self):
		"""What the stock held at both ends and how it got there, for the whole and for the items. A stock belongs to
		no customer, channel or cost center, so such a member has none."""
		of_item = defaultdict(lambda: defaultdict(set))
		for row in self.entries:
			if row.item_code:
				for name in OF_ITEM:
					if row.get(name):
						of_item[row.item_code][name].add(row[name])
		for row in self.stock_rows:
			for name in OF_ITEM[1:]:
				known = of_item[row.item_code][name]
				row[name] = row.get(name) or (next(iter(known)) if len(known) == 1 else None)
			if "period" in self.dimensions:
				row.period = self.period(row)
		settled = any(row.event == "STOCK_SETTLEMENT" for row in self.stock_rows)
		self.stock = [Line("STOCK", _("Stock of the Items"), kind="heading")]
		for suffix, kind, measure in (("", "stock", "source_amount"), ("_QTY", "stock_quantity", "qty")):
			lines = {
				code: Line(
					f"{code}{suffix}", _(label) if kind == "stock" else _("{0}, Quantity").format(_(label))
				)
				for code, label, _event in STOCK
				if code != "STOCK_SETTLED" or (settled and kind == "stock")
			}
			for member in self.members:
				sides = {side: self.stock_of(side, member, measure) for side in (PLAN, ACTUAL)}
				for code, line in lines.items():
					line.kind, line.indent = kind, 1
					line.cells[member] = {
						**{side: found and found[code] for side, found in sides.items()},
						LAST_YEAR: None,
					}
			self.stock += lines.values()

	def stock_of(self, side, member, measure):
		"""{code: amount} or None where a stock cannot be told. The opening is that of an item's first month here and
		the closing that of its last."""
		wanted = dict(zip(self.dimensions, member, strict=False))
		names = {name for name in wanted if name != "period"} | {name for name, _value in self.fixed}
		if names - set(OF_ITEM) or (side == PLAN and not self.plan):
			return None
		if any(value in (None, OTHERS) for value in wanted.values()):
			return None

		def mine(row):
			return (
				row.side == side
				and all(row.get(name) == value for name, value in wanted.items())
				and all(row.get(name) == value for name, value in self.fixed)
			)

		rows = [row for row in self.stock_rows if mine(row)]
		if not rows and side == PLAN:
			return None
		if measure == "qty" and len({row.uom for row in rows}) > 1:
			return None
		digits = self.digits if measure == "source_amount" else 6
		ends = defaultdict(dict)
		out = dict.fromkeys((code for code, _label, _event in STOCK), 0.0)
		for row in rows:
			if row.event == "PRODUCTION":
				out["STOCK_PRODUCTION"] += flt(row[measure])
			elif row.event == "STOCK_SETTLEMENT":
				out["STOCK_SETTLED"] += flt(row[measure])
			else:
				ends[row.event, row.item_code][getdate(row.period_start)] = flt(row[measure])
		for (event, _item), months in ends.items():
			opening = event == "OPENING_STOCK"
			out["STOCK_OPENING" if opening else "STOCK_CLOSING"] += months[(min if opening else max)(months)]
		items = {row.item_code for row in rows}
		for row in self.entries:
			if row.side != side or row.item_code not in items:
				continue
			if row.period != wanted.get("period", row.period):
				continue
			if measure == "qty" and row.line == QUANTITY:
				out["STOCK_SOLD"] -= row.amount
			elif (
				measure != "qty"
				and row.event in ("COGS", "COGS_SALE")
				# the share of the goods sold in a settlement was a cost of the month: it was never in the stock
				and not (row.component or "").endswith("_SETTLEMENT")
			):
				out["STOCK_SOLD"] += row.amount
		known = ("STOCK_OPENING", "STOCK_PRODUCTION", "STOCK_SOLD", "STOCK_SETTLED")
		out["STOCK_OTHER"] = out["STOCK_CLOSING"] - sum(out[code] for code in known)
		return {code: flt(amount, digits) + 0.0 for code, amount in out.items()}

	def fill(self, lines, sums):
		for line in lines:
			if line.kind in ("line", "quantity"):
				for member in self.members:
					line.cells[member] = self.cell(line.code, member, sums)

	def cell(self, code, member, sums):
		actual = sums[ACTUAL][code].get(member)
		plan = None
		if self.plan:
			plan = sums[PLAN][code].get(member)
			if self.is_unsaid(code, member, plan, actual):
				plan = None
			else:
				plan = flt(plan, self.digits)
		return {
			PLAN: plan,
			ACTUAL: flt(actual, self.digits),
			LAST_YEAR: flt(sums[LAST_YEAR][code].get(member), self.digits)
			if cint(self.filters.show_last_year)
			else None,
		}

	def is_unsaid(self, code, member, plan, actual):
		"""Whether the plan cannot tell this member's amount, which is not a plan of nothing."""
		if any(name not in self.owned for name in self.dimensions[: len(member)]):
			return True
		if any(name not in self.owned for name, _value in self.fixed):
			return True
		if self.may_have(self.undecided[code], member):
			return True  # its share, if it has one, is not known to be all of it
		if plan is not None or not actual:
			return False
		return self.may_have(self.partly[code], member)

	@staticmethod
	def may_have(keys, member):
		"""Whether an amount that does not name its member, under one of these keys, could be of this one."""
		return None in keys or any(
			len(key) == len(member)
			and all(known in (None, value) for known, value in zip(key, member, strict=True))
			for key in keys
			if key is not None and key != member
		)

	@staticmethod
	def is_undecided(row):
		"""A part of a factory cost of the plan that is neither given to an item nor kept with a reason."""
		return row.event == "RETAINED" and row.coverage == UNDECIDED

	def total_up(self, lines, order):
		"""A total with a part whose plan is unknown has no plan either: a smaller one would be believed."""
		by_code = {line.code: line for line in lines}
		for code in order:
			line = by_code[code]
			for member in self.members:
				cells = [by_code[part].cells[member] for part in line.parts]
				line.cells[member] = {
					side: None
					if any(cell[side] is None for cell in cells)
					else flt(sum(cell[side] for cell in cells), self.digits)
					for side in SIDES
				}
		for line in lines:
			if line.kind != "ratio":
				continue
			top, bottom = (by_code[code] for code in line.ratio)
			# in the signs the template shows, where a cost is positive
			sign = self.definition.by_code[top.code].display * self.definition.by_code[bottom.code].display
			for member in self.members:
				line.cells[member] = {
					side: sign * top.cells[member][side] / bottom.cells[member][side] * 100
					if bottom.cells[member][side] and top.cells[member][side] is not None
					else None
					for side in SIDES
				}

	# the cost of goods sold, opened

	def open_cost(self, row, keys, opened):
		"""The parts of the cost, in the proportion of the amount whose parts are known. An amount without parts on the
		same line is one that is not detailed."""
		parts = row.parts or []
		whole = sum(amount for _name, amount in parts)
		left = row.amount
		for name, amount in parts if whole else ():
			share = row.amount * amount / whole
			left -= share
			for key in keys:
				opened[row.line, name or NOT_DETAILED][row.side][key] += share
		if abs(left) > 1e-9:
			for key in keys:
				opened[row.line, NOT_DETAILED][row.side][key] += left

	def insert_parts(self, opened):
		names = defaultdict(list)
		for code, name in opened:
			names[code].append(name)
		lines = []
		for line in self.lines:
			known = sorted(names.get(line.code, ()), key=lambda name: (name == NOT_DETAILED, part_name(name)))
			parts = [
				Line(
					f"{line.code}|{name}",
					part_name(name),
					kind="part",
					indent=line.indent + 1,
					display=line.display,
				)
				for name in known
			]
			for member in self.members:
				for part, name in zip(parts, known, strict=True):
					sums = opened[line.code, name]
					part.cells[member] = {
						# a part the plan leaves out of a cost it planned is a plan of nothing
						PLAN: None
						if line.cells[member][PLAN] is None
						else flt(sums[PLAN].get(member), self.digits),
						ACTUAL: flt(sums[ACTUAL].get(member), self.digits),
						LAST_YEAR: None,
					}
				self.round_parts(line, parts, member)
			lines += [line, *parts]
		self.lines = lines

	def round_parts(self, line, parts, member):
		"""The cents that rounding leaves go to the largest part, so the parts add up to the cost."""
		for side in (PLAN, ACTUAL):
			if parts and line.cells[member][side] is not None:
				largest = max(parts, key=lambda part: abs(part.cells[member][side]))
				left = line.cells[member][side] - sum(part.cells[member][side] for part in parts)
				largest.cells[member][side] = flt(largest.cells[member][side] + left, self.digits)

	def sort(self, members):
		"""In order, what belongs to none last, and the total of a group after its members. A total of one member is
		left out, unless it is as far as the plan goes."""

		def position(member):
			return [*((0, value is None, str(value or "")) for value in member), (1,)]

		children = defaultdict(int)
		for member in members:
			if member:
				children[member[:-1]] += 1
		size = len(self.dimensions)
		return [
			member
			for member in sorted(members, key=position)
			if len(member) in (0, size)
			or children[member] > 1
			or (self.plan and self.dimensions[len(member)] not in self.owned)
		]


def first(names, shown=10):
	names = sorted(names)
	return "; ".join(names[:shown]) + (" …" if len(names) > shown else "")


def part_name(code):
	"""What a component is called in the language of the reader."""
	for end, text in (
		("_EXPENSE", _("{0}, Expense")),
		("_ABSORBED", _("{0}, Loaded on Goods")),
		("_SETTLEMENT", _("{0}, Settled")),
	):
		if code.endswith(end):
			kind = code.removesuffix(end)
			return text.format(_("Not Identified") if kind == NOT_DETAILED else part_name(kind))
	return _(NAMES.get(code) or frappe.unscrub(code.lower()))


def label(member, dimensions):
	"""What a column is called."""
	if not member:
		return _("Total")
	out = []
	for name, value in zip(dimensions, member, strict=False):
		if value is None:
			out.append(_("Not Attributed"))
		elif value == OTHERS:
			out.append(_("Others"))
		elif name == "period":
			out.append(formatdate(value, "MMM YYYY"))
		else:
			out.append(str(value))
	if len(member) < len(dimensions):
		out.append(_("Total"))
	return " · ".join(out)


def variance(cell):
	"""(actual less plan, its percentage of the plan) or None where the plan does not say."""
	if cell[PLAN] is None or cell[ACTUAL] is None:
		return None, None
	difference = cell[ACTUAL] - cell[PLAN]
	return difference, difference / abs(cell[PLAN]) * 100 if abs(cell[PLAN]) > 0.004 else None


def favourable(cell):
	"""1 where the difference from the plan is better for the profit, 0 where it is worse, else None. It is asked of the
	effects on profit: the sign of the amount shown does not say it."""
	difference, _percent = variance(cell)
	return None if difference is None or abs(difference) <= 0.004 else int(difference > 0)
