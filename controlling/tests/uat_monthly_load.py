"""How long the sheet of a month and the profitability statement take with 300 items, 2 channels and 2 months.
A script and not a unit test, because it commits. Only on a test site, from the folder `sites`:

	../env/bin/python ../apps/controlling/controlling/tests/uat_monthly_load.py <site>
"""

import sys
import time

import frappe

from controlling import statement
from controlling.api import epm_v1
from controlling.tests import demo, sales

ITEMS = 300
KEY = str(int(time.time()))[-6:]
COMPANY, ABBR = f"_Load {KEY}", f"L{KEY}"
MONTHS = (("2026-04-01", "2026-04-30"), ("2026-05-01", "2026-05-31"))
CHANNELS = ("TMLOCAL", "TMEXPORT")


class Clock:
	def __init__(self):
		self.times = {}

	def __call__(self, name, work, *args, **kwargs):
		frappe.db.commit()
		frappe.clear_messages()
		began = time.monotonic()
		out = work(*args, **kwargs)
		self.times[name] = round(time.monotonic() - began, 1)
		print(f"{name}: {self.times[name]}s", flush=True)
		return out


def build():
	demo.build({"company": COMPANY, "abbr": ABBR, "centers": ["Freight", "Sales"], "entries": []})
	demo.open_year(COMPANY, 2026)
	frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 0)
	for channel in CHANNELS:
		sales.master("Sales Channel", channel, channel_code=channel, channel_name=channel)
	for number in range(ITEMS):
		sales.item(f"_TL {number:03}", stock=0)
	for customer in CHANNELS:
		sales.customer(f"_TL {customer}")
	for month, _end in MONTHS:
		for channel in CHANNELS:
			invoice = sales.invoice(
				COMPANY,
				month,
				f"_TL {channel}",
				[(f"_TL {number:03}", 1 + number % 7, 100 + number) for number in range(ITEMS)],
				"Sales",
			)
			frappe.db.sql(
				"update `tabSales Invoice Item` set controlling_sales_channel = %s where parent = %s",
				(channel, invoice.name),
			)
		demo.journal(COMPANY, month, "Freight and Forwarding Charges", {"Freight": 98765.43})


def rows():
	return [
		{
			"row_id": f"{channel}-{number}",
			"expense_account": f"Freight and Forwarding Charges - {ABBR}",
			"source_cost_center": f"Freight - {ABBR}",
			"item_code": f"_TL {number:03}",
			"customer": f"_TL {channel}",
			"sales_channel": channel,
			"quantity": 1 + number % 7,
			"tariff": 160 + number / 10,
		}
		for channel in CHANNELS
		for number in range(ITEMS)
	]


def main():
	frappe.init(site=sys.argv[1], sites_path=".")
	frappe.connect()
	frappe.set_user("Administrator")
	clock = Clock()
	clock("building the data", build)
	for start, end in MONTHS:
		doc = frappe.get_doc(
			doctype="Monthly Cost Allocation",
			company=COMPANY,
			from_date=start,
			to_date=end,
			reference="Load",
			details=rows(),
		)
		clock(f"{start} saving the sheet, {len(doc.details)} rows", doc.insert)
		assert not doc.problems, doc.problems
		clock(f"{start} preparing", doc.prepare_analysis)
		clock(f"{start} approving", doc.submit)
		run = frappe.get_doc("Allocation Run", clock(f"{start} preview", doc.preview))
		clock(f"{start} applying the run", run.submit)
		assert run.moved == 98765.43, run.moved
	filters = {"company": COMPANY, "from_date": MONTHS[0][0], "to_date": MONTHS[1][1]}
	for view in (statement.BEFORE, statement.AFTER, statement.DETAILED):
		clock(f"statement by item, {view}", statement.read, {**filters, "view": view, "columns_by": "Item"})
	clock(
		"statement by item and month",
		statement.read,
		{**filters, "view": statement.AFTER, "columns_by": "Item", "periodicity": "Monthly"},
	)
	got = clock("read_actual", epm_v1.read_actual, COMPANY, MONTHS[0][0], MONTHS[1][1], view="AFTER")
	print("rows of the contract:", len(got["rows"] if isinstance(got, dict) else got))
	slowest = max((t, n) for n, t in clock.times.items() if n != "building the data")
	print("slowest:", *slowest)
	frappe.db.commit()


if __name__ == "__main__":
	main()
