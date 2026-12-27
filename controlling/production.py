"""Cost of production orders. Reads only: it posts nothing, values nothing again and stores nothing.

What an order cost comes from its own documents: the stock ledger of its stock entries, the time on its job
cards at the rate ERPNext charged, and the operating cost its stock entries loaded on the goods. Those are then
compared with the stock and the general ledger, and with the standard:

- an order still open has cost in process: materials not used up and operations not loaded yet;
- a finished order has differences against the standard for its good quantity. Before that they would mix work
  done ahead with waste.

Departments are compared by capacity: the approved hourly price against the ledger of the period.
"""

from collections import defaultdict
from fractions import Fraction
from heapq import heappop, heappush
from math import floor

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, getdate

from controlling import classification, coverage, loading, profitability
from controlling.permissions import permitted

PRODUCED, OPEN = "Produced in the Period", "Open at Period End"
MAKE, USE, UNMAKE = "Manufacture", "Material Consumption for Manufacture", "Disassemble"
TRANSFER = "Material Transfer for Manufacture"
# where the operating cost loaded on the goods was proven
BY_OPERATION, ONLY_OPERATION, ORDER_TOTAL, PLANNED, NOT_LOADED = (
	"Operation Reference",
	"The Order's Only Operation",
	"Order Total, Operation Unknown",
	"Planned, No Time Recorded",
	"Nothing Loaded Yet",
)
FIXED, VARIABLE = "Fixed", "Variable"
TOLERANCE = 0.05
BATCH = 1000


def in_batches(sql, names, **values):
	names = sorted(names)
	out = []
	for start in range(0, len(names), BATCH):
		out += frappe.db.sql(sql, {**values, "names": names[start : start + BATCH]}, as_dict=True)
	return out


def check(filters):
	"""An order's cost has no meaning in part, so a user who sees part of the company's centers or warehouses
	is refused rather than shown a smaller cost."""
	from frappe.permissions import get_user_permissions

	coverage.check_filters(filters)
	limits = get_user_permissions(frappe.session.user)
	for doctype in ("Cost Center", "Warehouse"):
		names = [d.doc for d in limits.get(doctype, [])]
		if names and frappe.db.exists(doctype, {"company": filters.company, "name": ("not in", names)}):
			frappe.throw(
				_("Production cost needs the whole company; your user permissions limit {0}").format(
					_(doctype)
				),
				frappe.PermissionError,
			)


def read(filters):
	"""{orders, currency, restricted}: each order with its operations and, once finished, its differences."""
	filters = frappe._dict(filters)
	check(filters)
	orders = find_orders(filters)
	out = frappe._dict(
		currency=frappe.get_cached_value("Company", filters.company, "default_currency"), restricted=False
	)
	allowed = permitted()
	for field in ("item_code", "item_group"):
		if allowed.get(field):
			seen = {name: o for name, o in orders.items() if o[field] in allowed[field]}
			out.restricted = out.restricted or len(seen) != len(orders)
			orders = seen
	if orders:
		add_stock(orders, filters)
		add_operations(orders, filters)
		add_loading(orders)
		add_ledger(orders, filters.company)
		add_standard(orders)
		for order in orders.values():
			finish(order)
	out.orders = [
		o
		for o in orders.values()
		if filters.orders != OPEN or not o.finished or o.in_process is None or abs(o.in_process) > TOLERANCE
	]
	return out


def find_orders(filters):
	"""Orders with production in the period, or every order something moved for until its end."""
	conditions = "se.posting_date between %(from_date)s and %(to_date)s and se.purpose in %(made)s"
	if filters.orders == OPEN:
		conditions = "se.posting_date <= %(to_date)s"
	values = {**filters, "made": (MAKE, UNMAKE)}
	names = set(
		frappe.db.sql_list(
			f"""select distinct se.work_order from `tabStock Entry` se
			where se.docstatus = 1 and se.company = %(company)s and ifnull(se.work_order, '') != ''
				and {conditions}""",
			values,
		)
	)
	if filters.orders == OPEN:
		names |= set(
			frappe.db.sql_list(
				"""select distinct jc.work_order from `tabJob Card` jc
				join `tabJob Card Time Log` t on t.parent = jc.name and t.parenttype = 'Job Card'
				where jc.docstatus = 1 and jc.company = %(company)s and date(t.to_time) <= %(to_date)s""",
				values,
			)
		)
	if filters.work_order:
		names &= {filters.work_order}
	rows = in_batches(
		"""select w.name, w.production_item item_code, w.item_name, i.item_group, w.status, w.qty, w.bom_no,
			w.use_multi_level_bom, w.wip_warehouse, date(w.planned_start_date) planned_date, i.stock_uom,
			ifnull(b.process_loss_percentage, 0) loss_percent
		from `tabWork Order` w join `tabItem` i on i.name = w.production_item
		left join `tabBOM` b on b.name = w.bom_no
		where w.docstatus = 1 and w.name in %(names)s order by w.name""",
		names,
	)
	return {o.name: o for o in rows if not filters.item_code or o.item_code == filters.item_code}


def add_stock(orders, filters):
	"""Quantities and values as the stock ledger holds them now, after any repost."""
	entries = in_batches(
		"""select name, work_order, purpose from `tabStock Entry`
		where docstatus = 1 and posting_date <= %(to_date)s and work_order in %(names)s""",
		orders,
		to_date=filters.to_date,
	)
	for order in orders.values():
		order.update(entries=[], good=0.0, into_stock=0.0, scrap=0.0, stock_net=0.0, left=0.0)
		order.used = defaultdict(lambda: frappe._dict(qty=0.0, value=0.0))  # {item used: quantity, value}
		order.replaced = {}  # {item used: the standard item it replaced}
	purpose = {e.name: e.purpose for e in entries}
	order_of = {e.name: orders[e.work_order] for e in entries}
	for e in entries:
		if e.purpose != TRANSFER:
			order_of[e.name].entries.append(e.name)

	rows = in_batches(
		"""select d.parent, d.item_code, d.original_item, d.is_finished_item, d.is_scrap_item, l.warehouse,
			sum(l.actual_qty) qty, sum(l.stock_value_difference) value
		from `tabStock Ledger Entry` l join `tabStock Entry Detail` d on d.name = l.voucher_detail_no
		where l.voucher_type = 'Stock Entry' and l.is_cancelled = 0 and l.voucher_no in %(names)s
		group by d.name, l.warehouse""",
		purpose,
	)
	# materials in process: what transfers brought to a warehouse, less what left it for the order
	process = defaultdict(set)
	for row in rows:
		order = order_of[row.parent]
		if purpose[row.parent] == TRANSFER and row.qty > 0 and row.warehouse == order.wip_warehouse:
			process[order.name].add(row.warehouse)
	for row in rows:
		order = order_of[row.parent]
		if not (row.is_finished_item or row.is_scrap_item) and row.warehouse in process[order.name]:
			order.left += row.value
		if purpose[row.parent] == TRANSFER:
			continue
		order.stock_net += row.value
		if row.is_finished_item:
			order.good += row.qty
			order.into_stock += row.value
		elif row.is_scrap_item:
			order.scrap += row.value
		else:
			used = order.used[row.item_code]
			used.qty -= row.qty
			used.value -= row.value
			if row.original_item and row.original_item != row.item_code:
				order.replaced[row.item_code] = row.original_item


def add_operations(orders, filters):
	"""Hours from the job cards' time logs, at the rate the order charged them."""
	centers = workstation_centers(filters.company)
	operations = {}
	for order in orders.values():
		order.operations = []
	for op in in_batches(
		"""select name, parent, operation, workstation, time_in_mins, hour_rate from `tabWork Order Operation`
		where parenttype = 'Work Order' and parent in %(names)s order by parent, idx""",
		orders,
	):
		op.update(hours=0.0, loaded=0.0, evidence=None, rework=0, cost_center=centers.get(op.workstation))
		op.planned_hours = flt(op.time_in_mins) / 60
		op.rate = flt(op.hour_rate)
		operations[op.name] = op
		orders[op.parent].operations.append(op)
	for log in in_batches(
		"""select jc.work_order, jc.operation, jc.operation_id, jc.workstation, jc.hour_rate,
			ifnull(jc.is_corrective_job_card, 0) rework, sum(t.time_in_mins) / 60 hours
		from `tabJob Card` jc join `tabJob Card Time Log` t on t.parent = jc.name and t.parenttype = 'Job Card'
		where jc.docstatus = 1 and date(t.to_time) <= %(to_date)s and jc.work_order in %(names)s
		group by jc.name order by jc.work_order, jc.name""",
		orders,
		to_date=filters.to_date,
	):
		if log.rework:
			orders[log.work_order].operations.append(
				frappe._dict(
					operation=log.operation,
					workstation=log.workstation,
					cost_center=centers.get(log.workstation),
					planned_hours=0.0,
					hours=flt(log.hours),
					rate=flt(log.hour_rate),
					loaded=0.0,
					evidence=None,
					rework=1,
				)
			)
		elif log.operation_id in operations:
			operations[log.operation_id].hours += flt(log.hours)
	for order in orders.values():
		for op in order.operations:
			op.cost = flt(op.hours * op.rate, 2)


def add_loading(orders):
	"""The operating cost the stock entries put on the goods, by the marks ERPNext left on each row."""
	order_of = {entry: order for order in orders.values() for entry in order.entries}
	rows = defaultdict(list)
	meta = frappe.get_meta("Landed Cost Taxes and Charges")
	operating = "has_operating_cost" if meta.has_field("has_operating_cost") else "0"
	operation = "operation_id" if meta.has_field("operation_id") else "NULL"
	corrective = "has_corrective_cost" if meta.has_field("has_corrective_cost") else "0"
	for row in in_batches(
		f"""select parent, base_amount amount, {operating} operating, {corrective} corrective,
			{operation} operation_id from `tabLanded Cost Taxes and Charges`
		where parenttype = 'Stock Entry' and parent in %(names)s order by parent, idx""",
		order_of,
	):
		rows[row.parent].append(row)
	for order in orders.values():
		# no column at all is an ERPNext that marks nothing; a row without the mark is an entry from before it
		order.update(
			loaded_total=0.0, other=0.0, unidentified=0.0, additional=0.0, unmarkable=operating == "0"
		)
	for entry, costs in rows.items():
		order = order_of[entry]
		regular = {op.name: op for op in order.operations if not op.rework}
		rework = [op for op in order.operations if op.rework]
		marked = any(row.operating for row in costs)
		for row in costs:
			amount = flt(row.amount)
			order.additional += amount
			if row.corrective:
				total = sum(op.cost for op in rework)
				for op in rework:
					op.loaded += amount * op.cost / total if total else amount / len(rework)
					op.evidence = BY_OPERATION
				if not rework:
					order.other += amount
			elif row.operating and row.operation_id in regular:
				regular[row.operation_id].loaded += amount
				regular[row.operation_id].evidence = BY_OPERATION
			elif row.operating and len(regular) == 1 and not order.use_multi_level_bom:
				op = next(iter(regular.values()))
				op.loaded += amount
				op.evidence = op.evidence or ONLY_OPERATION
			elif row.operating:
				order.loaded_total += amount
			elif regular and not marked:
				# an entry of an older version marks nothing: this may be the operating cost, or not
				order.unidentified += amount
			else:
				order.other += amount


def add_ledger(orders, company):
	"""What the general ledger holds on stock accounts for the same entries; None where it is not kept."""
	if not cint(frappe.get_cached_value("Company", company, "enable_perpetual_inventory")):
		for order in orders.values():
			order.ledger_net = None
		return
	order_of = {entry: order for order in orders.values() for entry in order.entries}
	for order in orders.values():
		order.ledger_net = 0.0
	for row in in_batches(
		"""select g.voucher_no, sum(g.debit - g.credit) amount from `tabGL Entry` g
		join `tabAccount` a on a.name = g.account and a.account_type = 'Stock'
		where g.voucher_type = 'Stock Entry' and g.is_cancelled = 0 and g.voucher_no in %(names)s
		group by g.voucher_no""",
		order_of,
	):
		order_of[row.voucher_no].ledger_net += flt(row.amount)


def add_standard(orders):
	"""What the good quantity should have used: the order's own copy of its bill of materials, and the
	department's approved price on the day the order was planned for."""
	for order in orders.values():
		order.required = {}
		planned_good = flt(order.qty) * (1 - flt(order.loss_percent) / 100)
		order.share = order.good / planned_good if planned_good > 0 else 0.0
	for row in in_batches(
		"""select r.parent, r.item_code, sum(r.required_qty) qty, max(r.rate) rate, b.base_rate bill_rate,
			if(w.use_multi_level_bom, 1, b.conversion_factor) factor
		from `tabWork Order Item` r join `tabWork Order` w on w.name = r.parent
		left join `tabBOM Item` b on b.name = (select f.name from `tabBOM Item` f
			where f.parent = w.bom_no and f.item_code = r.item_code order by f.idx limit 1)
		where r.parenttype = 'Work Order' and r.parent in %(names)s group by r.parent, r.item_code""",
		orders,
	):
		row.rate = stock_unit_rate(flt(row.rate), flt(row.bill_rate), flt(row.factor))
		orders[row.parent].required[row.item_code] = row
	prices = get_prices({op.cost_center for o in orders.values() for op in o.operations if op.cost_center})
	for order in orders.values():
		for op in order.operations:
			op.allowed_hours = op.planned_hours * order.share
			price = price_on(prices, op.cost_center, order.planned_date)
			op.price = price.name if price else None
			op.standard_rate = flt(price.hourly_rate) if price else op.rate


def stock_unit_rate(rate, bill_rate, factor):
	"""A single level order kept the price of the bill's unit; later versions of ERPNext 15 keep the price of the
	stock unit, and orders of both stay on one site. The row does not say which, so it is the nearer of the two:
	a price that changed since the order moves it far less than a box is from a piece."""
	if factor in (0, 1) or rate <= 0 or bill_rate <= 0:
		return rate
	from_bill = max(rate / bill_rate, bill_rate / rate)
	from_stock = max(rate * factor / bill_rate, bill_rate / (rate * factor))
	return rate / factor if from_bill < from_stock else rate


def finish(order):
	regular = [op for op in order.operations if not op.rework]
	for op in order.operations:
		if op.loaded and not op.hours:
			op.cost, op.evidence = op.loaded, PLANNED
		op.not_loaded = flt(op.cost - op.loaded, 2)
	# cost loaded for the order as a whole cannot be said to belong to one operation
	if order.loaded_total:
		for op in regular:
			op.not_loaded, op.evidence = None, ORDER_TOTAL
	for op in order.operations:
		op.evidence = op.evidence or NOT_LOADED
	order.materials = sum(used.value for used in order.used.values())
	order.operating = sum(op.cost for op in regular)
	order.rework = sum(op.cost for op in order.operations if op.rework)
	order.loaded = sum(op.loaded for op in order.operations) + order.loaded_total
	order.not_loaded = flt(order.operating + order.rework - order.loaded, 2)
	# An unmarked charge may already be represented by the time logs. Keep its full value
	# in the stock reconciliation, but do not present an unproven cost or variance.
	pending = bool(order.unidentified)
	order.other_costs = order.other
	order.incurred = order.materials + order.operating + order.rework + order.other_costs
	if pending:
		order.incurred = None
	order.left = flt(order.left, 2)
	order.in_process = None if pending else order.left + order.not_loaded
	order.finished = order.status in ("Closed", "Stopped") or flt(order.share, 6) >= 1
	order.unit_cost = order.into_stock / order.good if flt(order.good, 6) else None
	order.stock_difference = flt(order.stock_net - order.additional, 2)
	order.ledger_difference = None if order.ledger_net is None else flt(order.ledger_net - order.stock_net, 2)
	order.differences = compare(order) if order.finished and not pending else []
	order.standard = order.variance = None
	if order.finished and not pending:
		order.standard = sum(d.standard for d in order.differences)
		order.variance = sum(d.total for d in order.differences)
	order.review = review(order)


def compare(order):
	"""Actual less standard of every resource; a higher cost is positive. Price and usage add up to the
	difference, and what the two cannot explain stays apart."""
	out = []

	def add(kind, resource, allowed, actual, standard_rate, cost, comparable=True, unit=None):
		standard = allowed * standard_rate
		price = usage = 0.0
		if comparable:
			usage = (actual - allowed) * standard_rate
			price = cost - actual * standard_rate
		total = cost - standard
		out.append(
			frappe._dict(
				kind=kind,
				resource=resource,
				unit=unit,
				allowed=allowed,
				actual=actual,
				standard_rate=standard_rate,
				actual_rate=cost / actual if actual else None,
				standard=standard,
				cost=cost,
				price=price,
				usage=usage,
				other=total - price - usage,
				total=total,
			)
		)

	mixed = set(order.replaced.values())
	for code in sorted(set(order.required) | set(order.used)):
		required = order.required.get(code) or frappe._dict(qty=0.0, rate=0.0)
		used = order.used.get(code) or frappe._dict(qty=0.0, value=0.0)
		# no price to compare with, or another item took part of its place
		comparable = flt(required.rate) > 0 and code not in mixed
		add(
			"Material",
			code,
			flt(required.qty) * order.share,
			used.qty,
			flt(required.rate),
			used.value,
			comparable,
		)
	for op in order.operations:
		if op.rework:
			add("Rework", op.operation, 0.0, op.hours, op.rate, op.cost, False, "Hour")
		else:
			timed = op.evidence != PLANNED
			add(
				"Operation",
				op.operation,
				op.allowed_hours,
				op.hours,
				op.standard_rate,
				op.cost,
				timed,
				"Hour",
			)
	if flt(order.other_costs, 2):
		add("Other Cost", None, 0.0, 0.0, 0.0, order.other_costs, False)
	if flt(order.scrap, 2):
		add("Scrap Returned to Stock", None, 0.0, 0.0, 0.0, -order.scrap, False)
	return out


def review(order):
	"""What someone has to look at. Said, never corrected."""
	regular = [op for op in order.operations if not op.rework]
	tests = (
		(abs(order.stock_difference) > TOLERANCE, _("Stock value differs from the cost of the entries")),
		(abs(order.ledger_difference or 0) > TOLERANCE, _("Ledger differs from the stock ledger")),
		(
			bool(order.unidentified) and order.unmarkable,
			_(
				"This ERPNext does not mark operating cost on stock entries, so the additional cost may be operating cost"
			),
		),
		(
			bool(order.unidentified) and not order.unmarkable,
			_("Additional cost without a mark, it may be operating cost"),
		),
		(
			order.finished and not order.unidentified and abs(order.not_loaded) > TOLERANCE,
			_("Finished, operating cost not fully loaded"),
		),
		(order.finished and abs(order.left) > TOLERANCE, _("Finished, materials still in process")),
		(any(op.evidence == PLANNED for op in regular), _("Planned cost loaded, no time recorded")),
		(any(not op.cost_center for op in order.operations), _("Workstation has no cost center")),
	)
	return "; ".join(text for failed, text in tests if failed)


def marked_costs(vouchers, company):
	"""The additional costs of stock entries that ERPNext marked, each with the workstation of its operation, the
	rates there and the rate of its order: all empty where this version does not tell the operation."""
	fields = {
		"workstation": "w.name",
		"center": "w.controlling_cost_center",
		"hour_rate": "o.hour_rate",
		**{field: f"w.{field}" for field in COMPONENTS.values()},
	}
	joins = """left join `tabWork Order Operation` o on o.name = c.operation_id and o.parent = s.work_order
		left join `tabWorkstation` w on w.name = o.workstation"""
	if not loading.has("operation_id"):
		fields, joins = dict.fromkeys(fields, "null"), ""
	return in_batches(
		f"""select c.parent voucher, c.expense_account account, c.base_amount amount,
			{", ".join(f"{column} {name}" for name, column in fields.items())}
		from `tabLanded Cost Taxes and Charges` c join `tabStock Entry` s on s.name = c.parent
		{joins}
		where c.parenttype = 'Stock Entry' and s.docstatus = 1 and s.company = %(company)s
			and ({loading.marks()}) and c.parent in %(names)s""",
		vouchers,
		company=company,
	)


def loaded_by_department(lines, company, identified=None):
	"""([(account, cost center, amount)], cost with no known department) for the ledger lines of a period.

	ERPNext credits the operating cost on the cost center of the goods. The operation on each row of the stock
	entry says whose work it was, so the credit is moved there: the moves add up to zero. Nothing is posted."""
	posted = defaultdict(lambda: defaultdict(float))
	for line in lines:
		if line.voucher_type == "Stock Entry":
			posted[line.voucher_no, line.account][line.cost_center] += line.amount
	if not posted:
		return [], 0.0
	centers = set(workstation_centers(company).values())
	moves, unknown = [], 0.0
	vouchers = {voucher for voucher, _account in posted}
	by_hand = [
		frappe._dict(voucher=row.voucher, account=row.loading_account, center=row.center, amount=row.amount)
		for row in loading.approved(vouchers, company)
	]
	centers |= {row.center for row in by_hand}
	for row in [*marked_costs(vouchers, company), *by_hand]:
		held = posted.get((row.voucher, row.account), {})
		total = sum(held.values())
		if not flt(total, 2):
			continue
		if row.center not in centers:
			unknown += flt(row.amount)
			continue
		if identified is not None:
			# When the posted center already is the department, the move is zero but loading is real.
			identified[row.center] += (-1 if total > 0 else 1) * abs(flt(row.amount))
		for center, amount in held.items():
			part = amount * abs(flt(row.amount) / total)
			moves += [(row.account, center, -part), (row.account, row.center, part)]
	return moves, unknown


def loading_credits(lines):
	"""Names of the lines that are the ledger's credit for operating cost loaded on goods: the account of the
	operating cost rows of a manufacture entry, marked by ERPNext or proven by an approved Loading Evidence, which
	ERPNext credits on the cost center of the goods."""
	vouchers = {line.voucher_no for line in lines if line.voucher_type == "Stock Entry"}
	if not vouchers:
		return set()
	rows = in_batches(
		f"""select distinct c.parent, c.expense_account account from `tabLanded Cost Taxes and Charges` c
		where c.parenttype = 'Stock Entry' and ({loading.marks()}) and c.parent in %(names)s""",
		vouchers,
	)
	pairs = {(row.parent, row.account) for row in rows}
	pairs |= {(row.voucher, row.loading_account) for row in loading.approved(vouchers)}
	return {
		line.name
		for line in lines
		if line.voucher_type == "Stock Entry" and (line.voucher_no, line.account) in pairs
	}


COMPONENTS = {
	"Labour": "hour_rate_labour",
	"Electricity": "hour_rate_electricity",
	"Consumable": "hour_rate_consumable",
	"Rent": "hour_rate_rent",
}


def loading_by_component(rows):
	"""(known {(department, component): amount}, {department: amount whose component is unknown},
	amount whose department is unknown) of rows of loading_rows."""
	known, unknown, nowhere = defaultdict(float), defaultdict(float), 0.0
	for _voucher, center, component, amount in rows:
		if not center:
			nowhere += amount
		elif not component:
			unknown[center] += amount
		else:
			known[center, component] += amount
	return known, unknown, nowhere


def loading_cells(vouchers, company):
	"""({stock entry: {(department, component): exact units}}, {stock entry: {(workstation, hour rate of its order):
	{component: rate today}}}) of what ERPNext marked and of what evidence proves. A cost of neither is in no cell, see
	loading.unread."""
	cells = proven_cells(vouchers, company)  # what a person put on the goods and proved
	rates = defaultdict(dict)
	centers = set(workstation_centers(company).values())
	unit = 10 ** coverage.currency_precision(frappe.get_cached_value("Company", company, "default_currency"))
	for row in marked_costs(vouchers, company):
		amount = Fraction(str(flt(row.amount))) * unit
		parts = {name: Fraction(str(flt(row[field]))) for name, field in COMPONENTS.items()}
		rates[row.voucher][row.workstation or "", flt(row.hour_rate)] = {
			name: float(rate) for name, rate in parts.items()
		}
		if row.center not in centers:
			cells[row.voucher][None, None] += amount
			continue
		total = sum(parts.values())
		if total <= 0 or abs(total - Fraction(str(flt(row.hour_rate)))) > Fraction("0.005"):
			cells[row.voucher][row.center, None] += amount
			continue
		for name, rate in parts.items():
			if rate:
				cells[row.voucher][row.center, name] += amount * rate / total
	return cells, rates


def proven_cells(vouchers, company):
	"""{stock entry: {(department, component): exact units}} of the approved evidence, every paper of it added up."""
	unit = 10 ** coverage.currency_precision(frappe.get_cached_value("Company", company, "default_currency"))
	cells = defaultdict(lambda: defaultdict(Fraction))
	for row in loading.approved(vouchers, company):
		cells[row.voucher][row.center, row.component] += Fraction(str(flt(row.amount))) * unit
	return cells


def named_accounts(vouchers, company):
	"""{(stock entry, department, component): {account: units}} of the approved evidence: the account each cost was first
	posted on, as its paper says. What ERPNext marked names none and is not here."""
	unit = 10 ** coverage.currency_precision(frappe.get_cached_value("Company", company, "default_currency"))
	out = defaultdict(lambda: defaultdict(int))
	for row in loading.approved(vouchers, company):
		out[row.voucher, row.center, row.component][row.account] += round(flt(row.amount) * unit)
	return out


def still_stands(units, now, proven):
	"""Whether what an applied run read of an entry can be read again: of the same amount, and with all that evidence
	proves today, but for the coin whole_coins may take."""
	return sum(units.values()) == round(sum(now.values())) and all(
		units.get(key, 0) > part - 1 for key, part in proven.items()
	)


def reading_changes(lines, company, recorded):
	"""{stock entry: then, now, rates, gone} of recorded {stock entry: rows of loading_rows}, for those the workstations
	and the evidence of today read otherwise by a coin or more: less is the rounding of the entries together. gone: the
	recorded reading cannot be used again."""
	vouchers = recorded.keys() & {line.voucher_no for line in lines if line.voucher_type == "Stock Entry"}
	if not vouchers:
		return {}
	cells, rates = loading_cells(vouchers, company)
	proven = proven_cells(vouchers, company)
	unit = 10 ** coverage.currency_precision(frappe.get_cached_value("Company", company, "default_currency"))
	out = {}
	for voucher in sorted(vouchers & cells.keys()):
		now = cells[voucher]
		then = {(center, part): round(flt(amount) * unit) for _v, center, part, amount in recorded[voucher]}
		if any(abs(then.get(key, 0) - now.get(key, 0)) >= 1 for key in {*then, *now}):
			out[voucher] = frappe._dict(
				then=[(*key, units / unit) for key, units in sorted(then.items(), key=str)],
				now=[
					(*key, units / unit)
					for key, units in sorted(whole_coins({voucher: now})[voucher].items(), key=str)
				],
				rates=[(*key, rate) for key, rate in sorted(rates[voucher].items())],
				gone=not still_stands(then, now, proven[voucher]),
			)
	return out


def loading_rows(lines, company, saved=None):
	"""[(stock entry, department or None, component or None, amount)] of what ERPNext marked and evidence proves.
	Amounts are whole coins, see whole_coins; no coin goes from one month to another.

	What the manufacture entries of the period put on goods for each operation. The hour rate of an operation
	is the sum of its workstation's rates for labour, electricity, consumables and rent, so the amount is split
	in their proportion. ERPNext keeps no history of those rates: when the order's rate no longer equals the
	workstation's, or the workstation has no split, the component is unknown.

	saved: {stock entry: its rows as an applied run read them}. They stand while the entry's amount and its evidence
	are the same, since the workstation they were read from may have another rate or department by now."""
	vouchers = {line.voucher_no for line in lines if line.voucher_type == "Stock Entry"}
	if not vouchers:
		return []
	cells, _rates = loading_cells(vouchers, company)
	proven = proven_cells(saved, company) if saved else {}
	unit = 10 ** coverage.currency_precision(frappe.get_cached_value("Company", company, "default_currency"))
	kept = {}
	for voucher, rows in (saved or {}).items():
		units = {(center, component): round(flt(amount) * unit) for _v, center, component, amount in rows}
		if voucher in cells and still_stands(units, cells[voucher], proven[voucher]):
			kept[voucher] = units
			del cells[voucher]  # its coins are settled: the other entries are rounded among themselves
	month = {line.voucher_no: coverage.month(line.posting_date) for line in lines}
	months = defaultdict(dict)
	for voucher, parts in cells.items():
		months[month[voucher]][voucher] = parts
	for parts in months.values():
		kept.update(whole_coins(parts))
	return [
		(voucher, center, component, units / unit)
		for voucher, parts in sorted(kept.items())
		for (center, component), units in sorted(parts.items(), key=str)
		if units
	]


def whole_coins(cells):
	"""{voucher: {key: units}} of {voucher: {key: exact units}}: each voucher adds up to its own amount, each key
	to its exact total rounded down or up, the largest remainders up first, and only a part with a fraction is
	rounded up. The order the vouchers come in changes nothing."""
	out, short = {}, {}  # short: coins of the voucher not given to a key yet
	exact, ready = defaultdict(Fraction), defaultdict(int)
	fractions = {}  # voucher: {key: minus its fraction}
	up = defaultdict(set)  # voucher: the keys rounded up
	free = defaultdict(list)  # key: heap of the vouchers that may give it a coin of their own
	swap = defaultdict(list)  # (key, other key): heap of those that may move the other key's coin to it
	for voucher, parts in cells.items():
		total = sum(parts.values())
		if total:  # an amount with more decimals than the currency
			parts = {key: part * round(total) / total for key, part in parts.items()}
		out[voucher] = {key: floor(part) for key, part in parts.items()}
		short[voucher] = round(total) - sum(out[voucher].values())
		fractions[voucher] = {k: floor(part) - part for k, part in parts.items() if part != floor(part)}
		for key, part in parts.items():
			exact[key] += part
			ready[key] += floor(part)
		for key, fraction in fractions[voucher].items():
			heappush(free[key], (fraction, voucher))
	keys = sorted(exact, key=str)

	def first(heap, usable):
		"""The heap keeps vouchers that stopped being usable until they come first."""
		while heap and not usable(heap[0][1]):
			heappop(heap)
		return heap[0][1] if heap else None

	def give(voucher, key, instead=None):
		"""Round the voucher's part of the key up, in place of another key or with a coin of its own."""
		mine = fractions[voucher]
		if instead is None:
			short[voucher] -= 1
		else:
			up[voucher].remove(instead)
			heappush(free[instead], (mine[instead], voucher))
			for other in up[voucher]:
				heappush(swap[instead, other], (mine[instead], voucher))
		up[voucher].add(key)
		for other in mine.keys() - up[voucher]:
			heappush(swap[other, key], (mine[other], voucher))

	def round_up(key):
		"""One more coin for the key: a voucher's own, or by the shortest chain of keys that hand theirs over."""
		came = {key: None}
		queue = [key]
		for here in queue:
			voucher = first(free[here], lambda v: short[v] and here not in up[v])
			if voucher is not None:
				give(voucher, here)
				while came[here]:
					before, voucher = came[here]
					give(voucher, before, instead=here)
					here = before
				return
			for other in keys:
				if other not in came:
					voucher = first(swap[here, other], lambda v: here not in up[v] and other in up[v])
					if voucher is not None:
						came[other] = here, voucher
						queue.append(other)

	for key in keys:
		for _coin in range(floor(exact[key]) - ready[key]):
			round_up(key)
	for key in sorted(keys, key=lambda k: floor(exact[k]) - exact[k]):
		if exact[key] != floor(exact[key]):
			round_up(key)
	for voucher, rounded in up.items():
		for key in rounded:
			out[voucher][key] += 1
	return out


def workstation_centers(company):
	return dict(
		frappe.db.sql(
			"""select w.name, c.name from `tabWorkstation` w
			join `tabCost Center` c on c.name = w.controlling_cost_center and c.company = %s""",
			company,
		)
	)


def get_prices(centers):
	out = defaultdict(list)
	for price in frappe.get_all(
		"Activity Price",
		filters={"docstatus": 1, "cost_center": ("in", sorted(centers) or [""])},
		fields=["*"],
		order_by="from_date",
	):
		out[price.cost_center].append(price)
	return out


def price_on(prices, center, date):
	return next((p for p in prices.get(center, []) if p.from_date <= getdate(date) <= p.to_date), None)


def capacity(filters):
	"""{centers, currency, restricted, partial, changed_runs, cut_runs}: each department's normal capacity and
	price against its worked hours and its own cost in the ledger, after the allocation runs in effect."""
	filters = frappe._dict(filters)
	check(filters)
	start, end = getdate(filters.from_date), getdate(filters.to_date)
	names = frappe.get_all("Cost Center", filters={"company": filters.company, "is_group": 0}, pluck="name")
	centers = defaultdict(
		lambda: defaultdict(float, {"priced": False})
	)  # only departments with a price or worked hours
	partial = []
	prices = get_prices(names)
	for center, approved in prices.items():
		for price in approved:
			days = date_diff(min(end, price.to_date), max(start, price.from_date)) + 1
			if days <= 0:
				continue
			part = days / (date_diff(price.to_date, price.from_date) + 1)
			if part < 1:
				partial.append(price.name)
			row = centers[center]
			row["priced"] = True
			for field in ("normal_hours", "fixed_cost", "variable_cost"):
				row[field] += flt(price[field]) * part
	for log in frappe.db.sql(
		"""select w.controlling_cost_center center, date(t.to_time) day, sum(t.time_in_mins) / 60 hours,
			sum(t.time_in_mins / 60 * if(jc.is_corrective_job_card, jc.hour_rate, ifnull(o.hour_rate, 0))) charged
		from `tabJob Card` jc join `tabJob Card Time Log` t on t.parent = jc.name and t.parenttype = 'Job Card'
		join `tabWorkstation` w on w.name = jc.workstation
		left join `tabWork Order Operation` o on o.name = jc.operation_id
		where jc.docstatus = 1 and jc.company = %s and date(t.to_time) between %s and %s
		group by w.controlling_cost_center, date(t.to_time)""",
		(filters.company, start, end),
		as_dict=True,
	):
		row = centers[log.center if log.center in names else ""]
		row["hours"] += flt(log.hours)
		row["charged"] += flt(log.charged)
		price = price_on(prices, log.center, log.day)
		if price:
			row["absorbed_fixed"] += flt(log.hours) * flt(price.fixed_rate)
			row["absorbed_variable"] += flt(log.hours) * flt(price.variable_rate)
	data = add_actual(centers, filters)
	for row in centers.values():
		# more hours than normal give a negative figure: the rate charged more than the fixed cost planned
		row["unused"] = row["fixed_cost"] - row["absorbed_fixed"]
		row["spending"] = row["actual_fixed"] - row["fixed_cost"]
		row["fixed_difference"] = row["actual_fixed"] - row["absorbed_fixed"]
		row["variable_difference"] = row["actual_variable"] - row["absorbed_variable"]
	return frappe._dict(
		centers=dict(sorted(centers.items(), key=lambda c: (not c[0], c[0]))),
		partial=partial,
		**data,
	)


def add_actual(centers, filters):
	period = (filters.company, filters.from_date, filters.to_date)
	data = coverage.read(
		{
			**{f: filters[f] for f in ("company", "from_date", "to_date")},
			"statement": coverage.PL,
			"mapping": 0,
		}
	)
	policy = classification.Policy(filters.company)
	# what production loaded on the goods is the other side of these costs, not a smaller cost
	stock = {line.voucher_no for line in data.lines if line.voucher_type == "Stock Entry"}
	made = {
		r.name
		for r in in_batches(
			"select name from `tabStock Entry` where purpose in %(made)s and name in %(names)s",
			stock,
			made=(MAKE, USE, UNMAKE),
		)
	}
	moves, cut, conflicts = profitability.reviewed_moves(data, period)
	lines = [line for line in data.lines if line.voucher_type != "Stock Entry" or line.voucher_no not in made]
	for line in [*lines, *moves]:
		account = policy.of_line(line)
		if account.root_type == "Expense" and line.cost_center in centers:
			kind = {FIXED: "actual_fixed", VARIABLE: "actual_variable"}.get(account.behavior, "unclassified")
			centers[line.cost_center][kind] += flt(line.amount)
	return {
		"currency": data.currency,
		"restricted": data.restricted,
		"changed_runs": data.changed_runs,
		"cut_runs": cut,
		"conflicts": conflicts,
	}
