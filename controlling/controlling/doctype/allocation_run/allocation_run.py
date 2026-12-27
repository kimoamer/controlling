import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.translate import print_language
from frappe.utils import getdate

from controlling import allocation, capabilities, management_lines, rules


class AllocationRun(Document):
	"""Draft: a preview, recalculated on every save. Submitted: applied. Cancelled: reversed."""

	def check_if_latest(self):
		"""One approval at a time per company: two cycles, or a sheet that retains cost, may want the same ledger lines. The
		company is locked before the run, as every approval does, so that none waits for the other for ever."""
		if self.docstatus:
			frappe.db.get_value("Company", self.company, "name", for_update=True)
		super().check_if_latest()

	def validate(self):
		cycle = self.check_cycle()
		submitting = self._action == "submit"
		# the notes are part of the fingerprint: compare them in the language of the preview, not the approver's
		with print_language(self.preview_language if submitting else None):
			result = allocation.compute(
				cycle,
				self.from_date,
				self.to_date,
				lock=submitting,
				read_again=getattr(self, "read_loading_again", 0),
			)
		if submitting:
			self.check_approval(result)
			self.status = "In Effect"
			self.lines = result.lines + result.holds
			self.classification = result.classification
			self.loading_met = json.dumps(
				{
					"met": result.loading_met,
					"loading": result.loading,
					"dates": result.loading_dates,
					"received": result.loading_received,
					"accounts": result.loading_accounts,
				}
			)
			return
		self.set("segments", result.segments)
		self.set("shares", result.shares)
		self.set("customer_shares", result.customer_shares)
		self.moved = result.moved
		self.loading_met = self.classification = None
		self.review_notes = "\n".join(result.review)
		self.temporary_allocation = result.temporary_allocation
		self.problems = "\n".join(result.problems)
		self.status = "Blocked" if result.problems else "Preview"
		self.fingerprint = result.fingerprint
		self.preview_language = frappe.local.lang
		self.versions = ", ".join(f"{app} {version}" for app, version in capabilities.versions().items())

	def check_cycle(self):
		cycle = frappe.get_doc("Allocation Cycle", self.cycle)
		self.company = cycle.company
		if cycle.docstatus != 1:
			frappe.throw(_("{0} is not approved").format(cycle.name))
		start, end = getdate(self.from_date), getdate(self.to_date)
		if start > end:
			frappe.throw(_("From Date must be on or before To Date"))
		if start < getdate(cycle.valid_from) or (cycle.valid_to and end > getdate(cycle.valid_to)):
			frappe.throw(
				_("{0} is valid from {1} to {2}").format(
					cycle.name, cycle.valid_from, cycle.valid_to or _("no end")
				)
			)
		return cycle

	def check_approval(self, result):
		rules.check_approver(self)
		if result.problems:
			frappe.throw("<br>".join(result.problems), title=_("Not ready for approval"))
		if result.fingerprint != self.fingerprint:
			frappe.throw(
				_(
					"The ledger, the readings or another run changed since this preview. Refresh it and review the new figures."
				),
				title=_("The preview is out of date"),
			)

	def on_update(self):
		# the figures are known only now: a user limited to some customers may not be shown those of the others
		self.check_permission("read")

	def on_submit(self):
		management_lines.insert(self, self.lines)
		self.tell_sheet()

	def on_cancel(self):
		self.db_set("status", "Reversed")
		self.tell_sheet()

	def before_cancel(self):
		self.ignore_linked_doctypes = ("Monthly Cost Allocation",)  # the sheet follows its run

	def tell_sheet(self):
		from controlling import monthly

		monthly.follow(self)

	def on_trash(self):
		frappe.db.delete(management_lines.LINE, {"allocation_run": self.name})

	@frappe.whitelist()
	def refresh_preview(self):
		self.check_permission("write")
		self.save()


@frappe.whitelist()
def start(cycle, from_date, to_date):
	"""The run of this cycle and period: its open draft, the applied one when nothing is left, or a new draft."""
	frappe.has_permission("Allocation Run", "create", throw=True)
	frappe.has_permission("Allocation Cycle", "read", doc=cycle, throw=True)
	same = {"cycle": cycle, "from_date": from_date, "to_date": to_date}
	draft = frappe.db.get_value("Allocation Run", {**same, "docstatus": 0})
	if draft:
		return draft
	applied = frappe.db.get_value("Allocation Run", {**same, "docstatus": 1})
	run = frappe.get_doc(doctype="Allocation Run", **same)
	if applied:
		doc = frappe.get_doc("Allocation Cycle", cycle)
		result = allocation.compute(doc, from_date, to_date)
		if result.nothing_to_allocate:
			if result.unanswered:
				advice = _(
					"Goods made after {0} may carry cost that it gave to the products. Reverse it and run the period again."
				).format(applied)
				frappe.msgprint([*result.unanswered, advice], title=_("Loading Without Cost"), as_list=True)
			return applied
	return run.insert().name
