"""Cost center and statement coverage of the ledger. Reads only: it never writes a document.

read(filters) returns the ledger lines with the proof found for each one. The report shows them, and
the allocation documents must read the same function, so both work on the same amounts and reasons.

Independent tests run on every line (a line can have several reasons):
- cost center: required by the account's policy, valid, and not the company's catch-all center;
- statement line: from Financial Budget's mapping, when that app is there;
- document rows: the rows of the voucher that posted the line. GL Entry keeps no row number, so they
  are found by account and cost center and proven by amount, including ERPNext's own Cost Center
  Allocation. What cannot be proven is said to be unproven, never guessed.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.permissions import has_user_permission
from frappe.utils import cint, flt, getdate
from pypika.terms import Criterion

from controlling import capabilities, management_lines, permissions

# reason: rank. The first one of a line carries its amount, so amounts by main reason add up.
REASONS = (
	"CC_MISSING",
	"CC_INVALID",
	"FX_MISMATCH",
	"SPLIT_UNCERTAIN",
	"MAP_CONFLICT",
	"MAP_MISSING",
	"CC_DEFAULT",
	"REF_MISSING",
	"REF_AMOUNT",
	"CC_DISABLED",
	"GL_SPLIT_CONFIRMED",
	"RUN_CONSUMED",
	"SETTLED",
)
# Says what is known of the amount, not that something is wrong with it: no test fails for it and no run holds it.
# A disabled center is one of them because ERPNext keeps no date of the disabling: the line may be older.
INFORMATION = {"CC_DISABLED", "GL_SPLIT_CONFIRMED", "RUN_CONSUMED", "SETTLED"}
PL = "Profit and Loss"
BATCH = 1000

# proof of the document rows
ROW, ROWS, SPLIT, AMOUNT, UNCERTAIN, NONE = (
	"Single Row",
	"Several Rows",
	"Standard Allocation",
	"Amount Differs",
	"Uncertain Allocation",
	"Not Found",
)
REASON_OF_PROOF = {AMOUNT: "REF_AMOUNT", UNCERTAIN: "SPLIT_UNCERTAIN", NONE: "REF_MISSING"}


def read(filters):
	"""{lines, currency, mapping_note, restricted, changed_runs} for the filters of the coverage report.

	`amount` of a line is what the ledger holds, `open` what no applied Allocation Run has moved yet and no Production
	Cost Settlement gave to the goods: that part is in `settled`, and `settlement` names the document. With own_customers, documents of customers the user may not see are left out, as those of a cost center are."""
	from controlling import settled  # which reads the ledger through this module

	filters = frappe._dict(filters)
	check_filters(filters)
	accounts = get_accounts(filters.company)
	centers = get_cost_centers(filters.company)
	mapping, mapping_note = (
		capabilities.statement_mapping(filters.company) if cint(filters.get("mapping", 1)) else (None, None)
	)
	consumed = management_lines.consumed(
		filters.company, filters.from_date, filters.to_date, lock=filters.get("lock")
	)
	lines, restricted = read_ledger(filters, accounts)
	for line in lines:
		line.amount = flt(line.debit) - flt(line.credit)
	valued = settled.held(
		filters.company,
		filters.from_date,
		filters.to_date,
		[line for line in lines if accounts[line.account].report_type == PL],
		lock=filters.get("lock"),
	)
	currency = frappe.get_cached_value("Company", filters.company, "default_currency")

	for line in lines:
		account = accounts[line.account]
		center = centers.get(line.cost_center)
		line.report_type = account.report_type
		line.required = account.required
		moved = consumed.get(line.name)
		line.consumed = flt(moved.amount) if moved else 0.0
		line.settlement, line.settled = valued.get(line.name, (None, 0.0))
		line.open = line.amount - line.consumed - line.settled
		line.runs = moved.runs if moved else None
		line.reasons = ["RUN_CONSUMED"] if moved else []
		if line.settlement:
			line.reasons.append("SETTLED")
		line.proof = line.source_rows = line.source_row = line.item = line.allocated_from = None
		line.rows = []  # [(document row, its percentage on this cost center)]
		if line.cost_center:
			if not center or center.is_group:
				line.reasons.append("CC_INVALID")
			elif line.required and center.unassigned:
				line.reasons.append("CC_DEFAULT")
			if center and center.disabled:
				line.reasons.append("CC_DISABLED")
		elif line.required:
			line.reasons.append("CC_MISSING")
		if mapping:
			found = mapping.resolve(line.account, line.cost_center)
			line.statement_line = found.code
			line.mapping_rule = mapping.describe(found)["mapping_rule"]
			if found.status != "Mapped":
				line.reasons.append("MAP_CONFLICT" if found.status == "Conflict" else "MAP_MISSING")
		if currency_differs(line, currency):
			line.reasons.append("FX_MISMATCH")
	prove_rows([line for line in lines if line.report_type == PL], filters.company)
	for line in lines:
		if line.proof in REASON_OF_PROOF:
			line.reasons.append(REASON_OF_PROOF[line.proof])
		elif line.proof == SPLIT:
			line.reasons.append("GL_SPLIT_CONFIRMED")
		line.reasons.sort(key=REASONS.index)
	# only now: the lines of a voucher are proven together, including those the filters below leave out
	inside = selected_centers(filters, centers)
	if inside is not None:
		lines = [line for line in lines if line.cost_center in inside]
	if filters.get("project"):
		lines = [line for line in lines if line.project == filters.project]
	if filters.get("transaction_currency"):
		wanted = filters.transaction_currency
		lines = [line for line in lines if (line.transaction_currency or currency) == wanted]
	return frappe._dict(
		lines=lines,
		currency=currency,
		mapped=bool(mapping),
		mapping_note=mapping_note,
		mapping_version=mapping and mapping.hash,
		restricted=restricted,
		changed_runs=management_lines.changed_runs(filters.company, filters.from_date, filters.to_date),
		history=filters.get("cycle")
		and management_lines.history(
			filters.company, filters.cycle, filters.from_date, filters.to_date, lock=filters.get("lock")
		),
		reversed_runs=filters.get("cycle")
		and management_lines.reversed_runs(filters.cycle, filters.from_date, filters.to_date),
	)


def month(date):
	"""Calendar month and year of a date, or of its text: 2026-11."""
	return str(date)[:7]


def currency_precision(currency):
	"""Decimals of the ledger's amounts in the currency, zero included."""
	precision = frappe.get_precision("GL Entry", "debit", currency=currency)
	return 2 if precision is None else precision


def check_filters(filters):
	for field in ("company", "from_date", "to_date"):
		if not filters.get(field):
			frappe.throw(_("Company, From Date and To Date are required"))
	if getdate(filters.from_date) > getdate(filters.to_date):
		frappe.throw(_("From Date must be on or before To Date"))
	frappe.has_permission("GL Entry", "read", throw=True)
	# an Auditor reads the ledger without a right on Company itself; User Permissions still decide which one
	if not has_user_permission(frappe.get_cached_doc("Company", filters.company)):
		frappe.throw(_("Not permitted for company {0}").format(filters.company), frappe.PermissionError)


def get_accounts(company):
	"""{account: report_type, lft, rgt, required, component, behavior}. A blank setting is taken from the nearest parent."""
	accounts = {}
	for a in frappe.get_all(
		"Account",
		filters={"company": company},
		fields=[
			"name",
			"parent_account",
			"root_type",
			"account_type",
			"report_type",
			"lft",
			"rgt",
			"controlling_cost_center_policy",
			"controlling_margin_component",
			"controlling_cost_behavior",
			"controlling_loading_component",
		],
		order_by="lft",  # a parent is always read before its children
	):
		parent = accounts.get(a.parent_account)
		a.policy = a.controlling_cost_center_policy or (parent.policy if parent else None)
		a.required = a.policy == "Required" if a.policy else a.report_type == PL
		a.component = a.controlling_margin_component or (parent.component if parent else None)
		a.behavior = a.controlling_cost_behavior or (parent.behavior if parent else None)
		a.loading_component = a.controlling_loading_component or (
			parent.loading_component if parent else None
		)
		accounts[a.name] = a
	return accounts


def get_cost_centers(company):
	default = frappe.get_cached_value("Company", company, "cost_center")
	centers = {
		c.name: c
		for c in frappe.get_all(
			"Cost Center",
			filters={"company": company},
			fields=["name", "is_group", "disabled", "lft", "rgt", "controlling_coverage_treatment"],
		)
	}
	for c in centers.values():
		treatment = c.controlling_coverage_treatment
		c.unassigned = treatment == "Unassigned" if treatment else c.name == default
	return centers


def read_ledger(filters, accounts):
	"""(lines, whether user permissions narrowed them), with the rules of ERPNext's own statements."""
	from erpnext.accounts.report.financial_statements import apply_additional_conditions
	from frappe.desk.reportview import build_match_conditions

	gle = frappe.qb.DocType("GL Entry")
	query = (
		frappe.qb.from_(gle)
		.select(
			gle.name,
			gle.posting_date,
			gle.account,
			gle.cost_center,
			gle.project,
			gle.finance_book,
			gle.voucher_type,
			gle.voucher_no,
			gle.voucher_detail_no,
			gle.debit,
			gle.credit,
			gle.transaction_currency,
			gle.transaction_exchange_rate,
			(gle.debit_in_transaction_currency - gle.credit_in_transaction_currency).as_(
				"transaction_amount"
			),
			gle.account_currency,
			(gle.debit_in_account_currency - gle.credit_in_account_currency).as_("account_amount"),
		)
		.where((gle.company == filters.company) & (gle.is_cancelled == 0))
		.where(gle.posting_date <= getdate(filters.to_date))
		.where(gle.account.isin(selected_accounts(filters, accounts) or [""]))
	)
	if filters.get("vouchers"):  # {voucher type: names}
		query = query.where(
			Criterion.any(
				(gle.voucher_type == kind) & gle.voucher_no.isin(list(names))
				for kind, names in filters.vouchers.items()
			)
		)
	for field in ("voucher_type", "voucher_no"):
		if filters.get(field):
			query = query.where(gle[field] == filters[field])
	standard = frappe._dict(
		company=filters.company,
		finance_book=filters.get("finance_book"),
		include_default_book_entries=cint(filters.get("include_default_book_entries", 1)),
	)
	query = apply_additional_conditions(
		"GL Entry", query, getdate(filters.from_date), not cint(filters.get("include_closing")), standard
	)
	sql, params = query.walk()
	everything = sql
	match = [condition for condition in (build_match_conditions("GL Entry"),) if condition]
	own = permissions.customers() if filters.get("own_customers") else None
	if own:
		# Frappe has doubled the percent signs of its own condition already
		match.append(f"not {permissions.is_hidden_voucher(own)}".replace("%", "%%"))
	if match:
		sql += " and " + " and ".join(match)
	sql += " order by `tabGL Entry`.`posting_date`, `tabGL Entry`.`name`"
	lines = frappe.db.sql(sql, params, as_dict=True)
	# a permission for a whole company, say, has conditions but hides nothing of it
	hidden = match and frappe.db.sql(f"select count(*) from ({everything}) t", params)[0][0] != len(lines)
	return lines, bool(hidden)


def selected_accounts(filters, accounts):
	top = accounts.get(filters.get("account"))
	if filters.get("account") and not top:
		frappe.throw(_("Account {0} does not belong to {1}").format(filters.account, filters.company))
	return [
		a.name
		for a in accounts.values()
		if (not filters.get("statement") or a.report_type == filters.statement)
		and (not top or (top.lft <= a.lft and a.rgt <= top.rgt))
	]


def selected_centers(filters, centers):
	"""The chosen cost centers with all below them, each once; None when the filter is empty."""
	chosen = frappe.parse_json(filters.get("cost_center") or "[]")
	if not chosen:
		return None
	tops = [centers[c] for c in chosen if c in centers]
	return {c.name for c in centers.values() if any(t.lft <= c.lft and c.rgt <= t.rgt for t in tops)}


def currency_differs(line, company_currency):
	"""Whether the document currency amount does not give the company amount at the line's own rate.

	ERPNext before 15.125 leaves the full document amount on every share of a split line."""
	rate, amount = flt(line.transaction_exchange_rate), flt(line.transaction_amount)
	if not line.transaction_currency or line.transaction_currency == company_currency:
		return False
	if not rate or not amount:
		return bool(line.amount or amount)
	return abs(amount * rate - line.amount) > max(rate, 1) * 0.02


def prove_rows(lines, company):
	"""Set proof, source_rows and item on the lines from the rows of their vouchers."""
	vouchers = defaultdict(set)
	for line in lines:
		vouchers[line.voucher_type].add(line.voucher_no)
	allocations = get_allocations(company)
	rows = defaultdict(list)
	for voucher_type, names in vouchers.items():
		for row in read_rows(voucher_type, sorted(names)):
			rows[(voucher_type, row.voucher_no, row.account)].append(row)

	posted = defaultdict(lambda: defaultdict(list))
	for line in lines:
		posted[(line.voucher_type, line.voucher_no, line.account)][line.cost_center].append(line)
	for key, by_center in posted.items():
		prove_account(by_center, rows.get(key, []), allocations)


def prove_account(by_center, rows, allocations):
	"""Compare the ledger of one voucher and account, by cost center, with its document rows."""
	row_centers = defaultdict(list)
	for row in rows:
		row_centers[row.cost_center].append(row)
	total = {cc: sum(line.amount for line in lines) for cc, lines in by_center.items()}
	date = next(iter(by_center.values()))[0].posting_date
	shares = {cc: shares_on(allocations, cc, date) for cc in row_centers if cc}

	for center, lines in by_center.items():
		direct = row_centers.get(center) or row_centers.get(None) or []
		sources = [cc for cc, targets in shares.items() if center in targets]
		parts = [(row, 100) for row in direct]
		parts += [(row, shares[cc][center]) for cc in sources for row in row_centers[cc]]
		used = [row for row, _percentage in parts]
		if used and all(row.debit is not None for row in used):
			# Two equal errors of opposite signs must not prove each other. Check the two
			# directions even if a direct part and a standard allocation share a center.
			fits = all(
				close(
					sum(max(0, sign * line.amount) for line in lines),
					sum(max(0, sign * flt(row.debit)) * pct / 100 for row, pct in parts),
					len(used),
				)
				for sign in (1, -1)
			)
			if sources:
				proof = SPLIT if fits else UNCERTAIN
			else:
				proof = (ROW if len(direct) == 1 else ROWS) if fits else AMOUNT
		elif sources:
			expected = expected_share(center, direct, sources, shares, total)
			fits = expected is not None and close(total[center], expected, len(used))
			proof = SPLIT if fits else UNCERTAIN
		elif not direct:
			proof = NONE
		else:
			proof = ROW if len(direct) == 1 else ROWS
		for line in lines:
			selected = parts
			if proof in (ROW, ROWS, SPLIT) and line.amount and all(r.debit is not None for r in used):
				selected = [(r, p) for r, p in parts if flt(r.debit) * line.amount > 0]
			items = {r.item for r, _pct in selected}
			line.proof = proof
			line.rows = selected
			line.source_rows = len(selected)
			line.item = items.pop() if len(items) == 1 else None
			line.source_row = selected[0][0].name if len(selected) == 1 else None
			line.allocated_from = ", ".join(sources) or None


def expected_share(center, direct, sources, shares, total):
	"""What standard allocation should have posted on `center`; None when the rows cannot tell."""
	if direct or len(sources) > 1:
		return None
	# valued rows hold no amount: the posted shares themselves must be in the allocation's proportion
	targets = shares[sources[0]]
	return sum(total.get(cc, 0) for cc in targets) * targets[center] / 100


def close(a, b, rows):
	return abs(a - b) <= 0.02 * (rows + 1)


def read_rows(voucher_type, names):
	for source in frappe.get_hooks("controlling_voucher_sources", {}).get(voucher_type, []):
		if not frappe.db.exists("DocType", source["doctype"]):
			continue
		meta = frappe.get_meta(source["doctype"])
		child = source["doctype"] != voucher_type
		item = "item_code" if meta.has_field("item_code") else "null"
		# table, columns and the amount expression come from the hooks of installed apps, never from a user
		sql = f"""select name, {"parent" if child else "name"} voucher_no, {source["account"]} account,
				{source.get("cost_center") or "null"} cost_center, {source.get("debit") or "null"} debit,
				{item} item
			from `tab{source["doctype"]}`
			where {"parenttype = %(type)s and parent" if child else "name"} in %(names)s
				and ifnull({source["account"]}, '') != ''"""
		for start in range(0, len(names), BATCH):
			for row in frappe.db.sql(
				sql, {"type": voucher_type, "names": names[start : start + BATCH]}, as_dict=True
			):
				row.doctype = source["doctype"]
				yield row


def get_allocations(company):
	"""{cost center: [(valid from, {target: percentage})]}, latest first, as ERPNext picks them."""
	parents = frappe.get_all(
		"Cost Center Allocation",
		filters={"company": company, "docstatus": 1},
		fields=["name", "main_cost_center", "valid_from"],
		order_by="valid_from desc, creation desc",
	)
	percentages = defaultdict(dict)
	for row in frappe.get_all(
		"Cost Center Allocation Percentage",
		filters={"parent": ("in", [p.name for p in parents] or [""])},
		fields=["parent", "cost_center", "percentage"],
	):
		percentages[row.parent][row.cost_center] = flt(row.percentage)
	out = defaultdict(list)
	for p in parents:
		out[p.main_cost_center].append((getdate(p.valid_from), percentages[p.name]))
	return out


def shares_on(allocations, cost_center, date):
	return next((t for start, t in allocations.get(cost_center, []) if start <= getdate(date)), {})


def measures(data):
	"""The coverage tests: (code, label, eligible lines, reasons that fail the test). Amounts are absolute,
	so a missing debit and a missing credit never hide each other."""
	tests = [
		("cost_center", _("Cost center present and valid"), "required", ("CC_MISSING", "CC_INVALID")),
		(
			"responsible",
			_("Responsible cost center, not the default one"),
			"required",
			("CC_MISSING", "CC_INVALID", "CC_DEFAULT"),
		),
		("statement", _("Mapped to a statement line"), "mapped", ("MAP_MISSING", "MAP_CONFLICT")),
		("rows", _("Proven by document rows"), "proof", ("REF_MISSING", "REF_AMOUNT", "SPLIT_UNCERTAIN")),
	]
	out = []
	for code, label, scope, failing in tests:
		if scope == "mapped":
			eligible = data.lines if data.mapped else []
		else:
			eligible = [line for line in data.lines if line[scope]]
		good = [line for line in eligible if not set(failing) & set(line.reasons)]
		value, covered = (sum(abs(line.amount) for line in part) for part in (eligible, good))
		out.append(
			frappe._dict(
				code=code,
				label=label,
				lines=len(eligible),
				vouchers=len({(line.voucher_type, line.voucher_no) for line in eligible}),
				value=value,
				covered_lines=len(good),
				covered_value=covered,
				# nothing to test is "not available", never 0% or 100%
				value_percent=covered / value * 100 if value else None,
				line_percent=len(good) / len(eligible) * 100 if eligible else None,
			)
		)
	return out
