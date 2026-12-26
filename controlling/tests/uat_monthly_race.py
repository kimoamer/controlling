"""Two people at the same moment, on two database connections, with the sheet of a month and the rules it makes.
A script and not a unit test, because it commits. Only on a test site, from the folder `sites`:

	../env/bin/python ../apps/controlling/controlling/tests/uat_monthly_race.py <site>
"""

import multiprocessing
import sys
import time

import frappe

from controlling import monthly
from controlling.tests import demo, sales

SHEET = "Monthly Cost Allocation"
fork = multiprocessing.get_context("fork")
KEY = str(int(time.time()))[-6:]
COMPANY, ABBR = f"_Race {KEY}", f"R{KEY}"
FREIGHT = f"Freight and Forwarding Charges - {ABBR}"
MONTH = {"from_date": "2026-04-01", "to_date": "2026-04-30"}


def center(name):
	return f"{name} - {ABBR}"


def user(out, work, args, gate=None):
	frappe.init(site=sys.argv[1], sites_path=".")
	frappe.connect()
	frappe.set_user("Administrator")
	frappe.flags.mute_messages = True
	if gate:
		frappe.db.count(SHEET)  # the database keeps showing this moment to the whole request
		gate.wait()
	try:
		said = work(*args)
		if gate:
			time.sleep(1.5)  # the other one is waiting now
		frappe.db.commit()
		out.put(("done", said))
	except Exception as error:
		frappe.db.rollback()
		out.put((type(error).__name__, frappe.utils.strip_html(str(error))[:200]))
	frappe.destroy()


def run(work, *calls):
	"""`work` once for each call, in a process of its own; all of them at the same moment."""
	out, gate = fork.Queue(), fork.Barrier(len(calls)) if len(calls) > 1 else None
	processes = [fork.Process(target=user, args=(out, *call, gate)) for call in ((work, c) for c in calls)]
	for process in processes:
		process.start()
	answers = [out.get(timeout=90) for _ in processes]
	for process in processes:
		process.join()
	return answers


def alone(work, *args):
	((how, said),) = run(work, args)
	assert how == "done", said
	return said


def base():
	demo.build({"company": COMPANY, "abbr": ABBR, "centers": ["Freight", "Local", "Export"], "entries": []})
	demo.open_year(COMPANY, 2026)
	frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 0)
	for item in ("_TR H", "_TR D"):
		sales.item(item, stock=0)
	demo.journal(COMPANY, "2026-04-10", "Freight and Forwarding Charges", {"Freight": 1000})


def sheet(first, second, to=None):
	rows = [("1", first, "_TR H", "Local"), ("2", second, "_TR D", "Export")]
	return (
		frappe.get_doc(
			doctype=SHEET,
			company=COMPANY,
			**MONTH,
			reference="Race",
			details=[
				{
					"row_id": key,
					"expense_account": FREIGHT,
					"source_cost_center": center("Freight"),
					"item_code": None if to else item,
					"cost_center": center(other) if to else None,
					"value": value,
				}
				for key, value, item, other in rows
			],
		)
		.insert()
		.name
	)


def prepare(name):
	frappe.get_doc(SHEET, name).prepare_analysis()


def approve(name):
	frappe.get_doc(SHEET, name).submit()


def preview(name):
	return frappe.get_doc(SHEET, name).preview()


def apply(name):
	frappe.get_doc("Allocation Run", name).submit()


def divide(name, how, valid_from="2026-06-01"):
	if how == "sheet":
		out = frappe.get_doc(SHEET, name).split_center(center("Freight"), valid_from, every_cost=1, submit=1)
		assert out.document, out.message
		return out.document
	frappe.get_doc("Cost Center Allocation", how).submit()
	return how


def draft(valid_from):
	"""Somebody's own rule, saved on ERPNext's form and not approved yet."""
	rule = frappe.get_doc(
		doctype="Cost Center Allocation",
		company=COMPANY,
		main_cost_center=center("Freight"),
		valid_from=valid_from,
		allocation_percentages=[
			{"cost_center": center("Local"), "percentage": 50},
			{"cost_center": center("Export"), "percentage": 50},
		],
	).insert()
	return rule.name


def count(doctype, **filters):
	return frappe.db.count(doctype, {"company": COMPANY, **filters})


def one_won(answers):
	print("  ", answers)
	assert sum(how == "done" for how, _said in answers) == 1, answers
	assert not {how for how, _said in answers} & {"QueryDeadlockError", "AttributeError", "TypeError"}, (
		answers
	)


def main():
	alone(base)
	name = alone(sheet, 3, 1)
	print("the same sheet prepared twice")
	one_won(run(prepare, (name,), (name,)))
	assert alone(count, "Key Figure Reading") == 1

	print("one more sheet of the same month, both approved")
	other = alone(sheet, 1, 1)
	alone(prepare, other)
	one_won(run(approve, (name,), (other,)))
	assert alone(count_submitted, "Key Figure Reading") == 1
	winner = name if alone(value, SHEET, name, "docstatus") == 1 else other

	print("the same preview asked twice")
	answers = run(preview, (winner,), (winner,))
	print("  ", answers)
	assert alone(count, "Allocation Run") == 1
	made = next(said for how, said in answers if how == "done")

	print("the same run approved twice")
	one_won(run(apply, (made,), (made,)))
	assert alone(value, "Allocation Run", made, "moved") == 1000

	print("a division of the center from two sheets")
	first, second = alone(sheet, 60, 40, True), alone(sheet, 70, 30, True)
	one_won(run(divide, (first, "sheet"), (second, "sheet")))
	assert alone(count_submitted, "Cost Center Allocation") == 1

	print("a division from a sheet and another approved on ERPNext's own form")
	form = alone(draft, "2026-07-01")
	one_won(run(divide, (alone(sheet, 80, 20, True), "sheet", "2026-07-01"), (form, form)))
	assert alone(count_submitted, "Cost Center Allocation") == 2
	print("ok")


def count_submitted(doctype):
	return count(doctype, docstatus=1)


def value(doctype, name, field):
	return frappe.db.get_value(doctype, name, field)


if __name__ == "__main__":
	main()
