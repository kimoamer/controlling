"""Two different activities built from settings only: the same code must serve both.

bench --site <test site> execute controlling.tests.demo.create
"""

import frappe

ACTIVITIES = {
	"service": {
		"company": "Demo University",
		"abbr": "DUNI",
		"centers": ["Shared Services", "Program One", "Program Two"],
		# date, expense or income account, {cost center: debit minus credit}; the rest goes to Cash
		"entries": [
			("2026-03-05", "Salary", {"Shared Services": 100000}),
			("2026-03-06", "Office Rent", {"Program One": 20000}),
			("2026-03-07", "Telephone Expenses", {"Main": 3000}),
			("2026-03-08", "Service", {"Program One": -150000, "Program Two": -50000}),
		],
	},
	"factory": {
		"company": "Demo Factory",
		"abbr": "DFAC",
		"centers": ["Utilities", "Preparation", "Packing", "Selling"],
		"entries": [
			("2026-03-05", "Utility Expenses", {"Utilities": 100000, "Preparation": 20000}),
			("2026-03-07", "Telephone Expenses", {"Main": 5000}),
			("2026-03-08", "Sales", {"Selling": -300000}),
		],
	},
}


def create():
	for activity in ACTIVITIES.values():
		if not frappe.db.exists("Company", activity["company"]):
			build(activity)
	frappe.db.commit()  # run by hand from bench


def build(activity):
	company = frappe.get_doc(
		doctype="Company",
		company_name=activity["company"],
		abbr=activity["abbr"],
		default_currency="EGP",
		country="Egypt",
		chart_of_accounts="Standard",
	).insert()
	for center in activity["centers"]:
		frappe.get_doc(
			doctype="Cost Center",
			cost_center_name=center,
			company=company.name,
			parent_cost_center=f"{company.name} - {company.abbr}",
		).insert()
	for date, account, amounts in activity["entries"]:
		journal(company.name, date, account, amounts)
	return company


def journal(company, date, account, amounts):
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
