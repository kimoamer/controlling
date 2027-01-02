import frappe
from frappe import _
from frappe.model import no_value_fields
from frappe.model.document import Document
from frappe.utils import cint, cstr, flt, get_datetime, getdate, now_datetime

from controlling import baseline, management_lines, monthly, rules
from controlling.controlling.doctype.allocation_run.allocation_run import start


class MonthlyCostAllocation(Document):
	"""Draft: calculated again on every save. Submitted: the shares are approved, with the reading and the cycle made
	for them. The Allocation Run is what takes effect."""

	def check_if_latest(self):
		"""The company first, then this sheet, as an approval of an Allocation Run does: what one of them decides about
		a cost, the other reads. A draft that retains cost waits too, for its rows are read by those approvals."""
		if self.docstatus or self.retained:
			frappe.db.get_value("Company", self.company, "name", for_update=True)
		super().check_if_latest()

	def validate(self):
		if getdate(self.from_date) > getdate(self.to_date):
			frappe.throw(_("From Date must be on or before To Date"))
		self.finance_book = frappe.get_cached_value("Company", self.company, "default_finance_book")
		self.revision = 1
		if self.amended_from:
			self.revision = cint(frappe.db.get_value(self.doctype, self.amended_from, "revision")) + 1
		if self.docstatus == 0:  # a copy of an approved sheet: what was released there is not decided here
			self.retained = [row for row in self.retained if not row.released_on]
		sheet = monthly.calculate(self, lock=self._action == "submit")
		if self._action == "submit":
			return self.check_approval(sheet)
		self.put("checks", sheet.checks)
		sources = sheet.sources()
		self.put("sources", sources[: monthly.SHOWN])
		if len(sources) > monthly.SHOWN:
			sheet.notes.append(
				_("The first {0} of {1} entries are listed; the checks count them all").format(
					monthly.SHOWN, len(sources)
				)
			)
		self.problems, self.notes = "\n".join(sheet.problems), "\n".join(sheet.notes)
		self.fingerprint = sheet.fingerprint()
		prepared = any(row.document_type == monthly.CYCLE for row in self.documents)
		empty = not self.details and not self.retained
		self.status = (
			"Draft" if self.problems or empty else "Prepared" if prepared and self.details else "Ready"
		)

	def put(self, table, rows):
		"""Leave the table alone when it already says the same: the history shows only what changed."""
		fields = [
			df
			for df in frappe.get_meta(self.meta.get_field(table).options).fields
			if df.fieldtype not in no_value_fields
		]

		def said(row):
			return [
				flt(row.get(df.fieldname), 9) if df.fieldtype == "Currency" else cstr(row.get(df.fieldname))
				for df in fields
			]

		if [said(row) for row in rows] != [said(row) for row in self.get(table)]:
			self.set(table, rows)

	def check_approval(self, sheet):
		rules.check_approver(self)
		if sheet.problems:
			frappe.throw("<br>".join(sheet.problems), title=_("Not ready for approval"))
		if sheet.fingerprint() != self.fingerprint:
			frappe.throw(
				_(
					"The ledger or the file changed since this sheet was saved. Save it again and review the new shares."
				),
				title=_("The sheet is out of date"),
			)
		if sheet.parts:
			if not monthly.document(self, monthly.CYCLE):
				frappe.throw(_("Prepare the analysis first"))
			before = [(row.document_type, row.document) for row in self.documents]
			monthly.prepare(self, sheet)  # the drafts must still say what the sheet says
			if [(row.document_type, row.document) for row in self.documents] != before:
				frappe.throw(_("The prepared documents changed. Prepare the analysis again."))
		elif not sheet.kept:
			frappe.throw(_("The file gives nothing to anyone"))
		else:  # it only retains cost: drafts made for shares it no longer has are not approved with it
			self.documents = [
				row for row in self.documents if row.document_type not in (monthly.READING, monthly.CYCLE)
			]
		self.status, self.approved_by = "Approved", frappe.session.user
		self.flags.ledger_baseline = baseline.take(self, sheet)

	def on_submit(self):
		# not a change to show in the history of the sheet: it is as long as the ledger of its sources
		self.db_set("ledger_baseline", self.flags.ledger_baseline, update_modified=False)
		for row in self.documents:
			if row.document_type in (monthly.READING, monthly.CYCLE) and row.state == monthly.NEW:
				doc = frappe.get_doc(row.document_type, row.document)
				if doc.docstatus == 0:
					doc.submit()  # with the approver's own rights
				row.db_set("status", "Submitted")

	def before_cancel(self):
		run = self.run()
		if run and frappe.db.get_value(monthly.RUN, run, "docstatus") == 1:
			frappe.throw(_("{0} is applied; reverse it first").format(run))

	def on_cancel(self):
		"""The reading made for this sheet goes with it. A cycle or a rule that others may use stays."""
		run = self.run()
		if run and frappe.db.get_value(monthly.RUN, run, "docstatus") == 0:
			frappe.delete_doc(monthly.RUN, run)
		for row in self.documents:
			if row.document_type == monthly.READING and row.state == monthly.NEW:
				reading = frappe.get_doc(monthly.READING, row.document)
				if reading.docstatus == 1:
					reading.cancel()
				row.db_set("status", "Cancelled")
		self.db_set("status", "Cancelled")

	def run(self):
		return monthly.document(self, monthly.RUN)

	@frappe.whitelist()
	def preview_shares(self, gl_entry, shares=None):
		"""Trial the same pool that will be consumed, including sources beyond the displayed rows."""
		self.check_permission("write")
		self.check_draft()
		original = self.details
		try:
			self.set("details", [row.as_dict() for row in original])
			sheet = monthly.calculate(self)
			selected = next((r for r in sheet.sources() if r["gl_entry"] == gl_entry), None)
			if not selected or not selected["cost_center"]:
				frappe.throw(_("Select one expense source before adding shares"))
			account, center = selected["account"], selected["cost_center"]
			if isinstance(shares, str):
				shares = frappe.parse_json(shares)
			for part in shares or []:
				row = self.append(
					"details",
					{
						name: part.get(name)
						for name in (
							"cost_center",
							"item_code",
							"customer",
							"sales_channel",
							"value",
							"basis",
							"uom",
							"evidence",
						)
					},
				)
				row.update(
					{"expense_account": account, "source_cost_center": center, "source_gl_entry": gl_entry}
				)
			if shares:
				sheet = monthly.calculate(self)
			if sheet.problems:
				frappe.throw("<br>".join(map(frappe.utils.escape_html, sheet.problems)))
			check = next(
				(c for c in sheet.checks if (c["account"], c["cost_center"]) == (account, center)), None
			)
			if not check:
				sheet.trial({(account, center): []}, {})
				pool = sheet.pools[account, center]
				sheet.add_check((account, center), pool, 0, "Analytical Only")
				check = sheet.checks[-1]
			return dict(
				check,
				rows=[
					{k: r.get(k) for k in (*monthly.COLUMNS, "source_gl_entry", "amount")}
					for r in self.details[len(original) :]
				],
			)
		finally:
			self.details = original

	@frappe.whitelist()
	def ledger_preview(self, cost_center, valid_from):
		self.check_permission("write")
		self.check_draft()
		if not valid_from:
			frappe.throw(_("Choose Valid From"))
		return monthly.center_split(self, cost_center, valid_from, preview=True)

	@frappe.whitelist()
	def import_file(self, file_url):
		"""Put the rows of an attached file in the place of those of the sheet. The file stays attached."""
		self.check_permission("write")
		self.check_draft()
		file = frappe.get_doc(
			"File", {"file_url": file_url, "attached_to_name": self.name, "attached_to_doctype": self.doctype}
		)
		file.check_permission("read")
		rows = monthly.read_file(file.file_name, file.get_content())
		self.set("details", [{"basis": monthly.WEIGHT, **row} for row in rows])
		self.save()
		return len(rows)

	@frappe.whitelist()
	def file_template(self):
		self.check_permission("read")
		found = sorted(
			{(row.account, row.cost_center) for row in self.sources if row.open_amount and row.cost_center}
		)
		return monthly.template(found)

	@frappe.whitelist()
	def prepare_analysis(self):
		self.check_permission("write")
		self.lock()
		self.check_draft()
		sheet = monthly.calculate(self)
		if sheet.problems or not sheet.parts:
			frappe.throw("<br>".join(sheet.problems) or _("The file gives nothing to anyone"))
		monthly.prepare(self, sheet)
		self.save()

	@frappe.whitelist()
	def split_center(self, cost_center, valid_from, every_cost=0, submit=0):
		self.check_permission("write")
		self.lock()
		out = monthly.center_split(self, cost_center, valid_from, cint(every_cost), cint(submit))
		if out.document:
			monthly.record(self, "Division in the Ledger", monthly.SPLIT_RULE, out.document, out.state)
			self.save()
		return out

	@frappe.whitelist()
	def preview(self):
		"""The run of the approved sheet: its draft to review, or the one already applied."""
		self.check_permission("read")
		if self.docstatus != 1:
			frappe.throw(_("Approve the sheet first"))
		self.lock()
		if not monthly.document(self, monthly.CYCLE):
			frappe.throw(_("This sheet only retains cost: it is in effect, and there is no run to preview."))
		if any(row.released_on for row in self.retained):
			frappe.throw(
				_(
					"Cost this sheet retained was released, so its shares would be of another amount. Cancel it and make a new revision."
				)
			)
		name = start(monthly.document(self, monthly.CYCLE), self.from_date, self.to_date)
		run = frappe.get_doc(monthly.RUN, name)
		if run.docstatus == 0:
			run.refresh_preview()
			if differences := monthly.compare(monthly.calculate(self), run):
				frappe.throw("<br>".join(differences), title=_("The run is not what the sheet says"))
		old = self.run()
		if old and old != name:  # reversed: the new one takes its place
			self.documents = [row for row in self.documents if row.document != old]
		monthly.record(self, "Run", monthly.RUN, name, monthly.NEW)
		self.status = "Applied" if run.docstatus == 1 else "Previewed"
		self.save()
		return name

	@frappe.whitelist()
	def release_retained(self, row, reason):
		"""The cost of one decision is free again. The shares, the run and the other decisions of the sheet stay."""
		self.check_permission("submit")
		self.lock()
		if self.docstatus != 1:
			frappe.throw(_("Approve the sheet first"))
		rules.check_approver(self)
		found = next((r for r in self.retained if r.name == row), None)
		if not found or found.released_on:
			frappe.throw(_("This cost is not retained any more"))
		if not cstr(reason).strip():
			frappe.throw(_("Say why it is released"))
		if monthly.document(self, monthly.CYCLE) and self.status != "Applied":
			frappe.throw(
				_(
					"The shares of this sheet were approved beside what it retains, and are not applied yet. Cancel the sheet instead and make a new revision."
				)
			)
		found.db_set(
			{
				"released_on": now_datetime(),
				"released_by": frappe.session.user,
				"release_reason": cstr(reason).strip(),
			}
		)
		self.db_set("status", self.status)  # an open page of the sheet is an old one now
		self.add_comment(
			"Info",
			_("Released {0} of {1} on {2}: {3}").format(
				found.get_formatted("amount"),
				found.expense_account,
				found.source_cost_center,
				frappe.utils.escape_html(cstr(reason).strip()),
			),
		)

	@frappe.whitelist()
	def reconcile(self):
		"""Read the ledger again beside the sheet, see controlling.baseline. An approved sheet keeps its figures, and
		its run stays as it is. `changed` is None when nothing proves either answer."""
		self.check_permission("read")
		if self.docstatus == 0:
			self.save()
			return {"changed": False}
		run = self.run()
		applied = self.status == "Applied"
		sheet = monthly.Sheet(self)
		sheet.lines = sheet.read_ledger(self.finance_book or "")
		broken = run in management_lines.changed_runs(self.company, self.from_date, self.to_date)
		if self.ledger_baseline:
			out = baseline.compare(self, sheet)
			out["changed"] = out["changed"] or broken
		else:
			same = applied or monthly.calculate(self).fingerprint() == self.fingerprint
			out = {"changed": True if broken or not same else None, "ledger": None, "rules": [], "rows": []}
		out.update(baseline=bool(self.ledger_baseline), applied=applied, currency=self.currency)
		out["broken_run"] = run if broken else None
		out["next_step"] = self.next_step(out)
		return out

	def next_step(self, out):
		if out["changed"] is False:
			return None
		again = (
			_("Reverse {0}, cancel this sheet, make a new revision and review its preview.").format(
				self.run()
			)
			if out["applied"]
			else _("Cancel this sheet, make a new revision and review its preview.")
		)
		if out["changed"]:
			return again
		return _(
			"This sheet was approved by a version that kept no list of its entries, so what was posted since cannot be said. To have it checked: {0}"
		).format(again)

	def check_draft(self):
		if self.docstatus:
			frappe.throw(_("{0} is not a draft").format(self.name))

	def lock(self):
		"""One at a time, the company before the sheet as in check_if_latest. The database keeps showing this request the moment it began, so when somebody finished while
		it waited, it cannot go on with what it sees."""
		frappe.db.get_value("Company", self.company, "name", for_update=True)
		stored = frappe.db.get_value(self.doctype, self.name, "modified", for_update=True)
		seen = frappe.db.get_value(self.doctype, self.name, "modified")
		if stored != seen:
			frappe.throw(
				_("{0} changed while this was waiting. Reload it and try again.").format(self.name),
				frappe.TimestampMismatchError,
			)
		if get_datetime(stored) != get_datetime(self.modified):
			self.reload()  # an old page: go on from what is stored
