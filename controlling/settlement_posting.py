"""Posts an approved Production Cost Settlement with documents of ERPNext, takes it back, and reads the books beside it.

Every document is a transaction of its own, which also keeps its name on the settlement: after a lost answer or a worker
that stopped, whoever continues finds what was posted and never posts it twice. Before each of them the company, the
settlement, the entries of its costs and the stock ledger of its goods are locked, in this order, and all of it is worked
out again. What differs from what was approved is not posted.

All of it runs with the rights of the person who approved, continued or reversed it."""

import json
import time

import frappe
from frappe import _
from frappe.utils import cstr, flt, get_datetime, getdate, now_datetime

from controlling import capabilities, coverage, management_lines, settled, settlement
from controlling.settlement import (
	BALANCE,
	CLAIM,
	DOCUMENT,
	JOURNAL,
	POOLED,
	RECONCILIATION,
	SETTLEMENT,
	SOURCE,
	STOCK_STEP,
)

(
	DRAFT,
	BLOCKED,
	PREVIEW,
	READY,
	REVIEW,
	APPROVED,
	POSTING,
	WAITING,
	FAILED,
	PARTLY,
	COMPLETED,
	CHANGED,
	REVERSING,
	NOT_REVERSED,
	REVERSED,
) = (
	"Draft",
	"Blocked",
	"Preview Only",
	"Ready",
	"Under Review",
	"Approved",
	"Posting",
	"Waiting for Repost",
	"Not Posted",
	"Partly Failed",
	"Completed",
	"Needs Review",
	"Reversing",
	"Reversal Failed",
	"Reversed",
)
TO_POST = (APPROVED, POSTING, WAITING, FAILED, PARTLY)
# what may still give goods another value, as somebody sees it who began before it did
BEFORE_POSTING = (DRAFT, BLOCKED, PREVIEW, READY, REVIEW, *TO_POST)
TO_REVERSE = (COMPLETED, CHANGED, WAITING, FAILED, PARTLY, APPROVED, NOT_REVERSED)
TRIES = 5  # of what met somebody else's lock, a little later each time
SHOWN = 200
KINDS = {
	"entries": "GL Entry",
	"costs": "Stock Entry",
	"receipts": "Stock Entry",
	"movements": "Stock Ledger Entry",
}


class Stopped(frappe.ValidationError):
	"""The books are not those of the approval, or do not take the document: nothing of this step was posted."""


# locks


def lock(name):
	"""The settlement as it is now, with what it rests on held until this transaction ends. The locks come before any other
	reading: from then on this transaction sees the books as they were when it got the last of them. A sale or an entry
	that is being stored takes the same rows in an order of its own; then the database ends one of the two, and as nothing
	was done here yet, it is only asked again."""
	return patiently(hold, name)


def hold(name):
	frappe.db.commit()
	company = frappe.db.get_value(SETTLEMENT, name, "company")
	frappe.db.commit()
	frappe.db.get_value("Company", company, "name", for_update=True)
	(found,) = frappe.db.sql(
		f"select from_date, to_date from `tab{SETTLEMENT}` where name = %s for update", name, as_dict=True
	)
	held = {SOURCE: [], BALANCE: []}
	for kind, first, second in frappe.db.sql(
		f"select kind, first_name, second_name from `tab{CLAIM}` where parent = %s order by kind, first_name, second_name for update",
		name,
	):
		held[kind].append((first, second))
	for account, center in held[SOURCE]:
		frappe.db.sql(
			"""select name from `tabGL Entry` where account = %s and cost_center = %s and company = %s
				and posting_date between %s and %s for update""",
			(account, center, company, found.from_date, found.to_date),
		)
	for item in sorted({item for item, _warehouse in held[BALANCE]}):
		frappe.db.sql(
			"select name from `tabStock Ledger Entry` where item_code = %s and company = %s and posting_datetime >= %s for update",
			(item, company, get_datetime(f"{found.from_date} 00:00:00")),
		)
	return frappe.get_doc(SETTLEMENT, name)


# rights


def refuse_preparer(doc):
	"""Whoever prepared the figures neither approves nor reverses them, whatever the company allows for allocations: these
	documents change the ledger."""
	if frappe.session.user in {doc.owner, doc.sent_by, *cstr(doc.prepared_by).split()}:
		frappe.throw(
			_("{0} prepared this settlement, so someone else must approve or reverse it.").format(
				frappe.utils.get_fullname(frappe.session.user)
			),
			frappe.PermissionError,
			title=_("Another person is needed"),
		)


def check_rights(doc, right):
	"""right: submit to post, cancel to take back. ERPNext's own rights on its documents count as well."""
	doc.check_permission(right)
	refuse_preparer(doc)
	settlement.refuse_limited(doc.company)
	for kind in {row.document_type for row in doc.documents}:
		if not frappe.has_permission(kind, right):
			frappe.throw(
				_("This settlement needs the right to {0} a {1}, which {2} does not have.").format(
					_(right), _(kind), frappe.utils.get_fullname(frappe.session.user)
				),
				frappe.PermissionError,
			)


# posting


def start(name, method="post"):
	"""Goes on in a worker once this request is stored."""
	if frappe.flags.in_test:
		return
	frappe.enqueue(
		f"controlling.settlement_posting.{method}",
		queue="long",
		job_id=f"production-cost-settlement-{method}-{name}",
		deduplicate=True,
		enqueue_after_commit=True,
		name=name,
	)


def post(name):
	"""Every document that is not there yet, one after another; then the check of the books."""
	frappe.set_user_lang(frappe.session.user)  # a worker starts in the language of the site
	doc = lock(name)
	if doc.docstatus != 1 or doc.status not in TO_POST:
		return frappe.db.rollback()
	check_rights(doc, "submit")
	doc.db_set({"status": POSTING, "findings": None})
	for step in [row.step for row in doc.documents if not row.document]:
		try:
			patiently(post_step, name, step)
		except Exception as e:
			return failed(name, step, e)
	finish(name)


def patiently(work, *args):
	"""Somebody else may hold what the work needs, or wait for what it holds: the database ends one of the two. The other
	one needs a moment to finish, or both would meet again."""
	for attempt in range(1, TRIES + 1):
		try:
			return work(*args)
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			frappe.db.rollback()
			if attempt == TRIES:
				raise
			time.sleep(attempt / 2)


def as_approved(doc):
	"""The figures as the books give them now. Raises Stopped when they are not those of the approval, or when the month may
	not be closed on them."""
	figures = settlement.compute(doc, lock=True)
	if figures.problems or figures.fingerprint != doc.fingerprint:
		raise Stopped(
			_("The books changed since the approval, so nothing more is posted. {0}").format(
				" ".join(
					[
						*(text for _code, text in figures.problems),
						*(line["text"] for line in changes(doc)["rows"][:5]),
					]
					or [
						_(
							"The entries are the same, so a setting or the version of the app gives another result."
						)
					]
				)
			)
		)
	if figures.closed:
		raise Stopped(" ".join(text for _code, text in figures.closed))
	return figures


def post_step(name, step):
	doc = lock(name)
	row = next(row for row in doc.documents if row.step == step)
	if row.document:
		return frappe.db.commit()
	figures = as_approved(doc)
	frappe.flags.posting_settlement = name
	try:
		made = (post_stock if step.startswith(STOCK_STEP) else post_sold)(doc, row, figures)
	finally:
		frappe.flags.posting_settlement = None
	row.db_set(
		{
			"document": made.name,
			"status": "Posted",
			"posted_on": now_datetime(),
			"posted_by": frappe.session.user,
			"error": None,
		}
	)
	if made.doctype == RECONCILIATION:
		settled.posted(doc, step, made)
	frappe.db.commit()  # the document and the settlement that knows of it, together or not at all


def post_stock(doc, row, figures):
	"""The same goods at their new value: no quantity goes in or out."""
	balances = [balance for balance in figures.balances if balance.step == row.step]
	when = figures.closing
	made = frappe.new_doc(RECONCILIATION)
	made.update(
		{
			"company": doc.company,
			"purpose": RECONCILIATION,
			"set_posting_time": 1,
			"posting_date": when.date(),
			"posting_time": when.time(),
			"expense_account": figures.policy.contra_account,
			"cost_center": figures.policy.contra_cost_center,
		}
	)
	for balance in balances:
		item = {
			"item_code": balance.item_code,
			"warehouse": balance.warehouse,
			"qty": balance.qty,
			"valuation_rate": balance.rate_after,
		}
		if balance.treatment == POOLED:
			# all the batches at the new rate, in a bundle of our own: left to itself, 15.62.0 copies the bundle that is there
			# with its old rate, and the document is submitted without any effect
			item.update(
				reconcile_all_serial_batch=1,
				use_serial_batch_fields=0,
				serial_and_batch_bundle=bundle(doc, balance, when),
				# ERPNext fills the one of what is there now by itself. Made by it, 15.62.0 leaves the company out, and
				# it is refused or gets the default company of the site
				current_serial_and_batch_bundle=bundle(doc, balance, when, out=True),
			)
		made.append("items", item)
	made.insert()
	made.submit()
	check_stock(made, balances, figures)
	return made


def bundle(doc, balance, when, out=False):
	made = frappe.new_doc("Serial and Batch Bundle")
	made.update(
		{
			"item_code": balance.item_code,
			"warehouse": balance.warehouse,
			"company": doc.company,
			"type_of_transaction": "Outward" if out else "Inward",
			"voucher_type": RECONCILIATION,
			"posting_date": when.date(),
			"posting_time": when.time(),
		}
	)
	for batch, qty in balance.batches.items():
		made.append(
			"entries",
			{
				"batch_no": batch,
				"qty": -float(qty) if out else float(qty),
				"warehouse": balance.warehouse,
				"incoming_rate": balance.rate_before if out else balance.rate_after,
				"is_outward": int(out),
			},
		)
	made.insert()
	return made.name


def check_stock(made, balances, figures):
	"""What ERPNext wrote, read back before it is kept."""
	if frappe.db.get_value(made.doctype, made.name, "docstatus") != 1:
		raise Stopped(_("{0} was put in a queue instead of being posted").format(made.name))
	if others := frappe.get_all(
		"Serial and Batch Bundle",
		{"voucher_no": made.name, "is_cancelled": 0, "company": ("!=", made.company)},
		pluck="company",
	):
		raise Stopped(
			_("ERPNext wrote a bundle of {0} for {1}").format(settlement.names(others), made.company)
		)
	for balance in balances:
		place = {"item_code": balance.item_code, "warehouse": balance.warehouse}
		(moved,) = frappe.db.sql(
			"""select sum(actual_qty) qty, sum(stock_value_difference) value from `tabStock Ledger Entry`
			where voucher_no = %s and item_code = %s and warehouse = %s and is_cancelled = 0""",
			(made.name, balance.item_code, balance.warehouse),
			as_dict=True,
		)
		qty, value = at(figures, place)
		if (
			flt(moved.qty, 6)
			or figures.units(moved.value) != balance.difference
			or flt(qty - balance.qty, 6)
			or figures.units(value) != balance.value_after
			or (
				balance.treatment == POOLED
				and figures.batches_of((balance.item_code, balance.warehouse)) != balance.batches
			)
		):
			raise Stopped(
				_(
					"{0} in {1}: ERPNext would leave {2} worth {3}, and the settlement is of {4} worth {5}"
				).format(
					balance.item_code,
					balance.warehouse,
					flt(qty, 6),
					flt(value, figures.digits),
					balance.qty,
					figures.money(balance.value_after),
				)
			)
	check_ledger(
		made,
		figures.policy.contra_account,
		figures.policy.contra_cost_center,
		-sum(b.difference for b in balances),
		figures,
	)


def at(figures, place):
	"""(quantity, value) in the stock ledger at the closing."""
	found = frappe.db.sql(
		"""select qty_after_transaction, stock_value from `tabStock Ledger Entry` where item_code = %(item_code)s
			and warehouse = %(warehouse)s and is_cancelled = 0 and posting_datetime <= %(closing)s
		order by posting_datetime desc, creation desc limit 1""",
		{**place, "closing": figures.closing},
	)
	return (flt(found[0][0]), flt(found[0][1])) if found else (0.0, 0.0)


def check_ledger(made, account, center, units, figures):
	"""The document put this much on the account and center, and nothing on another account of profit and loss."""
	found = frappe.db.sql(
		"""select g.account, g.cost_center, sum(g.debit - g.credit) from `tabGL Entry` g join `tabAccount` a on a.name = g.account
		where g.voucher_no = %s and g.is_cancelled = 0 and a.report_type = %s group by g.account, g.cost_center""",
		(made.name, coverage.PL),
	)
	posted = {(row[0], row[1]): figures.units(row[2]) for row in found if figures.units(row[2])}
	wanted = {(account, center): units} if not isinstance(account, dict) else account
	if posted != {key: value for key, value in wanted.items() if value}:
		raise Stopped(_("{0} would post something else than the settlement says").format(made.name))


def post_sold(doc, row, figures):
	"""Only between two accounts of profit and loss: the profit is the same."""
	policy, units = figures.policy, sum(source.sold for source in figures.sources.values())
	sides = {
		(policy.sold_account, policy.sold_cost_center): units,
		(policy.contra_account, policy.contra_cost_center): -units,
	}
	made = frappe.new_doc(JOURNAL)
	made.update(
		{
			"voucher_type": JOURNAL,
			"company": doc.company,
			"posting_date": figures.closing.date(),
			"user_remark": doc.name,
		}
	)
	for (account, center), part in sides.items():
		side = "debit_in_account_currency" if part > 0 else "credit_in_account_currency"
		made.append("accounts", {"account": account, "cost_center": center, side: figures.money(abs(part))})
	made.insert()
	made.submit()
	check_ledger(made, sides, None, None, figures)
	return made


def failed(name, step, error, reversing=False):
	"""Nothing of the step is kept. What was posted before it stays, and stays known."""
	frappe.db.rollback()
	frappe.local.message_log = []
	text = frappe.utils.strip_html(cstr(error)) or type(error).__name__
	if not isinstance(error, Stopped):
		frappe.log_error(
			title=f"controlling: {name} {step}", reference_doctype=SETTLEMENT, reference_name=name
		)
	doc = lock(name)
	row = next(row for row in doc.documents if row.step == step)
	row.db_set({"status": row.status if row.document else "Failed", "error": text[:500]})
	kept = any(row.document and not row.reversed_on for row in doc.documents)
	doc.db_set("status", NOT_REVERSED if reversing else PARTLY if kept else FAILED)
	frappe.db.commit()


def pending(company):
	"""{status: [Repost Item Valuation]} that ERPNext has not finished."""
	out = {}
	for row in frappe.get_all(
		"Repost Item Valuation",
		{"company": company, "docstatus": 1, "status": ("in", ("Queued", "In Progress", "Failed"))},
		["name", "status"],
	):
		out.setdefault(row.status, []).append(row.name)
	return out


def finish(name):
	"""Completed only when every document stands, no value is still being worked out, and the books say what was approved.
	Where no document was needed nothing asked yet whether the month may be closed now: it is asked here."""
	doc = lock(name)
	if (
		doc.docstatus != 1
		or doc.status not in (POSTING, WAITING)
		or any(not row.document for row in doc.documents)
	):
		return frappe.db.rollback()
	waits = pending(doc.company)
	if waits:
		text = _("ERPNext has not finished: {0}").format(
			settlement.names(n for found in waits.values() for n in found)
		)
		stopped = PARTLY if doc.documents else FAILED
		doc.db_set({"status": stopped if "Failed" in waits else WAITING, "findings": text})
		return frappe.db.commit()
	wrong = differences(doc)
	if not wrong and not doc.documents:
		try:
			as_approved(doc)
		except Stopped as e:
			doc.db_set({"status": FAILED, "findings": cstr(e)})
			return frappe.db.commit()
	doc.db_set(
		{
			"status": CHANGED if wrong else COMPLETED,
			"findings": "\n".join(wrong) or None,
			"completed_on": None if wrong else now_datetime(),
		}
	)
	frappe.db.commit()


def differences(doc):
	"""What the books say otherwise than the settlement, as text: its own effect, then what it rests on."""
	out = [
		_("{0} in {1}: {2} worth {3}, and the settlement left {4} worth {5}").format(
			row["item_code"],
			row["warehouse"],
			row["qty"],
			row["value"],
			row["wanted_qty"],
			row["wanted_value"],
		)
		for row in closing_stock(doc)
		if row["differs"]
	]
	out += [
		_("{0} {1} is not in effect").format(_(row.document_type), row.document)
		for row in doc.documents
		if row.document and frappe.db.get_value(row.document_type, row.document, "docstatus") != 1
	]
	return out + [line["text"] for line in changes(doc)["rows"][: settlement.SHOWN]]


def closing_stock(doc):
	figures = settlement.Settlement(doc)
	out = []
	for row in doc.balances:
		qty, value = at(figures, {"item_code": row.item_code, "warehouse": row.warehouse})
		out.append(
			{
				"item_code": row.item_code,
				"warehouse": row.warehouse,
				"qty": flt(qty, 6),
				"value": flt(value, figures.digits),
				"wanted_qty": flt(row.qty, 6),
				"wanted_value": flt(row.value_after, figures.digits),
				"differs": bool(flt(qty - row.qty, 6))
				or figures.units(value) != figures.units(row.value_after),
			}
		)
	return out


def compared(doc, figures):
	"""[(table, key, values at the approval, values now)] of every entry that is not what it was, None where there is none."""
	then = json.loads(doc.snapshot)
	now = json.loads(json.dumps(figures.look_again([row[1] for row in then["movements"].values()])))
	return [
		(table, key, then[table].get(key), now[table].get(key))
		for table in KINDS
		for key in sorted(then[table].keys() | now[table].keys())
		if then[table].get(key) != now[table].get(key)
	]


def changes(doc):
	"""{rows: [{table, kind, voucher, before, after, text}], count, difference} of the books now beside those of the approval,
	entry by entry: two changes that add up to nothing are two changes."""
	figures = settlement.Settlement(doc)
	rows, difference = [], 0
	for table, key, old, new in compared(doc, figures):
		kind = (
			_("New Entry")
			if old is None
			else _("Entry No Longer There")
			if new is None
			else _("Changed Entry")
		)
		whole = table in ("entries", "costs")
		figure = [None if row is None else figures.money(row[-1]) if whole else row[-1] for row in (old, new)]
		if table == "entries":
			difference += (new[-1] if new else 0) - (old[-1] if old else 0)
		voucher = (new or old)[0]
		rows.append(
			{
				"table": KINDS[table],
				"key": key,
				"kind": kind,
				"voucher": voucher,
				"before": figure[0],
				"after": figure[1],
				"text": f"{kind}: {voucher}, {figure[0] if figure[0] is not None else '–'} → {figure[1] if figure[1] is not None else '–'}",
			}
		)
	return {"rows": rows, "count": len(rows), "difference": figures.money(difference)}


def since_approval(doc):
	"""Why the figures of an approved settlement cannot stand beside the books as they are now, as text, a line for each
	document; nothing when they can. The status does not tell: goods that come back to a warehouse the settlement never saw,
	or entries of an earlier month, leave it as it is. Nothing is written.

	What moved after the closing time left at the new value, and is no change."""
	try:
		on_record = KINDS.keys() <= json.loads(doc.snapshot).keys()
	except (TypeError, ValueError, AttributeError):
		on_record = False
	if not on_record:
		return [_("what the books were at the approval is not on record")]
	figures = settlement.Settlement(doc)
	found = {}  # {(order, voucher): [what is different]}
	for table, key, old, new in compared(doc, figures):
		row = new or old
		if table == "movements" and old is None and get_datetime(row[3]) > figures.closing:
			continue
		found.setdefault((0 if old is None else 1 if new is None else 2, row[0]), []).append(
			(table, key, old, new)
		)
	out = []
	for (order, voucher), rows in sorted(found.items()):
		details = list(dict.fromkeys(filter(None, (what_changed(figures, *row) for row in rows))))
		text = (
			_("{0} came after the approval"),
			_("{0} is no longer in effect"),
			_("{0} is not what it was at the approval"),
		)[order].format(voucher_text(voucher, rows[0]))
		more = [_("{0} more").format(len(details) - 3)] if len(details) > 3 else []
		out.append(f"{text}: {'; '.join([*details[:3], *more])}" if details else text)
	out += effects_changed(doc, figures)
	if len(out) > settlement.SHOWN:
		out[settlement.SHOWN :] = [_("{0} more").format(len(out) - settlement.SHOWN)]
	return out


def voucher_text(voucher, row):
	"""The document with its kind and its date, as somebody looks for it."""
	table, key, old, new = row
	values = new or old
	if table == "entries":
		kind, date = values[1], values[4]
	elif table == "movements":
		kind, date = frappe.db.get_value("Stock Ledger Entry", key, "voucher_type"), values[3][:10]
	else:
		kind, date = "Stock Entry", frappe.db.get_value("Stock Entry", voucher, "posting_date")
	return " ".join(
		filter(None, (kind and _(kind), voucher, date and f"({frappe.format(getdate(date), 'Date')})"))
	)


def what_changed(figures, table, key, old, new):
	"""The goods or the account an entry is of, and its figures at the approval and now."""
	values = new or old
	if table == "movements":
		place = _("{0} in {1}").format(values[1], values[2])
		said = [row and _("{0} worth {1}").format(row[4], row[5]) for row in (old, new)]
	elif table == "entries":
		place = f"{values[2]}, {values[3]}"
		said = [row and str(figures.money(row[-1])) for row in (old, new)]
	else:  # what the entry made or loaded: its movement and its credit say the rest
		return ""
	return f"{place}: {' → '.join(filter(None, said))}"


def effects_changed(doc, figures):
	"""What the documents of the settlement do to the stock now, where it is not what was approved: ERPNext works them out
	again when an entry is put before them, in an earlier month as well."""
	out = [
		_("{0} {1} is not in effect").format(_(row.document_type), row.document)
		for row in doc.documents
		if row.document and frappe.db.get_value(row.document_type, row.document, "docstatus") != 1
	]
	documents = {row.step: row.document for row in doc.documents if row.document_type == RECONCILIATION}
	for row in doc.balances:
		(moved,) = frappe.db.sql(
			"""select sum(actual_qty), sum(stock_value_difference) from `tabStock Ledger Entry`
			where voucher_no = %s and item_code = %s and warehouse = %s and is_cancelled = 0""",
			(documents.get(row.step), row.item_code, row.warehouse),
		)
		qty, value = at(figures, {"item_code": row.item_code, "warehouse": row.warehouse})
		if figures.units(moved[1]) != figures.units(row.difference):
			out.append(
				_("{0} changes the value of {1} in {2} by {3} now, and {4} was approved").format(
					documents.get(row.step),
					row.item_code,
					row.warehouse,
					flt(moved[1], figures.digits),
					row.difference,
				)
			)
		elif (
			flt(moved[0], 6)
			or flt(qty - row.qty, 6)
			or figures.units(value) != figures.units(row.value_after)
		):
			out.append(
				_("{0} in {1}: {2} worth {3}, and the settlement left {4} worth {5}").format(
					row.item_code,
					row.warehouse,
					flt(qty, 6),
					flt(value, figures.digits),
					flt(row.qty, 6),
					flt(row.value_after, figures.digits),
				)
			)
	return out


def all_posted(doc):
	return all(row.document and not row.reversed_on for row in doc.documents)


def confirm(name):
	"""A settlement that needed a review is complete again when the books say what was approved."""
	doc = lock(name)
	if doc.docstatus != 1 or doc.status != CHANGED or not all_posted(doc):
		return frappe.db.rollback()
	if wrong := differences(doc):
		frappe.db.rollback()
		frappe.throw("<br>".join(wrong), title=_("The books still differ"))
	figures = settlement.Settlement(doc)
	if doc.documents:  # they stand in the books since before the period was closed
		figures.check_reposts()
	else:
		figures.check_time()
	if figures.closed:
		frappe.db.rollback()
		frappe.throw(
			"<br>".join(text for _code, text in figures.closed), title=_("The month cannot be closed now")
		)
	doc.db_set({"status": COMPLETED, "findings": None})
	frappe.db.commit()


def ledger_of(doc):
	"""What each document put on every account and center, as the ledger has it, to open beside the plan."""
	out = []
	for row in doc.documents:
		if not row.document:
			continue
		entries = frappe.db.sql(
			"""select account, cost_center, sum(debit) debit, sum(credit) credit from `tabGL Entry` where voucher_type = %s
				and voucher_no = %s and is_cancelled = 0 group by account, cost_center order by account""",
			(row.document_type, row.document),
			as_dict=True,
		)
		out.append(
			{
				"step": row.step,
				"document_type": row.document_type,
				"document": row.document,
				"entries": entries,
			}
		)
	return out


# taking it back


def dependents(doc):
	"""What has to be taken back or finished first, as text. Asked again before every document: goods may have left at the
	value of the settlement since the last one was cancelled."""
	figures = settlement.Settlement(doc)
	out = []
	stands = [row for row in doc.documents if row.document and not row.reversed_on]
	own = [row.document for row in doc.documents if row.document] or [""]
	# only the goods that a document in effect gave another value: a settlement that revalued nothing, no longer does, or did
	# it in one warehouse and was refused in the next, has no hold on the others
	revalued = {row.step: row.document for row in stands if row.document_type == RECONCILIATION}
	places = [(row.item_code, row.warehouse) for row in doc.balances if row.step in revalued]
	out += unlinked(doc, revalued)
	if places:
		later = frappe.db.sql_list(
			"""select distinct voucher_no from `tabStock Ledger Entry` where company = %s and is_cancelled = 0
				and (item_code, warehouse) in %s and posting_datetime >= %s and voucher_no not in %s""",
			(doc.company, places, figures.closing, own),
		)
		if later:
			out.append(
				_(
					"The goods moved after the settlement, at its value: {0}. Cancel these entries first, or leave the settlement and correct the difference in a later month."
				).format(settlement.names(later))
			)
		reserved = frappe.db.sql_list(
			"""select distinct name from `tabStock Reservation Entry` where docstatus = 1 and (item_code, warehouse) in %s
				and reserved_qty > delivered_qty and status not in ('Delivered', 'Cancelled')""",
			(places,),
		)
		if reserved:
			out.append(
				_("Stock is reserved: {0}. ERPNext does not revalue reserved stock.").format(
					settlement.names(reserved)
				)
			)
	if runs := allocated(doc):
		out.append(
			_("The released cost of the period was allocated by {0}. Reverse it first.").format(
				settlement.names(runs)
			)
		)
	if stands:
		figures.check_frozen(figures.closing.date())
		out += [text for _code, text in figures.closed]
	# once the first document is cancelled, what waits is the work of that cancellation
	if not any(row.reversed_on for row in doc.documents) and (waits := pending(doc.company)):
		out.append(
			_("ERPNext has not finished: {0}").format(
				settlement.names(n for found in waits.values() for n in found)
			)
		)
	return out


def unlinked(doc, revalued):
	"""Which goods a document valued is on the settlement and on the document itself. Where they differ nobody can tell whose
	movements to look for, as text."""
	out = []
	for step, document in revalued.items():
		planned = {(row.item_code, row.warehouse) for row in doc.balances if row.step == step}
		made = set(
			frappe.db.sql(
				"select item_code, warehouse from `tabStock Reconciliation Item` where parent = %s", document
			)
		)
		if not made or planned != made:
			out.append(
				_("{0} valued other goods than the settlement has for it: {1}").format(
					document,
					settlement.names(_("{0} in {1}").format(*place) for place in planned ^ made) or "–",
				)
			)
	return out


def allocated(doc):
	"""The applied runs that moved cost this settlement released."""
	sources = {(row.expense_account, row.cost_center) for row in doc.sources}
	entries = {
		row.name
		for row in frappe.get_all(
			"GL Entry",
			{
				"company": doc.company,
				"is_cancelled": 0,
				"posting_date": ("between", [doc.from_date, doc.to_date]),
				"account": ("in", [a for a, _c in sources] or [""]),
			},
			["name", "account", "cost_center"],
		)
		if (row.account, row.cost_center) in sources
	}
	moved = management_lines.consumed(doc.company, doc.from_date, doc.to_date)
	return {run for name in entries & moved.keys() for run in cstr(moved[name].runs).split(",")}


def begin_reversal(name, reason):
	doc = lock_for_decision(name)
	if doc.docstatus != 1 or doc.status not in TO_REVERSE:
		frappe.throw(_("{0} cannot be reversed while it is {1}").format(name, _(doc.status)))
	if found := dependents(doc):
		frappe.throw("<br>".join(found), title=_("Not reversed"))
	doc.db_set(
		{"status": REVERSING, "reversal_reason": reason, "reversed_by": frappe.session.user, "findings": None}
	)
	start(name, "reverse")


def lock_for_decision(name):
	"""The company, then the settlement, as it is now. Nothing else is held, for nothing is posted here."""
	company = frappe.db.get_value(SETTLEMENT, name, "company")
	frappe.db.get_value("Company", company, "name", for_update=True)
	frappe.db.get_value(SETTLEMENT, name, "name", for_update=True)
	doc = frappe.get_doc(SETTLEMENT, name, for_update=True)
	return doc


def reverse(name):
	"""The documents, the last one first; then the settlement itself, once the stock has the value of before."""
	frappe.set_user_lang(frappe.session.user)
	doc = lock(name)
	if doc.docstatus != 1 or doc.status != REVERSING:
		return frappe.db.rollback()
	check_rights(doc, "cancel")
	frappe.db.commit()
	for step in [row.step for row in reversed(doc.documents) if row.document and not row.reversed_on]:
		try:
			patiently(reverse_step, name, step)
		except Exception as e:
			return failed(name, step, e, reversing=True)
	finish_reversal(name)


def reverse_step(name, step):
	doc = lock(name)
	row = next(row for row in doc.documents if row.step == step)
	if row.reversed_on:
		return frappe.db.commit()
	made = frappe.get_doc(row.document_type, row.document)
	if made.docstatus == 1:
		if found := dependents(doc):
			raise Stopped(" ".join(found))
		frappe.flags.posting_settlement = name
		try:
			made.cancel()
		finally:
			frappe.flags.posting_settlement = None
	row.db_set({"status": "Reversed", "reversed_on": now_datetime(), "error": None})
	frappe.db.commit()


def finish_reversal(name):
	doc = lock(name)
	if (
		doc.docstatus != 1
		or doc.status != REVERSING
		or any(row.document and not row.reversed_on for row in doc.documents)
	):
		return frappe.db.rollback()
	waits = pending(doc.company)
	if waits:
		text = _("ERPNext has not finished: {0}").format(
			settlement.names(n for found in waits.values() for n in found)
		)
		doc.db_set({"status": NOT_REVERSED if "Failed" in waits else REVERSING, "findings": text})
		return frappe.db.commit()
	figures = settlement.Settlement(doc)
	if wrong := [*not_restored(doc, figures), *left_behind(doc, figures)]:
		doc.db_set({"status": NOT_REVERSED, "findings": "\n".join(wrong)})
		return frappe.db.commit()
	doc.flags.reversed = True
	doc.findings = None
	doc.cancel()
	frappe.db.commit()


def batches_at_approval(doc):
	"""{(item, warehouse): [(batch, quantity)]} as the approval kept them, see Settlement.read_result."""
	try:
		return {(row[0], row[1]): row[5] for row in json.loads(doc.snapshot)["balances"]}
	except (TypeError, ValueError, KeyError, IndexError):
		return {}


def not_restored(doc, figures):
	"""How the goods that a document of the settlement valued differ now from what they were before it, as text: quantity,
	value, and the quantity of every batch, as the approval kept them. Goods whose document was never posted were not
	touched."""
	posted = {row.step for row in doc.documents if row.document}
	kept = batches_at_approval(doc)
	out = []
	for row in doc.balances:
		if row.step not in posted:
			continue
		place = row.item_code, row.warehouse
		qty, value = at(figures, {"item_code": row.item_code, "warehouse": row.warehouse})
		if flt(qty - row.qty, 6) or figures.units(value) != figures.units(row.value_before):
			out.append(
				_(
					"{0} in {1}: {2} worth {3} after the reversal, and {4} worth {5} before the settlement"
				).format(*place, flt(qty, 6), flt(value, figures.digits), flt(row.qty, 6), row.value_before)
			)
		if place not in kept:
			out.append(
				_(
					"{0} in {1}: what its batches were at the approval is not on record, so it cannot be told whether they are there again"
				).format(*place)
			)
			continue
		then = {batch: flt(qty, 6) for batch, qty in kept[place]}
		now = {batch: flt(float(qty), 6) for batch, qty in figures.batches_of(place).items()}
		out += [
			_("{0} in {1}, batch {2}: {3} after the reversal, and {4} before the settlement").format(
				*place, batch, now.get(batch, 0), then.get(batch, 0)
			)
			for batch in sorted({*then, *now}, key=cstr)
			if then.get(batch, 0) != now.get(batch, 0)
		]
	return out


def left_behind(doc, figures):
	"""What the documents of the settlement still do to the ledgers after they were taken back, as text. ERPNext keeps the
	entries of a cancelled document, marked as cancelled or with opposite ones beside them: both come to nothing here."""
	out = []
	for row in doc.documents:
		if not row.document:
			continue
		if frappe.db.get_value(row.document_type, row.document, "docstatus") != 2:
			out.append(
				_("{0} {1} is not there as a cancelled document").format(_(row.document_type), row.document)
			)
		for table, places, amount in (
			("GL Entry", "account, cost_center", "debit - credit"),
			("Stock Ledger Entry", "item_code, warehouse", "stock_value_difference"),
		):
			for line in frappe.db.sql(
				f"""select company, concat_ws(' · ', {places}) place, sum({amount}) amount from `tab{table}`
				where voucher_type = %s and voucher_no = %s and is_cancelled = 0 group by company, {places}""",
				(row.document_type, row.document),
				as_dict=True,
			):
				if figures.units(line.amount):
					out.append(
						_("{0} still has {1} on {2} in {3}, of {4}").format(
							row.document,
							figures.money(figures.units(line.amount)),
							line.place,
							_(table),
							line.company,
						)
					)
	return out


def follow_up():
	"""Every hour: goes on where only ERPNext's own work was waited for, or where the worker ended after the last document and
	before the check of the books. It never posts or cancels a document of ERPNext."""
	for name, status, by in frappe.get_all(
		SETTLEMENT,
		{"docstatus": 1, "status": ("in", (POSTING, WAITING, REVERSING))},
		["name", "status", "reversed_by"],
		as_list=True,
	):
		user = frappe.session.user
		try:
			if status in (POSTING, WAITING):
				finish(name)
			elif by and frappe.db.get_value("User", by, "enabled"):
				frappe.set_user(by)  # the settlement is cancelled with the rights of who reversed it
				finish_reversal(name)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"controlling: {name}", reference_doctype=SETTLEMENT, reference_name=name)
			frappe.db.commit()
		finally:
			frappe.set_user(user)


# what others do to its books


def ledger_changed(doc, method=None):
	"""GL Entry and Stock Ledger Entry: a new entry, or the cancellation of one, on what a completed settlement rests on.
	Goods that move after the closing are ordinary: they leave at the new value.

	The entry may have begun before the settlement was posted, and then it goes on seeing it as it was. So what decides is
	read as it is now, with a lock, and only for an entry that concerns a settlement."""
	if frappe.flags.posting_settlement or not getdate(doc.posting_date):
		return
	if doc.doctype == "Stock Ledger Entry":
		refuse_old_value(doc)
	month = frappe.get_all(
		SETTLEMENT,
		{
			"company": doc.company,
			"docstatus": ("<", 2),
			"from_date": ("<=", doc.posting_date),
			"to_date": (">=", doc.posting_date),
		},
		pluck="name",
	)
	if not month:
		return
	of = frappe._dict(company=doc.company, from_date=doc.posting_date)
	if doc.doctype == "GL Entry":
		key = settlement.source_key(of, doc.account, doc.cost_center)
		made = False
	else:
		key = settlement.balance_key(of, doc.item_code, doc.warehouse)
		# goods nobody made before: they take a share of the month's cost as well
		made = (
			doc.voucher_type == "Stock Entry"
			and frappe.db.get_value("Stock Entry", doc.voucher_no, "purpose") == "Manufacture"
		)
	try:
		held = frappe.db.sql_list(
			f"select parent from `tab{CLAIM}` where active_key = %s lock in share mode nowait", key
		)
	except frappe.QueryTimeoutError:
		# it is being posted or taken back right now. The worker reads the entries of what it holds after this one is
		# stored, and finds it by itself
		return
	for name, status in frappe.db.sql(
		f"select name, status from `tab{SETTLEMENT}` where name in %s and docstatus = 1 lock in share mode",
		(month if made else held or [""],),
	):
		if status == COMPLETED and not frappe.db.exists(
			DOCUMENT, {"parent": name, "document": doc.voucher_no}
		):
			needs_review(
				name,
				_("{0} {1} of {2}").format(
					_(doc.voucher_type), doc.voucher_no, frappe.format(doc.posting_date, "Date")
				),
			)


def refuse_old_value(line):
	"""An entry that began before a settlement gave the goods another value, or took that back, and is stored after it. ERPNext
	15.62.0 works out the value of batches and the rate of a transfer from what the entry read when it began, and looks for
	the ledger line before it among those of an earlier time. The goods would leave at the value from before, and nothing
	would work it out again. So it is refused, before anything of its document is kept."""
	months = frappe.get_all(
		SETTLEMENT,
		{"company": line.company, "docstatus": ("<", 2), "to_date": ("<=", line.posting_date)},
		["to_date", "status"],
	)
	if not months:
		return
	valued = f"""select voucher_no, creation from `tabStock Ledger Entry` where item_code = %s and warehouse = %s
		and is_cancelled = 0 and voucher_type = '{RECONCILIATION}' and voucher_no != %s and posting_date in %s
		and posting_datetime <= %s"""
	of = (
		line.item_code,
		line.warehouse,
		line.voucher_no,
		[month.to_date for month in months],
		line.posting_datetime,
	)
	began_with = dict(frappe.db.sql(valued, of))
	changed = set()
	if began_with:
		changed = began_with.keys() - frappe.db.sql_list(
			f"select name from `tab{RECONCILIATION}` where name in %s and docstatus = 1 lock in share mode",
			(list(began_with),),
		)
	# who sees a settlement as posted began after its documents, so an ordinary entry stops here
	if any(month.status in BEFORE_POSTING for month in months):
		# the lines ERPNext locks a moment later, when it looks for the one before
		for name, creation in frappe.db.sql(f"{valued} for update", of):
			if name not in began_with or creation >= get_datetime(line.creation):
				changed.add(name)
	if changed:
		frappe.throw(
			_(
				"{0} changed the value of {1} in {2} while this entry was being stored, and it would leave at the value from before. Nothing of it was kept: submit it again."
			).format(settlement.names(changed), line.item_code, line.warehouse),
			title=_("The value of the goods has just changed"),
		)


def needs_review(name, text):
	frappe.db.set_value(
		SETTLEMENT,
		name,
		{
			"status": CHANGED,
			"findings": _("The books changed since: {0}. Open Compare With the Books.").format(text),
		},
	)


def before_cancel_document(doc, method=None):
	"""Stock Reconciliation and Journal Entry: one that a settlement posted goes back only with the settlement."""
	found = settled_by(doc)
	if found and frappe.flags.posting_settlement != found:
		frappe.throw(
			_("{0} belongs to {1}. Reverse the settlement instead: it also frees its costs.").format(
				doc.name, found
			),
			title=_("Posted by a settlement"),
		)


def on_cancel_document(doc, method=None):
	"""Called after ERPNext's own: the settlement that cancels its document is no reason to keep it."""
	if settled_by(doc):
		doc.ignore_linked_doctypes = (*(doc.get("ignore_linked_doctypes") or ()), SETTLEMENT)


def settled_by(doc):
	found = frappe.db.get_value(
		DOCUMENT, {"document_type": doc.doctype, "document": doc.name, "docstatus": 1}, "parent"
	)
	return found if found and frappe.db.get_value(SETTLEMENT, found, "docstatus") == 1 else None


def versions():
	return ", ".join(f"{app} {version}" for app, version in capabilities.versions().items())
