"""Lists what the findings of 0.14.1 may concern among the production settlements of a site, for finance to look at.

With a company it is of that company alone, by its whole name; of all of them only when none is given.

It only reads: the session of the database is set to read only first, so nothing can be written by mistake, and nothing is
decided here. A line is a question, not a verdict. It runs with 0.14.0 and with 0.14.1, by an administrator of the server:

    cd sites
    ../env/bin/python ../apps/controlling/docs/tools/settlements_to_check.py <site> [company] > settlements_to_check.csv
"""

import csv
import json
import re
import sys

import frappe
from frappe.utils import cstr, flt, get_datetime

OWN_VALUES = ("Weight of Each Receipt", "Amount of Each Receipt")
RETURNS = {"Sales Invoice": "sales_invoice_item", "Delivery Note": "dn_detail"}
PLAIN = re.compile(r"[0-9]+(\.[0-9]+)?")
COLUMNS = (
	"finding",
	"company",
	"month",
	"settlement",
	"status",
	"account",
	"cost_center",
	"voucher",
	"row",
	"as_settled",
	"as_found",
	"settlement_difference",
	"documents",
	"what_to_look_at",
)
SETTLEMENT = "Production Cost Settlement"


def rows(query, *values):
	return frappe.db.sql(query, values, as_dict=True)


class Reader:
	def __init__(self, company=None):
		self.company, self.out = company, []

	def of_company(self):
		"""(condition, values) for a query: the name as it is, never a pattern. `_` and `%` are letters of a name."""
		return ("", ()) if self.company is None else ("and company = %s", (self.company,))

	def add(self, finding, text, doc=None, **more):
		line = {"finding": finding, "what_to_look_at": text, **more}
		if doc:
			line.update(
				company=doc.company,
				month=cstr(doc.from_date)[:7],
				settlement=doc.name,
				status=doc.status,
				settlement_difference=doc.total_difference,
				documents=", ".join(f"{d.document_type} {d.document}" for d in doc.posted) or "none",
			)
		self.out.append(line)

	def run(self):
		self.policies()
		condition, values = self.of_company()
		for doc in rows(
			f"""select name, company, from_date, to_date, closing_on, status, docstatus, policy, total_difference, completed_on,
				snapshot from `tab{SETTLEMENT}` where (docstatus = 1 or status = 'Reversed') {condition}
			order by company, from_date, name""",
			*values,
		):
			doc.posted = rows(
				"""select document_type, document from `tabProduction Settlement Document`
				where parent = %s and ifnull(document, '') != '' order by idx""",
				doc.name,
			)
			doc.costs = rows(
				"select * from `tabProduction Settlement Source` where parent = %s order by idx", doc.name
			)
			if doc.docstatus == 1:
				self.loaded_without_entry(doc)
				self.weights(doc)
				self.files(doc)
				self.closed_early(doc)
				self.returns(doc)
			else:
				self.taken_back(doc)
		return self.out

	def policies(self):
		"""Which months may be posted now. A policy holds until the next one of the company."""
		condition, values = self.of_company()
		for row in rows(
			f"""select name, company, valid_from, post_plain_items, post_pooled_batches,
				lead(valid_from) over (partition by company order by valid_from, creation) until_date
			from `tabProduction Settlement Policy` where docstatus = 1 {condition} order by company, valid_from""",
			*values,
		):
			opened = [
				text
				for field, text in (
					("post_plain_items", "items without batches"),
					("post_pooled_batches", "batches that share one value"),
				)
				if row[field]
			]
			self.add(
				"POLICY_OPEN" if opened else "POLICY_CLOSED",
				f"open for {' and '.join(opened)}: approve no new settlement until the trial is accepted"
				if opened
				else "closed: settlements can only be previewed",
				company=row.company,
				month=f"{cstr(row.valid_from)[:7]} to {cstr(row.until_date)[:7] or 'now'}",
				voucher=row.name,
			)

	def loaded_without_entry(self, doc):
		for cost in doc.costs:
			if flt(cost.loaded) <= 0 or cost.entries:
				continue
			(now,) = rows(
				"""select count(*) entries, sum(debit - credit) amount from `tabGL Entry` where company = %s and account = %s
					and cost_center = %s and posting_date between %s and %s and is_cancelled = 0""",
				doc.company,
				cost.expense_account,
				cost.cost_center,
				doc.from_date,
				doc.to_date,
			)
			self.add(
				"LOADED_WITHOUT_ENTRY",
				"goods carry this cost and the settlement found no expense entry: it took the whole amount off them again",
				doc,
				account=cost.expense_account,
				cost_center=cost.cost_center,
				as_settled=f"loaded {cost.loaded}, difference {cost.difference}",
				as_found=f"{now.entries} entries now, {flt(now.amount)}",
			)

	def weights(self, doc):
		"""The rows of weights beside the weights that were used."""
		costs = {(c.expense_account, c.cost_center): c for c in doc.costs}
		used = {}
		for row in rows("select * from `tabProduction Settlement Receipt` where parent = %s", doc.name):
			used[row.expense_account, row.cost_center, row.stock_entry, row.stock_entry_row] = row
		seen = set()
		for row in rows(
			"select * from `tabProduction Settlement Basis` where parent = %s order by idx", doc.name
		):
			cost = costs.get((row.expense_account, row.cost_center))
			hits = [
				key
				for key, receipt in used.items()
				if key[:3] == (row.expense_account, row.cost_center, cstr(row.stock_entry).strip())
				and row.stock_entry_row in (None, "", receipt.stock_entry_row)
				and row.item_code in (None, "", receipt.item_code)
				and flt(receipt.weight) == flt(row.value)
			]
			more = dict(account=row.expense_account, cost_center=row.cost_center, voucher=row.stock_entry)
			if not cost:
				text = "the row names no cost of the settlement, so its receipt took nothing"
			elif cost.basis not in OWN_VALUES:
				text = f"this cost is divided by {cost.basis}, so the row was not used"
			elif not hits and flt(row.value):
				text = "no receipt of the settlement has this weight"
			else:
				seen.update(hits)
				continue
			self.add("ROW_NOT_USED", text, doc, row=row.idx, as_settled=row.value, **more)
		for key, row in sorted(used.items()):
			cost = costs.get(key[:2])
			if cost and cost.basis in OWN_VALUES:
				self.add(
					"SHARE_TO_COMPARE",
					"compare with the file the weights came from: the value kept does not say how the number was written",
					doc,
					account=key[0],
					cost_center=key[1],
					voucher=key[2],
					as_settled=f"weight {row.weight}, share {row.eligible}, loaded {row.loaded}, difference {row.difference}",
				)
		if any(cost.basis in OWN_VALUES for cost in doc.costs):
			made = rows(
				"""select d.name, d.parent, d.item_code from `tabStock Entry Detail` d join `tabStock Entry` s on s.name = d.parent
				where s.company = %s and s.docstatus = 1 and s.purpose = 'Manufacture' and d.is_finished_item = 1
					and s.posting_date between %s and %s order by d.parent, d.idx""",
				doc.company,
				doc.from_date,
				doc.to_date,
			)
			for key, cost in costs.items():
				if cost.basis not in OWN_VALUES:
					continue
				for row in made:
					found = used.get((*key, row.parent, row.name))
					if not found or not flt(found.weight):
						self.add(
							"RECEIPT_TAKES_NOTHING",
							f"{row.item_code} took nothing of this cost: was that meant, or are these goods it does not belong to?",
							doc,
							account=key[0],
							cost_center=key[1],
							voucher=row.parent,
						)

	def files(self, doc):
		"""Numbers of the attached files that can be read in more than one way."""
		for name, file_name in frappe.db.sql(
			"select name, file_name from tabFile where attached_to_doctype = %s and attached_to_name = %s",
			(SETTLEMENT, doc.name),
		):
			if not cstr(file_name).lower().endswith((".csv", ".xlsx", ".xlsm")):
				continue
			try:
				content = frappe.get_doc("File", name).get_content()
				for number, value in read_values(file_name, content):
					self.add(
						"FILE_NUMBER",
						"0.14.0 took the comma out, or read zero",
						doc,
						voucher=file_name,
						row=number,
						as_found=value,
					)
			except Exception as e:
				self.add("FILE_NOT_READ", f"{type(e).__name__}: open it by hand", doc, voucher=file_name)

	def closed_early(self, doc):
		if doc.posted or not doc.completed_on:
			return
		early = get_datetime(doc.completed_on) < get_datetime(doc.closing_on)
		self.add(
			"CLOSED_BEFORE_ITS_TIME" if early else "CLOSED_WITHOUT_DOCUMENTS",
			"completed before the closing time: compare with the books again"
			if early
			else "what was frozen or still being valued at that time is not kept: compare with the books again",
			doc,
			as_settled=cstr(doc.completed_on),
			as_found=cstr(doc.closing_on),
		)

	def returns(self, doc):
		for kind, original in RETURNS.items():
			for row in rows(
				f"""select r.return_against voucher, d.`{original}` detail, l.item_code, sum(l.stock_value_difference) value,
					group_concat(distinct r.name order by r.name) returns
				from `tab{kind}` r join `tab{kind} Item` d on d.parent = r.name
				join `tabStock Ledger Entry` l on l.voucher_type = %s and l.voucher_no = r.name and l.voucher_detail_no = d.name
					and l.is_cancelled = 0
				where r.is_return = 1 and r.docstatus = 1 and l.company = %s and l.posting_datetime between %s and %s
					and exists (select 1 from `tabProduction Settlement Line` s where s.settlement = %s and s.kind = 'Sale'
						and s.voucher_no = r.return_against and s.voucher_detail_no = d.`{original}`)
				group by r.return_against, d.`{original}`, l.item_code""",
				kind,
				doc.company,
				f"{doc.from_date} 00:00:00",
				doc.closing_on,
				doc.name,
			):
				self.add(
					"REPORT_TOO_HIGH",
					"Settled Production Cost of 0.14.0 showed the original cost of this sale too high by this amount. The books are right.",
					doc,
					voucher=f"{kind} {row.voucher}",
					as_found=flt(row.value, 6),
					row=row.returns,
				)

	def taken_back(self, doc):
		"""A settlement that says Reversed: its documents are cancelled, come to nothing, and the batches are there again."""
		for made in doc.posted:
			if frappe.db.get_value(made.document_type, made.document, "docstatus") != 2:
				self.add("NOT_TAKEN_BACK", "the document is not cancelled", doc, voucher=made.document)
			for left in rows(
				"""select account, cost_center, sum(debit - credit) amount from `tabGL Entry` where voucher_type = %s
					and voucher_no = %s and is_cancelled = 0 group by account, cost_center""",
				made.document_type,
				made.document,
			):
				if flt(left.amount, 6):
					self.add(
						"NOT_TAKEN_BACK",
						"the cancelled document still has an amount on this account",
						doc,
						account=left.account,
						cost_center=left.cost_center,
						voucher=made.document,
						as_found=left.amount,
					)
		if not doc.posted:
			return
		for balance in json.loads(doc.snapshot or "{}").get("balances") or ():
			item, warehouse, _qty, _value, _difference, batches = balance
			then = {batch: flt(qty, 6) for batch, qty in batches}
			now = {}
			for row in rows(
				"""select e.batch_no, sum(e.qty) qty from `tabSerial and Batch Entry` e
					join `tabStock Ledger Entry` l on l.serial_and_batch_bundle = e.parent
				where l.item_code = %s and l.warehouse = %s and l.is_cancelled = 0 and l.posting_datetime <= %s group by e.batch_no
				union all select batch_no, sum(actual_qty) from `tabStock Ledger Entry` where item_code = %s and warehouse = %s
					and is_cancelled = 0 and posting_datetime <= %s and ifnull(batch_no, '') != ''
					and ifnull(serial_and_batch_bundle, '') = '' group by batch_no""",
				*(item, warehouse, doc.closing_on) * 2,
			):
				now[row.batch_no] = flt(now.get(row.batch_no, 0) + flt(row.qty), 6)
			now = {batch: qty for batch, qty in now.items() if qty}
			if then != now:
				self.add(
					"BATCHES_DIFFER",
					"the batches at the closing are not those of the approval: they moved since, or the reversal left them so",
					doc,
					voucher=f"{item} in {warehouse}",
					as_settled=json.dumps(then),
					as_found=json.dumps(now),
				)


def read_values(name, content):
	"""[(line, text)] of the cells under the heading of the value that have more than one reading."""
	if name.lower().endswith(".csv"):
		text = content.decode("utf-8-sig") if isinstance(content, bytes) else content.lstrip("\ufeff")
		first = text.split("\n", 1)[0]
		table = list(csv.reader(text.splitlines(), delimiter=max(",;\t", key=first.count)))
	else:
		from frappe.utils.xlsxutils import read_xlsx_file_from_attached_file

		table = read_xlsx_file_from_attached_file(fcontent=content)
	heads = [cstr(cell).strip().lower() for cell in table[0]] if table else []
	places = [i for i, head in enumerate(heads) if head in ("value", "weight or amount", "الوزن أو المبلغ")]
	for number, cells in enumerate(table[1:], 2):
		if not any(cstr(cell).strip() for cell in cells):
			continue
		for place in places:
			value = cells[place] if place < len(cells) else None
			is_number = isinstance(value, int | float) and not isinstance(value, bool)
			if not is_number and not PLAIN.fullmatch(cstr(value).strip()):
				yield number, cstr(value) or "(empty)"
		if len(cells) != len(heads):
			yield number, f"{len(cells)} cells under {len(heads)} headings"


def main(site, company=None):
	frappe.init(site=site)
	frappe.connect()
	try:
		frappe.db.commit()
		frappe.db.sql("set session transaction read only")
		frappe.db.sql("start transaction read only")
		if company is not None and not rows("select name from tabCompany where name = %s", company):
			sys.exit(f"There is no company named {company!r}. Leave the name out to read all of them.")
		lines = Reader(company).run()
	finally:
		frappe.db.rollback()
		frappe.destroy()
	writer = csv.DictWriter(sys.stdout, COLUMNS, restval="", lineterminator="\n")
	writer.writeheader()
	for line in lines:  # a text that begins like a formula stays a text in a spreadsheet
		writer.writerow({k: f"'{v}" if cstr(v)[:1] in ("=", "@", "+") else v for k, v in line.items()})


if __name__ == "__main__":
	main(*sys.argv[1:])
