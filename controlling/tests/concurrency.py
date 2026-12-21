"""Two sessions approve runs that want the same ledger lines at the same moment. Test sites only.

	bench --site <test site> execute controlling.tests.concurrency.run --kwargs "{'company': 'Demo University'}"

Each session is its own thread with its own database connection, so its own transaction: what one has not
committed the other cannot see. Both runs are previewed and committed first, then both sessions are released
together into submit. The approval locks the company row and checks the preview again under that lock, so
exactly one may apply; the other must be refused as out of date, and no ledger line may be moved more than
its amount. Everything the script made is reversed and deleted at the end, and the company setting it
changed is put back. Nothing touches the ledger or the stock ledger: a run posts nothing."""

import threading
import time

import frappe

from controlling import management_lines
from controlling.tests import demo

HOLD = 2.0  # seconds the first approval keeps its lock, so the other one must wait for it


def run(company="Demo University", from_date="2026-03-01", to_date="2026-03-31", source="Shared Services"):
	site = frappe.local.site
	cycle = frappe.db.get_value("Allocation Cycle", {"company": company, "docstatus": 1}, "name")
	targets = frappe.get_all(
		"Allocation Segment Target", {"parent": cycle, "sequence": 1}, pluck="target", order_by="idx"
	)
	separate = frappe.db.get_value("Company", company, "controlling_separate_approver")
	frappe.db.set_value("Company", company, "controlling_separate_approver", 0)
	other = demo.cycle(
		company,
		"_Concurrency second policy",
		[{"source": source, "method": "Equal Parts"}],
		[(1, t.rsplit(" - ", 1)[0], {}) for t in targets],
	)
	made = [other.name]
	frappe.db.commit()
	before = ledgers(company)
	results = {}
	try:
		for case, cycles in (("two policies", (cycle, other.name)), ("same policy twice", (cycle, cycle))):
			runs = [
				frappe.get_doc(
					doctype="Allocation Run", cycle=c, from_date=from_date, to_date=to_date
				).insert()
				for c in cycles
			]
			frappe.db.commit()
			made += [r.name for r in runs]
			results[case] = race(site, [r.name for r in runs])
			results[case]["check"] = check(company, from_date, to_date, [r.name for r in runs])
			for name in results[case]["applied"]:
				frappe.get_doc("Allocation Run", name).cancel()
			frappe.db.commit()
	finally:
		frappe.db.rollback()
		for name in reversed(made):
			doc = frappe.get_doc("Allocation Run" if name.startswith("ALR") else "Allocation Cycle", name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(doc.doctype, doc.name, force=True)
		frappe.db.set_value("Company", company, "controlling_separate_approver", separate)
		frappe.db.commit()
	for case, result in results.items():
		print(case, result)
		assert len(result["applied"]) == 1, result
		assert not result["check"]["over_consumed"], result
		assert result["check"]["lines_of_refused"] == 0, result
		assert result["waited"] >= HOLD * 0.8, result
	after = ledgers(company)
	print("ledgers before and after:", before, after)
	assert before == after
	print("left behind:", leftovers(made))
	return results


def ledgers(company):
	"""Lines and totals of the ledger and the stock ledger: a run must change neither."""
	return [
		frappe.db.sql(
			f"select count(*), round(sum({value}), 4) from `tab{table}` where company = %s and is_cancelled = 0",
			company,
		)[0]
		for table, value in (("GL Entry", "debit - credit"), ("Stock Ledger Entry", "stock_value_difference"))
	]


def race(site, names):
	"""Release one thread per run into submit at the same moment; {applied, refused, waited}."""
	start = threading.Barrier(len(names))
	out = {}
	original = management_lines.insert

	def slow_insert(run, lines):
		original(run, lines)
		time.sleep(HOLD)  # still inside the approving transaction, the company row locked

	def approve(name):
		frappe.init(site=site, sites_path=".")
		frappe.connect()
		frappe.set_user("Administrator")
		try:
			doc = frappe.get_doc("Allocation Run", name)
			start.wait()
			began = time.monotonic()
			try:
				doc.submit()
				frappe.db.commit()
				out[name] = ("applied", began, time.monotonic())
			except Exception as e:
				frappe.db.rollback()
				out[name] = (f"refused: {frappe.utils.strip_html(str(e))[:120]}", began, time.monotonic())
		finally:
			frappe.destroy()

	management_lines.insert = slow_insert
	try:
		threads = [threading.Thread(target=approve, args=(n,), name=n) for n in names]
		for t in threads:
			t.start()
		for t in threads:
			t.join()
	finally:
		management_lines.insert = original
	applied = [n for n, (state, *_t) in out.items() if state == "applied"]
	refused = {n: state for n, (state, *_t) in out.items() if state != "applied"}
	# the refused session could only decide once the applied one had committed
	waited = max(end - began for _state, began, end in out.values())
	return {"applied": applied, "refused": refused, "waited": round(waited, 2)}


def check(company, from_date, to_date, names):
	"""From the records: no ledger line moved more than its amount, and a refused run holds no line."""
	over = frappe.db.sql(
		f"""select l.gl_entry, max(g.debit - g.credit) amount, sum(-l.amount) moved
		from `tab{management_lines.LINE}` l join `tabAllocation Run` r on r.name = l.allocation_run
		join `tabGL Entry` g on g.name = l.gl_entry
		where r.docstatus = 1 and r.company = %s and l.posting_date between %s and %s
		group by l.gl_entry having abs(sum(-l.amount)) > abs(max(g.debit - g.credit)) + 0.005""",
		(company, from_date, to_date),
	)
	refused = [n for n in names if frappe.db.get_value("Allocation Run", n, "docstatus") != 1]
	lines = frappe.db.count(management_lines.LINE, {"allocation_run": ("in", refused or [""])})
	return {"over_consumed": over, "lines_of_refused": lines}


def leftovers(names):
	return {
		"runs": frappe.db.count("Allocation Run", {"name": ("in", names)}),
		"cycles": frappe.db.count("Allocation Cycle", {"name": ("in", names)}),
		"lines": frappe.db.count(management_lines.LINE, {"allocation_run": ("in", names)}),
	}
