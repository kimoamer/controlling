"""Two different activities built from settings only: the same code must serve both.

bench --site <test site> execute controlling.tests.demo.create
"""

import frappe

ACTIVITIES = {
	"service": {
		"company": "Demo University",
		"abbr": "DUNI",
		"sales": "services",
		"centers": ["Shared Services", "Program One", "Program Two", "Program Three"],
		# date, expense or income account, {cost center: debit minus credit}; the rest goes to Cash
		"entries": [
			("2026-03-05", "Salary", {"Shared Services": 100000}),
			("2026-03-06", "Office Rent", {"Program One": 20000}),
			("2026-03-07", "Telephone Expenses", {"Main": 3000}),
			("2026-03-08", "Service", {"Program One": -150000, "Program Two": -50000}),
		],
		# shared services to the programs by approved teaching hours: 60,000 / 30,000 / 10,000
		"figures": {"Demo Teaching Hours": {"Program One": 600, "Program Two": 300, "Program Three": 100}},
		"cycle": {
			"title": "Shared services to programs",
			"segments": [
				{"source": "Shared Services", "method": "Key Figure", "key_figure": "Demo Teaching Hours"}
			],
			"targets": [(1, "Program One", {}), (1, "Program Two", {}), (1, "Program Three", {})],
		},
	},
	"factory": {
		"company": "Demo Factory",
		"abbr": "DFAC",
		"sales": "goods",
		"production": "example",
		"centers": ["Utilities", "Preparation", "Processing", "Packing", "Wrapping", "Selling"],
		"entries": [
			("2026-03-05", "Utility Expenses", {"Utilities": 100000, "Preparation": 20000}),
			("2026-03-07", "Telephone Expenses", {"Main": 5000}),
			("2026-03-08", "Sales", {"Selling": -300000}),
		],
		"items": ["Demo Product S", "Demo Product P"],
		# utilities to departments 4:3:2:1, then what Preparation received to its products 2:3
		"cycle": {
			"title": "Utilities to departments and products",
			"segments": [
				{"source": "Utilities", "account": "Utility Expenses", "method": "Fixed Weight"},
				{
					"source": "Preparation",
					"take_from": "Earlier Segments",
					"method": "Fixed Weight",
					"target_type": "Item",
				},
			],
			"targets": [
				(1, "Preparation", {"value": 400}),
				(1, "Processing", {"value": 300}),
				(1, "Packing", {"value": 200}),
				(1, "Wrapping", {"value": 100}),
				(2, "Demo Product S", {"value": 2}),
				(2, "Demo Product P", {"value": 3}),
			],
		},
	},
}


def create():
	from controlling.tests import orders, sales

	for activity in ACTIVITIES.values():
		if not frappe.db.exists("Company", activity["company"]):
			build(activity)
		add_centers(activity)
		if not frappe.db.exists("Allocation Cycle", {"company": activity["company"]}):
			configure(activity)
		if not frappe.db.exists("Sales Invoice", {"company": activity["company"]}):
			getattr(sales, activity["sales"])(activity["company"])
		if activity.get("production") and not frappe.db.exists(
			"Work Order", {"company": activity["company"]}
		):
			getattr(orders, activity["production"])(activity["company"])
	frappe.db.commit()  # run by hand from bench


def books(company=None):
	"""Every row of both ledgers with all its columns. Totals alone would hide a row that was replaced by another."""
	where = "where company = %(company)s" if company else ""
	return {
		ledger: frappe.db.sql(f"select * from `tab{ledger}` {where} order by name", {"company": company})
		for ledger in ("GL Entry", "Stock Ledger Entry")
	}


def build(activity):
	company = frappe.get_doc(
		doctype="Company",
		company_name=activity["company"],
		abbr=activity["abbr"],
		default_currency="EGP",
		country="Egypt",
		chart_of_accounts="Standard",
	).insert()
	for year in (2026, 2027):
		open_year(company.name, year)
	add_centers(activity)
	for date, account, amounts in activity["entries"]:
		journal(company.name, date, account, amounts)
	return company


def open_year(company, year):
	"""The calendar year, open to the company also where a site keeps its fiscal years for some companies only."""
	dates = {"year_start_date": f"{year}-01-01", "year_end_date": f"{year}-12-31"}
	name = frappe.db.get_value("Fiscal Year", dates)
	if not name:
		frappe.get_doc(doctype="Fiscal Year", year=f"{year}", **dates).insert()
	elif companies := frappe.get_all("Fiscal Year Company", {"parent": name}, pluck="company"):
		if company not in companies:
			doc = frappe.get_doc("Fiscal Year", name)
			doc.append("companies", {"company": company})
			doc.save()


def permit(user, allow, value):
	"""Limit a user to a record. A limit to a cost center closes the whole company in ERPNext v15.62.0, unless the user
	may also see the cost centers that Company names for rounding and depreciation; a later version overlooks them.
	Returns the records the user may see."""
	values = {value}
	if allow == "Cost Center":
		company = frappe.get_cached_doc("Company", frappe.db.get_value(allow, value, "company"))
		for field in company.meta.get("fields", {"options": allow}):
			if not field.ignore_user_permissions and company.get(field.fieldname):
				values.add(company.get(field.fieldname))
	for name in sorted(values):
		frappe.get_doc(doctype="User Permission", user=user, allow=allow, for_value=name).insert()
	return values


def add_centers(activity):
	for center in activity["centers"]:
		if not frappe.db.exists("Cost Center", f"{center} - {activity['abbr']}"):
			frappe.get_doc(
				doctype="Cost Center",
				cost_center_name=center,
				company=activity["company"],
				parent_cost_center=f"{activity['company']} - {activity['abbr']}",
			).insert()


def configure(activity, **period):
	"""The activity's allocation policy, approved. One person runs the example, so it approves its own."""
	company = activity["company"]
	period = {"from_date": "2026-03-01", "to_date": "2026-03-31", **period}
	frappe.db.set_value("Company", company, "controlling_separate_approver", 0)
	for item in activity.get("items", []):
		if not frappe.db.exists("Item", item):
			frappe.get_doc(
				doctype="Item", item_code=item, item_group="All Item Groups", stock_uom="Nos", is_stock_item=0
			).insert()
	for figure, quantities in activity.get("figures", {}).items():
		key_figure(figure)
		reading(company, figure, quantities, **period)
	return cycle(company, **activity["cycle"])


def key_figure(name, unit="Hour", **fields):
	if not frappe.db.exists("Statistical Key Figure", name):
		frappe.get_doc(
			{
				"doctype": "Statistical Key Figure",
				"figure_name": name,
				"unit": unit,
				"target_type": "Cost Center",
				**fields,
			}
		).insert()
	return name


def full_name(company, kind, title):
	"""Cost centers and accounts carry the company's abbreviation; other beneficiaries do not."""
	if kind not in ("Cost Center", "Account"):
		return title
	return f"{title} - {frappe.get_cached_value('Company', company, 'abbr')}"


def reading(company, figure, quantities, from_date, to_date, reference="Demo register"):
	kind = frappe.db.get_value("Statistical Key Figure", figure, "target_type")
	return (
		frappe.get_doc(
			doctype="Key Figure Reading",
			company=company,
			key_figure=figure,
			from_date=from_date,
			to_date=to_date,
			reference=reference,
			readings=[
				{"target_type": kind, "target": full_name(company, kind, target), "quantity": quantity}
				for target, quantity in quantities.items()
			],
		)
		.insert()
		.submit()
	)


def cycle(company, title, segments, targets, submit=True, **fields):
	kinds = {s.get("sequence", i): s.get("target_type", "Cost Center") for i, s in enumerate(segments, 1)}
	rows = []
	for i, segment in enumerate(segments, 1):
		i = segment.get("sequence", i)
		row = {"sequence": i, "title": f"Segment {i}", "source_type": "Cost Center", "target_type": kinds[i]}
		row.update(segment)
		row["source"] = full_name(company, row["source_type"], segment["source"])
		if segment.get("account"):
			row["account"] = full_name(company, "Account", segment["account"])
		rows.append(row)
	doc = frappe.get_doc(
		{
			"doctype": "Allocation Cycle",
			"title": title,
			"company": company,
			"valid_from": "2026-01-01",
			"segments": rows,
			"targets": [
				{
					"sequence": i,
					"target_type": kinds.get(i, "Cost Center"),
					"target": full_name(company, kinds.get(i, "Cost Center"), target),
					**values,
				}
				for i, target, values in targets
			],
			**fields,
		}
	).insert()
	return doc.submit() if submit else doc


def journal(company, date, account, amounts, **fields):
	"""Submit a Journal Entry of `account` by cost center against Cash."""
	abbr = frappe.get_cached_value("Company", company, "abbr")

	def name(title):
		return f"{title} - {abbr}"

	rows = [
		{
			"account": name(account),
			"cost_center": name(center),
			"debit_in_account_currency": max(amount, 0),
			"credit_in_account_currency": max(-amount, 0),
			**fields,
		}
		for center, amount in amounts.items()
	]
	total = sum(amounts.values())
	rows.append(
		{
			"account": name("Cash"),
			"debit_in_account_currency": max(-total, 0),
			"credit_in_account_currency": max(total, 0),
		}
	)
	doc = frappe.get_doc(doctype="Journal Entry", company=company, posting_date=date, accounts=rows)
	return doc.insert().submit()
