import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime

from controlling import classification, rules
from controlling.classification import AXES, OF_ACCOUNT, OF_RULE, SHOWN


class ControllingClassificationVersion(Document):
	"""Draft: a copy of the rules on the accounts, taken again at every save. Submitted: what the company reads from."""

	def check_if_latest(self):
		"""The company first, then this document: an approval of an Allocation Run or of another version takes them in the
		same order, so of two at once one waits for the other and then reads what it decided."""
		if self.docstatus:
			frappe.db.get_value("Company", self.company, "name", for_update=True)
		super().check_if_latest()

	def validate(self):
		submitting = self._action == "submit"
		rows = classification.collect(self.company, lock=submitting)
		before = classification.in_force(self.company, lock=submitting)
		if submitting:
			return self.check_approval(rows, before)
		self.based_on = before
		self.set("rules", rows)
		self.fingerprint = classification.fingerprint(rows)
		problems, notes = classification.review(self.company, rows)
		added, removed = self.compare(rows, before)
		if before and not added and not removed:
			notes.append(_("These are the rules in force."))
		self.changes = "\n".join(
			[
				*(_("New: {0}").format(say(row)) for row in added),
				*(_("Removed: {0}").format(say(row)) for row in removed),
			]
		)
		self.problems, self.notes = "\n".join(problems), "\n".join(notes)
		self.status = "Blocked" if problems else "Preview"

	@staticmethod
	def compare(rows, before):
		"""The rows that are new and those that are gone, of the version before."""
		old = classification.rules_of(before) if before else []
		known, now = (set(map(tuple, map(classification.content, side))) for side in (old, rows))
		return (
			[row for row in rows if tuple(classification.content(row)) not in known],
			[row for row in old if tuple(classification.content(row)) not in now],
		)

	def check_approval(self, rows, before):
		rules.check_approver(self)
		if classification.fingerprint(rows) != self.fingerprint or before != (self.based_on or None):
			frappe.throw(
				_(
					"A rule, an account or the version in force changed since this preview. Save it again and review the changes."
				),
				title=_("The preview is out of date"),
			)
		problems, _notes = classification.review(self.company, rows)
		if problems:
			frappe.throw("<br>".join(problems[:SHOWN]), title=_("Not ready for approval"))
		added, _removed = self.compare(rows, before)
		# nobody knows who changed an account's own value before the first version
		mine = [
			row for row in added if row.prepared_by == frappe.session.user and (row.kind == OF_RULE or before)
		]
		if mine and cint(frappe.db.get_value("Company", self.company, "controlling_separate_approver")):
			frappe.throw(
				_("You wrote {0}, so someone else must approve it.").format(say(mine[0])),
				title=_("Another approver is needed"),
			)
		self.status, self.approved_by, self.approved_on = "In Force", frappe.session.user, now_datetime()

	def on_submit(self):
		if self.based_on:
			frappe.db.set_value(self.doctype, self.based_on, "status", "Replaced")

	@frappe.whitelist()
	def refresh_preview(self):
		self.check_permission("write")
		self.save()

	def before_cancel(self):
		if classification.in_force(self.company, lock=True) != self.name:
			return
		if classification.mode_of(self.company, lock=True) == classification.ACTIVE:
			frappe.throw(
				_(
					"This version is in force. Approve another one instead, or set the Cost Classification of {0} to Legacy first."
				).format(self.company)
			)

	def on_cancel(self):
		self.db_set("status", "Cancelled")
		before = classification.in_force(self.company, lock=True)
		if before:
			frappe.db.set_value(self.doctype, before, "status", "In Force")


def say(row):
	where = row.cost_center or _("every cost center")
	values = [_(row.get(field)) for field, _own, _label in AXES.values() if row.get(field)]
	if cint(row.no_loading):
		values.append(_("Never on Goods"))
	if row.business_code:
		values.append(row.business_code)
	if row.kind == OF_ACCOUNT:
		return f"{row.account}: {', '.join(values)}"
	return f"{row.account}, {where}, {row.valid_from} → {row.valid_to or '…'}: {', '.join(values)}"
