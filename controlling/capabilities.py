"""What this site offers to controlling. Other apps are optional: nothing imports them at load time."""

import importlib.util
import sys

import frappe
from frappe import _
from frappe.utils import getdate

# Shape of the lines in coverage.read(). Raise it when a field is renamed, removed or changes meaning.
CONTRACT_VERSION = 1  # 0.2.0 only added open, consumed and runs
CLASSIFICATION = "epm.classification.v1"  # what this app reads of Financial Budget's published statement


def versions():
	"""{app: version} of the apps whose code decides the figures, for the report and its export."""
	apps = ("frappe", "erpnext", "financial_budget", "controlling")
	installed = frappe.get_installed_apps()
	return {app: frappe.get_attr(f"{app}.__version__") for app in apps if app in installed}


def statement_mapping(company):
	"""(financial_budget's Mapping of the company, None) or (None, why it is not available)."""
	if "financial_budget" not in frappe.get_installed_apps():
		return None, _("Financial Budget is not installed")
	try:
		from financial_budget.financial_budget.advanced_statements import mapping
	except ImportError:
		return None, _("this version of Financial Budget has no statement mapping")
	doc = mapping.get_mapping_doc(company)
	if not doc:
		return None, _("{0} has no Financial Statement Mapping").format(company)
	return mapping.Mapping(company, doc=doc), None


def temporary_allocation(company, from_date, to_date):
	"""What Financial Budget's Temporary Allocation splits of the company's actual amounts in the period.

	{covers(line): the rule's targets or None, problem: why the scope cannot be proven, reference: the rules
	read}. A run must not split again a ledger line Financial Budget splits in its report: the same cost
	would show divided two ways. Each line is decided by Financial Budget's own rule for its account, cost
	center and posting date. A rule that cannot be read is never taken as no rule: every Profit and Loss
	line of the period is then said to be possibly covered."""
	out = frappe._dict(covers=lambda line: None, problem=None, reference=None)
	if "financial_budget" not in frappe.get_installed_apps():
		return out

	def unreadable(e):
		frappe.log_error(title="controlling: Temporary Allocation not readable")
		out.problem = _("The Temporary Allocation of Financial Budget could not be read ({0})").format(e)
		out.covers = lambda line: line.report_type == "Profit and Loss" or None
		return out

	package = "financial_budget.financial_budget.advanced_statements"
	try:
		from financial_budget.financial_budget.advanced_statements import mapping, temporary_allocation
	except ImportError as e:
		# Installed, but only a version whose package has no such module lacks the feature; anything else
		# (a package or a dependency that fails to load) leaves the rules unknown.
		loaded = getattr(sys.modules.get(package), "__path__", None)
		if loaded and importlib.util.find_spec(f"{package}.temporary_allocation") is None:
			return out
		return unreadable(e)
	try:
		doc = mapping.get_mapping_doc(company)
		if not temporary_allocation.enabled(doc) or not doc.allocate_actual:
			return out
		start, end = getdate(doc.allocation_from_date), getdate(doc.allocation_to_date)
		if start > getdate(to_date) or end < getdate(from_date):
			return out
		scope_of = getattr(temporary_allocation, "scope_of", None)
		rules = {}
		for rule in doc.allocation_rules:
			part = scope_of(rule) if scope_of else ("All P&L Accounts", "")
			rules.setdefault(rule.source_cost_center, {}).setdefault(part, []).append(
				(rule.target_cost_center, rule.allocation_percentage)
			)
		out.reference = frappe.as_json(
			{"mapping": doc.name, "rules": temporary_allocation.config(doc)}, indent=None
		)
		# a version before scopes split all Profit and Loss accounts of a source
		targets_of = getattr(temporary_allocation, "targets_of", None)
		state = frappe._dict(rules=rules, mapping=mapping.Mapping(company, doc=doc) if scope_of else None)
	except Exception as e:
		return unreadable(e)

	def covers(line):
		if line.cost_center not in rules or line.report_type != "Profit and Loss":
			return None
		if not start <= getdate(line.posting_date) <= end:
			return None
		if not targets_of:
			return next(iter(rules[line.cost_center].values()))
		return targets_of(state, line.account, line.cost_center)

	out.covers = covers
	return out


def released_plan(company, from_date, to_date, release=None, **options):
	"""(the answer of Financial Budget's read_released_plan, None) or (None, why there is no plan to compare with).

	Without a release the one in force for the fiscal year is read. The rights are Financial Budget's own: whoever
	may not see the whole plan gets no plan here, never a part of it that looks like the whole."""
	if "financial_budget" not in frappe.get_installed_apps():
		return None, _("Financial Budget is not installed")
	try:
		from financial_budget.api.epm_v1 import read_released_plan
	except ImportError:
		return None, _("this version of Financial Budget gives no released plan to other apps")
	before = len(frappe.local.message_log)
	try:
		release = release or release_in_force(company, from_date, to_date)
		if not release:
			return None, _("no released plan is in force for these dates")
		return read_released_plan(company, from_date, to_date, release, **options), None
	except (frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError) as e:
		reason = str(e) or _("you may not read the whole plan")
		return None, frappe.utils.strip_html(reason)
	finally:
		del frappe.local.message_log[before:]  # the reason is told in the report, not in a dialog


def published_classification(company, release):
	"""(the statement mapping the release was published with, None) or (None, why there is none). A release from before
	Financial Budget kept it has no reason here: its plan says so by itself."""
	if "financial_budget" not in frappe.get_installed_apps():
		return None, _("Financial Budget is not installed")
	try:
		from financial_budget.api.classification_v1 import read_classification
	except ImportError:
		return None, _("this version of Financial Budget does not keep the statement of a release")
	before = len(frappe.local.message_log)
	try:
		found = read_classification(company, release)
	except (frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError) as e:
		return None, frappe.utils.strip_html(str(e)) or _("you may not read the whole plan")
	finally:
		del frappe.local.message_log[before:]
	if found.schema_version != CLASSIFICATION:
		return None, _("Financial Budget answered in the format {0}, and this app reads {1}").format(
			found.schema_version, CLASSIFICATION
		)
	return found.mapping, None


def release_in_force(company, from_date, to_date):
	from erpnext.accounts.utils import get_fiscal_years

	years = [
		{y[0] for y in get_fiscal_years(day, company=company, verbose=0, boolean=True) or ()}
		for day in (from_date, to_date)
	]
	names = frappe.get_list(
		"Plan Release",
		{
			"company": company,
			"docstatus": 1,
			"status": "Active",
			"fiscal_year": ("in", sorted(years[0] & years[1])),
		},
		pluck="name",
		order_by="creation desc",
		limit=1,
	)
	return names[0] if names else None


def statement_definition(company, template=None):
	"""(Financial Budget's definition of a statement: the template's, else that of the company's mapping, None) or
	(None, why there is none)."""
	mapping, reason = statement_mapping(company)
	if not template:
		return (mapping.definition, None) if mapping else (None, reason)
	if "financial_budget" not in frappe.get_installed_apps():
		return None, reason
	from financial_budget.financial_budget.advanced_statements import statement_template

	frappe.has_permission("Financial Statement Template", "read", template, throw=True)
	return statement_template.load(template), None
