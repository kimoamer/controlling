"""Statistical key figures: how much of a basis each target used in a period.

The definition is configuration: approved readings entered once, or a field of submitted documents."""

from collections import defaultdict
from fractions import Fraction

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, getdate

from controlling import channels

READINGS, DOCUMENTS = "Approved Readings", "Documents"
TOTAL, IN_FORCE, COUNT = "Total of the Period", "In Force at Period End", "Number of Rows"


def read(key_figure, company, from_date, to_date, targets, missing_is_zero=False):
	"""{weights: {target: Fraction}, unit, left_out, problem}. No targets: every target that has a figure."""
	figure = frappe.get_cached_doc("Statistical Key Figure", key_figure)
	from_date, to_date = getdate(from_date), getdate(to_date)
	reader = read_documents if figure.source == DOCUMENTS else read_readings
	found, problem = reader(figure, company, from_date, to_date)
	wanted = targets or sorted(found)
	missing = [t for t in wanted if t not in found]
	if not problem and missing and not missing_is_zero:
		problem = _("No {0} for {1} in the whole period").format(figure.name, ", ".join(missing))
	if not problem and not wanted:
		problem = _("No {0} in the period").format(figure.name)
	return frappe._dict(
		weights={t: found.get(t, Fraction(0)) for t in wanted},
		unit=figure.unit,
		left_out=sum(quantity for target, quantity in found.items() if target not in wanted),
		problem=problem,
	)


def readings_of(figure, company, from_date, to_date):
	parent, value = frappe.qb.DocType("Key Figure Reading"), frappe.qb.DocType("Key Figure Reading Value")
	return (
		frappe.qb.from_(parent)
		.join(value)
		.on(value.parent == parent.name)
		.select(parent.name, parent.from_date, parent.to_date, value.target, value.customer, value.quantity)
		.where((parent.docstatus == 1) & (parent.company == company) & (parent.key_figure == figure.name))
		.where((parent.from_date <= to_date) & (parent.to_date >= from_date))
		.run(as_dict=True)
	)


def read_customers(key_figure, company, from_date, to_date):
	"""{item: {customer, blank when the evidence names none: Fraction}} of the readings `read` takes its weights from."""
	figure = frappe.get_cached_doc("Statistical Key Figure", key_figure)
	to_date, found = getdate(to_date), defaultdict(lambda: defaultdict(Fraction))
	for r in readings_of(figure, company, getdate(from_date), to_date):
		if figure.aggregation != IN_FORCE or r.from_date <= to_date <= r.to_date:
			found[r.target][r.customer or ""] += exact(r.quantity)
	return found


def read_readings(figure, company, from_date, to_date):
	rows = readings_of(figure, company, from_date, to_date)
	if figure.aggregation == IN_FORCE:
		found = defaultdict(Fraction)
		for r in rows:
			if r.from_date <= to_date <= r.to_date:
				found[r.target] += exact(r.quantity)
		return dict(found), None
	crossing = sorted({r.name for r in rows if r.from_date < from_date or r.to_date > to_date})
	if crossing:
		return {}, _("Reading {0} is partly outside the period").format(", ".join(crossing))
	found, days, counted = defaultdict(Fraction), defaultdict(int), set()
	for r in rows:
		found[r.target] += exact(r.quantity)
		if (r.name, r.target) not in counted:  # an item has a row for each of its customers
			counted.add((r.name, r.target))
			days[r.target] += date_diff(r.to_date, r.from_date) + 1
	# readings never overlap, so fewer days than the period means one of them is missing
	whole = date_diff(to_date, from_date) + 1
	return {target: quantity for target, quantity in found.items() if days[target] == whole}, None


def read_documents(figure, company, from_date, to_date):
	doctype = figure.document_type
	meta = frappe.get_meta(doctype)
	filters = [[figure.date_field, ">=", from_date], [figure.date_field, "<", add_days(to_date, 1)]]
	if meta.is_submittable:
		filters.append(["docstatus", "=", 1])
	if meta.has_field("company"):
		filters.append(["company", "=", company])
	names = every_document(doctype, filters, figure.name)
	table = doctype if not figure.table_field else meta.get_field(figure.table_field).options
	found, unnamed = defaultdict(Fraction), set()
	for start in range(0, len(names), 1000):
		batch = names[start : start + 1000]
		if figure.table_field:
			where = {"parent": ("in", batch), "parenttype": doctype, "parentfield": figure.table_field}
		else:
			where = {"name": ("in", batch)}
		fields = [f"{figure.target_field} as target"]
		if figure.aggregation != COUNT:
			fields.append(f"{figure.quantity_field} as quantity")
		if figure.get("sales_channel"):
			fields += [f"{channels.FIELD} as channel", "parent"]
		for r in frappe.get_all(table, filters=where, fields=fields, limit_page_length=0):
			if figure.get("sales_channel") and r.target and r.channel != figure.sales_channel:
				if not r.channel:
					unnamed.add(r.parent)
			elif r.target:
				found[r.target] += 1 if figure.aggregation == COUNT else exact(r.quantity)
	if unnamed:  # a weight of the channel without them would be too low, and nobody can say of which item
		return {}, _("Rows without a sales channel in {0}: {1}").format(
			_(doctype), ", ".join([*sorted(unnamed)[:20], *(["…"] if len(unnamed) > 20 else [])])
		)
	factor = exact(figure.factor or 1)
	return {target: quantity * factor for target, quantity in found.items()}, None


def every_document(doctype, filters, measured):
	"""Their names, if the user may read them all: weights of part of them would be wrong, not just partial."""
	frappe.has_permission(doctype, "read", throw=True)
	names = frappe.get_all(doctype, filters=filters, pluck="name")
	if len(names) != len(frappe.get_list(doctype, filters=filters, pluck="name", limit_page_length=0)):
		frappe.throw(
			_("Your permissions do not cover every {0} of the period, so {1} cannot be measured.").format(
				_(doctype), measured
			),
			frappe.PermissionError,
		)
	return names


def exact(number):
	return Fraction(str(number or 0))
