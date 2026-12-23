"""The coverage report on a site. Everything is rolled back.

Hand figures, March 2026, Profit and Loss, absolute amounts:
service: 100,000 + 20,000 + 3,000 + 200,000 = 323,000, of which 3,000 on the default center
factory: 120,000 + 5,000 + 300,000 = 425,000, of which 5,000 on the default center
"""

import copy

import frappe
from frappe.desk.query_report import run
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import coverage as cov
from controlling.controlling.report.cost_center_and_statement_coverage.cost_center_and_statement_coverage import (
	execute,
)
from controlling.tests import demo

REPORT = "Cost Center and Statement Coverage"


class TestCoverage(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for kind, abbr in (("service", "TCSV"), ("factory", "TCFA")):
			activity = copy.deepcopy(demo.ACTIVITIES[kind])
			activity.update(company=f"_Test Coverage {kind}", abbr=abbr)
			setattr(cls, kind, demo.build(activity).name)

	def read(self, company, **filters):
		filters = {"from_date": "2026-03-01", "to_date": "2026-03-31", "statement": cov.PL, **filters}
		return cov.read({"company": company, **filters})

	def measure(self, data, code):
		return next(m for m in cov.measures(data) if m.code == code)

	def test_two_activities_with_the_same_code(self):
		for company, value, default in ((self.service, 323000, 3000), (self.factory, 425000, 5000)):
			data = self.read(company)
			present, responsible = self.measure(data, "cost_center"), self.measure(data, "responsible")
			self.assertEqual((present.value, present.value_percent), (value, 100))
			self.assertEqual(responsible.value - responsible.covered_value, default)
			self.assertEqual(self.measure(data, "rows").value_percent, 100)

	def test_settings_decide_not_the_code(self):
		main = frappe.get_cached_value("Company", self.factory, "cost_center")
		frappe.db.set_value("Cost Center", main, "controlling_coverage_treatment", "Responsible Center")
		self.assertEqual(self.measure(self.read(self.factory), "responsible").value_percent, 100)
		frappe.db.set_value("Cost Center", main, "controlling_coverage_treatment", None)

		# a policy on a group account reaches its children: Cash now needs a cost center
		frappe.db.set_value("Account", "Current Assets - TCFA", "controlling_cost_center_policy", "Required")
		data = self.read(self.factory, statement="Balance Sheet")
		frappe.db.set_value("Account", "Current Assets - TCFA", "controlling_cost_center_policy", None)
		cash = [line for line in data.lines if line.account == "Cash - TCFA"]
		self.assertTrue(cash and all(line.required for line in cash))
		for line in cash:
			self.assertEqual("CC_MISSING" in line.reasons, not line.cost_center)

	def test_standard_allocation_is_recognised(self):
		frappe.get_doc(
			doctype="Cost Center Allocation",
			company=self.factory,
			main_cost_center="Utilities - TCFA",
			valid_from="2026-04-01",
			allocation_percentages=[
				{"cost_center": "Preparation - TCFA", "percentage": 60},
				{"cost_center": "Packing - TCFA", "percentage": 40},
			],
		).insert().submit()
		demo.journal(self.factory, "2026-04-02", "Utility Expenses", {"Utilities": 1000})
		data = self.read(self.factory, from_date="2026-04-01", to_date="2026-04-30")
		self.assertEqual(
			{line.cost_center: (line.amount, line.proof, line.allocated_from) for line in data.lines},
			{
				"Preparation - TCFA": (600, cov.SPLIT, "Utilities - TCFA"),
				"Packing - TCFA": (400, cov.SPLIT, "Utilities - TCFA"),
			},
		)
		# stock rows hold no amount: the shares prove each other, also when the filter asks for one of them
		frappe.get_doc(
			doctype="Item",
			item_code="_Test Coverage Stock",
			item_group="All Item Groups",
			stock_uom="Nos",
			is_stock_item=1,
		).insert()
		frappe.get_doc(
			doctype="Stock Entry",
			company=self.factory,
			stock_entry_type="Material Receipt",
			set_posting_time=1,
			posting_date="2026-04-03",
			items=[
				{
					"item_code": "_Test Coverage Stock",
					"qty": 10,
					"basic_rate": 100,
					"t_warehouse": "Stores - TCFA",
					"cost_center": "Utilities - TCFA",
					"expense_account": "Stock Adjustment - TCFA",
				}
			],
		).insert().submit()
		data = self.read(
			self.factory, from_date="2026-04-03", to_date="2026-04-30", cost_center=["Preparation - TCFA"]
		)
		self.assertEqual([(line.amount, line.proof) for line in data.lines], [(-600, cov.SPLIT)])
		# before the rule starts the amount is still on its source
		march = self.read(self.factory, account="Utility Expenses - TCFA")
		self.assertEqual({line.proof for line in march.lines}, {cov.ROW})

	def test_views_add_up_to_the_ledger_and_write_nothing(self):
		before = frappe.db.count("GL Entry"), frappe.db.count("Journal Entry")
		filters = {"company": self.service, "from_date": "2026-03-01", "to_date": "2026-03-31"}
		filters.update(statement=cov.PL, only_exceptions=0)
		for view in ("Accounts", "Lines"):
			rows = execute({**filters, "view": view})[1]
			self.assertEqual(sum(flt(r["debit"]) for r in rows), 123000)
			self.assertEqual(sum(flt(r["credit"]) for r in rows), 200000)
		rows = execute({**filters, "view": "Summary"})[1]
		default = next(r for r in rows if r["code"] == "CC_DEFAULT")
		self.assertEqual((default["value"], default["lines"]), (3000, 1))
		self.assertEqual(before, (frappe.db.count("GL Entry"), frappe.db.count("Journal Entry")))

	def test_statement_lines_come_from_financial_budget(self):
		if "financial_budget" not in frappe.get_installed_apps():
			self.skipTest("Financial Budget is not installed")
		self.assertIsNone(self.measure(self.read(self.service), "statement").value_percent)  # no mapping yet
		frappe.get_doc(
			doctype="Financial Statement Mapping",
			company=self.service,
			template="Manufacturing v1",
			rules=[
				{"account": "Salary - TCSV", "report_line": "OPEX_ADMIN"},
				{"account": "Service - TCSV", "report_line": "REV_LOCAL"},
				# the rent is on Program One, so this rule must not cover it
				{
					"account": "Office Rent - TCSV",
					"cost_center": "Program Two - TCSV",
					"report_line": "OPEX_SELL",
				},
			],
		).insert()
		data = self.read(self.service)
		statement = self.measure(data, "statement")
		self.assertEqual((statement.value, statement.covered_value), (323000, 300000))
		self.assertEqual(
			{line.account for line in data.lines if "MAP_MISSING" in line.reasons},
			{"Office Rent - TCSV", "Telephone Expenses - TCSV"},
		)

	def reader(self, role):
		"""Become a new user with this role only."""
		email = f"{frappe.generate_hash(length=10)}@example.com"
		user = frappe.get_doc(doctype="User", email=email, first_name=role, send_welcome_email=0)
		user.append("roles", {"role": role})
		user.insert()
		self.addCleanup(frappe.set_user, "Administrator")
		return email

	def test_every_role_opens_every_view(self):
		project = frappe.get_doc(
			doctype="Project", project_name="_Test Coverage", company=self.service
		).insert()
		entry = frappe.get_all("GL Entry", {"account": "Salary - TCSV"}, pluck="name", limit=1)[0]
		frappe.db.set_value("GL Entry", entry, "project", project.name)
		filters = {"company": self.service, "from_date": "2026-03-01", "to_date": "2026-03-31"}
		for role in ("Accounts User", "Accounts Manager", "Auditor"):
			email = self.reader(role)
			# since 0.9.0 the summary also has the three measures of beneficiaries
			for view, rows in (("Summary", 8), ("Accounts", 6), ("Lines", 9)):
				frappe.set_user(email)
				result = run(REPORT, filters={**filters, "view": view}, ignore_prepared_report=True)
				self.assertEqual(len(result["result"]), rows, (role, view))
			frappe.set_user("Administrator")

	def test_user_permissions_limit_the_result(self):
		email = self.reader("Accounts User")
		for allow, value in (("Company", self.service), ("Cost Center", "Program One - TCSV")):
			frappe.get_doc(doctype="User Permission", user=email, allow=allow, for_value=value).insert()
		frappe.set_user(email)
		data = self.read(self.service)
		self.assertTrue(data.restricted)
		self.assertEqual({line.cost_center for line in data.lines}, {"Program One - TCSV"})
		self.assertRaises(frappe.PermissionError, self.read, self.factory)
