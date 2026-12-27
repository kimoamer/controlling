import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

from controlling import coverage, permissions, rules, settlement


class ProductionSettlementPolicy(Document):
	"""What finance decided for one company: which costs belong to goods, on what basis, and what may be posted at all.
	It names nothing by itself: a company without an approved policy settles nothing."""

	def check_if_latest(self):
		if self.docstatus:  # the settlements of the company read it: one decision at a time
			frappe.db.get_value("Company", self.company, "name", for_update=True)
		super().check_if_latest()

	def validate(self):
		settlement.refuse_limited(self.company)  # it is of the whole company, and so is who decides it
		if getdate(self.valid_from).day != 1:
			frappe.throw(_("Valid From is the first day of a month: a month has one policy"))
		if not frappe.get_cached_value("Company", self.company, "enable_perpetual_inventory"):
			frappe.throw(
				_("{0} does not keep its stock in the ledger, so there is no value to settle").format(
					self.company
				)
			)
		self.check_sources()
		self.check_accounts()

	def check_sources(self):
		seen = set()
		for row in self.sources:
			where = _("Row {0}").format(row.idx)
			account = self.account(row.expense_account, where)
			if account.root_type != "Expense":
				frappe.throw(_("{0}: {1} is not an expense account").format(where, row.expense_account))
			rules.check_target("Cost Center", row.cost_center, self.company, where)
			key = row.expense_account, row.cost_center
			if key in seen:
				frappe.throw(_("{0}: {1} on {2} is listed twice").format(where, *key))
			seen.add(key)
			if row.basis != settlement.KEY_FIGURE:
				row.key_figure = None
			elif frappe.db.get_value("Statistical Key Figure", row.key_figure, "target_type") != "Item":
				frappe.throw(_("{0}: choose a key figure whose values are of items").format(where))

	def check_accounts(self):
		"""The other side of the stock is an account of its own: were it one of the costs, the difference that was just
		settled would come back next month as a new cost."""
		costs = {row.expense_account for row in self.sources}
		used = [(self.contra_account, self.contra_cost_center, self.meta.get_label("contra_account"))]
		if self.reclassify_sold:
			used.append((self.sold_account, self.sold_cost_center, _("Difference of Goods Sold")))
			if self.sold_account == self.contra_account:
				frappe.throw(
					_("The difference of goods sold needs another account than the difference account")
				)
		else:
			self.sold_account = self.sold_cost_center = None
		for name, center, label in used:
			self.account(name, _(label))
			rules.check_target("Cost Center", center, self.company, _(label))
			if name in costs:
				frappe.throw(_("{0}: {1} is itself one of the costs above").format(_(label), name))

	def account(self, name, where):
		found = frappe.get_cached_value(
			"Account",
			name,
			["company", "report_type", "root_type", "is_group", "disabled", "account_currency"],
			as_dict=True,
		)
		if not found or found.company != self.company or found.is_group or found.disabled:
			frappe.throw(
				_("{0}: {1} is not an account of {2} that takes entries").format(where, name, self.company)
			)
		if found.report_type != coverage.PL:
			frappe.throw(_("{0}: {1} is not an account of profit and loss").format(where, name))
		if found.account_currency != frappe.get_cached_value("Company", self.company, "default_currency"):
			frappe.throw(_("{0}: {1} is not kept in the currency of the company").format(where, name))
		return found

	def before_submit(self):
		if frappe.session.user == self.owner:
			frappe.throw(
				_("Someone other than its author approves a policy: it opens entries in the ledger."),
				frappe.PermissionError,
				title=_("Another person is needed"),
			)
		if permissions.unnamed():
			frappe.throw(
				_("Your access is limited, and the policy is of the whole company."), frappe.PermissionError
			)

	def before_cancel(self):
		"""An open settlement would lose what it was prepared by. Those that are finished keep it."""
		if used := frappe.get_all(settlement.SETTLEMENT, {"policy": self.name, "docstatus": 1}, pluck="name"):
			frappe.throw(
				_(
					"Settlements rest on it: {0}. Approve a newer policy instead, or reverse them first."
				).format(settlement.names(used))
			)
