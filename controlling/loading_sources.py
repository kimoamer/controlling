"""Explicit origins of manual costs. An unmarked legacy row has no implicit origin."""

from fractions import Fraction

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from controlling import classification, coverage, loading, rules, variance

RULE = "Controlling Cost Component"
FIELDS = ("controlling_cost_component", "controlling_source_account", "controlling_source_center")


def check_source(company, credited, account, center):
	if not account or not center:
		frappe.throw(_("Give both the original expense account and its cost center"))
	where = _("Original cost")
	rules.check_target("Account", account, company, where)
	rules.check_target("Cost Center", center, company, where)
	root, group = frappe.db.get_value("Account", account, ["root_type", "is_group"])
	if group or root != "Expense" or account == credited:
		frappe.throw(_("Choose the original expense account, not the one credited"))


def valid(rule, company, credited, day):
	return (
		rule.docstatus == 1
		and rule.company == company
		and rule.loading_account == credited
		and getdate(rule.valid_from) <= getdate(day)
		and (not rule.valid_to or getdate(rule.valid_to) >= getdate(day))
	)


def validate_stock(doc, method=None):
	"""Optional metadata only. ERPNext's amount, posting account and GL dimensions are never written."""
	for row in doc.get("additional_costs") or []:
		name, account, center = (row.get(field) for field in FIELDS)
		if not (name or account or center):
			continue
		if doc.purpose not in ("Manufacture", "Repack") or any(cint(row.get(m)) for m in loading.MARKS):
			frappe.throw(_("Only manual manufacturing or repacking costs can carry a loading source"))
		if account or center:
			check_source(doc.company, row.expense_account, account, center)
		if name:
			rule = frappe.get_doc(RULE, name)
			rule.check_permission("read")
			if not valid(rule, doc.company, row.expense_account, doc.posting_date):
				frappe.throw(
					_("The component does not cover this company, posting date and account credited")
				)
			if account and {(s.expense_account, s.cost_center) for s in rule.sources} != {(account, center)}:
				frappe.throw(_("The original expense conflicts with the selected component"))


def origins(costs):
	"""Read only for evidence, so reports on older installations need no new columns."""
	names = [r.cost_row for r in costs if not r.marked]
	if not names or not all(loading.has(f) for f in FIELDS):
		return {}
	result = {}
	for start in range(0, len(names), 1000):
		for row in frappe.get_all(
			"Landed Cost Taxes and Charges",
			{"parenttype": "Stock Entry", "name": ("in", names[start : start + 1000])},
			["name", *FIELDS],
		):
			if any(row.get(f) for f in FIELDS):
				result[row.name] = tuple(row.get(f) for f in FIELDS)
	return result


class Suggestions:
	def __init__(self, company, costs, policy=None):
		self.company, self.origins = company, origins(costs)
		self.policy = policy or classification.Policy(company)
		self.digits = coverage.currency_precision(
			frappe.get_cached_value("Company", company, "default_currency")
		)
		self.rules, self.checked = {}, set()

	def parts(self, cost):
		"""Return a list of sources, or a reason to ask the accountant. Never project a partial split onto a balance."""
		name, account, center = self.origins.get(cost.cost_row, (None, None, None))
		if not (name or account or center):
			return [], _("Original source not recorded")
		if name:
			if name not in self.rules:
				rule = frappe.get_doc(RULE, name)
				rule.check_permission("read")
				self.rules[name] = rule
			rule = self.rules[name]
			if not valid(rule, self.company, cost.loading_account, cost.posting_date):
				return [], _("Component outside its approved scope")
			shares = {
				(s.expense_account, s.cost_center): Fraction(str(s.percentage or 0)) for s in rule.sources
			}
			if (account or center) and set(shares) != {(account, center)}:
				return [], _("Conflicting original sources")
			if not rule.variable and (sum(shares.values()) != 100 or min(shares.values()) <= 0):
				return [], _("Invalid component percentages")
		else:
			shares = {(account, center): Fraction(100)}
		parts = []
		for key in shares:
			check = (cost.loading_account, *key)
			if check not in self.checked:
				try:
					check_source(self.company, *check)
				except frappe.ValidationError as error:
					frappe.clear_last_message()
					return [], str(error)
				self.checked.add(check)
			component = self.policy.of(*key, cost.posting_date).loading_component
			if not component:
				return [], _("Missing classification on the posting date")
			parts.append(dict(expense_account=key[0], cost_center=key[1], component=component))
		if name and rule.variable:
			return parts, _("Enter amounts from the source document")
		if cost.proven and len(parts) > 1:
			return parts, _("Check the remaining split against previous evidence")
		scale = 10**self.digits
		amounts = variance.share(round(flt(cost.amount - cost.proven, self.digits) * scale), shares)
		if min(amounts.values()) <= 0:
			return parts, _("Check the amounts after rounding")
		for part, key in zip(parts, shares, strict=True):
			part["amount"] = amounts[key] / scale
		return parts, None


def offer(company, from_date, to_date):
	if getdate(from_date) > getdate(to_date):
		frappe.throw(_("From Date must be on or before To Date"))
	costs = loading.cost_rows(company, from_date, to_date)
	suggestions = Suggestions(company, costs)
	out = []
	for cost in costs:
		left = flt(cost.amount - cost.proven, suggestions.digits)
		if cost.marked or left <= 0:
			continue
		parts, issue = suggestions.parts(cost)
		common = dict(
			stock_entry=cost.stock_entry,
			cost_idx=cost.idx,
			digits=suggestions.digits,
			cost_row=cost.cost_row,
			item_code=cost.item_code,
			batch_no=cost.batch_no,
			loading_account=cost.loading_account,
			original_amount=cost.amount,
			previously_proven=cost.proven,
			source_rule=suggestions.origins.get(cost.cost_row, [None])[0],
			classification_version=suggestions.policy.version,
			note=cost.description,
		)
		if issue:
			out.append(dict(common, amount=left, issue=issue, suggested_parts=parts))
		else:
			out.extend({**common, **part} for part in parts)
	return out
