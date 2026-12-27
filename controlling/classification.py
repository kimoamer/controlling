"""What a cost is, by its account, the cost center it was first posted on and its month.

An account carries one value of each kind for all its cost centers. In a company whose *Cost Classification* is Active,
the rules of its accounts say it for a cost center, for a group of them, and for a time. Each kind of value is looked for by
itself, on the account first: a rule for the cost center, then for the nearest group around it, then a rule for every cost
center, then the account's own value; then the same on the account above it. A value is never taken from a name, and one
that nobody gave stays unsaid, with the reason.

Rules are written on the accounts and count for nothing there. A *Controlling Classification Version*, prepared by one
person and approved by another, keeps a copy of all of them, and only the last approved copy is read. An account's own
values are in the copy too, so that in an Active company they do not change without an approval either.

The month an applied run decided about keeps the classification that run read, until it is reversed."""

import hashlib
import json
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import cint, cstr, get_first_day, get_last_day, getdate, now

from controlling import coverage

LEGACY, COMPARE, ACTIVE = "Legacy", "Compare", "Active"
MODE = "controlling_classification_mode"
RULE, VERSION = "Controlling Classification Rule", "Controlling Classification Version"
TABLE = "controlling_classification_rules"  # of the Account
OF_RULE, OF_ACCOUNT = "Rule", "Account Value"
# as coverage.get_accounts calls it: (field of a rule, field of the account, label)
AXES = {
	"component": ("margin_component", "controlling_margin_component", "Profitability Component"),
	"behavior": ("cost_behavior", "controlling_cost_behavior", "Cost Behavior"),
	"loading_component": (
		"loading_component",
		"controlling_loading_component",
		"Loaded Through Operation Rates As",
	),
}
BUSINESS = "business"  # the finance team's own words, read by the report only
SAYS = (
	"margin_component",
	"cost_behavior",
	"loading_component",
	"no_loading",
	"business_code",
	"business_label",
)
CONTENT = ("account", "cost_center", "valid_from", "valid_to", *SAYS)
EVER, NEVER = "0000-00", "9999-99"
SHOWN = 20


def mode_of(company, lock=False):
	if not frappe.get_meta("Company").has_field(MODE):
		return LEGACY
	if lock:  # as it is committed now, not as this transaction first saw it
		return frappe.db.get_value("Company", company, MODE, for_update=True) or LEGACY
	return frappe.get_cached_value("Company", company, MODE) or LEGACY


def in_force(company, lock=False):
	"""The version approved last, or None."""
	found = frappe.db.sql(
		f"""select name from `tab{VERSION}` where company = %s and docstatus = 1
		order by approved_on desc, name desc limit 1{" lock in share mode" if lock else ""}""",
		company,
	)
	return found[0][0] if found else None


def rules_of(version, lock=False):
	return frappe.db.sql(
		f"""select {", ".join(CONTENT)}, kind, reason, prepared_by from `tab{RULE}`
		where parenttype = %s and parent = %s order by idx{" lock in share mode" if lock else ""}""",
		(VERSION, version),
		as_dict=True,
	)


def collect(company, lock=False):
	"""The rules as they are on the accounts now, and the values the accounts carry themselves: what a version keeps."""
	share = " lock in share mode" if lock else ""
	fields = ", ".join(f"r.{field}" for field in CONTENT if field != "account")
	rows = frappe.db.sql(
		f"""select a.name account, {fields}, r.reason, r.prepared_by, r.idx from `tab{RULE}` r
		join `tabAccount` a on a.name = r.parent and a.company = %s
		where r.parenttype = 'Account' and r.enabled = 1 order by a.lft, a.name, r.idx{share}""",
		company,
		as_dict=True,
	)
	own = ", ".join(f"{field} {name}" for name, field, _label in AXES.values())
	values = frappe.db.sql(
		f"""select name account, {own}, modified_by prepared_by from `tabAccount` where company = %s
			and ({" or ".join(f"ifnull({field}, '') != ''" for _name, field, _label in AXES.values())})
		order by lft, name{share}""",
		company,
		as_dict=True,
	)
	return [frappe._dict(row, kind=OF_RULE) for row in rows] + [
		frappe._dict(row, kind=OF_ACCOUNT) for row in values
	]


def content(row):
	"""What a rule says, as text: who wrote it and why are not part of it."""
	return [row.kind, *(cstr(row.get(f)) if f != "no_loading" else str(cint(row.get(f))) for f in CONTENT)]


def fingerprint(rows):
	return hashlib.sha256(json.dumps(sorted(map(content, rows))).encode()).hexdigest()[:32]


class Policy:
	"""Reads the classification of a company once for as many ledger lines as are asked for.

	rules: read these as if they were approved and the company Active, to see what they would do."""

	def __init__(self, company, lock=False, rules=None):
		self.company, self.version = company, None
		self.accounts = coverage.get_accounts(company)
		self.mode = mode_of(company, lock)
		self.active = rules is not None or self.mode == ACTIVE
		self.found = {}
		if not self.active:
			return
		if rules is None:
			self.version = in_force(company, lock)
			if not self.version:
				frappe.throw(
					_("The Cost Classification of {0} is Active and it has no approved version.").format(
						company
					)
				)
			rules = rules_of(self.version, lock)
		self.rules = defaultdict(list)
		for rule in rules:
			rule = frappe._dict(
				rule,
				starts=coverage.month(rule.valid_from) if rule.valid_from else EVER,
				ends=coverage.month(rule.valid_to) if rule.valid_to else NEVER,
			)
			self.rules[rule.account].append(rule)
		self.parents = dict(
			frappe.get_all(
				"Cost Center", {"company": company}, ["name", "parent_cost_center"], as_list=True, limit=0
			)
		)
		self.kept = kept_by_runs(company, self.accounts, lock)

	def of(self, account, cost_center, when):
		"""The account with the component, behavior and loading_component it has for this cost center and month."""
		plain = self.accounts[account]
		if not self.active:
			return plain
		key = account, cost_center or None, coverage.month(when)
		if key not in self.found:
			kept = self.kept.get(key)
			self.found[key] = frappe._dict(
				plain,
				**(kept if kept else {axis: self.value(axis, self.matches(axis, *key)) for axis in AXES}),
			)
		return self.found[key]

	def of_line(self, line):
		"""The same of a ledger line, or of what a run moved: that is still the cost of the center it came from."""
		return self.of(line.account, line.get("origin_cost_center") or line.cost_center, line.posting_date)

	def places(self, cost_center):
		"""The cost center, the groups around it from the nearest, then None for a rule of every cost center."""
		out = []
		while cost_center and cost_center not in out:
			out.append(cost_center)
			cost_center = self.parents.get(cost_center)
		return [*out, None]

	def matches(self, axis, account, cost_center, month):
		"""Every rule and value that says something of this kind here, the one that counts first."""
		out, places, seen = [], self.places(cost_center), set()
		while account and account not in seen:
			seen.add(account)
			says = [
				r for r in self.rules.get(account, ()) if says_of(r, axis) and r.starts <= month <= r.ends
			]
			for place in places:
				out += [r for r in says if r.kind == OF_RULE and (r.cost_center or None) == place]
			out += [r for r in says if r.kind == OF_ACCOUNT]
			account = (self.accounts.get(account) or {}).get("parent_account")
		return out

	@staticmethod
	def value(axis, matches):
		return (matches[0].get(AXES[axis][0]) or None) if matches else None

	def business(self, account, cost_center, month):
		"""(code, label) of the finance team's own classification."""
		found = self.matches(BUSINESS, account, cost_center or None, month)
		return (found[0].business_code, found[0].business_label) if found else (None, None)

	def explain(self, account, cost_center, month):
		"""{kind of value: what counts, what it hides, or why there is none} in words."""
		out, kept = {}, self.kept.get((account, cost_center or None, month))
		for axis in (*AXES, BUSINESS):
			found = self.matches(axis, account, cost_center or None, month)
			if kept and axis in AXES:
				out[axis] = _("As the applied {0} read it").format(kept.run)
			elif not found:
				out[axis] = _("Nothing on the account or above it")
			else:
				hidden = [describe(rule) for rule in found[1:]]
				out[axis] = describe(found[0]) + (
					" · " + _("before {0}").format(", ".join(hidden[:3]) + (" …" if len(hidden) > 3 else ""))
					if hidden
					else ""
				)
		return out


def says_of(rule, axis):
	if axis == BUSINESS:
		return bool(rule.business_code)
	return bool(rule.get(AXES[axis][0]) or (axis == "loading_component" and cint(rule.no_loading)))


def describe(rule):
	if rule.kind == OF_ACCOUNT:
		return _("value of {0}").format(rule.account)
	when = f"{coverage.month(rule.valid_from)} → {coverage.month(rule.valid_to) if rule.valid_to else '…'}"
	return _("rule of {0} for {1} ({2})").format(
		rule.account, rule.cost_center or _("every cost center"), when
	)


def kept_by_runs(company, accounts, lock=False):
	"""{(account, cost center, month): the values an applied run read there, and its name}.

	A run approved before 0.13.0 kept none. The company had no rules then, so it read the account's own values."""
	share = " lock in share mode" if lock else ""
	out, unsaid = {}, []
	for run in frappe.db.sql(
		f"""select name, from_date, to_date, classification from `tabAllocation Run`
		where company = %s and docstatus = 1 order by name{share}""",
		company,
		as_dict=True,
	):
		if not run.classification:
			unsaid.append(run)
			continue
		for account, center, month, *values in json.loads(run.classification)["cells"]:
			out.setdefault(
				(account, center, month), frappe._dict(zip(AXES, values, strict=True), run=run.name)
			)
	if unsaid:
		periods = {run.name: months(run.from_date, run.to_date) for run in unsaid}
		for name, account, center in frappe.db.sql(
			f"""select distinct allocation_run, account, origin_cost_center
			from `tabManagement Accounting Line Item` where allocation_run in %s{share}""",
			(list(periods),),
		):
			for month in periods[name] if account in accounts else ():
				values = {axis: accounts[account].get(axis) for axis in AXES}
				out.setdefault((account, center, month), frappe._dict(values, run=name))
	return out


def months(start, end):
	out, day = [], get_first_day(start)
	while day <= getdate(end):
		out.append(coverage.month(day))
		day = get_first_day(day, d_months=1)
	return out


def record(policy, origins, start, end):
	"""What an approved run keeps of the classification it read, for the cost centers and accounts it decided about."""
	return json.dumps(
		{
			"version": policy.version,
			"mode": policy.mode,
			"cells": cells(policy, origins, start, end),
		}
	)


def cells(policy, origins, start, end):
	"""[[account, cost center, month, component, behavior, loading component]] of these accounts and centers."""
	return [
		[account, center, month, *(policy.of(account, center, month).get(axis) for axis in AXES)]
		for account, center in sorted(origins, key=str)
		for month in months(start, end)
	]


def renamed(doc, method, old, new, merge=False):
	"""The names in what the runs keep follow the account or the cost center, as the links of their lines do."""
	at = 0 if doc.doctype == "Account" else 1
	for name, kept in frappe.get_all(
		"Allocation Run",
		{"company": doc.company, "classification": ("like", f"%{json.dumps(old)[1:-1]}%")},
		["name", "classification"],
		as_list=True,
	):
		kept = json.loads(kept)
		for cell in kept["cells"]:
			if cell[at] == old:
				cell[at] = new
		frappe.db.set_value("Allocation Run", name, "classification", json.dumps(kept), update_modified=False)


# what is wrong with a set of rules


def review(company, rows):
	"""(problems, warnings) of the rules together. With a problem they are not approved."""
	problems, warnings = [], []
	centers = dict(
		frappe.db.sql(
			"select name, company from `tabCost Center` where name in %s",
			([r.cost_center or "" for r in rows],),
		)
		if rows
		else ()
	)
	groups, labels = defaultdict(list), defaultdict(set)
	for row in rows:
		if row.business_code:
			labels[row.business_code].add(row.business_label or "")
		if row.kind != OF_RULE:
			continue
		groups[row.account, row.cost_center or None].append(row)
		if row.cost_center and centers.get(row.cost_center) != company:
			problems.append(
				_("{0}: the cost center {1} is not of {2}").format(row.account, row.cost_center, company)
			)
		problems += [f"{row.account}: {text}" for text in wrong_dates(row)]
	for (account, center), found in groups.items():
		for i, one in enumerate(found):
			for other in found[i + 1 :]:
				if not overlap(one, other):
					continue
				where = _("{0}, {1}").format(account, center or _("every cost center"))
				for label in differences(one, other):
					problems.append(
						_(
							"{0}: two rules of the same months say another {1}. Neither is before the other."
						).format(where, label)
					)
				if content(one) == content(other):
					warnings.append(_("{0}: the same rule is there twice and counts once").format(where))
	for code, found in sorted(labels.items()):
		if len(found) > 1:
			problems.append(
				_("The classification {0} has more than one label: {1}").format(
					code, ", ".join(sorted(found))
				)
			)
	return problems, warnings


def overlap(one, other):
	def ends(row):
		return cstr(row.valid_to or NEVER)

	return cstr(one.valid_from) <= ends(other) and cstr(other.valid_from) <= ends(one)


def differences(one, other):
	"""Labels of what both rules say and say differently."""
	out = [
		_(label)
		for axis, (field, _own, label) in AXES.items()
		if says_of(one, axis)
		and says_of(other, axis)
		and (one.get(field) or None) != (other.get(field) or None)
	]
	if one.business_code and other.business_code and one.business_code != other.business_code:
		out.append(_("Business Classification"))
	return out


def wrong_dates(row):
	"""A decision holds for whole months: cost is allocated by the month."""
	if not row.valid_from:
		return [_("say from which month the rule is valid")]
	start, end = getdate(row.valid_from), getdate(row.valid_to) if row.valid_to else None
	if start != get_first_day(start) or (end and end != get_last_day(end)):
		return [_("a rule starts on the first day of a month and ends on the last day of one")]
	return [_("the rule ends before it starts")] if end and end < start else []


# the rules on an account


def before_account(doc, method=None):
	"""ERPNext makes a new account of a parent company in its children too, by copying it with all its rows. A rule of the
	parent's cost centers is not one of the child's."""
	if not has_table():
		return
	rows = doc.get(TABLE) or []
	for row in rows:
		row.account_company = row.account_company or doc.company
	foreign = [row for row in rows if row.account_company != doc.company]
	if foreign and not doc.flags.ignore_root_company_validation:
		frappe.throw(
			_("The classification rules of an account of {0} cannot be given to one of {1}.").format(
				foreign[0].account_company, doc.company
			)
		)
	if foreign:
		doc.set(TABLE, [row for row in rows if row not in foreign])


def has_table():
	"""Whether the accounts have our table. Another app may have had a field of that name first, see install."""
	field = frappe.get_meta("Account").get_field(TABLE)
	return bool(field and field.fieldtype == "Table" and field.options == RULE)


def check_account(doc, method=None):
	if not has_table():
		return
	rows, before = doc.get(TABLE) or [], doc.get_doc_before_save()
	check_rows(doc, rows, (before.get(TABLE) or []) if before else [])


def check_rows(account, rows, before):
	"""Whoever writes a rule needs the right to prepare a version, not only the one to change the chart of accounts."""
	before = {row.name: row for row in before}
	said = {name: written(row) for name, row in before.items()}
	changed = [row for row in rows if written(row) != said.get(row.name)]
	for row in rows:  # what the browser says of these is not taken
		row.update({"account": account.name, "account_company": account.company, "kind": OF_RULE})
		row.prepared_by = frappe.session.user if row in changed else before[row.name].prepared_by
	if not changed and len(rows) == len(before):
		return
	if not frappe.has_permission(VERSION, "create"):
		frappe.throw(
			_("You may not write classification rules. That needs the right to create a {0}.").format(
				_(VERSION)
			),
			frappe.PermissionError,
		)
	for row in changed:
		check_row(account, row)
	enabled = [row for row in rows if cint(row.enabled)]
	for row in changed:
		for other in enabled if cint(row.enabled) else ():
			if other is not row and content_on_account(row) == content_on_account(other):
				frappe.throw(_("Classification rule {0} repeats rule {1}").format(row.idx, other.idx))


def content_on_account(row):
	return [
		cstr(row.get(f)) if f != "no_loading" else str(cint(row.get(f))) for f in CONTENT if f != "account"
	]


def written(row):
	return [*content_on_account(row), cint(row.enabled), cstr(row.reason)]


def check_row(account, row):
	where = _("Classification rule {0}").format(row.idx)

	def refuse(text):
		frappe.throw(f"{where}: {text}")

	if account.report_type != coverage.PL:
		refuse(_("only an account of the profit and loss has one"))
	for text in wrong_dates(row):
		refuse(text)
	if row.cost_center:
		company = frappe.db.get_value("Cost Center", row.cost_center, "company")
		if company != account.company:
			refuse(_("{0} is not a cost center of {1}").format(row.cost_center, account.company))
	if not any(row.get(field) for field in SAYS):
		refuse(_("it says nothing"))
	if row.business_label and not row.business_code:
		refuse(_("a label needs its code"))
	if cint(row.no_loading) and row.loading_component:
		refuse(_("a cost that never goes on goods has no component there"))
	if account.root_type != "Expense" and (
		row.cost_behavior or row.loading_component or cint(row.no_loading)
	):
		refuse(_("a cost behavior and what is loaded on goods are of an expense account"))
	if not cstr(row.reason).strip():
		refuse(_("say why"))


@frappe.whitelist()
def rules_on(account):
	"""{rules, seen} of an account, to change them without the right to change the chart of accounts."""
	doc = frappe.get_doc("Account", account)
	doc.check_permission("read")
	frappe.has_permission(VERSION, "read", throw=True)
	rows = (doc.get(TABLE) or []) if has_table() else []
	return {"rules": [row.as_dict() for row in rows], "seen": seen(rows)}


def seen(rows):
	return hashlib.sha256(json.dumps([[row.name, *written(row)] for row in rows]).encode()).hexdigest()[:32]


@frappe.whitelist(methods=["POST"])
def save_rules(account, rules, seen_before):
	"""Write the rules of an account, and nothing else of it. seen_before: `seen` of the rules that were changed."""
	frappe.has_permission(VERSION, "create", throw=True)
	if not has_table():
		frappe.throw(
			_("The accounts have a field {0} of another kind, so there are no classification rules.").format(
				TABLE
			)
		)
	doc = frappe.get_doc("Account", account, for_update=True)
	doc.check_permission("read")
	stored = {row.name: row for row in doc.get(TABLE) or []}
	before = [frappe._dict(row.as_dict()) for row in stored.values()]
	if seen(before) != seen_before:
		frappe.throw(_("Someone changed the rules of {0} meanwhile. Open them again.").format(account))
	rows = []
	for idx, values in enumerate(frappe.parse_json(rules), 1):
		row = stored.get(values.get("name")) or frappe.get_doc(
			doctype=RULE, parent=doc.name, parenttype="Account", parentfield=TABLE
		)
		if row in rows:
			frappe.throw(_("Classification rule {0} repeats rule {1}").format(idx, row.idx))
		row.update(
			{field: values.get(field) for field in (*CONTENT, "reason", "enabled") if field != "account"}
		)
		row.idx = idx
		rows.append(row)
	check_rows(doc, rows, before)
	for row in rows:
		row._validate_selects()
		row._validate_length()
	for name in stored.keys() - {row.name for row in rows}:
		frappe.db.delete(RULE, {"name": name, "parent": doc.name, "parenttype": "Account"})
	for row in rows:
		row.db_update() if row.name else row.db_insert()
	# a form that is open elsewhere still shows the old rules and must not save them
	frappe.db.set_value("Account", doc.name, "modified", now(), update_modified=False)
	frappe.clear_document_cache("Account", doc.name)
	return rules_on(account)


# the setting of the company


def check_company(doc, method=None):
	if not doc.meta.has_field(MODE):
		return
	before = doc.get_doc_before_save()
	mode, was = doc.get(MODE) or LEGACY, (before and before.get(MODE)) or LEGACY
	if mode == was:
		return
	if ACTIVE in (mode, was):
		frappe.has_permission(VERSION, "submit", throw=True)
	if mode != ACTIVE:
		return
	if not has_table():
		frappe.throw(
			_("The accounts have a field {0} of another kind, so there are no classification rules.").format(
				TABLE
			)
		)
	version = in_force(doc.name, lock=True) if before else None
	if not version:
		frappe.throw(
			_(
				"Approve a {0} of {1} first: with an Active classification only approved rules are read."
			).format(_(VERSION), doc.name),
			title=_("No approved rules"),
		)
	problems, _warnings = review(doc.name, rules_of(version, lock=True))
	if problems:
		frappe.throw("<br>".join(problems[:SHOWN]), title=_("The approved rules cannot be used now"))
