"""The January 2027 sample of plan v4: two sales channels, one freight bill ERPNext splits between them.

bench --site <test site> execute controlling.tests.channels.create

Test sites only: it submits invoices and stock receipts. `build` with shared=True adds an export sale of the
product the local channel sells too, apart from the sample so that its own figures stay as the plan has them."""

import copy

import frappe

from controlling.tests import demo, sales

JAN = {"from_date": "2027-01-01", "to_date": "2027-01-31"}
A, B, C = "Channel A", "Channel B", "Channel C"
NILE, SAFA, WAHA = "Channel Nile", "Channel Safa", "Channel Waha"
LOCAL, EXPORT, SHIPPING = "Local", "Export", "Shipping"
FREIGHT = "Freight and Forwarding Charges"
# a sale of 1,000 each on its own row and cost center
SALES = ((NILE, A, 225, LOCAL), (SAFA, A, 75, LOCAL), (NILE, B, 110, LOCAL), (WAHA, C, 240, EXPORT))
# what the goods sold cost, in whole prices: 180,000, 80,000 and 140,000
STOCK = ((A, 300, 600), (B, 80, 727), (B, 30, 728), (C, 160, 583), (C, 80, 584))


def create():
	for title, abbr, shared in (("Demo Channels", "DCHN", False), ("Demo Channels Shared", "DCHS", True)):
		if not frappe.db.exists("Company", title):
			build(title, abbr, shared)
			policy(title)
			if shared:  # the same shares, by the channel's own customers: preview both and compare
				policy(
					title,
					"Shipping to the customers of its channel",
					customer_allocation_scope="Source Cost Center Sales",
				)
	frappe.db.commit()  # run by hand from bench


def build(title, abbr, shared=False):
	activity = copy.deepcopy(demo.ACTIVITIES["service"])
	activity.update(company=title, abbr=abbr, entries=[], centers=[LOCAL, EXPORT, SHIPPING])
	company = demo.build(activity).name
	frappe.db.set_value("Company", company, "controlling_separate_approver", 0)
	sales.components(
		company, {"Sales": "Sales", "Cost of Goods Sold": "Cost of Goods Sold", FREIGHT: "Freight"}
	)
	# the ledger's own split, a standard document of ERPNext
	frappe.get_doc(
		doctype="Cost Center Allocation",
		company=company,
		main_cost_center=demo.full_name(company, "Cost Center", SHIPPING),
		valid_from=JAN["from_date"],
		allocation_percentages=[
			{"cost_center": demo.full_name(company, "Cost Center", center), "percentage": percent}
			for center, percent in ((LOCAL, 60), (EXPORT, 40))
		],
	).insert().submit()
	# all received before any sale: goods received later with an earlier date leave the sales already made without a
	# cost until ERPNext's Repost Item Valuation runs, and a test site may have no scheduler
	for code, quantity, rate in (*STOCK, *([(A, 100, 600)] if shared else [])):
		sales.receive(company, "2027-01-02", sales.item(code), quantity, rate)
	for buyer, code, quantity, center in (*SALES, *([(WAHA, A, 100, EXPORT)] if shared else [])):
		sell(company, buyer, code, quantity, center)
	sales.bill(company, "2027-01-28", "Channel Carrier", "Channel Transport", 100000, FREIGHT, SHIPPING)
	return company


def sell(company, buyer, code, quantity, center, date="2027-01-15", rate=1000):
	return sales.invoice(
		company,
		date,
		sales.customer(buyer),
		[(code, quantity, rate)],
		center,
		update_stock=1,
		set_warehouse=demo.full_name(company, "Account", "Stores"),
	)


def policy(company, title="Shipping to items and customers", first=10, second=20, targets=None, **fields):
	"""Local shipping 60 / 40 to A and B, export shipping to C, each by what the customers bought."""
	common = {
		"account": FREIGHT,
		"method": "Percentage",
		"target_type": "Item",
		"customer_basis": "Net Amount",
		"include_ledger_allocated": 1,
		**fields,
	}
	return demo.cycle(
		company,
		title,
		[
			{"sequence": first, "title": "Local shipping", "source": LOCAL, **common},
			{"sequence": second, "title": "Export shipping", "source": EXPORT, **common},
		],
		targets or [(first, A, {"value": 60}), (first, B, {"value": 40}), (second, C, {"value": 100})],
		valid_from=JAN["from_date"],
	)
