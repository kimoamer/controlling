"""The actual result of a period for the other apps and for the comparison report, in the shape agreed as epm.v1.

Called on the server only, with the rights of the user. It reads the ledger and the applied allocation runs, posts
nothing, and needs neither Financial Budget nor Revenue Budget: without a statement mapping `statement_line` is blank.

Rows carry the effect on profit: income is positive, cost is negative.

- POSTING: a ledger entry, or the part of it that belongs to one row of its own document, for ERPNext merges the
  rows of an invoice that share an account and a cost center. A sale is its price before discount and its discount,
  as the plan has it, whose sum is the ledger's. All postings add up to the ledger.
- ATTRIBUTION: whose a posting is, by a link to a sale or by an applied run. Never add it to its posting.
- COMPONENT: what the goods sold were made of, adding up to their posting.
- DRIVER: the quantity of a sale, and on request what the stock of an item held and what was made of it. It has no
  effect on profit and is never added to money; `source_amount` is the value of the stock.

In the view ORIGINAL the postings are the result and the others explain them. In the view AFTER every posting that
was divided is replaced by its shares and by what is left of it, once; one that was not divided stays as it is.

The names of events, components, statuses and severities are those Revenue Budget uses for the plan. OTHER and
SALES_OTHER are of the ledger alone: what no setting describes, and sales posted without the row of an invoice.

A Production Cost Settlement adds, only where there is one: the event SETTLEMENT, what its documents took off the cost of
production; components that end with _SETTLEMENT, such as GAS_SETTLEMENT, what it found of that cost to belong to goods.
That of the goods sold is an ATTRIBUTION of the posting that holds it, with the event COGS_SALE, the sale and no quantity;
that of the goods left is in their cost of goods sold when they are sold. In the stock, STOCK_SETTLEMENT is by how much
the settlement changed its value: it is neither production nor quantity."""

import hashlib
from collections import defaultdict
from fractions import Fraction

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt, formatdate, getdate

from controlling import (
	capabilities,
	channels,
	classification,
	cogs,
	coverage,
	production,
	profitability,
	retained,
	settled,
	stock,
)
from controlling.allocation import COST_CENTER, apportion
from controlling.permissions import permitted

SCHEMA = "epm.v1"
ORIGINAL, AFTER = VIEWS = ("ORIGINAL", "AFTER")
POSTING, ATTRIBUTION, COMPONENT, DRIVER = "POSTING", "ATTRIBUTION", "COMPONENT", "DRIVER"
ERROR, WARNING = "ERROR", "WARNING"
ENVELOPE = (
	"schema_version",
	"company",
	"period_start",
	"period_end",
	"fiscal_year",
	"currency",
	"precision",
	"view",
	"finance_book",
	"include_default_book_entries",
	"release_id",
	"manifest",
	"policy_id",
	"mapping_revision",
	"classification_version",
	"fingerprint",
	"status",
	"rows",
	"issues",
)
ROW = (
	"source_key",
	"parent_key",
	"root_key",
	"layer",
	"event",
	"source_doctype",
	"source_name",
	"source_row_id",
	"revision",
	"period_start",
	"account",
	"original_cost_center",
	"receiving_cost_center",
	"product_cost_center",
	"sales_channel",
	"item_code",
	"item_group",
	"brand",
	"customer",
	"customer_group",
	"territory",
	"sales_person",
	"sales_row_id",
	"qty",
	"uom",
	"source_currency",
	"source_amount",
	"exchange_rate",
	"signed_base_amount",
	"statement_line",
	"allocation_ref",
	"coverage",
	"reason",
	"component",
	# of the actual only
	"posting_date",
	"gl_entry",
	"stock_ledger_entry",
	"manufacturing_document",
	"batch_no",
	"issued_batch_no",
	"cost_source",
)
NOTES = ("reason",)  # written in the language of the reader, so not in the fingerprint
# since 0.13.0, of a COMPONENT row: batch_no is the batch whose cost it is, these are the batches that left the stock and
# whether the cost came from one source. In the fingerprint only where they say something: other answers keep theirs
LATER = ("issued_batch_no", "cost_source")
OF_SALE = ("sales_channel", "item_code", "item_group", "brand", "customer", "customer_group", "territory")
EVENTS = {
	profitability.SALES: "SALES_OTHER",
	profitability.COGS: "COGS",
	profitability.FREIGHT: "SELLING_EXPENSE",
	profitability.COMMISSION: "SELLING_EXPENSE",
	profitability.SERVICE: "SELLING_EXPENSE",
	profitability.OTHER: "ADMINISTRATION",
	profitability.SETTLED: "COGS",
}
OF_SHARE = {
	"COGS": "COGS_SALE",
	"SELLING_EXPENSE": "SELLING_SHARE",
}  # the others keep the name of their posting
CODES = {  # what a component is called here: in every app
	cogs.RAW: "RAW",
	"Packaging": "PACK",
	"Labour": "LABOR",
	"Electricity": "POWER",
	"Depreciation": "DEP",
	cogs.PURCHASED: "PURCHASED",
	cogs.UNIDENTIFIED: "UNIDENTIFIED",
	profitability.SERVICE: "SERVICE",
	profitability.OTHER: None,
	profitability.SALES: None,
	profitability.COGS: None,
}
# coverage of a row
COMPLETE, NOT_ATTRIBUTED, DIVIDED, UNALLOCATED, BY_VALUE, NO_ITEM, UNIDENTIFIED = (
	"COMPLETE",
	"NOT_ATTRIBUTED",
	"DIVIDED",
	"UNALLOCATED",
	"BY_NET_AMOUNT",
	"NO_ITEM",
	"UNIDENTIFIED",
)
COVERAGE = {
	profitability.VALUE: BY_VALUE,
	profitability.CUSTOMER_ONLY: NO_ITEM,
}


def read_actual(
	company,
	period_start,
	period_end,
	*,
	view=ORIGINAL,
	finance_book=None,
	include_default_book_entries=True,
	run_ids=None,
	components=False,
	stocks=False,
):
	"""stocks: also the opening stock, the production and the closing stock of the items sold and made, by month.

	components: also what the goods sold were made of, as COMPONENT rows of the view ORIGINAL. It follows the
	stock ledger of the items sold from its beginning, so it is read only when asked for.

	run_ids: None for every applied run the user may read; a list for those only, each of which must be an applied
	run of the company inside the period. An empty list is no run at all.

	status: COMPLETE, EMPTY when nothing was posted, or PARTIAL when part of what was asked is hidden or cannot be
	proven, and `issues` says which. `retained` lists the cost an approved decision leaves on its cost center: it is in
	the rows as any cost there, and is no issue. `allocations` lists what each run took from an account and a cost center beside what it gave of it."""
	if view not in VIEWS:
		frappe.throw(_("Unknown view {0}").format(view))
	period_start, period_end = getdate(period_start), getdate(period_end)
	reader = read_both(
		company,
		period_start,
		period_end,
		finance_book,
		include_default_book_entries,
		run_ids,
		components,
		stocks,
	)
	rows = reader.rows if view == ORIGINAL else reader.after
	issues = reader.issues_of(view)
	envelope = dict.fromkeys(ENVELOPE)
	envelope.update(
		schema_version=SCHEMA,
		company=company,
		period_start=cstr(period_start),
		period_end=cstr(period_end),
		fiscal_year=reader.fiscal_year(),
		currency=reader.data.currency,
		precision=reader.digits,
		view=view,
		finance_book=finance_book,
		include_default_book_entries=include_default_book_entries,
		manifest={"runs": reader.runs},
		policy_id=", ".join(sorted({run["cycle"] for run in reader.runs})) or None,
		mapping_revision=reader.data.mapping_version,
		classification_version=reader.policy.version,
		status=reader.status(issues),
		rows=rows,
		issues=issues,
		allocations=reader.allocations,
		retained=reader.retained(),
	)
	envelope["fingerprint"] = fingerprint([company, view, envelope["mapping_revision"], reader.runs], rows)
	return envelope


def read_both(
	company,
	period_start,
	period_end,
	finance_book=None,
	include_default_book_entries=True,
	run_ids=None,
	components=False,
	stocks=False,
):
	"""An Actual with `rows` of the view ORIGINAL and `after` of the view AFTER, from one reading."""
	frappe.has_permission("Company", "read", company, throw=True)
	reader = Actual(
		company,
		getdate(period_start),
		getdate(period_end),
		finance_book,
		include_default_book_entries,
		components,
	)
	reader.choose(run_ids)
	reader.read()
	if stocks:
		reader.add_stocks()
	return reader


def fingerprint(head, rows):
	"""The same for the same rows in any order, and in any language."""
	fields = [f for f in ROW if f not in (*NOTES, *LATER)]
	body = sorted(
		[
			*(f"{row[f]:.9f}" if isinstance(row[f], float) else cstr(row[f]) for f in fields),
			*(f"{f}={row[f]}" for f in LATER if row.get(f)),
		]
		for row in rows
	)
	return hashlib.sha256(frappe.as_json([head, body], indent=None).encode()).hexdigest()


def code(component):
	"""The name of a component in the contract, the same in every language."""
	if not component:
		return None
	if component.endswith(settled.PART):
		return f"{code(component.removesuffix(settled.PART))}_SETTLEMENT"
	return CODES[component] if component in CODES else frappe.scrub(component).upper()


class Actual:
	def __init__(self, company, start, end, finance_book, include_default, components=False):
		self.components = components
		self.filters = frappe._dict(
			company=company,
			from_date=start,
			to_date=end,
			finance_book=finance_book,
			include_default_book_entries=cint(include_default),
			statement=coverage.PL,
			own_customers=1,
			mapping=1,
			runs=None,
		)
		self.digits = coverage.currency_precision(
			frappe.get_cached_value("Company", company, "default_currency")
		)
		self.rows, self.after, self.issues, self.runs, self.allocations = [], [], [], [], []

	def status(self, issues=None):
		if any(issue["severity"] == ERROR for issue in (self.issues if issues is None else issues)):
			return "PARTIAL"
		return "COMPLETE" if self.rows else "EMPTY"

	def issue(self, name, severity, message, ref=None):
		self.issues.append(self.told(name, severity, message, ref))

	def told(self, name, severity, message, ref=None):
		return {
			"code": name,
			"severity": severity,
			"period_start": cstr(self.filters.from_date),
			"ref": ref,
			"message": message,
		}

	def issues_of(self, view):
		"""The ledger itself is whole, so its view has no issue of a cost another app divides as well. What was divided
		is not final then."""
		message = view == AFTER and capabilities.given_twice_note(
			self.filters.company, self.filters.from_date, self.filters.to_date
		)
		return [*self.issues, self.told("DOUBLE_ALLOCATION", ERROR, message)] if message else self.issues

	def retained(self):
		"""[{document, account, cost_center, amount, reason}] of the period. Nothing for whoever sees part of the ledger."""
		if self.data.restricted:
			return []
		return [
			{field: row[field] for field in ("document", "account", "cost_center", "amount", "reason")}
			for row in retained.of_period(self.filters.company, self.filters.from_date, self.filters.to_date)
		]

	def fiscal_year(self):
		"""The year that holds the whole period, None when it is of two."""
		from erpnext.accounts.utils import get_fiscal_years

		first, last = (
			{
				year[0]
				for year in get_fiscal_years(day, company=self.filters.company, verbose=0, boolean=True) or ()
			}
			for day in (self.filters.from_date, self.filters.to_date)
		)
		return min(first & last, default=None)

	def choose(self, run_ids):
		"""The runs asked for must be applied ones of this company, inside the period, that the user may read."""
		period = self.filters
		seen = {
			run.name: run
			for run in frappe.get_list(
				"Allocation Run",
				filters={
					"company": period.company,
					"docstatus": 1,
					"from_date": (">=", period.from_date),
					"to_date": ("<=", period.to_date),
				},
				fields=["name", "cycle", "fingerprint"],
				limit_page_length=0,
			)
		}
		if run_ids is not None:
			run_ids = set(run_ids)
			if wrong := sorted(run_ids - seen.keys(), key=str):
				frappe.throw(
					_(
						"Not an applied allocation run of {0} between {1} and {2} that you may read: {3}"
					).format(
						period.company,
						formatdate(period.from_date),
						formatdate(period.to_date),
						", ".join(map(cstr, wrong)),
					)
				)
			if others := sorted(seen.keys() - run_ids):
				self.issue(
					"PARTIAL_RUNS",
					"WARNING",
					_("Only some of the applied runs were asked for. Left out: {0}").format(
						", ".join(others)
					),
				)
			period.runs = run_ids
		self.seen = seen

	def read(self):
		self.data = data = coverage.read(self.filters)
		found = self.found = profitability.posted(self.filters, data)
		self.allowed = permitted()
		self.policy = classification.Policy(self.filters.company)
		self.loading = production.loading_credits(data.lines)
		self.loaded = self.loaded_parts(data.lines)
		self.statement = {(line.account, line.cost_center): line.statement_line for line in data.lines}
		# taken off sales already made, by a document of its own that a Sales Cost Link ties to them
		self.agreed = {
			part.gl_entry
			for part in found.parts
			if part.component == profitability.SALES
			and part.method in (profitability.LINKED, profitability.CUSTOMER_ONLY)
		}
		self.settling = settled.own_accounts(self.filters.company)
		self.hidden = 0
		self.trace_goods(found.parts)
		direct, shared = defaultdict(list), []
		for part in found.parts:
			if part.run:
				shared.append(part)
			else:
				direct[part.gl_entry].append(part)
		for line in data.lines:
			if self.units(line.amount):
				self.add_posting(line, direct.get(line.name, []), found.taken.get(line.name, 0.0))
		self.add_shares(shared)
		self.explain(shared)
		self.explain_goods_at_nothing()

	def units(self, amount):
		return round(flt(amount, self.digits) * 10**self.digits)

	def money(self, amount):
		return flt(amount, self.digits) + 0.0  # never -0.0

	# the ledger

	def add_posting(self, line, parts, taken):
		"""One ledger entry: a posting for each row of its own document, and one for the rest of it."""
		key = f"GL|{line.name}"
		own = [] if taken else [part for part in parts if part.method == profitability.ROW and part.row]
		for part in own:
			if self.sees(part):
				row = self.row(line, f"{key}|{part.row.name}", -part.amount, part)
				for one in self.split_price(row, part):
					self.rows.append(one)
					self.after.append(dict(one, receiving_cost_center=line.cost_center))
				self.add_quantity(row, part)
				self.add_components(row, part)
		rest = [part for part in parts if part not in own]
		if not rest and not taken:
			return
		whole = -line.amount + sum(part.amount for part in own)
		shares = [part for part in rest if part.row]
		hidden = [part for part in shares if not self.sees(part)]
		posting = self.row(line, key, whole)
		if not hidden:  # its amount would tell what the hidden share is
			if shares or taken:
				posting["coverage"] = DIVIDED
			if taken:
				posting["allocation_ref"] = self.runs_of(line)
			self.rows.append(posting)
		if not shares and not taken:
			if parts := self.loaded.get(line.name):
				self.rows.remove(posting)
				for one in self.split_loading(posting, parts):
					self.rows.append(one)
					self.after.append(dict(one, receiving_cost_center=line.cost_center))
				return
			self.after.append(dict(posting, receiving_cost_center=line.cost_center))
			return
		for number, part in enumerate(sorted(shares, key=lambda p: (p.row.name, p.amount)), 1):
			if not self.sees(part):
				continue
			row = self.row(line, f"{key}|{part.row.name}|{number}", -part.amount, part)
			center = sale_center(part.row)
			row.update(
				layer=ATTRIBUTION,
				event=OF_SHARE.get(row["event"], row["event"]),
				parent_key=key,
				root_key=key,
				receiving_cost_center=center or line.cost_center,
				reason=_(part.method),
			)
			self.rows.append(row)
			self.after.append(row)
			self.add_quantity(row, part)
			self.add_components(row, part)
		left = [part for part in rest if not part.row]
		if left:
			amount = -sum(part.amount for part in left)
			row = self.row(line, f"{key}|LEFT", amount)
			row.update(
				parent_key=key,
				root_key=key,
				receiving_cost_center=line.cost_center,
				coverage=UNALLOCATED,
			)
			self.after.append(row)

	def sees(self, part):
		if profitability.visible(part, self.allowed):
			return True
		self.hidden += 1
		return False

	def runs_of(self, line):
		return ", ".join(sorted(set(cstr(line.runs).split(",")) - {""})) or None

	def row(self, line, key, amount, part=None):
		account = self.policy.of_line(line)
		amount = self.money(amount)
		row = dict.fromkeys(ROW)
		foreign = line.transaction_currency and line.transaction_currency != self.data.currency
		whole = self.units(amount) == -self.units(line.amount)
		row.update(
			source_key=key,
			root_key=key,
			layer=POSTING,
			event=self.event(line, account, part),
			source_doctype=line.voucher_type,
			source_name=line.voucher_no,
			source_row_id=line.voucher_detail_no,
			period_start=cstr(getdate(line.posting_date).replace(day=1)),
			posting_date=cstr(line.posting_date),
			gl_entry=line.name,
			account=line.account,
			original_cost_center=line.cost_center,
			source_currency=line.transaction_currency or self.data.currency,
			# part of an entry in another currency has no amount of its own in it
			source_amount=(-flt(line.transaction_amount) + 0.0 if whole else None) if foreign else amount,
			exchange_rate=flt(line.transaction_exchange_rate) or None if foreign else 1.0,
			signed_base_amount=amount,
			statement_line=line.statement_line,
			component=code(
				(part.detail or part.component) if part else account.loading_component or account.component
			),
			coverage=NOT_ATTRIBUTED,
		)
		if part and part.row:
			sale = part.row
			row.update({field: part[field] for field in OF_SALE})
			row.update(
				source_row_id=row["source_row_id"] or sale.name,
				sales_row_id=sale.name,
				product_cost_center=sale_center(sale),
				coverage=COVERAGE.get(part.method, COMPLETE),
			)
		if row["event"] == "FACTORY_EXPENSE" and row["component"]:
			row["component"] += "_EXPENSE"
		return row

	def event(self, line, account, part=None):
		if line.name in self.loading:
			return "ABSORPTION"
		voucher = (line.voucher_type, line.voucher_no)
		if voucher in self.settling and not (part and part.row):
			return "COGS" if line.account == self.settling[voucher] else "SETTLEMENT"
		if account.loading_component and not (part and part.row):
			return "FACTORY_EXPENSE"
		component = part.component if part else account.component
		if component == profitability.SALES and line.name in self.agreed:
			return "COMMERCIAL_DISCOUNT"
		if component == profitability.SALES and part and part.row:
			return "SALES_RETURN" if part.row.is_return or part.amount > 0 else "SALES_GROSS"
		if component:
			return EVENTS[component]
		return (
			"SALES_OTHER"
			if account.root_type == "Income" and line.voucher_type == "Sales Invoice"
			else "OTHER"
		)

	def loaded_parts(self, lines):
		"""{entry: {component: units}} of the credits for cost loaded on goods, where their evidence says it. Of a
		stock entry with more than one such credit nobody says which part is on which."""
		credits = defaultdict(list)
		for line in lines:
			if line.name in self.loading:
				credits[line.voucher_no].append(line)
		cells, _rates = production.loading_cells(set(credits), self.filters.company) if credits else ({}, {})
		out = {}
		for voucher, (line, *others) in credits.items():
			if others:
				continue
			parts = defaultdict(int)
			for (_center, component), units in cells.get(voucher, {}).items():
				parts[component] += round(units)
			whole = -self.units(line.amount)
			parts[None] += whole - sum(parts.values())
			if whole > 0 and all(units >= 0 for units in parts.values()):
				out[line.name] = parts
		return out

	def split_loading(self, posting, parts):
		for component, units in sorted(parts.items(), key=lambda entry: str(entry[0])):
			if units:
				amount = self.money(units / 10**self.digits)
				name = f"{code(component) or 'UNIDENTIFIED'}_ABSORBED"
				yield dict(
					posting,
					source_key=f"{posting['source_key']}|{name}",
					root_key=f"{posting['source_key']}|{name}",
					component=name,
					signed_base_amount=amount,
					source_amount=amount,
				)

	def add_stocks(self):
		"""The stock of the items sold and made. It is the company's, so not for a user who sees a part of it."""
		if any(issue["code"] == "RESTRICTED" for issue in self.issues):
			return self.issue(
				"STOCK_RESTRICTED",
				WARNING,
				_("The stock is that of the whole company, and your user permissions limit this result"),
			)
		period = self.filters
		sold = {sale.item_code for sale in self.found.sales}
		found = stock.movements(period.company, period.from_date, period.to_date, sold)
		units = dict(
			frappe.get_all(
				"Item",
				{"name": ("in", list({item for item, _month in found}))},
				["name", "stock_uom"],
				as_list=True,
				limit=0,
			)
		)
		for (item, month), events in sorted(found.items()):
			for event, (qty, value) in events.items():
				key = f"STOCK|{item}|{month}|{event}"
				row = dict.fromkeys(ROW)
				row.update(
					source_key=key,
					root_key=key,
					layer=DRIVER,
					event=event,
					source_doctype="Item",
					source_name=item,
					period_start=cstr(month),
					item_code=item,
					qty=qty,
					uom=units.get(item),
					source_currency=self.data.currency,
					source_amount=self.money(value),
					component=event,
					coverage=COMPLETE,
				)
				self.rows.append(row)
				self.after.append(row)

	def split_price(self, sale, part):
		"""The price before discount and the discount of a sale. A return takes back its net price, as in the plan."""
		discount = self.money(part.discount) if part.qty and sale["event"] == "SALES_GROSS" else 0.0
		if not discount:
			return [sale]
		key = f"{sale['source_key']}|LINE_DISCOUNT"
		gross = self.money(sale["signed_base_amount"] + discount)
		home = (
			sale["source_currency"] == self.data.currency
		)  # the ledger has the net amount alone in another one
		return [
			dict(sale, signed_base_amount=gross, source_amount=gross if home else None),
			dict(
				sale,
				source_key=key,
				event="LINE_DISCOUNT",
				signed_base_amount=-discount,
				source_amount=-discount if home else None,
			),
		]

	def add_quantity(self, sale, part):
		"""The quantity of a sale, once, whatever costs are joined to it."""
		if not part.qty:
			return
		row = dict(
			sale,
			source_key=f"{sale['source_key']}|SALES_QTY",
			parent_key=None,
			root_key=sale["source_key"],
			layer=DRIVER,
			event="SALES_QTY",
			account=None,
			qty=part.qty,
			uom=part.stock_uom,
			source_amount=None,
			signed_base_amount=None,
			statement_line=None,
			coverage=COMPLETE,
		)
		self.rows.append(row)
		self.after.append(row)

	def trace_goods(self, parts):
		self.goods = None
		if not self.components:
			return
		items = {part.item_code for part in parts if part.component == profitability.COGS and part.row}
		try:
			self.goods = cogs.trace(self.filters.company, self.filters.to_date, items).sold
		except cogs.TooMany:
			self.issue(
				"NOT_TRACED",
				"WARNING",
				_(
					"The stock ledger of these items is too long to follow, so the cost of goods sold is not explained"
				),
			)

	def add_components(self, posting, part):
		"""What the goods of this entry were made of, adding up to the entry."""
		if self.components and part.component == profitability.SETTLED:
			self.rows.append(
				dict(
					posting,
					source_key=f"{posting['source_key']}|{posting['component']}",
					parent_key=posting["source_key"],
					layer=COMPONENT,
					event="COGS_COMPONENT",
					cost_source=part.settlement,
				)
			)
		if not self.components or part.component != profitability.COGS or part.method != profitability.ROW:
			return
		goods = (self.goods or {}).get(part.row.name) or frappe._dict(
			parts={}, entries=[], made_by=(), batch=(), of=()
		)
		source, batch, maker = cogs.source_of(goods)
		weights = {
			name: Fraction(str(round(abs(amount), 6)))
			for name, amount in goods.parts.items()
			if amount * part.amount > 0
		}
		value = sum(goods.parts.values())
		# an entry of another amount than the goods' is explained up to the goods' own
		units = self.units(part.amount)
		known = min(abs(units), abs(self.units(value))) * (1 if units > 0 else -1)
		shares = apportion(known, weights) if sum(weights.values()) else {}
		beyond = units - sum(shares.values())  # posted for the row, and of no goods that left
		shares[cogs.UNIDENTIFIED] = shares.get(cogs.UNIDENTIFIED, 0) + beyond
		for name, share in sorted(shares.items()):
			if not share:
				continue
			amount = self.money(-share / 10**self.digits)
			sure = not (beyond and name == cogs.UNIDENTIFIED)
			self.rows.append(
				dict(
					posting,
					source_key=f"{posting['source_key']}|{code(name)}",
					parent_key=posting["source_key"],
					layer=COMPONENT,
					event="COGS_COMPONENT",
					component=code(name),
					signed_base_amount=amount,
					source_amount=amount,
					qty=None,
					coverage=UNIDENTIFIED if name == cogs.UNIDENTIFIED else posting["coverage"],
					stock_ledger_entry=", ".join(sorted(goods.entries)) or None,
					manufacturing_document=maker if sure else None,
					batch_no=batch if sure else None,
					issued_batch_no=", ".join(sorted(goods.batch)) or None,
					cost_source=source if sure else cogs.UNPROVEN,
				)
			)

	# the applied runs

	def add_shares(self, parts):
		"""What each beneficiary ended with. A center that passed its share on ends with nothing."""
		centers = defaultdict(set)
		for sale in self.found.sales:
			center = sale_center(sale)
			for customer in (sale.customer, None):
				for channel in (sale.sales_channel, None):
					centers[sale.item_code, customer, channel].add(center)
		ended = {}
		for part in parts:
			key = (
				part.run,
				part.account,
				part.origin_cost_center,
				part.cost_center,
				*(part[f] for f in ("holder_type", "holder", "customer", "sales_channel")),
			)
			if key in ended:
				ended[key].units += part.units
			else:
				ended[key] = frappe._dict(part)
		for key, part in sorted(ended.items(), key=lambda entry: str(entry[0])):
			if not part.units or not self.sees(part):
				continue
			run, account, origin = key[:3]
			pool = f"RUN|{run}|{account}|{origin or ''}"
			known = (
				centers.get((part.item_code, part.customer, part.sales_channel), ()) if part.item_code else ()
			)
			product = next(iter(known)) if len(known) == 1 else None
			line = frappe._dict(
				name=None,
				amount=0,
				posting_date=part.posting_date,
				voucher_type="Allocation Run",
				voucher_no=run,
				account=account,
				cost_center=origin,
				statement_line=self.statement.get((account, origin)),
			)
			row = self.row(
				line, "|".join(["RUN", *(cstr(value) for value in key)]), -part.units / 10**self.digits
			)
			row.update({field: part[field] for field in OF_SALE})
			row.update(
				layer=ATTRIBUTION,
				event=OF_SHARE.get(row["event"], row["event"]),
				parent_key=pool,
				root_key=pool,
				allocation_ref=run,
				component=code(part.component) or row["component"],
				product_cost_center=product,
				receiving_cost_center=part.cost_center
				if part.holder_type == COST_CENTER
				else product or part.cost_center,
				coverage=COMPLETE
				if part.holder_type == COST_CENTER or (part.item_code and product)
				else (NOT_ATTRIBUTED if part.item_code else NO_ITEM if part.customer else COMPLETE),
			)
			if part.item_code and not product:
				row["reason"] = _("The item was not sold from one cost center in the period")
			self.rows.append(row)
			self.after.append(row)

	def explain(self, shared):
		"""Every amount a run took has its shares, and what is hidden, left out or missing is said."""
		data, found = self.data, self.found
		restricted = bool(data.restricted or found.restricted or self.hidden)
		pools = defaultdict(lambda: {"taken": 0, "given": 0, "entries": []})
		for part in shared:
			pools[part.run, part.account, part.origin_cost_center]["given"] += part.units
		for move in found.moves:
			if move.gl_entry:
				pool = pools[move.allocation_run, move.account, move.origin_cost_center]
				pool["taken"] -= self.units(move.amount)
				pool["entries"].append(move.gl_entry)
		used = {part.run for part in shared}
		self.runs = [
			{"name": run.name, "cycle": run.cycle, "fingerprint": run.fingerprint}
			for run in sorted(self.seen.values(), key=lambda run: run.name)
			if run.name in used
		]
		if restricted:  # totals would tell what the user may not see
			self.issue(
				"RESTRICTED",
				"ERROR",
				_("Your user permissions limit this result; it is not the whole company."),
			)
		else:
			self.reconcile(pools)
		for name, severity, names, message in (
			(
				"CHANGED_RUNS",
				"ERROR",
				data.changed_runs,
				_(
					"These runs were omitted because their ledger entries changed. Reverse and repeat them. {0}"
				),
			),
			(
				"CONFLICTING_RUNS",
				"ERROR",
				found.conflicts,
				_("Runs omitted because they overlap direct sales costs. Review and reverse if needed: {0}."),
			),
			(
				"CUT_RUNS",
				"WARNING",
				found.cut_runs,
				_("Not included, their period is only partly inside this one: {0}."),
			),
			(
				"OTHER_BOOK",
				"WARNING",
				found.other_book,
				_("Runs left out because they allocated entries of a finance book not shown here: {0}."),
			),
		):
			if names:
				self.issue(name, severity, message.format(", ".join(names)))
		self.explain_mapping()
		self.explain_channels()

	def reconcile(self, pools):
		unit = 10**self.digits
		for (run, account, center), pool in sorted(pools.items(), key=lambda entry: str(entry[0])):
			difference = pool["taken"] - pool["given"]
			self.allocations.append(
				{
					"run": run,
					"account": account,
					"original_cost_center": center,
					"taken": pool["taken"] / unit,
					"given": pool["given"] / unit,
					"difference": difference / unit,
					"gl_entries": sorted(set(pool["entries"])),
				}
			)
			if difference:
				self.issue(
					"UNEXPLAINED",
					"ERROR",
					_("{0} took {1} from {2} on {3} and gave {4}").format(
						run, pool["taken"] / unit, account, center, pool["given"] / unit
					),
					run,
				)

	def explain_goods_at_nothing(self):
		"""The ledger agrees with itself, and still lacks the cost of goods that left at no value."""
		message = profitability.goods_at_nothing(self.filters)
		if message:
			self.issue("ZERO_COST", ERROR, message)

	def explain_mapping(self):
		if not self.data.mapped:
			return self.issue(
				"NO_MAPPING", "WARNING", _("Statement lines are blank: {0}").format(self.data.mapping_note)
			)
		missing = {
			line.account for line in self.data.lines if {"MAP_MISSING", "MAP_CONFLICT"} & set(line.reasons)
		}
		if missing:
			self.issue(
				"UNMAPPED",
				"WARNING",
				_("Accounts without one statement line, shown as unclassified: {0}").format(
					", ".join(sorted(missing))
				),
			)

	def explain_channels(self):
		rows = [
			sale
			for sale in self.found.sales
			if sale.doctype == "Sales Invoice" and profitability.visible(sale, self.allowed)
		]
		if not rows:
			return
		known = channels.coverage(rows)
		if known.named < known.rows:
			self.issue(
				"CHANNEL_MISSING",
				"WARNING",
				_("{0} of {1} sales rows name their channel, {2}% of the net value").format(
					known.named,
					known.rows,
					flt(known.named_value / known.value * 100, 1) if known.value else 0,
				),
			)


def sale_center(sale):
	"""The cost center on the row of the sale: its product line. A return has that of the row it returns."""
	return (
		sale.original_cost_center if sale.is_return and sale.original_cost_center else sale.sales_cost_center
	)
