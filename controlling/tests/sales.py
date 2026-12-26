"""Sales documents for the examples and the tests: goods that are shipped, and services that are not."""

import frappe

from controlling.tests.demo import full_name


def master(doctype, name, **fields):
	if not frappe.db.exists(doctype, name):
		frappe.get_doc({"doctype": doctype, **fields}).insert()
	return name


def customer(name):
	group = frappe.db.get_value("Customer Group", {"is_group": 0})
	territory = frappe.db.get_value("Territory", {"is_group": 0}) or "All Territories"
	return master("Customer", name, customer_name=name, customer_group=group, territory=territory)


def supplier(name):
	return master(
		"Supplier",
		name,
		supplier_name=name,
		supplier_group=frappe.db.get_value("Supplier Group", {"is_group": 0}),
	)


def item(code, weight=0, stock=1):
	return master(
		"Item",
		code,
		item_code=code,
		item_group="All Item Groups",
		stock_uom="Nos",
		is_stock_item=stock,
		weight_per_unit=weight,
		weight_uom="Kg" if weight else None,
	)


def document(doctype, company, date, submit=True, **fields):
	if doctype in ("Sales Invoice", "Purchase Invoice"):
		fields.setdefault("due_date", date)
	doc = frappe.get_doc(
		{"doctype": doctype, "company": company, "posting_date": date, "set_posting_time": 1, **fields}
	).insert()
	return doc.submit() if submit else doc


def receive(company, date, code, qty, rate):
	return document(
		"Stock Entry",
		company,
		date,
		stock_entry_type="Material Receipt",
		items=[
			{
				"item_code": code,
				"qty": qty,
				"basic_rate": rate,
				"t_warehouse": full_name(company, "Account", "Stores"),
				"expense_account": full_name(company, "Account", "Temporary Opening"),
			}
		],
	)


def deliver(company, date, buyer, rows, center):
	"""rows: [(item, quantity, rate)]"""
	return document(
		"Delivery Note",
		company,
		date,
		customer=buyer,
		items=[
			{
				"item_code": code,
				"qty": qty,
				"rate": rate,
				"warehouse": full_name(company, "Account", "Stores"),
				"cost_center": full_name(company, "Cost Center", center),
			}
			for code, qty, rate in rows
		],
	)


def invoice(company, date, buyer, rows, center, **fields):
	"""rows: [(item, quantity, rate, delivery row or None)]"""
	delivered = {row[3].name: row[3].parent for row in rows if len(row) > 3 and row[3]}
	return document(
		"Sales Invoice",
		company,
		date,
		customer=buyer,
		items=[
			{
				"item_code": row[0],
				"qty": row[1],
				"rate": row[2],
				"cost_center": full_name(company, "Cost Center", center),
				"dn_detail": row[3].name if len(row) > 3 and row[3] else None,
				"delivery_note": delivered.get(row[3].name) if len(row) > 3 and row[3] else None,
			}
			for row in rows
		],
		**fields,
	)


def give_back(doc, date, quantities, **fields):
	"""Return against an invoice or a delivery: {row number: quantity}."""
	from erpnext.controllers.sales_and_purchase_return import make_return_doc

	back = make_return_doc(doc.doctype, doc.name)
	back.update({"posting_date": date, "set_posting_time": 1, **fields})
	back.items = [row for row in back.items if row.idx in quantities]
	for row in back.items:
		row.qty = -quantities[row.idx]
	return back.insert().submit()


def address(title, doctype, name):
	found = frappe.db.get_value("Address", {"address_title": title})
	return found or (
		frappe.get_doc(
			doctype="Address",
			address_title=title,
			address_type="Shipping",
			address_line1="1 Example Street",
			city="Cairo",
			country="Egypt",
			links=[{"link_doctype": doctype, "link_name": name}],
		)
		.insert()
		.name
	)


def ship(company, date, buyer, deliveries, amount):
	"""One shipment of the deliveries, at the freight agreed with the carrier."""
	return (
		frappe.get_doc(
			doctype="Shipment",
			pickup_from_type="Company",
			pickup_company=company,
			pickup_address_name=address(company, "Company", company),
			delivery_to_type="Customer",
			delivery_customer=buyer,
			delivery_address_name=address(buyer, "Customer", buyer),
			pickup_date=max(
				date, frappe.utils.today()
			),  # ERPNext takes no day before today; nothing here reads it
			pickup_from="09:00",
			pickup_to="17:00",
			description_of_content="Goods",
			shipment_amount=amount,
			value_of_goods=1,
			shipment_parcel=[{"length": 1, "width": 1, "height": 1, "weight": 1, "count": 1}],
			shipment_delivery_note=[
				{"delivery_note": d.name, "grand_total": d.base_grand_total} for d in deliveries
			],
		)
		.insert()
		.submit()
	)


def bill(company, date, seller, code, amount, account, center):
	"""What a carrier or a partner charges."""
	return document(
		"Purchase Invoice",
		company,
		date,
		supplier=supplier(seller),
		bill_no=frappe.generate_hash(length=8),
		items=[
			{
				"item_code": item(code, stock=0),
				"qty": -1 if amount < 0 else 1,
				"rate": abs(amount),
				"expense_account": full_name(company, "Account", account),
				"cost_center": full_name(company, "Cost Center", center),
			}
		],
		is_return=int(amount < 0),
	)


def link(source, target, **fields):
	return frappe.get_doc(
		doctype="Sales Cost Link",
		source_type=source.doctype,
		source=source.name,
		target_type=target.doctype,
		target=target.name,
		**fields,
	).insert()


def components(company, accounts):
	"""{account title: profitability component}, the company's own setting."""
	for title, component in accounts.items():
		frappe.db.set_value(
			"Account", full_name(company, "Account", title), "controlling_margin_component", component
		)


def goods(company, buyer="Demo Trading Co", prefix="Demo", date="2026-04-10", later="2026-05-05"):
	"""600 kg and 400 kg in one shipment agreed at 8,000; the carrier billed 9,000 a month later.
	Three quarters of the first row are invoiced now, the rest later."""
	components(company, {"Freight and Forwarding Charges": "Freight"})
	first, second = item(f"{prefix} Heavy", 6), item(f"{prefix} Light", 4)
	receive(company, "2026-04-01", first, 500, 100)
	receive(company, "2026-04-01", second, 500, 50)
	out = frappe._dict(buyer=customer(buyer), first=first, second=second)
	out.delivery = deliver(company, date, buyer, [(first, 100, 300), (second, 100, 200)], "Selling")
	out.shipment = ship(company, date, buyer, [out.delivery], 8000)
	heavy, light = out.delivery.items
	out.invoice = invoice(
		company, date, buyer, [(first, 75, 300, heavy), (second, 100, 200, light)], "Selling"
	)
	out.later = invoice(company, later, buyer, [(first, 25, 300, heavy)], "Selling")
	out.freight = bill(
		company,
		later,
		f"{prefix} Carrier",
		f"{prefix} Transport",
		9000,
		"Freight and Forwarding Charges",
		"Selling",
	)
	out.link = link(out.freight, out.shipment)
	return out


def services(company, buyer="Demo Sponsor", prefix="Demo", date="2026-04-10", center="Program One"):
	"""100,000 of services through a partner at 5%, a fifth of them credited later. No delivery, no stock."""
	components(company, {"Commission on Sales": "Commission"})
	partner = f"{prefix} Partner"
	territory = frappe.db.get_value("Territory", {"is_group": 0}) or "All Territories"
	master("Sales Partner", partner, partner_name=partner, commission_rate=5, territory=territory)
	out = frappe._dict(buyer=customer(buyer), item=item(f"{prefix} Course", stock=0))
	frappe.db.set_value("Item", out.item, "grant_commission", 1)
	out.invoice = invoice(
		company,
		date,
		buyer,
		[(out.item, 100, 1000)],
		center,
		sales_partner=partner,
		commission_rate=5,
	)
	return out
