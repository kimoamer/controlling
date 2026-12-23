"""What leaves the site: the files of the Export button and of the lists, prepared reports, and what a user of one
customer finds in them. The requests are the browser's own; only the sign-in is left out. Rolled back at the end."""

import json
from unittest.mock import patch

import frappe
from frappe.core.doctype.prepared_report.prepared_report import generate_report, make_prepared_report
from frappe.desk.query_report import run as run_report
from frappe.utils import flt

from controlling.management_lines import LINE
from controlling.tests import demo, sales
from controlling.tests.channels import EXPORT, FREIGHT, LOCAL, NILE, SAFA, WAHA, A
from controlling.tests.test_epm_channels import OWN, Channels

PREPARED = "frappe.core.doctype.prepared_report.prepared_report"
BY_CUSTOMER = {"basis": "Posting Period", "group_by": "Customer"}
REPORTS = (
	("Sales Profitability", {**BY_CUSTOMER, "then_by": "Item"}),
	("Sales Profitability", {"basis": "Posting Period", "view": "Details"}),
	("Sales Profitability", {"basis": "Sales of the Period", "group_by": "Customer", "as_of": "2027-01-31"}),
	("Cost After Allocation", {"view": "Beneficiaries"}),
	("Cost After Allocation", {"view": "Cost Centers and Accounts"}),
	("Cost Center and Statement Coverage", {"view": "Lines"}),
	("Cost Center and Statement Coverage", {"view": "Accounts"}),
	("Cost Center and Statement Coverage", {"view": "Summary"}),
	("Allocation Runs Over Several Months", {}),
)


class TestExports(Channels):
	title, abbr, shared = "_Test Channels Exports", "TCHP", True

	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.set_user, "Administrator")
		self.run_ = self.preview(self.policy("exports", customer_allocation_scope=OWN)).submit()

	def user(self, *roles, **limits):
		"""A user of this test only: no password, no mail, and gone with the rollback."""
		email = f"{frappe.generate_hash(length=10)}@example.com"
		user = frappe.get_doc(doctype="User", email=email, first_name="Exports", send_welcome_email=0)
		for role in roles:
			user.append("roles", {"role": role})
		user.insert()
		for allow, value in limits.items():
			frappe.get_doc(
				doctype="User Permission",
				user=email,
				allow=allow.replace("_", " "),
				for_value=value,
			).insert()
		return email

	def listing(self, doctype, *fields, **filters):
		"""The file of a list's Export; a field of a table is written (table, field)."""
		names = [
			f"`tab{f[0]}`.`{f[1]}`" if isinstance(f, tuple) else f"`tab{doctype}`.`{f}`"
			for f in ("name", *fields)
		]
		response = self.call(
			"frappe.desk.reportview.export_query",
			doctype=doctype,
			title=doctype,
			view="Report",
			fields=json.dumps(names),
			filters=json.dumps([[doctype, field, "=", value] for field, value in filters.items()]),
			order_by=f"`tab{doctype}`.`name`",
			file_format_type="CSV",
			start=0,
			page_length=500,
		)
		return self.rows_of(response)

	def hidden(self):
		"""What must not reach a user of Waha: the other customers and their documents."""
		documents = frappe.get_all(
			"Sales Invoice", {"company": self.company, "customer": ("!=", WAHA)}, pluck="name"
		)
		self.assertEqual(len(documents), 3)
		return {NILE, SAFA, *documents}

	def assert_not_in(self, words, rows, where):
		text = json.dumps(rows, default=str)
		self.assertEqual({word for word in words if word in text}, set(), where)

	def test_files_of_a_user_of_the_whole_company(self):
		frappe.set_user(self.user("Accounts User"))
		for kind in ("CSV", "Excel"):
			rows = self.download("Sales Profitability", kind, **BY_CUSTOMER)
			self.assertEqual(
				{r.Customer: (flt(r["Net Sales"]), flt(r.Freight), flt(r["Operating Profit"])) for r in rows},
				{
					NILE: (335000, 51000, 69000),
					SAFA: (75000, 9000, 21000),
					WAHA: (340000, 40000, 100000),
					"Total": (750000, 100000, 190000),
				},
			)
		found = {
			(r["Cost Center"], r.Account): (flt(r.Ledger), flt(r["After Allocation"]))
			for r in self.download(
				"Cost After Allocation", view="Cost Centers and Accounts", statement="Profit and Loss"
			)
		}
		self.assertEqual(found.pop(("Total", "")), (-190000, -190000))
		self.assertEqual(found, {key: (cost, cost) for key, cost in self.of_ledger().items()})

	def test_files_of_a_user_of_one_customer(self):
		hidden = self.hidden()
		frappe.set_user(self.user("Accounts User", Customer=WAHA))
		for kind in ("CSV", "Excel"):
			for name, filters in REPORTS:
				self.assert_not_in(hidden, self.download(name, kind, **filters), (name, filters))
			rows = self.download("Sales Profitability", kind, **BY_CUSTOMER)
			# the total is of what is shown: nothing is left to subtract
			self.assertEqual(
				{r.Customer: (flt(r["Net Sales"]), flt(r.Freight), flt(r["Operating Profit"])) for r in rows},
				{WAHA: (340000, 40000, 100000), "Total": (340000, 40000, 100000)},
			)
		local = {
			r.Account
			for r in self.download("Cost After Allocation", view="Cost Centers and Accounts")
			if r["Cost Center"] == self.full(LOCAL)
		}
		self.assertNotIn(self.full("Sales"), local)  # all of it was sold to the others

	def test_lists_of_a_user_of_one_customer(self):
		"""A run is one document: whoever may not see all its customers does not see it, nor its rows."""
		hidden = self.hidden()
		direct = self.preview(self.direct_policy())  # 60,000 of local freight, straight to two customers
		step = {"source": EXPORT, "account": FREIGHT, "method": "Equal Parts", "target_type": "Item"}
		mine = self.preview(demo.cycle(self.company, "_Test Ch mine", [step], [(1, A, {})]))
		self.run_.reload().cancel()
		# all its customers are Waha, but its notes tell how much of the item the others bought
		noted = self.preview(self.export_policy())
		self.assertEqual({row.customer for row in noted.customer_shares}, {WAHA})
		self.assertIn("sold on other cost centers, and not counted", noted.review_notes)
		direct.reload().refresh_preview()
		direct.submit()
		everything = {self.run_.name, direct.name, mine.name, noted.name}
		fields = {
			"Allocation Run": [
				("Allocation Run Customer Share", "customer"),
				("Allocation Run Share", "target"),
			],
			"Allocation Cycle": [("Allocation Segment Target", "target")],
			"Key Figure Reading": [("Key Figure Reading Value", "target")],
			LINE: ["allocation_run", "holder", "customer", "amount"],
		}
		demo.key_figure("_Test Ch Visits", target_type="Customer")
		demo.reading(self.company, "_Test Ch Visits", {NILE: 5, WAHA: 1}, **self.month)
		whole, limited = self.user("Accounts User"), self.user("Accounts User", Customer=WAHA)
		for user in (whole, limited):
			frappe.set_user(user)
			for doctype, columns in fields.items():
				rows = self.listing(doctype, *columns, company=self.company)
				if user == whole:
					self.assertIn(NILE, json.dumps(rows), doctype)
				else:
					self.assert_not_in(hidden, rows, doctype)
			seen = {row.ID for row in self.listing("Allocation Run", company=self.company)}
			self.assertEqual(seen, everything if user == whole else {mine.name})
			self.assertEqual(frappe.has_permission("Allocation Run", doc=direct.name), user == whole)
			for table in ("Allocation Run Customer Share", "Allocation Run Share"):
				rows = frappe.get_list(table, parent_doctype="Allocation Run", fields=["*"], limit=0)
				if user == limited:
					self.assert_not_in(hidden, rows, table)
			rows, _note = self.report("Cost After Allocation", view="Beneficiaries")
			if user == limited:
				self.assert_not_in(hidden, rows, "Beneficiaries")
		# its own share of the direct policy is still there
		lines = frappe.get_list(
			LINE, {"allocation_run": direct.name, "amount": (">", 0)}, ["holder", "amount"]
		)
		self.assertEqual([(line.holder, line.amount) for line in lines], [(WAHA, 18000)])

	def test_a_preview_of_a_user_of_one_customer(self):
		"""Who prepares is shown the figures at once, before any list or form asks for the right to read them. By what
		customers bought it was refused already, for want of their invoices; cost given to them by name was not."""
		self.run_.reload().cancel()
		cycles = frappe.get_doc("Allocation Cycle", self.run_.cycle), self.direct_policy()
		whole, limited = self.user("Accounts User"), self.user("Accounts User", Customer=WAHA)
		for cycle in cycles:
			frappe.set_user(limited)
			self.assertRaises(frappe.PermissionError, self.preview, cycle)
			frappe.set_user(whole)
			self.assertEqual(self.preview(cycle).status, "Preview")

	def test_cost_links_of_a_user_of_one_customer(self):
		bill = frappe.db.get_value("Purchase Invoice", {"company": self.company, "docstatus": 1})
		sale = {
			buyer: frappe.db.get_value("Sales Invoice", {"company": self.company, "customer": buyer})
			for buyer in (NILE, WAHA)
		}
		links = {
			buyer: frappe.get_doc(
				doctype="Sales Cost Link",
				source_type="Purchase Invoice",
				source=bill,
				source_row=frappe.db.get_value("Purchase Invoice Item", {"parent": bill}),
				target_type="Sales Invoice",
				target=invoice,
				share=10,
			).insert()
			for buyer, invoice in sale.items()
		}
		frappe.set_user(self.user("Accounts User", Customer=WAHA))
		rows = self.listing("Sales Cost Link", "target", "amount", company=self.company)
		self.assertEqual([row.ID for row in rows], [links[WAHA].name])
		self.assertFalse(frappe.has_permission("Sales Cost Link", doc=links[NILE].name))

	def export_policy(self):
		step = {"source": EXPORT, "account": FREIGHT, "method": "Equal Parts", "target_type": "Item"}
		step.update(customer_basis="Net Amount", customer_allocation_scope=OWN, include_ledger_allocated=1)
		return demo.cycle(self.company, "_Test Ch export", [step], [(1, A, {})])

	def direct_policy(self):
		step = {"source": LOCAL, "account": FREIGHT, "method": "Percentage", "target_type": "Customer"}
		return demo.cycle(
			self.company,
			"_Test Ch direct",
			[{**step, "include_ledger_allocated": 1}],
			[(1, NILE, {"value": 70}), (1, WAHA, {"value": 30})],
			valid_from=self.month["from_date"],
		)

	def test_a_limit_by_group_or_territory(self):
		"""The same limit, given by the customer's group: the ledger and the runs know only the customer."""
		group = frappe.get_doc(
			doctype="Customer Group",
			customer_group_name="_Test Ch 5% Abroad",
			parent_customer_group="All Customer Groups",
		).insert()
		frappe.db.set_value("Customer", WAHA, "customer_group", group.name)
		frappe.db.set_value("Sales Invoice", {"customer": WAHA}, "customer_group", group.name)
		hidden = self.hidden()
		frappe.set_user(self.user("Accounts User", Customer_Group=group.name))
		for name, filters in REPORTS:
			self.assert_not_in(hidden, self.download(name, **filters), (name, filters))
		rows = self.listing(LINE, "holder", "customer", "amount", allocation_run=self.run_.name)
		self.assert_not_in(hidden, rows, LINE)
		self.assertIn(WAHA, json.dumps(rows))
		self.assertEqual(self.listing("Allocation Run", company=self.company), [])
		self.assertFalse(frappe.has_permission("Allocation Run", doc=self.run_.name))

	def test_a_limit_to_a_name_with_a_percent_sign(self):
		"""Frappe's own condition is used as it comes; the one of customers is in the case above."""
		center = self.center("Fair 5%").name
		self.spend("Fair 5%", 700)
		frappe.set_user(self.user("Accounts User", Cost_Center=center))
		rows = self.download("Cost Center and Statement Coverage", view="Lines", statement="Profit and Loss")
		self.assertEqual([(r["Cost Center"], flt(r.Debit)) for r in rows], [(center, 700)])

	def test_goods_delivered_and_not_invoiced(self):
		"""The note of Sales Profitability gives their cost: only of the user's own customers."""
		for buyer, quantity in ((NILE, 10), (WAHA, 5)):
			sales.receive(self.company, "2027-01-03", A, quantity, 600)
			note = sales.deliver(
				self.company, "2027-01-20", sales.customer(buyer), [(A, quantity, 1000)], LOCAL
			)
			sales.invoice(self.company, "2027-01-21", buyer, [(A, quantity - 1, 1000, note.items[0])], LOCAL)

		def note():
			return self.report("Sales Profitability", basis="Sales of the Period", as_of="2027-01-31")[1]

		self.assertIn("1,200", note())
		frappe.set_user(self.user("Accounts User", Customer=WAHA))
		self.assertIn("600", note())
		self.assertNotIn("1,200", note())

	def test_prepared_report(self):
		"""Off in the app, but Frappe turns it on by itself for a report that takes long. A user finds only what
		was prepared for that user, on the screen and in the file."""
		name, filters = "Sales Profitability", {"company": self.company, **self.month, **BY_CUSTOMER}
		self.assertFalse(frappe.db.get_value("Report", name, "prepared_report"))
		frappe.db.set_value("Report", name, "prepared_report", 1)
		frappe.clear_document_cache("Report", name)
		self.addCleanup(frappe.clear_document_cache, "Report", name)

		def prepare():
			# what the worker does, here and now: Frappe commits in it, and that would keep this test's documents
			with patch(f"{PREPARED}.enqueue"), patch.object(frappe.db, "commit"):
				prepared = make_prepared_report(name, filters)["name"]
				generate_report(prepared)
			return prepared

		def shown(**more):
			result = run_report(name, filters={**filters, **more})
			return {row["key_1"]: row["net"] for row in result.get("result") or []}

		whole, limited = self.user("Accounts User"), self.user("Accounts User", Customer=WAHA)
		frappe.set_user(whole)
		prepared = prepare()
		everyone = {NILE: 335000, SAFA: 75000, WAHA: 340000, "Total": 750000}
		self.assertEqual(shown(), everyone)
		self.assertEqual(
			{r.Customer: flt(r["Net Sales"]) for r in self.download(name, **BY_CUSTOMER)}, everyone
		)

		frappe.set_user(limited)
		self.assertEqual(shown(), {})  # not the one of the other user
		self.assertRaises(frappe.PermissionError, shown, prepared_report_name=prepared)
		self.assertRaises(
			frappe.PermissionError, self.download, name, prepared_report_name=prepared, **BY_CUSTOMER
		)
		prepare()
		own = {WAHA: 340000, "Total": 340000}
		self.assertEqual(shown(), own)
		self.assertEqual({r.Customer: flt(r["Net Sales"]) for r in self.download(name, **BY_CUSTOMER)}, own)

	def test_no_file_without_the_right(self):
		"""Reading is not exporting, and a user without the accounts has neither."""
		reader = self.user("Accounts User")
		for doctype in ("GL Entry", LINE):
			frappe.permissions.update_permission_property(doctype, "Accounts User", 0, "export", 0)
			self.addCleanup(frappe.clear_cache, doctype=doctype)
		frappe.set_user(reader)
		self.assertTrue(self.report("Sales Profitability", **BY_CUSTOMER)[0])
		self.assertRaises(frappe.PermissionError, self.download, "Sales Profitability", **BY_CUSTOMER)
		self.assertRaises(frappe.PermissionError, self.listing, LINE, "amount")
		frappe.set_user("Administrator")
		frappe.set_user(self.user("Sales User"))
		for name, filters in REPORTS:
			self.assertRaises(frappe.PermissionError, self.download, name, **filters)
