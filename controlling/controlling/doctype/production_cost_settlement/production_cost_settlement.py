import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import (
	cint,
	cstr,
	escape_html,
	flt,
	get_datetime,
	get_first_day,
	get_last_day,
	getdate,
	now_datetime,
)

from controlling import monthly, receipt_basis, settled, settlement
from controlling import settlement_posting as posting
from controlling.settlement import CLAIM, KEY_FIGURE, POLICY, SETTLEMENT

BASIS = ("expense_account", "cost_center", "stock_entry", "item_code", "batch_no", "stock_entry_row", "value")
# what only the server writes: a saved page never brings it
OWN = (
	"status",
	"findings",
	"sent_by",
	"sent_on",
	"approved_by",
	"approved_on",
	"completed_on",
	"reversal_reason",
	"reversed_by",
	"reversed_on",
	"prepared_by",
	"fingerprint",
	"snapshot",
)
DECISION = ("released", "released_by", "released_on", "release_reason")


class ProductionCostSettlement(Document):
	"""Draft: read and worked out again on every save. Sent for review: what the books and the decisions are is kept, and an
	approval is of that. Submitted: the documents of ERPNext are posted one by one, see controlling.settlement_posting, and
	`status` says how far it came. Cancelled: all of them were taken back."""

	def insert(self, *args, **kwargs):
		"""Another revision of what was taken back brings the documents of the first one, all cancelled: they stay with it. Nor
		does it keep a policy that was cancelled since: the one in force is read. Frappe refuses both before `validate`."""
		if self.amended_from:
			self.set("documents", [])
			if self.policy and frappe.db.get_value(POLICY, self.policy, "docstatus") != 1:
				self.policy = None
		return super().insert(*args, **kwargs)

	def check_if_latest(self):
		"""The company first, as every approval in this app and in Financial Budget does."""
		if self.docstatus:
			frappe.db.get_value("Company", self.company, "name", for_update=True)
		super().check_if_latest()

	def validate(self):
		settlement.refuse_limited(self.company)
		# before Frappe makes a number of whatever the page or another program sent
		values = [(_("Weights, row {0}").format(row.idx), row.value) for row in self.basis]
		for row, value in zip(self.basis, monthly.plain_numbers(values), strict=True):
			row.value = value
		stored = self.get_doc_before_save()
		receipt_basis.protect(self, stored)
		for field in OWN:
			self.set(field, stored.get(field) if stored else None)
		self.set("claims", [])
		self.set_period()
		if self._action == "submit":
			return self.check_approval()
		for row in self.sources:
			row.update(dict.fromkeys(DECISION))
		self.calculate()
		self.prepared_by = "\n".join(sorted({*cstr(self.prepared_by).split(), frappe.session.user}))
		self.sent_by = self.sent_on = self.fingerprint = self.snapshot = None

	def set_period(self):
		day = getdate(self.from_date)
		self.from_date, self.to_date = get_first_day(day), get_last_day(day)
		self.closing_on = get_datetime(self.closing_on or f"{self.to_date} 23:59:59").replace(microsecond=0)
		if self.closing_on.date() != self.to_date:
			frappe.throw(
				_(
					"The goods are revalued on the last day of the month, after everything else that happened in it"
				)
			)
		self.finance_book, self.currency = frappe.get_cached_value(
			"Company", self.company, ["default_finance_book", "default_currency"]
		)
		self.revision = 1
		if self.amended_from:
			self.revision = cint(frappe.db.get_value(SETTLEMENT, self.amended_from, "revision")) + 1

	def calculate(self):
		self.policy = self.policy or settlement.policy_of(self.company, self.from_date)
		for table in ("receipts", "balances", "documents"):
			self.set(table, [])
		if not self.sources:  # nothing was read yet: Get Sources lists the costs of the policy
			self.status = posting.DRAFT
			self.problems = self.closed = self.notes = None
			return None
		figures = settlement.compute(self)
		self.show(figures)
		self.status = (
			posting.BLOCKED if figures.problems else posting.PREVIEW if figures.closed else posting.READY
		)
		return figures

	def show(self, figures):
		"""The tables of the document from the figures: what a page sent for them does not count."""
		self.problems = "\n".join(text for _code, text in figures.problems)
		self.closed = "\n".join(text for _code, text in figures.closed)
		self.notes = "\n".join(dict.fromkeys(figures.notes))
		self.versions = posting.versions()
		done = not figures.problems
		totals = dict.fromkeys(("actual", "period", "loaded", "difference", "sold", "stock", "pending"), 0)
		for row in self.sources:
			source = figures.sources.get((row.expense_account, row.cost_center))
			if not source:
				row.update(
					dict.fromkeys(
						("actual", "eligible", "loaded", "difference", "sold", "stock", "pending"), 0
					)
				)
				continue
			row.basis, row.key_figure = source.basis, source.key_figure
			row.component, row.entries = source.component, len(source.lines)
			found = {
				"actual": source.actual,
				"period": source.period,
				"loaded": source.loaded,
				"difference": source.eligible - source.loaded,
				"sold": source.get("sold") or 0,
				"stock": source.get("stock") or 0,
			}
			# until every coin was followed, what was not is said to be so
			found["pending"] = found["difference"] - found["sold"] - found["stock"]
			for name, units in found.items():
				totals[name] += units
				if name != "period":
					row.set(name, figures.money(units))
			row.eligible = figures.money(source.eligible)
		for name, units in totals.items():
			self.set(f"total_{name}", figures.money(units))
		self.set("receipts", self.receipt_rows(figures))
		self.set("balances", self.balance_rows(figures) if done else [])
		if self.docstatus == 0 or not self.documents:
			self.set("documents", self.document_rows(figures) if done else [])

	def receipt_rows(self, figures):
		out = []
		for receipt in figures.receipts.values():
			for key in sorted({*receipt.difference, *receipt.loaded, *receipt.left_out}):
				out.append(
					{
						"posting_date": receipt.posting_date,
						"stock_entry": receipt.stock_entry,
						"stock_entry_row": receipt.name,
						"item_code": receipt.item_code,
						"warehouse": receipt.warehouse,
						"batch_no": ", ".join(sorted(receipt.batches)),
						"qty": receipt.qty,
						"uom": receipt.uom,
						"expense_account": key[0],
						"cost_center": key[1],
						"weight": float(receipt.weight.get(key, 0)),
						"eligible": figures.money(receipt.due.get(key, 0)),
						"loaded": figures.money(receipt.loaded.get(key, 0)),
						"difference": figures.money(receipt.difference.get(key, 0)),
					}
				)
		return out

	def balance_rows(self, figures):
		return [
			{
				"item_code": row.item_code,
				"warehouse": row.warehouse,
				"treatment": row.treatment,
				"batches": "\n".join(f"{batch}: {float(qty):g}" for batch, qty in row.batches.items()),
				"step": row.step,
				"qty": row.qty,
				"value_before": figures.money(row.value_before),
				"difference": figures.money(row.difference),
				"value_after": figures.money(row.value_after),
				"rate_before": row.rate_before,
				"rate_after": row.rate_after,
			}
			for row in figures.balances
		]

	def document_rows(self, figures):
		return [
			{
				"step": row.step,
				"document_type": row.document_type,
				"debit_account": row.debit_account or _("Stock of the warehouses"),
				"credit_account": row.credit_account or _("Stock of the warehouses"),
				"amount": figures.money(row.units),
				"rows": row.rows,
				"cost_center": row.cost_center,
				"status": "Planned",
			}
			for row in figures.documents
		]

	# approval

	def check_approval(self):
		"""The page that was approved may be anybody's: only what was sent for review counts, and the books as they are."""
		if self.status != posting.REVIEW:
			frappe.throw(_("Send the settlement for review first"), title=_("Not ready for approval"))
		posting.check_rights(self, "submit")
		figures = settlement.compute(self, lock=True)
		if figures.problems:
			frappe.throw(
				"<br>".join(text for _code, text in figures.problems), title=_("Not ready for approval")
			)
		if figures.fingerprint != self.fingerprint:
			frappe.throw(
				_(
					"The books or the decisions changed since this settlement was sent for review. Save it again and review the new figures."
				),
				title=_("The settlement is out of date"),
			)
		if figures.closed:
			frappe.throw("<br>".join(text for _code, text in figures.closed), title=_("Posting is closed"))
		self.set("documents", [])
		self.show(figures)
		self.claim(figures)
		self.status, self.approved_by, self.approved_on = (
			posting.APPROVED,
			frappe.session.user,
			now_datetime(),
		)
		self.flags.figures = figures

	def claim(self, figures):
		"""One settlement at a time holds a cost, and the value of an item in a warehouse, in a month. The key is unique in the
		database, so two approvals that never saw each other cannot both have it."""
		held = [
			(settlement.SOURCE, *key, settlement.source_key(self, *key)) for key in sorted(figures.sources)
		]
		places = {(row.item_code, row.warehouse) for row in [*figures.ledger, *figures.balances]}
		held += [
			(settlement.BALANCE, *place, settlement.balance_key(self, *place)) for place in sorted(places)
		]
		for kind, first, second, key in held:
			self.append(
				"claims", {"kind": kind, "first_name": first, "second_name": second, "active_key": key}
			)

	def on_submit(self):
		settled.insert(self, self.flags.figures)
		posting.start(self.name)

	def before_cancel(self):
		if not self.flags.reversed:
			frappe.throw(
				_(
					"Reverse the settlement instead: that takes back its documents in order and checks the stock after it."
				),
				title=_("Not cancelled"),
			)

	def on_cancel(self):
		for row in self.claims:
			row.db_set({"active_key": None, "released_on": now_datetime()})
		self.db_set({"status": posting.REVERSED, "reversed_on": now_datetime(), "findings": None})

	def on_trash(self):
		if self.docstatus or frappe.db.exists(CLAIM, {"parent": self.name}):
			frappe.throw(_("{0} was approved once, so it is kept as a record").format(self.name))

	# the buttons

	@frappe.whitelist()
	def get_sources(self):
		"""The costs of the policy that are not listed yet. What was decided about the others stays."""
		self.check_permission("write")
		self.check_draft()
		self.policy = self.policy or settlement.policy_of(self.company, self.from_date)
		if not self.policy:
			frappe.throw(_("{0} has no approved settlement policy for this month").format(self.company))
		listed = {(row.expense_account, row.cost_center) for row in self.sources}
		for rule in frappe.get_doc(POLICY, self.policy).sources:
			if (rule.expense_account, rule.cost_center) not in listed:
				self.append(
					"sources",
					{
						"expense_account": rule.expense_account,
						"cost_center": rule.cost_center,
						"basis": rule.basis,
						"key_figure": rule.key_figure if rule.basis == KEY_FIGURE else None,
					},
				)
		self.save()

	@frappe.whitelist()
	def generate_basis(self, sources, method_name, unit=None, figure=None, preview_token=None):
		return receipt_basis.generate(self, sources, method_name, unit, figure, preview_token)

	@frappe.whitelist()
	def exception_template(self):
		self.check_permission("read")
		settlement.refuse_limited(self.company)
		return monthly.write_rows(
			receipt_basis.EXCEPTIONS,
			[{key: r.get(key) for key in receipt_basis.EXCEPTIONS} for r in self.basis if r.generated_from],
		)

	@frappe.whitelist()
	def import_exceptions(self, file_url):
		self.check_permission("write")
		self.check_draft()
		settlement.refuse_limited(self.company)
		if self.status == posting.REVIEW:
			frappe.throw(_("Save an editable draft first"))
		file = frappe.get_doc(
			"File", {"file_url": file_url, "attached_to_name": self.name, "attached_to_doctype": self.doctype}
		)
		file.check_permission("read")
		return receipt_basis.apply_exceptions(self, file)

	@frappe.whitelist()
	def import_basis(self, file_url):
		"""Put the rows of an attached file in the place of the weights and amounts entered: all of them, or none when one does
		not name a cost of this settlement and one of its receipts, or when they cannot divide the costs they are for. The
		table stays as it was then. What is in the way for another reason is no fault of the file, and is said on the page."""
		self.check_permission("write")
		self.check_draft()
		file = frappe.get_doc(
			"File", {"file_url": file_url, "attached_to_name": self.name, "attached_to_doctype": self.doctype}
		)
		file.check_permission("read")
		rows = monthly.read_whole_file(
			file.file_name,
			file.get_content(),
			"Production Settlement Basis",
			BASIS,
			("expense_account", "cost_center", "stock_entry", "value"),
			("value",),
		)
		before = self.basis
		try:
			self.set("basis", [])
			for line, row in rows:
				self.append("basis", row).flags.line = line
			figures = settlement.compute(self)
			wrong = [*figures.wrong_rows, *figures.wrong_shares]
			if not figures.policy:
				wrong += [text for _code, text in figures.problems]
			if wrong:
				frappe.throw("<br>".join(map(escape_html, wrong)), title=_("Nothing was imported"))
			self.save()
		except Exception:
			self.basis = before
			raise
		return len(rows)

	@frappe.whitelist()
	def basis_template(self):
		"""A CSV with a line for every receipt that each cost shared by such values may belong to."""
		self.check_permission("read")
		figures = settlement.compute(self)
		rows = [
			{
				"expense_account": key[0],
				"cost_center": key[1],
				"stock_entry": receipt.stock_entry,
				"item_code": receipt.item_code,
				"batch_no": min(receipt.batches, default=""),
				"stock_entry_row": receipt.name,
				"value": "",
			}
			for key, source in figures.sources.items()
			if source.basis in settlement.OWN_VALUES
			for receipt in figures.receipts_of(source).values()
		]
		return monthly.write_rows(BASIS, rows)

	@frappe.whitelist()
	def send_for_review(self):
		"""What the approval will be of is kept on the server now: the books, the decisions and what came out of them."""
		self.check_permission("write")
		self.check_draft()
		self.save()
		if self.status != posting.READY:
			frappe.throw(
				"<br>".join(filter(None, [self.problems, self.closed])).replace("\n", "<br>")
				or _("Get the sources first"),
				title=_("Not ready for review"),
			)
		figures = settlement.compute(self)
		self.db_set(
			{
				"status": posting.REVIEW,
				"sent_by": frappe.session.user,
				"sent_on": now_datetime(),
				"fingerprint": figures.fingerprint,
				"snapshot": json.dumps(figures.facts, default=str),
			}
		)

	@frappe.whitelist()
	def goods_sold(self):
		"""What belongs to each sale, to look at before the approval and after it."""
		self.check_permission("read")
		settlement.refuse_limited(self.company)
		if self.docstatus:
			return settled.sales(self)
		figures = settlement.compute(self)
		return [
			{
				"posting_date": sale.posting_date,
				"voucher_type": sale.voucher_type,
				"voucher_no": sale.voucher_no,
				"item_code": sale.item_code,
				"warehouse": sale.warehouse,
				"customer": sale.customer,
				"qty": sale.qty,
				"settled": figures.money(sum(sale.parts.values())),
			}
			for sale in figures.sales
		]

	@frappe.whitelist()
	def resume(self):
		"""Go on where it stopped, posting or taking back: what was done is found by its link, and only the rest is done."""
		if self.docstatus == 1 and self.status in (posting.REVERSING, posting.NOT_REVERSED):
			posting.check_rights(self, "cancel")
			if self.status == posting.NOT_REVERSED:
				self.db_set("status", posting.REVERSING)
			return posting.start(self.name, "reverse")
		posting.check_rights(self, "submit")
		if self.docstatus != 1 or self.status not in posting.TO_POST:
			frappe.throw(_("There is nothing left to post"))
		posting.start(self.name)

	@frappe.whitelist()
	def reconcile(self):
		"""The books now beside the settlement. It changes no figure; an accountant's look at a finished settlement that finds
		a difference marks it."""
		self.check_permission("read")
		settlement.refuse_limited(self.company)
		if self.docstatus != 1:
			frappe.throw(_("Only an approved settlement is compared with the books"))
		changes = posting.changes(self)
		stock = posting.closing_stock(self) if posting.all_posted(self) else []
		wrong = changes["count"] or any(row["differs"] for row in stock)
		if wrong and self.status == posting.COMPLETED:
			posting.needs_review(self.name, _("{0} differences").format(changes["count"] or len(stock)))
		return {
			"changes": changes["rows"][: posting.SHOWN],
			"count": changes["count"],
			"difference": changes["difference"],
			"stock": stock,
			"documents": posting.ledger_of(self),
			"available": settled.available(self),
			"waiting": posting.pending(self.company),
			"currency": self.currency,
			"status": frappe.db.get_value(SETTLEMENT, self.name, "status"),
		}

	@frappe.whitelist()
	def confirm_review(self):
		"""The books say again what was approved, after an entry was corrected."""
		posting.check_rights(self, "submit")
		if self.docstatus != 1 or self.status != posting.CHANGED:
			frappe.throw(_("There is nothing to confirm"))
		posting.confirm(self.name)

	@frappe.whitelist()
	def reverse(self, reason):
		"""Take back the documents of ERPNext, the last one first, then the settlement."""
		posting.check_rights(self, "cancel")
		if not cstr(reason).strip():
			frappe.throw(_("Say why it is reversed"))
		posting.begin_reversal(self.name, cstr(reason).strip())

	@frappe.whitelist()
	def release_period_cost(self, row, amount, reason):
		"""Let an allocation give away a part of the cost of the period. It is a decision of the analysis: nothing is posted."""
		posting.check_rights(self, "submit")
		doc = posting.lock_for_decision(self.name)
		if doc.docstatus != 1 or doc.status != posting.COMPLETED:
			frappe.throw(_("Only the cost of the period of a completed settlement is released"))
		found = next((source for source in doc.sources if source.name == row), None)
		if not found:
			frappe.throw(_("Choose a cost of this settlement"))
		amount = flt(amount, found.precision("period_cost"))
		if not 0 <= amount <= flt(found.period_cost, found.precision("period_cost")):
			frappe.throw(
				_("Between nothing and {0}, the cost of the period, can be released").format(
					found.get_formatted("period_cost")
				)
			)
		if not cstr(reason).strip():
			frappe.throw(_("Say why it is released"))
		if amount < flt(found.released) and (runs := posting.allocated(doc)):
			frappe.throw(_("{0} allocated some of it. Reverse it first.").format(settlement.names(runs)))
		found.db_set(
			{
				"released": amount,
				"released_by": frappe.session.user,
				"released_on": now_datetime(),
				"release_reason": cstr(reason).strip(),
			}
		)
		settled.release(doc, found)
		doc.add_comment(
			"Info",
			_("Released {0} of {1} on {2}: {3}").format(
				found.get_formatted("released"),
				found.expense_account,
				found.cost_center,
				frappe.utils.escape_html(cstr(reason).strip()),
			),
		)

	def check_draft(self):
		if self.docstatus:
			frappe.throw(_("{0} is not a draft").format(self.name))
