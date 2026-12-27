"""What applied Allocation Runs moved, and in lines of no amount what they held or found adding up to nothing.

Only runs that are submitted and not reversed count."""

import json
from collections import defaultdict

import frappe
from frappe.utils import flt

from controlling import permissions

LINE = permissions.LINE
HOLDS = ("loaded", "pending_review", "unclassified_held")
# of the beneficiary, kept with the line: changing an item or a customer later does not change a closed month. The group of a
# customer is a text there, because ERPNext writes a new one into every document that links both
CLASSES = ("item_group", "brand", "customer_group", "territory")


def group_renamed(doc, method, old, new, merge=False):
	"""A new name of the group is followed, as Frappe does in the links beside it."""
	frappe.db.set_value(LINE, {"customer_group": old}, "customer_group", new, update_modified=False)


def used_by_cycle(cycle, from_date, to_date, lock=False):
	"""{(step, GL Entry)} an applied run of this cycle already decided about, whatever its period was.

	A partial share leaves a balance for other policies, not for a second pass of the same step: a run of
	the same cycle over the same or an overlapping period must not take its percentage again."""
	rows = frappe.db.sql(
		f"""select l.sequence, l.gl_entry from `tab{LINE}` l
		join `tabAllocation Run` r on r.name = l.allocation_run
		where r.docstatus = 1 and r.cycle = %s and l.posting_date between %s and %s
			and ifnull(l.gl_entry, '') != ''{" lock in share mode" if lock else ""}""",
		(cycle, from_date, to_date),
	)
	return {(sequence, entry) for sequence, entry in rows}


def history(company, cycle, from_date, to_date, lock=False):
	"""{holds: {GL Entry: amount held}, runs, rows} of this cycle's applied runs that touch the period, or None.

	A run's `loading_met` is [[stock entry, department, component or None, amount]], the loading its holds
	answer for; None when it was approved before 0.7.0, which recorded neither. `loading` is all the loading of
	its period as the run read it, in the same form; None when approved before 0.7.1. `dates` is {stock entry of
	loading_met: posting date}; empty when approved before 0.7.2. `received` is [[origin, account, month, amount]],
	what it held of cost received from other centers; None when approved before 0.8.0. `accounts` is [[stock entry,
	department, component, account, amount]], the part of loading_met held on the account its evidence names; None when
	approved before 0.12.0, which did not say.

	rows: what each step of each run moved out of a ledger line and held of it, over the whole period of the run,
	and what it held of cost received from other centers, of no gl_entry. `met` is the part of `held` that
	answers for loading."""
	share = " lock in share mode" if lock else ""
	# by name, from their lines: a locking search of the runs would also wait for the drafts of other sessions,
	# which wait for this approval. What a run gave is dated at its end.
	names = frappe.db.sql_list(
		f"select distinct allocation_run from `tab{LINE}` where company = %s and posting_date >= %s{share}",
		(company, from_date),
	)
	runs = names and frappe.db.sql(
		f"""select name, from_date, to_date, loading_met from `tabAllocation Run`
		where name in %s and docstatus = 1 and cycle = %s and from_date <= %s and to_date >= %s
		order by name{share}""",
		(names, cycle, to_date, from_date),
		as_dict=True,
	)
	if not runs:
		return None
	for run in runs:
		read_record(run)
	rows = frappe.db.sql(
		f"""select allocation_run, sequence, gl_entry, posting_date, origin_cost_center, account,
			sum(-amount) moved, sum(loaded + unclassified_held) met,
			sum(loaded + pending_review + unclassified_held) held
		from `tab{LINE}` where allocation_run in %s and (amount = 0 or ifnull(gl_entry, '') != '')
		group by allocation_run, sequence, gl_entry, posting_date, origin_cost_center, account{share}""",
		([run.name for run in runs],),
		as_dict=True,
	)
	holds = defaultdict(float)
	for row in rows:
		if row.gl_entry and row.held:
			holds[row.gl_entry] += row.held
	return frappe._dict(holds=dict(holds), runs=runs, rows=rows)


def read_record(run):
	"""Allocation Run.loading_met as the versions stored it, see history."""
	record = json.loads(run.loading_met) if run.loading_met else None
	recorded = isinstance(record, dict)
	run.loading_met, run.loading = (record["met"], record["loading"]) if recorded else (record, None)
	run.dates = record.get("dates", {}) if recorded else {}
	run.received = record.get("received") if recorded else None
	run.accounts = record.get("accounts") if recorded else None


def reversed_runs(cycle, from_date, to_date):
	"""The cycle's reversed runs that touch the period with their record, in the order they were approved.
	`loading` is None when the run kept no reading: before 0.7.1, and before 0.8.0 when it held nothing."""
	runs = frappe.db.sql(
		"""select name, from_date, to_date, loading_met from `tabAllocation Run`
		where docstatus = 2 and cycle = %s and from_date <= %s and to_date >= %s order by name""",
		(cycle, to_date, from_date),
		as_dict=True,
	)
	if not runs:
		return []
	approved = dict(
		frappe.db.sql(
			f"select allocation_run, max(creation) from `tab{LINE}` where allocation_run in %s group by allocation_run",
			([run.name for run in runs],),
		)
	)
	for run in runs:
		read_record(run)
		if not run.loading and run.received is None:
			run.loading = None
	return sorted(runs, key=lambda run: str(approved.get(run.name) or ""))


def consumed(company, from_date, to_date, lock=False):
	"""{GL Entry: amount, runs} already moved out of the ledger's lines of the period."""
	rows = frappe.db.sql(
		f"""select l.gl_entry, sum(-l.amount) amount, group_concat(distinct l.allocation_run) runs
		from `tab{LINE}` l join `tabAllocation Run` r on r.name = l.allocation_run and r.docstatus = 1
		where l.company = %s and l.posting_date between %s and %s and ifnull(l.gl_entry, '') != ''
			and l.amount != 0
		group by l.gl_entry{" lock in share mode" if lock else ""}""",
		(company, from_date, to_date),
		as_dict=True,
	)
	return {r.gl_entry: r for r in rows}


def changed_runs(company, from_date, to_date):
	"""Applied runs of the period whose ledger lines were cancelled, replaced or changed afterwards.

	ERPNext gives reposted entries new names, so what such a run moved can no longer be recognised."""
	return frappe.db.sql_list(
		f"""select distinct r.name from `tabAllocation Run` r
		join `tab{LINE}` l on l.allocation_run = r.name and ifnull(l.gl_entry, '') != ''
		left join `tabGL Entry` g on g.name = l.gl_entry
		where r.docstatus = 1 and r.company = %s and r.from_date <= %s and r.to_date >= %s
			and (g.name is null or g.is_cancelled = 1 or abs(g.debit - g.credit - l.source_amount) > 0.0001)
		order by r.name""",
		(company, to_date, from_date),
	)


def applied(company, from_date, to_date, by_entry=False):
	"""(lines of the runs wholly inside the period, names of the runs it cuts), as the user may read them.

	by_entry also keeps the ledger line each amount was taken from."""
	runs = frappe.get_all(
		"Allocation Run",
		filters={
			"company": company,
			"docstatus": 1,
			"from_date": ("<=", to_date),
			"to_date": (">=", from_date),
		},
		fields=["name", "from_date", "to_date"],
	)
	inside = [r.name for r in runs if str(r.from_date) >= str(from_date) and str(r.to_date) <= str(to_date)]
	own = ("customer", "sales_channel", *CLASSES)
	group = f"allocation_run, account, cost_center, origin_cost_center, holder_type, holder, sequence, {', '.join(own)}"
	lines = frappe.get_list(
		LINE,
		filters={"allocation_run": ("in", inside or [""]), "amount": ("!=", 0)},
		fields=[
			"allocation_run",
			"account",
			"cost_center",
			"origin_cost_center",
			"holder_type",
			"holder",
			*own,
			"sequence",
			"sum(amount) as amount",
			*(["gl_entry", "max(posting_date) as posting_date"] if by_entry else []),
		],
		group_by=group + ", gl_entry" * by_entry,
		limit_page_length=0,
	)
	return lines, sorted({r.name for r in runs} - set(inside))


def hides_shares(company, from_date, to_date):
	"""Whether the user is limited to some customers or items and runs of the period gave cost to others. What
	applied() gives such a user does not add up."""
	filters = {"company": company, "posting_date": ("between", [from_date, to_date])}
	if not (permissions.customers() or permissions.items()):
		return False
	seen = frappe.get_list(LINE, filters=filters, pluck="name", limit_page_length=0)
	return len(seen) != frappe.db.count(LINE, filters)


def classify(lines):
	"""{(holder type, holder, customer): its item group, brand, customer group and territory of today}."""
	keys = {(line.holder_type, line.holder, line.get("customer")) for line in lines}
	masters = {}
	for kind, fields, names in (
		("Item", CLASSES[:2], {holder for kind, holder, _customer in keys if kind == "Item"}),
		(
			"Customer",
			CLASSES[2:],
			{holder if kind == "Customer" else customer for kind, holder, customer in keys} - {None},
		),
	):
		for row in frappe.get_all(kind, {"name": ("in", list(names) or [""])}, ["name", *fields]):
			masters[kind, row.pop("name")] = row
	out = {}
	for kind, holder, customer in keys:
		out[kind, holder, customer] = {
			**masters.get((kind, holder), {}),
			**masters.get(("Customer", customer), {}),
			**({"item_group": holder} if kind == "Item Group" else {}),
		}
	return out


def insert(run, lines):
	fields = [
		"name",
		"owner",
		"creation",
		"modified",
		"modified_by",
		"company",
		"allocation_run",
		"sequence",
		"posting_date",
		"account",
		"cost_center",
		"origin_cost_center",
		"holder_type",
		"holder",
		"customer",
		"amount",
		"gl_entry",
		"source_amount",
		*HOLDS,
		"sales_channel",
		*CLASSES,
	]
	classes = classify(lines)
	user, now = frappe.session.user, frappe.utils.now()
	frappe.db.bulk_insert(
		LINE,
		fields,
		(
			(
				f"{run.name}-{i}",
				user,
				now,
				now,
				user,
				run.company,
				run.name,
				*(
					line.get(f)
					for f in (
						"sequence",
						"posting_date",
						"account",
						"cost_center",
						"origin_cost_center",
						"holder_type",
						"holder",
						"customer",
						"amount",
						"gl_entry",
					)
				),
				flt(line.get("source_amount")),
				*(flt(line.get(f)) for f in HOLDS),
				line.get("sales_channel"),
				*(classes[line.holder_type, line.holder, line.get("customer")].get(f) for f in CLASSES),
			)
			for i, line in enumerate(lines, 1)
		),
	)
