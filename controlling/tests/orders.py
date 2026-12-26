"""Production orders for the examples and the tests."""

import frappe
from frappe.utils import add_to_date, flt

from controlling import loading
from controlling.tests.demo import full_name, journal
from controlling.tests.sales import item, master, receive


def workstation(company, name, rate, center):
	master("Operation", name, __newname=name)
	master("Workstation", name, workstation_name=name, production_capacity=1, hour_rate_labour=rate)
	frappe.db.set_value(
		"Workstation", name, "controlling_cost_center", center and full_name(company, "Cost Center", center)
	)
	return name


def bom(company, product, materials, operations=(), quantity=100, loss=0, **fields):
	"""materials: [(item, quantity)]; operations: [(operation and workstation name, hours)], for `quantity`."""
	return (
		frappe.get_doc(
			{
				"doctype": "BOM",
				"item": product,
				"company": company,
				"quantity": quantity,
				"currency": "EGP",
				"conversion_rate": 1,
				"process_loss_percentage": loss,
				"with_operations": int(bool(operations)),
				"transfer_material_against": "Work Order",
				"items": [
					row if isinstance(row, dict) else {"item_code": row[0], "qty": row[1]}
					for row in materials
				],
				"operations": [
					{"operation": name, "workstation": name, "time_in_mins": hours * 60}
					for name, hours in operations
				],
				**fields,
			}
		)
		.insert()
		.submit()
	)


def order(company, recipe, qty, date="2026-04-01", transfer=False, **fields):
	def warehouse(title):
		return full_name(company, "Account", title)

	doc = frappe.get_doc(
		{
			"doctype": "Work Order",
			"production_item": recipe.item,
			"bom_no": recipe.name,
			"company": company,
			"qty": qty,
			"use_multi_level_bom": 0,
			"skip_transfer": int(not transfer),
			"source_warehouse": warehouse("Stores"),
			"wip_warehouse": warehouse("Work In Progress"),
			"fg_warehouse": warehouse("Finished Goods"),
			"scrap_warehouse": warehouse("Stores"),
			"planned_start_date": f"{date} 08:00:00",
			"transfer_material_against": "Work Order",
			**fields,
		}
	)
	doc.get_items_and_operations_from_bom()
	return doc.insert().submit()


def work(doc, name, hours, qty, start, **fields):
	"""Time and good quantity of one operation, on a job card of its own."""
	row = next(op for op in doc.operations if op.operation == name)
	waiting = frappe.get_all("Job Card", {"work_order": doc.name, "docstatus": 0}, pluck="name")
	for card in waiting:
		frappe.delete_doc("Job Card", card)
	return (
		frappe.get_doc(
			{
				"doctype": "Job Card",
				"work_order": doc.name,
				"company": doc.company,
				"bom_no": doc.bom_no,
				"production_item": doc.production_item,
				"operation": name,
				"operation_id": row.name,
				"workstation": name,
				"wip_warehouse": doc.wip_warehouse or doc.source_warehouse,
				"for_quantity": qty,
				"posting_date": start[:10],
				"hour_rate": row.hour_rate,
				"time_logs": [
					{
						"from_time": start,
						"to_time": add_to_date(start, seconds=round(hours * 3600), as_datetime=True),
						"completed_qty": qty,
					}
				],
				**fields,
			}
		)
		.insert()
		.submit()
	)


def produce(doc, qty, date, used=None, purpose="Manufacture", submit=True):
	"""used: {item: quantity} in place of what the bill of materials gives."""
	from erpnext.manufacturing.doctype.work_order.work_order import make_stock_entry

	entry = frappe.get_doc(make_stock_entry(doc.name, purpose, qty))
	entry.update({"posting_date": date, "posting_time": "18:00:00", "set_posting_time": 1})
	for row in entry.items:
		if row.item_code in (used or {}) and not row.is_finished_item:
			row.qty = used[row.item_code]
			row.transfer_qty = flt(row.qty) * flt(row.conversion_factor or 1)
	entry.insert()
	doc.reload()
	return entry.submit() if submit else entry


def marked():
	"""Whether this ERPNext marks the cost of an operation on the stock entry (v15.62.0 does not)."""
	return loading.has("has_operating_cost") and loading.has("operation_id")


def needs_marks(test, why):
	if not marked():
		test.skipTest(f"This ERPNext does not mark the cost of an operation on the stock entry: {why}")


def prove(entry):
	"""Where ERPNext marks no operation, a person says what the mark would: the entry's one operation, by the rates of its
	workstation, on the accounts that are declared to be loaded through them. Returns the evidence, if there is any."""
	(operation,) = frappe.get_doc("Work Order", entry.work_order).operations
	station = frappe.get_doc("Workstation", operation.workstation)
	rates = {
		"Labour": flt(station.hour_rate_labour),
		"Electricity": flt(station.hour_rate_electricity),
		"Consumable": flt(station.hour_rate_consumable),
		"Rent": flt(station.hour_rate_rent),
	}
	rows = []
	for cost in entry.additional_costs:
		for component, rate in rates.items():
			account = frappe.db.get_value(
				"Account", {"company": entry.company, "controlling_loading_component": component}
			)
			if rate and account:
				rows.append(
					{
						"stock_entry": entry.name,
						"cost_row": cost.name,
						"expense_account": account,
						"cost_center": station.controlling_cost_center,
						"amount": flt(cost.base_amount * rate / sum(rates.values()), 2),
					}
				)
	if marked() or not rows:
		return
	return (
		frappe.get_doc(
			doctype="Loading Evidence",
			company=entry.company,
			from_date=entry.posting_date,
			to_date=entry.posting_date,
			reference="Work order",
			rows=rows,
		)
		.insert()
		.submit()
	)


def price(company, center, hours, fixed=0, variable=0, start="2026-04-01", end="2026-04-30", submit=True):
	doc = frappe.get_doc(
		doctype="Activity Price",
		company=company,
		cost_center=full_name(company, "Cost Center", center),
		from_date=start,
		to_date=end,
		normal_hours=hours,
		fixed_cost=fixed,
		variable_cost=variable,
		reference="Example",
	).insert()
	return doc.submit() if submit else doc


def behavior(company, title, kind):
	frappe.db.set_value("Account", full_name(company, "Account", title), "controlling_cost_behavior", kind)


DEPARTMENTS = (
	("Preparation", 200, 150),
	("Processing", 300, 200),
	("Packing", 400, 180),
	("Wrapping", 100, 180),
)


def four_departments(company, prefix="Demo"):
	"""One order through four departments: 1,000 hours and 180,000 of operating cost, as in the plan."""
	raw, product = item(f"{prefix} Raw"), item(f"{prefix} Finished")
	receive(company, "2026-04-01", raw, 2000, 10)
	names = [workstation(company, f"{prefix} {name}", rate, name) for name, _hours, rate in DEPARTMENTS]
	hours = [hours for _name, hours, _rate in DEPARTMENTS]
	recipe = bom(company, product, [(raw, 1000)], list(zip(names, hours, strict=True)))
	doc = order(company, recipe, 100)
	for name, spent in zip(names, hours, strict=True):
		work(doc, name, spent, 100, "2026-04-02 08:00:00")
	produce(doc, 100, "2026-04-28")
	return doc


def example(company):
	"""For the demo: the four departments, a price for one of them, and an order left open."""
	setting = ("Manufacturing Settings", "disable_capacity_planning")
	before = frappe.db.get_single_value(*setting)
	frappe.db.set_single_value(*setting, 1)
	behavior(company, "Utility Expenses", "Variable")
	behavior(company, "Office Rent", "Fixed")
	price(company, "Preparation", 250, fixed=25000, variable=12500)
	journal(company, "2026-04-10", "Office Rent", {"Preparation": 27000})
	four_departments(company)
	recipe = bom(company, item("Demo Part"), [("Demo Raw", 100)], [("Demo Preparation", 10)])
	doc = order(company, recipe, 100, "2026-04-20", transfer=True)
	produce(doc, 100, "2026-04-20", purpose="Material Transfer for Manufacture")
	work(doc, "Demo Preparation", 6, 40, "2026-04-20 08:00:00")
	produce(doc, 40, "2026-04-21")
	work(doc, "Demo Preparation", 5, 30, "2026-04-22 08:00:00")
	frappe.db.set_single_value(*setting, before)
