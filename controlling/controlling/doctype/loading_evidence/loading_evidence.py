from collections import defaultdict
from math import isfinite

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from controlling import classification, coverage, loading, loading_sources, permissions, rules, settled


class LoadingEvidence(Document):
	"""Who proved which cost was put on goods by hand. It posts nothing and changes no stock entry."""

	def validate(self):
		if getdate(self.from_date) > getdate(self.to_date):
			frappe.throw(_("From Date must be on or before To Date"))
		self.check_rows()
		self.total_amount = sum(flt(row.amount) for row in self.rows)

	def check_rows(self):
		digits = coverage.currency_precision(
			frappe.get_cached_value("Company", self.company, "default_currency")
		)
		found = {row.cost_row: row for row in loading.cost_rows(self.company, self.from_date, self.to_date)}
		policy, seen, given = classification.Policy(self.company, lock=self._action == "submit"), set(), {}
		suggestions = loading_sources.Suggestions(self.company, found.values(), policy)
		by_cost, checked = defaultdict(list), set()
		for row in self.rows:
			where = _("Row {0}").format(row.idx)
			cost = found.get(row.cost_row)
			if not cost or cost.stock_entry != row.stock_entry:
				frappe.throw(
					_("{0}: {1} has no such additional cost in these dates").format(where, row.stock_entry)
				)
			if cost.marked:
				frappe.throw(
					_("{0}: ERPNext marked this cost with its operation, which proves it already").format(
						where
					)
				)
			account = policy.accounts.get(row.expense_account)
			if not account or account.root_type != "Expense" or row.expense_account == cost.loading_account:
				frappe.throw(
					_(
						"{0}: choose the expense account the cost was first posted on, not the one credited"
					).format(where)
				)
			pair = row.expense_account, row.cost_center
			if pair not in checked:
				rules.check_target("Cost Center", row.cost_center, self.company, where)
				loading_sources.check_source(self.company, cost.loading_account, *pair)
				checked.add(pair)
			by_cost[row.cost_row].append(row)
			component = policy.of(row.expense_account, row.cost_center, cost.posting_date).loading_component
			if not component:
				frappe.throw(
					_(
						"{0}: no approved classification rule says as what {1} of {2} goes on goods in this month"
					).format(where, row.expense_account, row.cost_center)
					if policy.active
					else _("{0}: set Loaded Through Operation Rates As on the account {1}").format(
						where, row.expense_account
					)
				)
			row.amount = flt(row.amount, digits)
			if not isfinite(row.amount) or row.amount <= 0:
				frappe.throw(_("{0}: the amount must be more than zero").format(where))
			key = (row.cost_row, row.expense_account, row.cost_center)
			if key in seen:
				frappe.throw(_("{0} repeats an earlier row").format(where))
			seen.add(key)
			given[row.cost_row] = given.get(row.cost_row, 0) + row.amount
			row.update(
				{
					"loading_account": cost.loading_account,
					"item_code": cost.item_code,
					"batch_no": cost.batch_no,
					"component": component,
					"original_amount": cost.amount,
					"previously_proven": cost.proven,
					"source_rule": suggestions.origins.get(cost.cost_row, [None])[0],
					"classification_version": policy.version,
				}
			)
		for name, amount in given.items():
			cost = found[name]
			if flt(amount + cost.proven - cost.amount, digits) > 0:
				frappe.throw(
					_("{0}: {1} is proven for a cost of {2}, {3} of it by other evidence").format(
						cost.stock_entry, flt(amount + cost.proven, digits), cost.amount, cost.proven
					),
					title=_("More than the cost itself"),
				)

			if name in suggestions.origins:
				parts, issue = suggestions.parts(cost)
				expected = {
					(part["expense_account"], part["cost_center"]): part.get("amount") for part in parts
				}
				for row in by_cost[name]:
					key = row.expense_account, row.cost_center
					if (
						key not in expected or (not issue and flt(row.amount - expected[key], digits))
					) and not (row.exception_reason or "").strip():
						frappe.throw(
							_("Row {0}: explain the difference from the original loading source").format(
								row.idx
							)
						)

	def before_submit(self):
		rules.check_approver(self)
		# two people approving evidence of one entry wait for each other, so its cost is never proven twice
		names = sorted({row.stock_entry for row in self.rows})
		locked = frappe.db.sql(
			"""select name from `tabStock Entry` where name in %s and company=%s and docstatus=1
			and posting_date between %s and %s order by name for update""",
			(names, self.company, self.from_date, self.to_date),
		)
		if len(locked) != len(names):
			frappe.throw(_("A stock entry is no longer submitted in this company and period"))
		# A current read after the lock also sees an approval committed while we waited.
		self.check_rows()
		given = defaultdict(float)
		for row in self.rows:
			given[row.cost_row] += row.amount
		for name, amount in frappe.db.sql(
			"""select cost_row, amount from `tabLoading Evidence Row`
			where stock_entry in %s and docstatus=1 for update""",
			(names,),
		):
			given[name] += flt(amount)
		digits = coverage.currency_precision(
			frappe.get_cached_value("Company", self.company, "default_currency")
		)
		for row in self.rows:
			if flt(given[row.cost_row] - row.original_amount, digits) > 0:
				frappe.throw(_("More than the cost itself"))

	def before_cancel(self):
		names = {row.stock_entry for row in self.rows}
		used = [
			run.name
			for run in frappe.get_all(
				"Allocation Run",
				{"company": self.company, "docstatus": 1, "loading_met": ("is", "set")},
				["name", "loading_met"],
			)
			if names & loading.entries_of(run.loading_met)
		]
		if used:
			frappe.throw(
				_("Applied runs held cost because of this evidence. Reverse them first: {0}").format(
					", ".join(sorted(used))
				)
			)
		if found := settled.of_entries(self.company, names, lock=True):
			frappe.throw(
				_("Settled goods rest on this evidence. Reverse the settlement first: {0}").format(
					", ".join(found)
				)
			)


@frappe.whitelist()
def unproven_rows(company: str, from_date: str, to_date: str):
	"""The additional costs of the dates that nothing proves, each with the amount that is left."""
	frappe.has_permission("Loading Evidence", "create", throw=True)
	frappe.has_permission("Company", "read", company, throw=True)
	if permissions.limits_of_whole():
		frappe.throw(
			_("The loading preview requires access to all sources of the company"), frappe.PermissionError
		)
	return loading_sources.offer(company, from_date, to_date)
