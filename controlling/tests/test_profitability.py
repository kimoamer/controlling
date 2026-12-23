"""Profitability on a site, with the plan's own numbers. Everything is rolled back."""

import copy
from unittest.mock import patch

import frappe
from frappe.desk.form.linked_with import get_submitted_linked_docs
from frappe.desk.query_report import run as run_report
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import profitability as pa
from controlling.tests import demo, sales

APRIL = {"from_date": "2026-04-01", "to_date": "2026-04-30"}
MAY = {"from_date": "2026-05-01", "to_date": "2026-05-31"}
SALE = {"basis": pa.SALE}


class TestProfitability(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for kind, abbr in (("service", "TPSV"), ("factory", "TPFA")):
			activity = copy.deepcopy(demo.ACTIVITIES[kind])
			activity.update(company=f"_Test Profit {kind}", abbr=abbr)
			setattr(cls, kind, demo.build(activity).name)

	def setUp(self):
		frappe.db.savepoint("profitability_test")
		self.addCleanup(frappe.db.rollback, save_point="profitability_test")

	def report(self, company, **filters):
		result = run_report(
			"Sales Profitability",
			filters={"company": company, "basis": pa.POSTING, "group_by": "Item", **filters},
			ignore_prepared_report=True,
		)
		rows = [row for row in result["result"] if isinstance(row, dict)]
		return frappe._dict({row["key_1"]: frappe._dict(row) for row in rows}, message=result["message"])

	def figures(self, row, *fields):
		return tuple(flt(row[field], 2) for field in fields)

	def assertLedger(self, company):
		"""By posting period the profit is the ledger's, in every month and by every choice of rows."""
		for month in ({"from_date": "2026-03-01", "to_date": "2026-03-31"}, APRIL, MAY):
			ledger = frappe.db.sql(
				"""select sum(g.credit - g.debit) from `tabGL Entry` g join `tabAccount` a on a.name = g.account
				where g.company = %s and g.is_cancelled = 0 and a.report_type = 'Profit and Loss'
				and g.posting_date between %s and %s""",
				(company, month["from_date"], month["to_date"]),
			)[0][0]
			for group in ("Item", "Customer", "Cost Center", "Sales Document"):
				self.assertEqual(
					self.figures(self.report(company, group_by=group, **month).Total, "profit"),
					(flt(ledger, 2),),
				)

	def test_late_freight_by_both_periods(self):
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		rows = self.report(self.factory, **APRIL)
		# the ledger of April has the cost of all that left, and no freight yet
		self.assertEqual(self.figures(rows[g.first], "qty", "net", "cogs", "freight"), (75, 22500, 10000, 0))
		self.assertEqual(self.figures(rows[g.second], "net", "cogs"), (20000, 5000))
		rows = self.report(self.factory, **MAY)
		self.assertEqual(self.figures(rows[g.first], "net", "cogs", "freight"), (7500, 0, 5400))
		self.assertEqual(self.figures(rows[g.second], "net", "freight"), (0, 3600))
		self.assertLedger(self.factory)

		# the sales of April: the estimate first, then the carrier's invoice in its place, never both
		rows = self.report(self.factory, **APRIL, **SALE, as_of="2026-04-30")
		self.assertEqual(
			self.figures(rows[g.first], "net", "cogs", "freight", "estimate"), (22500, 7500, 0, 3600)
		)
		self.assertEqual(self.figures(rows[g.second], "cogs", "freight", "estimate"), (5000, 0, 3200))
		rows = self.report(self.factory, **APRIL, **SALE, as_of="2026-05-31")
		self.assertEqual(
			self.figures(rows[g.first], "cogs", "freight", "estimate", "after_service"),
			(7500, 4050, 0, 10950),
		)
		self.assertEqual(self.figures(rows[g.second], "freight", "estimate"), (3600, 0))
		rows = self.report(self.factory, **MAY, **SALE, as_of="2026-05-31")
		self.assertEqual(self.figures(rows.Total, "net", "cogs", "freight"), (7500, 2500, 1350))

	def test_partial_carrier_invoice_and_its_cancellation(self):
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		g.link.delete()
		half = sales.bill(
			self.factory,
			"2026-05-06",
			"_Test Pa Carrier",
			"_Test Pa Transport",
			4500,
			"Freight and Forwarding Charges",
			"Selling",
		)
		sales.link(half, g.shipment, covers=50)
		period = {"from_date": APRIL["from_date"], "to_date": MAY["to_date"], **SALE, "as_of": "2026-05-31"}
		# 4,500 billed and half of the 8,000 still expected
		self.assertEqual(
			self.figures(self.report(self.factory, **period).Total, "freight", "estimate"), (4500, 4000)
		)
		half.cancel()
		self.assertEqual(
			self.figures(self.report(self.factory, **period).Total, "freight", "estimate"), (0, 8000)
		)
		self.assertLedger(self.factory)

	def test_two_carrier_invoices_and_one_cancelled(self):
		"""Kit S05: two bills of 4,500, each covering half of the shipment, replace the whole 8,000 estimate
		with 9,000; cancelling one releases only its half."""
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		g.link.delete()
		g.freight.cancel()  # the helper's single carrier invoice is not part of this case
		bills = [
			sales.bill(
				self.factory,
				day,
				"_Test Pa Carrier",
				"_Test Pa Transport",
				4500,
				"Freight and Forwarding Charges",
				"Selling",
			)
			for day in ("2026-05-06", "2026-05-07")
		]
		for bill in bills:
			sales.link(bill, g.shipment, covers=50)
		period = {"from_date": APRIL["from_date"], "to_date": MAY["to_date"], **SALE, "as_of": "2026-05-31"}
		total = self.report(self.factory, **period).Total
		self.assertEqual(self.figures(total, "freight", "estimate"), (9000, 0))
		# by posting period the same bills are May's cost, and no estimate is ever added
		self.assertEqual(
			self.figures(self.report(self.factory, **MAY).Total, "freight", "estimate"), (9000, 0)
		)
		bills[1].cancel()
		total = self.report(self.factory, **period).Total
		self.assertEqual(self.figures(total, "freight", "estimate"), (4500, 4000))
		self.assertLedger(self.factory)

	def test_freight_linked_whole_to_one_item(self):
		"""Kit site case: 9,000 linked in full to an invoice of one item stays on that item; none on the other."""
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		g.link.delete()
		sales.link(g.freight, g.later)
		rows = self.report(self.factory, **MAY)
		self.assertEqual(rows[g.first].freight, 9000)
		# the other item has no sale in May, so no row; nothing is left unattributed either
		self.assertEqual(sum(flt(rows[k].freight) for k in rows if k not in (g.first, "Total", "message")), 0)
		self.assertLedger(self.factory)

	def test_service_with_commission_and_partial_credit(self):
		s = sales.services(self.service, "_Test Sponsor", "_Test Pa")
		row = self.report(self.service, **APRIL, **SALE)[s.item]
		self.assertEqual(
			self.figures(row, "net", "cogs", "estimate", "after_service"), (100000, 0, 5000, 95000)
		)
		posted = sales.bill(
			self.service,
			"2026-05-02",
			"_Test Pa Agent",
			"_Test Pa Fee",
			5000,
			"Commission on Sales",
			"Program One",
		)
		sales.link(posted, s.invoice)
		sales.give_back(s.invoice, "2026-05-10", {1: 20})
		row = self.report(self.service, **APRIL, **SALE, as_of="2026-05-31")[s.item]
		# the credit belongs to the April sale; the commission paid stays until the partner gives it back
		self.assertEqual(
			self.figures(row, "qty", "gross", "returns", "net", "commission", "estimate"),
			(80, 100000, 20000, 80000, 5000, 0),
		)
		self.assertEqual(self.figures(row, "after_service_percent"), (93.75,))
		# in the ledger of May it is a return of May
		row = self.report(self.service, **MAY, group_by="Customer")[s.buyer]
		self.assertEqual(
			self.figures(row, "net", "returns", "commission", "profit"), (-20000, 20000, 5000, -25000)
		)
		self.assertLedger(self.service)

	def test_commission_that_the_partner_gives_back(self):
		"""Case S02: a fifth of the sale comes back. The partner's own credit note takes the commission to 4,000; until
		it is posted, the 5,000 stay."""
		s = sales.services(self.service, "_Test Sponsor", "_Test Pa")
		fee = ("_Test Pa Agent", "_Test Pa Fee")
		sales.link(
			sales.bill(self.service, "2026-05-02", *fee, 5000, "Commission on Sales", "Program One"),
			s.invoice,
		)
		sales.give_back(s.invoice, "2026-05-10", {1: 20})
		sale = {**APRIL, **SALE, "as_of": "2026-05-31"}
		row = self.report(self.service, **sale)[s.item]
		self.assertEqual(self.figures(row, "net", "commission", "estimate"), (80000, 5000, 0))
		back = sales.bill(self.service, "2026-05-12", *fee, -1000, "Commission on Sales", "Program One")
		sales.link(back, s.invoice, covers=0)
		row = self.report(self.service, **sale)[s.item]
		self.assertEqual(self.figures(row, "net", "commission", "estimate"), (80000, 4000, 0))
		self.assertLedger(self.service)

	def test_freight_accrued_then_billed(self):
		"""Case S05: 8,000 accrued in the month of the sale and taken back in the next, when the carrier bills 9,000.
		That month then has the difference only, and the sale has 9,000 once."""
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		freight = "Freight and Forwarding Charges"
		for date, amount in (("2026-04-30", 8000), ("2026-05-01", -8000)):
			sales.link(demo.journal(self.factory, date, freight, {"Selling": amount}), g.shipment)
		self.assertEqual(self.figures(self.report(self.factory, **APRIL).Total, "freight"), (8000,))
		self.assertEqual(self.figures(self.report(self.factory, **MAY).Total, "freight"), (1000,))
		both = {"from_date": APRIL["from_date"], "to_date": MAY["to_date"], **SALE}
		for as_of, freight in (("2026-04-30", 8000), ("2026-05-31", 9000)):
			total = self.report(self.factory, **both, as_of=as_of).Total
			self.assertEqual(self.figures(total, "freight", "estimate"), (freight, 0), as_of)
		self.assertLedger(self.factory)

	def test_discount_of_a_tier_and_of_early_payment(self):
		"""Cases S03 and S04: 10% from 100 pieces is a trade discount, inside net sales. 2% for paying early is a cost
		of its own account when it is granted, and never lowers net sales."""
		buyer, code = sales.customer("_Test Buyer"), sales.item("_Test Pa Course", stock=0)
		frappe.get_doc(
			doctype="Pricing Rule",
			title="_Test Pa Tier",
			apply_on="Item Code",
			items=[{"item_code": code}],
			selling=1,
			company=self.service,
			currency="EGP",
			min_qty=100,
			valid_from="2026-01-01",
			rate_or_discount="Discount Percentage",
			discount_percentage=10,
		).insert()
		frappe.get_doc(
			doctype="Item Price",
			item_code=code,
			price_list="Standard Selling",
			price_list_rate=1000,
			valid_from="2026-01-01",
		).insert()
		for quantity, net, discount in ((99, 99000, 0), (100, 90000, 10000)):
			frappe.db.savepoint("tier")
			doc = sales.document(
				"Sales Invoice",
				self.service,
				"2026-04-10",
				customer=buyer,
				selling_price_list="Standard Selling",
				items=[{"item_code": code, "qty": quantity, "cost_center": "Program One - TPSV"}],
			)
			self.assertEqual(doc.net_total, net)
			row = self.report(self.service, **APRIL)[code]
			self.assertEqual(self.figures(row, "discount", "net"), (discount, net))
			if quantity == 99:
				frappe.db.rollback(save_point="tier")
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

		payment = get_payment_entry("Sales Invoice", doc.name, bank_account="Cash - TPSV")
		payment.update({"posting_date": "2026-04-15", "reference_no": "1", "reference_date": "2026-04-15"})
		payment.update({"paid_amount": 88200, "received_amount": 88200})
		payment.references[0].allocated_amount = 90000
		payment.append(
			"deductions",
			{"account": "Write Off - TPSV", "cost_center": "Program One - TPSV", "amount": 1800},
		)
		payment.insert().submit()
		report = self.report(self.service, **APRIL)
		self.assertEqual(self.figures(report[code], "discount", "net"), (10000, 90000))
		self.assertEqual(
			self.figures(report.Total, "discount", "net", "overhead", "profit"), (10000, 90000, 1800, 88200)
		)
		self.assertLedger(self.service)

	def test_deferred_income_finds_its_row(self):
		from erpnext.accounts.deferred_revenue import convert_deferred_revenue_to_income

		buyer, code = sales.customer("_Test Sponsor"), sales.item("_Test Pa Course", stock=0)
		deferred = frappe.get_doc(
			doctype="Account",
			account_name="Deferred Revenue",
			parent_account="Current Liabilities - TPSV",
			company=self.service,
		).insert()
		doc = sales.invoice(self.service, "2026-04-01", buyer, [(code, 1, 6100)], "Program One", submit=False)
		doc.items[0].update(
			{
				"enable_deferred_revenue": 1,
				"deferred_revenue_account": deferred.name,
				"service_start_date": "2026-04-01",
				"service_end_date": "2026-05-31",
			}
		)
		doc.save().submit()
		for through_journal in (0, 1):
			frappe.db.savepoint("deferred")
			frappe.db.set_single_value(
				"Accounts Settings", "book_deferred_entries_via_journal_entry", through_journal
			)
			frappe.db.set_single_value("Accounts Settings", "submit_journal_entries", 1)
			process = frappe.get_doc(
				doctype="Process Deferred Accounting",
				company=self.service,
				posting_date="2026-04-30",
				start_date="2026-04-01",
				end_date="2026-04-30",
				type="Income",
			).insert()
			with patch.object(frappe.db, "commit"):  # ERPNext commits here, which would keep the test's data
				convert_deferred_revenue_to_income(
					process.name, "2026-04-01", "2026-04-30", conditions=f" and item.parent = '{doc.name}'"
				)
			self.assertEqual(
				self.figures(self.report(self.service, **APRIL)[code], "net"), (3000,), through_journal
			)
			self.assertLedger(self.service)
			frappe.db.rollback(save_point="deferred")

	def test_goods_come_back_or_not(self):
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		sale = {**APRIL, **SALE, "as_of": "2026-05-31"}
		# a credit without the goods gives no cost back
		sales.give_back(g.invoice, "2026-05-07", {2: 10}, update_stock=0)
		self.assertEqual(
			self.figures(self.report(self.factory, **sale)[g.second], "qty", "net", "cogs"), (90, 18000, 5000)
		)
		sales.give_back(g.delivery, "2026-05-08", {2: 10})
		self.assertEqual(
			self.figures(self.report(self.factory, **sale)[g.second], "net", "cogs", "freight"),
			(18000, 4500, 3600),
		)
		self.assertLedger(self.factory)

	def test_returned_before_it_was_invoiced(self):
		buyer, code = sales.customer("_Test Buyer"), sales.item("_Test Pa Heavy", 6)
		sales.receive(self.factory, "2026-04-01", code, 500, 100)
		note = sales.deliver(self.factory, "2026-04-02", buyer, [(code, 100, 300)], "Selling")
		sales.invoice(self.factory, "2026-04-03", buyer, [(code, 60, 300, note.items[0])], "Selling")
		sale = {**APRIL, **SALE, "as_of": "2026-05-31"}
		rows = self.report(self.factory, **sale)
		self.assertEqual(self.figures(rows[code], "cogs"), (6000,))
		self.assertIn("4,000", rows.message)  # delivered, not invoiced: shown and left out
		sales.give_back(note, "2026-04-04", {1: 40})
		rows = self.report(self.factory, **sale)
		self.assertEqual(self.figures(rows[code], "cogs"), (6000,))
		self.assertNotIn("not invoiced yet", rows.message)

	def test_invoice_that_moves_stock_with_discounts_and_tax(self):
		buyer = sales.customer("_Test Buyer")
		heavy, light = sales.item("_Test Pa Heavy", 6), sales.item("_Test Pa Light", 4)
		for code in (heavy, light):
			sales.receive(self.factory, "2026-04-01", code, 50, 40)
		doc = sales.invoice(
			self.factory,
			"2026-04-05",
			buyer,
			[(heavy, 10, 100), (light, 10, 300)],
			"Selling",
			update_stock=1,
			set_warehouse="Stores - TPFA",
			apply_discount_on="Net Total",
			discount_amount=400,
			taxes=[
				{
					"charge_type": "On Net Total",
					"account_head": "Duties and Taxes - TPFA"
					if frappe.db.get_value("Account", "Duties and Taxes - TPFA", "is_group") == 0
					else frappe.db.get_value(
						"Account", {"company": self.factory, "account_type": "Tax", "is_group": 0}
					),
					"description": "Tax",
					"rate": 14,
				},
				# delivery charged to the customer: income of the whole invoice, not of one row
				{
					"charge_type": "Actual",
					"account_head": "Service - TPFA",
					"description": "Delivery",
					"tax_amount": 80,
					"cost_center": "Selling - TPFA",
				},
			],
		)
		rows = self.report(self.factory, **APRIL)
		self.assertEqual(
			self.figures(rows[heavy], "qty", "gross", "discount", "net", "cogs"), (10, 1020, 100, 920, 400)
		)
		self.assertEqual(self.figures(rows[light], "gross", "discount", "net"), (3060, 300, 2760))
		self.assertEqual(
			self.figures(self.report(self.factory, **APRIL, **SALE).Total, "net", "cogs"), (3680, 800)
		)
		sales.give_back(doc, "2026-05-05", {1: 5})
		self.assertEqual(
			self.figures(
				self.report(self.factory, **APRIL, **SALE, as_of="2026-05-31")[heavy], "qty", "cogs"
			),
			(5, 200),
		)
		self.assertLedger(self.factory)

	def test_no_weight_names_the_customer_not_the_item(self):
		buyer = sales.customer("_Test Buyer")
		heavy, plain = sales.item("_Test Pa Heavy", 6), sales.item("_Test Pa Plain")
		for code in (heavy, plain):
			sales.receive(self.factory, "2026-04-01", code, 50, 40)
		note = sales.deliver(
			self.factory, "2026-04-02", buyer, [(heavy, 10, 100), (plain, 10, 300)], "Selling"
		)
		sales.link(
			sales.bill(
				self.factory,
				"2026-04-03",
				"_Test Pa Carrier",
				"_Test Pa Transport",
				1000,
				"Freight and Forwarding Charges",
				"Selling",
			),
			note,
		)
		freight = lambda group: {  # noqa: E731
			key: flt(row.service, 2)
			for key, row in self.report(self.factory, group_by=group, **APRIL).items()
			if key not in ("Total", "message") and row.service
		}
		# the account has no component of its own, so a linked cost is a cost to serve
		self.assertEqual(freight("Item"), {"Not Attributed": 1000})
		self.assertEqual(freight("Customer"), {buyer: 1000})
		frappe.db.set_value("Company", self.factory, "controlling_service_basis", "Net Amount")
		frappe.clear_document_cache("Company", self.factory)
		self.assertEqual(freight("Item"), {heavy: 250, plain: 750})

	def test_allocation_to_customers_keeps_the_total(self):
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		demo.journal(self.factory, "2026-04-20", "Marketing Expenses", {"Utilities": 3000})
		cycle = demo.cycle(
			self.factory,
			title="Campaign",
			segments=[{"source": "Utilities", "method": "Equal Parts", "target_type": "Customer"}],
			targets=[(1, g.buyer, {})],
			submit=False,
		)
		frappe.db.set_value("Company", self.factory, "controlling_separate_approver", 0)
		cycle.submit()
		before = self.report(self.factory, group_by="Customer", **APRIL)
		self.assertEqual(self.figures(before["Not Attributed"], "overhead"), (3000,))
		frappe.get_doc(doctype="Allocation Run", cycle=cycle.name, **APRIL).insert().submit()
		after = self.report(self.factory, group_by="Customer", **APRIL)
		self.assertNotIn("Not Attributed", after)
		self.assertEqual(self.figures(after[g.buyer], "overhead"), (3000,))
		self.assertEqual(before.Total.profit, after.Total.profit)
		self.assertLedger(self.factory)

	def test_partial_link_then_allocation_and_reversal(self):
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		g.link.share = 60
		g.link.save()
		frappe.db.set_value("Company", self.factory, "controlling_separate_approver", 0)
		policy = demo.cycle(
			self.factory,
			"_Test unlinked freight",
			[
				{
					"source": "Selling",
					"account": "Freight and Forwarding Charges",
					"method": "Equal Parts",
					"target_type": "Item",
				}
			],
			[(1, g.first, {}), (1, g.second, {})],
		)
		run = frappe.get_doc(doctype="Allocation Run", cycle=policy.name, **MAY).insert()
		self.assertEqual((run.segments[0].direct, run.moved), (5400, 3600))
		# the link is changed between preview and approval: the preview no longer holds
		g.link.share = 70
		g.link.save()
		self.assertRaisesRegex(frappe.ValidationError, "changed since this preview", run.submit)
		g.link.share = 60
		g.link.save()
		run.reload()
		run.refresh_preview()
		run.submit()
		report = self.report(self.factory, **MAY)
		self.assertEqual((report[g.first].freight, report[g.second].freight), (5040, 3960))
		self.assertLedger(self.factory)
		run.reload().cancel()
		report = self.report(self.factory, **MAY)
		self.assertEqual((report[g.first].freight, report[g.second].freight), (3240, 2160))
		self.assertEqual(report["Not Attributed"].freight, 3600)

	def test_link_is_checked_and_never_holds_a_document(self):
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		s = sales.services(self.service, "_Test Sponsor", "_Test Pa")
		# the whole row is taken; another company's sale; a document that is no cost
		self.assertRaisesRegex(
			frappe.ValidationError, "already linked", sales.link, g.freight, g.delivery, share=1
		)
		self.assertRaisesRegex(frappe.ValidationError, "does not belong", sales.link, g.freight, s.invoice)
		cash = (
			frappe.get_doc(
				doctype="Journal Entry",
				company=self.factory,
				posting_date="2026-04-02",
				accounts=[
					{"account": "Cash - TPFA", "debit_in_account_currency": 5},
					{"account": "Temporary Opening - TPFA", "credit_in_account_currency": 5},
				],
			)
			.insert()
			.submit()
		)
		self.assertRaisesRegex(frappe.ValidationError, "Choose a row", sales.link, cash, g.delivery)

		# ERPNext neither refuses to cancel the sale nor offers to cancel the carrier's invoice with it
		for doc in (g.shipment, g.invoice):
			linked = {d["name"] for d in get_submitted_linked_docs(doc.doctype, doc.name)["docs"]}
			self.assertNotIn(g.freight.name, linked)
		g.shipment.reload().cancel()
		self.assertEqual(self.figures(self.report(self.factory, **MAY)["Not Attributed"], "freight"), (9000,))
		self.assertLedger(self.factory)

	def test_two_people_see_what_they_may(self):
		g = sales.goods(self.factory, "_Test Buyer", "_Test Pa")
		other = sales.customer("_Test Other Buyer")
		sales.invoice(
			self.factory, "2026-04-12", other, [(sales.item("_Test Pa Course", stock=0), 1, 700)], "Selling"
		)
		users = {}
		for role in ("Accounts User", "Auditor"):
			users[role] = f"{frappe.scrub(role)}@pa.example.com"
			frappe.get_doc(
				doctype="User",
				email=users[role],
				first_name=role,
				send_welcome_email=0,
				roles=[{"role": role}],
			).insert()
		self.addCleanup(frappe.set_user, "Administrator")
		for user in users.values():
			frappe.set_user(user)
			for view in ("Summary", "Details"):
				run_report(
					"Sales Profitability",
					filters={"company": self.factory, "basis": pa.POSTING, "view": view, **APRIL},
					ignore_prepared_report=True,
				)
			self.assertIn(other, self.report(self.factory, group_by="Customer", **APRIL))
		frappe.set_user("Administrator")
		frappe.permissions.add_user_permission("Customer", g.buyer, users["Accounts User"])
		frappe.set_user(users["Accounts User"])
		for basis in (pa.POSTING, pa.SALE):
			rows = self.report(self.factory, group_by="Customer", **APRIL, basis=basis)
			self.assertIn(g.buyer, rows)
			self.assertNotIn(other, rows)
			self.assertIn("not the whole company", rows.message)
