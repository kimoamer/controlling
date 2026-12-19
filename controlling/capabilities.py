"""What this site offers to controlling. Other apps are optional: nothing imports them at load time."""

import frappe
from frappe import _
from frappe.utils import getdate

# Shape of the lines in coverage.read(). Raise it when a field is renamed, removed or changes meaning.
CONTRACT_VERSION = 1  # 0.2.0 only added open, consumed and runs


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


def temporary_allocation_sources(company, from_date, to_date):
	"""Cost centers Financial Budget already splits in its own report during the period: a run on them too
	would show the same cost divided in two ways."""
	if "financial_budget" not in frappe.get_installed_apps():
		return set()
	try:
		from financial_budget.financial_budget.advanced_statements import mapping, temporary_allocation
	except ImportError:
		return set()
	doc = mapping.get_mapping_doc(company)
	if not temporary_allocation.enabled(doc) or not doc.allocate_actual:
		return set()
	if getdate(doc.allocation_from_date) > getdate(to_date) or getdate(doc.allocation_to_date) < getdate(
		from_date
	):
		return set()
	return {rule.source_cost_center for rule in doc.allocation_rules}
