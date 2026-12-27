"""The sheet of one month: from the expenses of the ledger and the shares of a file to an allocation run."""

import io
import json
import re
from unittest.mock import patch

import frappe
from frappe.desk.form.linked_with import cancel_all_linked_docs, get_submitted_linked_docs
from frappe.desk.form.meta import get_meta as get_form_meta
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import monthly, profitability
from controlling.tests import demo, sales

COMPANY, ABBR, P = "_Test Monthly Sheet", "TMSH", "_TM "
CENTERS = ("Local Freight", "Export Freight", "Freight", "Herbs", "Dates", "Office")
FREIGHT, OTHER = f"Freight and Forwarding Charges - {ABBR}", f"Telephone Expenses - {ABBR}"
MONTH = {"from_date": "2026-04-01", "to_date": "2026-04-30"}


def center(name):
	return f"{name} - {ABBR}"


def share(row_id, source, value, item=None, account=FREIGHT, to=None, **fields):
	return {
		"row_id": row_id,
		"expense_account": account,
		"source_cost_center": center(source),
		"cost_center": center(to) if to else None,
		"item_code": f"{P}{item}" if item else None,
		"value": value,
		"basis": "Weight",
		**fields,
	}


class MonthlyCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Company", COMPANY):
			demo.build({"company": COMPANY, "abbr": ABBR, "centers": list(CENTERS), "entries": []})
		demo.open_year(COMPANY, 2026)
		frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 0)
		for item in ("H", "D"):
			sales.item(f"{P}{item}", stock=0)
		for customer in ("Nile", "Safa"):
			sales.customer(f"{P}{customer}")
		for channel in ("TMLOCAL", "TMEXPORT"):
			sales.master("Sales Channel", channel, channel_code=channel, channel_name=channel)

	def setUp(self):
		frappe.db.savepoint("monthly_case")
		frappe.local.request_cache.clear()  # ERPNext keeps the division rules of the request

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="monthly_case")

	def spend(self, amounts, account="Freight and Forwarding Charges", date="2026-04-10"):
		return demo.journal(COMPANY, date, account, amounts)

	def sheet(self, *rows, **fields):
		doc = frappe.get_doc(
			doctype="Monthly Cost Allocation",
			company=COMPANY,
			**MONTH,
			reference="April file",
			details=rows,
			**fields,
		)
		return doc.insert()

	def apply(self, doc):
		"""All the way with one person's rights: prepare, approve, preview, submit the run."""
		doc.prepare_analysis()
		doc.submit()
		run = frappe.get_doc("Allocation Run", doc.preview())
		run.submit()
		doc.reload()
		return run

	def amounts(self, doc):
		return {row.row_id: row.amount for row in doc.details}

	def ledger(self):
		return frappe.db.sql(
			"""select name, account, cost_center, debit, credit, is_cancelled, modified from `tabGL Entry`
			where company = %s order by name""",
			COMPANY,
		), frappe.db.sql(
			"select name, stock_value_difference, is_cancelled, modified from `tabStock Ledger Entry` where company = %s order by name",
			COMPANY,
		)


class TestShares(MonthlyCase):
	def test_each_channel_has_its_own_weights(self):
		"""11,200 local by 20 and 50, 8,800 of export by 15 and 40. One set of weights for both would give 3,136 and
		8,064 of the local cost."""
		self.spend({"Local Freight": 11200, "Export Freight": 8800})
		doc = self.sheet(
			share("L1", "Local Freight", 20, "H", sales_channel="TMLOCAL"),
			share("L2", "Local Freight", 50, "D", sales_channel="TMLOCAL"),
			share("E1", "Export Freight", 15, "H", sales_channel="TMEXPORT"),
			share("E2", "Export Freight", 40, "D", sales_channel="TMEXPORT"),
		)
		self.assertEqual(self.amounts(doc), {"L1": 3200, "L2": 8000, "E1": 2400, "E2": 6400})
		run = self.apply(doc)
		self.assertEqual({row.target: row.amount for row in run.shares[:2]}, {f"{P}H": 3200, f"{P}D": 8000})
		self.assertEqual({row.target: row.amount for row in run.shares[2:]}, {f"{P}H": 2400, f"{P}D": 6400})
		lines = frappe.get_all(
			"Management Accounting Line Item",
			{"allocation_run": run.name},
			["holder", "sales_channel", "amount"],
			as_list=True,
		)
		self.assertIn((f"{P}H", "TMLOCAL", 3200), lines)
		self.assertEqual(flt(sum(line[2] for line in lines), 2), 0)

	def test_two_channels_on_one_center(self):
		"""One cost of 1,000 for both channels: each channel is a step of its own, and the last coin is not lost."""
		self.spend({"Freight": 1000.01})
		doc = self.sheet(
			share("1", "Freight", 1, "H", sales_channel="TMLOCAL"),
			share("2", "Freight", 1, "D", sales_channel="TMLOCAL"),
			share("3", "Freight", 1, "H", sales_channel="TMEXPORT"),
		)
		self.assertEqual(flt(sum(self.amounts(doc).values()), 2), 1000.01)
		run = self.apply(doc)
		self.assertEqual([s.sales_channel for s in run.segments], ["TMEXPORT", "TMLOCAL"])
		self.assertEqual(run.moved, 1000.01)

	def test_only_what_is_free_is_shared(self):
		"""100,000 on one center: 40,000 used by a run, 20,000 of a sale, 10,000 in doubt. 60 and 40 of the rest."""
		self.spend({"Freight": 40000}, date="2026-04-01")
		first = self.sheet(share("1", "Freight", 1, "H"))
		self.apply(first)
		self.spend({"Freight": 30000})
		sale = sales.invoice(COMPANY, "2026-04-05", f"{P}Nile", [(f"{P}H", 10, 100)], "Herbs")
		bill = sales.bill(
			COMPANY,
			"2026-04-06",
			f"{P}Carrier",
			f"{P}Trip",
			20000,
			"Freight and Forwarding Charges",
			"Freight",
		)
		sales.link(bill, sale)
		doubt = self.spend({"Freight": 10000})
		entry = frappe.db.get_value(
			"GL Entry", {"voucher_no": doubt.name, "account": FREIGHT, "is_cancelled": 0}, "name"
		)
		frappe.db.set_value("GL Entry", entry, "debit", 10000.5)  # no longer what the document says
		doc = self.sheet(share("1", "Freight", 60, "H"), share("2", "Freight", 40, "D"))
		self.assertEqual(self.amounts(doc), {"1": 18000, "2": 12000})
		(check,) = doc.checks
		self.assertEqual(
			(
				check.ledger,
				check.moved,
				check.linked,
				check.held,
				check.eligible,
				check.given,
				check.remaining,
			),
			(100000.5, 40000, 20000, 10000.5, 30000, 30000, 0),
		)
		self.assertEqual(len(doc.sources), 4)
		self.assertIn("Held for Review", {row.status for row in doc.sources})

	def test_the_ledger_divided_it_already(self):
		"""The ledger gave 12,000 and 8,000, the file proves 11,200 and 8,800: 800 moves, and nothing is divided
		twice."""
		rule = frappe.get_doc(
			doctype="Cost Center Allocation",
			company=COMPANY,
			main_cost_center=center("Freight"),
			valid_from="2026-04-01",
			allocation_percentages=[
				{"cost_center": center("Local Freight"), "percentage": 60},
				{"cost_center": center("Export Freight"), "percentage": 40},
			],
		).insert()
		rule.submit()
		self.spend({"Freight": 20000})
		doc = self.sheet(
			share("1", "Freight", 11200, to="Local Freight", basis="Amount"),
			share("2", "Freight", 8800, to="Export Freight", basis="Amount"),
		)
		self.assertFalse(doc.problems, doc.problems)
		self.assertEqual(
			{c.cost_center: (c.ledger, c.given) for c in doc.checks},
			{center("Local Freight"): (12000, 800), center("Export Freight"): (8000, 0)},
		)
		run = self.apply(doc)
		self.assertEqual([(s.target, s.amount) for s in run.shares], [(center("Export Freight"), 800)])

	def test_customers_the_file_names(self):
		"""The evidence says whose each part is; it is not guessed again from the sales."""
		self.spend({"Freight": 10000})
		doc = self.sheet(
			share("1", "Freight", 5500, "H", customer=f"{P}Nile", basis="Amount"),
			share("2", "Freight", 1500, "H", customer=f"{P}Safa", basis="Amount"),
			share("3", "Freight", 2500, "D", customer=f"{P}Nile", basis="Amount"),
			share("4", "Freight", 400, "D", basis="Amount"),
		)
		(check,) = doc.checks
		self.assertEqual((check.given, check.remaining), (9900, 100))
		self.assertIn("No sale of the period", doc.notes)
		run = self.apply(doc)
		self.assertEqual(
			{
				(row.item.removeprefix(P), (row.customer or "").removeprefix(P)): row.amount
				for row in run.customer_shares
			},
			{("H", "Nile"): 5500, ("H", "Safa"): 1500, ("D", "Nile"): 2500, ("D", ""): 400},
		)
		parts = [p for p in profitability.read({"company": COMPANY, **MONTH}).parts if p.run]
		self.assertEqual(flt(sum(p.amount for p in parts if p.customer == f"{P}Nile"), 2), 8000)

	def test_cents_are_divided_as_the_run_divides_them(self):
		self.spend({"Freight": 100.01})
		rows = [
			share(
				f"{item}{customer}", "Freight", weight, item, customer=f"{P}{customer}" if customer else None
			)
			for item, customer, weight in (
				("H", "Nile", 1),
				("H", "Safa", 1),
				("H", "", 1),
				("D", "Nile", 3.7),
				("D", "Safa", 0.3),
			)
		]
		doc = self.sheet(*rows)
		self.assertEqual(flt(sum(self.amounts(doc).values()), 2), 100.01)
		run = self.apply(doc)
		got = {f"{r.item}{r.customer or ''}".replace(P, ""): r.amount for r in run.customer_shares}
		self.assertEqual(got, self.amounts(doc))

	def test_weights_by_tariff(self):
		self.spend({"Freight": 900})
		doc = self.sheet(
			share("1", "Freight", None, "H", quantity=10, tariff=3),
			share("2", "Freight", None, "D", quantity=20, tariff=3),
		)
		self.assertEqual((self.amounts(doc), doc.details[0].value), ({"1": 300, "2": 600}, 30))
		doc = self.sheet(share("1", "Freight", 31, "H", quantity=10, tariff=3))
		self.assertIn("quantity times tariff", doc.problems)

	def test_what_is_refused(self):
		self.spend({"Freight": 1000})
		one = share("1", "Freight", 1, "H")

		def problem(*rows):
			doc = self.sheet(*rows)
			self.assertEqual(doc.status, "Draft")
			self.assertRaises(frappe.ValidationError, doc.prepare_analysis)
			return doc.problems

		self.assertIn("same Row ID", problem(one, share("1", "Freight", 1, "D")))
		self.assertIn("same one as row 1", problem(one, share("2", "Freight", 2, "H")))
		self.assertIn("different bases", problem(one, share("2", "Freight", 2, "D", basis="Percent")))
		self.assertIn(
			"different units", problem(dict(one, uom="Nos"), share("2", "Freight", 2, "D", uom="Kg"))
		)
		self.assertIn("more than the", problem(share("1", "Freight", 1000.01, "H", basis="Amount")))
		self.assertIn("more than 100", problem(share("1", "Freight", 101, "H", basis="Percent")))
		self.assertIn("a cost center or an item", problem(share("1", "Freight", 1)))
		self.assertIn("receive its own", problem(share("1", "Freight", 1, to="Freight")))
		self.assertIn("negative", problem(share("1", "Freight", -1, "H")))
		self.assertIn("no such cost", problem(share("1", "Office", 1, "H")))
		self.assertIn("not an expense account", problem(dict(one, expense_account=f"Sales - {ABBR}")))
		self.assertIn("needs an item", problem(share("1", "Freight", 1, to="Herbs", customer=f"{P}Nile")))


class TestSteps(MonthlyCase):
	def ready(self, **fields):
		self.spend({"Freight": 1000})
		return self.sheet(share("1", "Freight", 75, "H"), share("2", "Freight", 25, "D"), **fields)

	def test_nothing_in_the_ledger_changes(self):
		"""750 and 250; after the run is reversed and the sheet cancelled everything is as it was."""
		doc = self.ready()
		before = self.ledger()
		run = self.apply(doc)
		self.assertEqual([(r.target, r.amount) for r in run.shares], [(f"{P}D", 250), (f"{P}H", 750)])
		self.assertEqual(doc.status, "Applied")
		self.assertRaisesRegex(frappe.ValidationError, "reverse it first", doc.cancel)
		doc.reload()
		run.cancel()
		doc.reload()
		self.assertEqual(doc.status, "Reversed")
		doc.cancel()
		self.assertEqual(self.ledger(), before)
		reading = monthly.document(doc, monthly.READING)
		self.assertEqual(frappe.db.get_value(monthly.READING, reading, "docstatus"), 2)
		again = frappe.copy_doc(doc, ignore_no_copy=False)
		again.update({"amended_from": doc.name, "docstatus": 0})
		again.insert()
		self.assertEqual(
			(again.revision, again.documents, self.amounts(again)), (2, [], {"1": 750, "2": 250})
		)
		self.assertEqual(self.apply(again).moved, 1000)

	def test_the_form_reverses_a_run_and_the_sheet_follows(self):
		"""The Cancel button first cancels the submitted documents that name the run, but for the doctypes its form leaves
		out. The sheet refuses that while its run is applied, so the form leaves it out, and the run tells it afterwards."""
		doc = self.ready()
		run = self.apply(doc)
		script = get_form_meta("Allocation Run").get("__js")
		found = re.search(r"frm\.ignore_doctypes_on_cancel_all = ([^;]+);", script)
		left_out = re.findall(r'"([^"]+)"', found.group(1)) if found else []
		linked = get_submitted_linked_docs(run.doctype, run.name, json.dumps(left_out))["docs"]
		if linked:
			cancel_all_linked_docs(json.dumps(linked), json.dumps(left_out))
		self.assertEqual(left_out, ["Monthly Cost Allocation"])
		run.reload()
		run.cancel()
		doc.reload()
		self.assertEqual((run.docstatus, run.status), (2, "Reversed"))
		self.assertEqual((doc.docstatus, doc.status), (1, "Reversed"))
		states = {row.document_type: row.status for row in doc.documents}
		self.assertEqual((states[monthly.RUN], states[monthly.CYCLE]), ("Cancelled", "Submitted"))
		reading = monthly.document(doc, monthly.READING)
		self.assertEqual(frappe.db.get_value(monthly.READING, reading, "docstatus"), 1)
		again = frappe.get_doc("Allocation Run", doc.preview())
		again.submit()
		self.assertEqual((again.moved, again.name == run.name), (1000, False))

	def test_a_sheet_never_run(self):
		"""Cancelled with its draft run; the cycle, which others may use, stays."""
		doc = self.ready()
		doc.prepare_analysis()
		doc.submit()
		run = doc.preview()
		doc.cancel()
		self.assertFalse(frappe.db.exists(monthly.RUN, run))
		self.assertEqual(
			frappe.db.get_value(monthly.CYCLE, monthly.document(doc, monthly.CYCLE), "docstatus"), 1
		)

	def test_a_failure_leaves_nothing_behind(self):
		"""The run fails when the reading was already approved: all or nothing, and the next attempt goes on."""
		doc = self.ready()
		doc.prepare_analysis()
		frappe.db.savepoint("attempt")
		with patch(
			"controlling.controlling.doctype.allocation_cycle.allocation_cycle.AllocationCycle.on_submit",
			side_effect=RuntimeError,
			create=True,
		):
			self.assertRaises(RuntimeError, doc.submit)
		frappe.db.rollback(save_point="attempt")
		doc = frappe.get_doc(doc.doctype, doc.name)
		self.assertEqual(
			(
				doc.docstatus,
				frappe.db.get_value(monthly.READING, monthly.document(doc, monthly.READING), "docstatus"),
			),
			(0, 0),
		)
		self.assertEqual(self.apply(doc).moved, 1000)

	def test_a_second_click_makes_nothing_new(self):
		doc = self.ready()
		doc.prepare_analysis()
		made = [(row.document_type, row.document) for row in doc.documents]
		self.assertEqual([kind for kind, _name in made], [monthly.FIGURE, monthly.READING, monthly.CYCLE])
		rows = [row.name for row in (*doc.sources, *doc.checks)]
		doc.prepare_analysis()
		self.assertEqual([row.name for row in (*doc.sources, *doc.checks)], rows)
		self.assertEqual([(row.document_type, row.document) for row in doc.documents], made)
		stale = frappe.get_doc(doc.doctype, doc.name)
		doc.prepare_analysis()
		stale.prepare_analysis()  # opened before the last save
		doc.reload()
		self.assertEqual([(row.document_type, row.document) for row in doc.documents], made)
		doc.submit()
		self.assertEqual(doc.preview(), doc.preview())
		self.assertEqual(frappe.db.count("Allocation Run", {"company": COMPANY}), 1)

	def test_our_drafts_follow_the_file(self):
		doc = self.ready()
		doc.prepare_analysis()
		doc.details[0].value = 60
		doc.save()
		self.assertRaisesRegex(frappe.ValidationError, "changed|review", self.submit_as_it_was, doc)
		doc.reload()
		doc.details[0].value = 60
		doc.save()
		doc.prepare_analysis()
		reading = frappe.get_doc(monthly.READING, monthly.document(doc, monthly.READING))
		self.assertEqual({r.target: r.quantity for r in reading.readings}, {f"{P}H": 60, f"{P}D": 25})
		self.assertEqual(self.apply(doc).moved, 1000)

	def submit_as_it_was(self, doc):
		doc.details[0].value = 61
		doc.submit()

	def test_next_month_uses_the_same_policy(self):
		first = self.ready()
		self.apply(first)
		self.spend({"Freight": 500}, date="2026-05-10")
		doc = self.sheet(share("1", "Freight", 1, "H"), share("2", "Freight", 1, "D"))
		doc.update({"from_date": "2026-05-01", "to_date": "2026-05-31"})
		doc.save()
		run = self.apply(doc)
		state = {row.document_type: row.state for row in doc.documents}
		self.assertEqual(
			(state[monthly.FIGURE], state[monthly.CYCLE], state[monthly.READING]), ("Reused", "Reused", "New")
		)
		self.assertEqual({r.amount for r in run.shares}, {250})

	def test_the_ledger_moved_before_the_approval(self):
		doc = self.ready()
		doc.prepare_analysis()
		self.spend({"Freight": 10})
		self.assertRaisesRegex(frappe.ValidationError, "changed since", doc.submit)
		doc.reload()
		doc.save()
		doc.submit()
		self.assertFalse(doc.reconcile()["changed"])
		self.spend({"Freight": 5})
		self.assertTrue(doc.reconcile()["changed"])

	def test_an_entry_behind_the_run_is_cancelled(self):
		entry = self.spend({"Freight": 400})
		doc = self.sheet(share("1", "Freight", 1, "H"))
		self.apply(doc)
		self.assertFalse(doc.reconcile()["changed"])
		entry.cancel()
		self.assertTrue(doc.reconcile()["changed"])

	def test_another_person_approves(self):
		frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 1)
		doc = self.ready()
		doc.prepare_analysis()
		self.assertRaisesRegex(frappe.ValidationError, "someone else must approve", doc.submit)
		user = "monthly-approver@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				doctype="User",
				email=user,
				first_name="Approver",
				send_welcome_email=0,
				roles=[{"role": "Accounts Manager"}],
			).insert()
		frappe.set_user(user)
		doc = frappe.get_doc(doc.doctype, doc.name)
		doc.submit()
		self.assertEqual((doc.approved_by, doc.status), (user, "Approved"))
		self.assertEqual({row.status for row in doc.documents}, {"Active", "Submitted"})

	def test_who_may_not_see_a_customer(self):
		self.spend({"Freight": 1000})
		doc = self.sheet(share("1", "Freight", 1, "H", customer=f"{P}Safa"))
		doc.prepare_analysis()
		reading = monthly.document(doc, monthly.READING)
		user = "monthly-limited@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				doctype="User",
				email=user,
				first_name="Limited",
				send_welcome_email=0,
				roles=[{"role": "Accounts User"}],
			).insert()
		frappe.get_doc(doctype="User Permission", user=user, allow="Customer", for_value=f"{P}Nile").insert()
		frappe.set_user(user)
		self.assertFalse(frappe.get_list(doc.doctype, {"name": doc.name}))
		self.assertFalse(frappe.get_list(monthly.READING, {"name": reading}))
		self.assertFalse(frappe.has_permission(doc.doctype, "read", doc.name))


class TestLedgerRule(MonthlyCase):
	def split(self, doc, **values):
		values = {"valid_from": "2026-04-01", "every_cost": 1, **values}
		return doc.split_center(center("Freight"), **values)

	def rows(self, account=FREIGHT, first=60, prefix="F"):
		return [
			share(f"{prefix}1", "Freight", first, to="Local Freight", account=account, basis="Percent"),
			share(
				f"{prefix}2", "Freight", 100 - first, to="Export Freight", account=account, basis="Percent"
			),
		]

	def test_before_anything_is_posted(self):
		"""Made with ERPNext's own document, once, and used again."""
		doc = self.sheet(*self.rows())
		demo.journal(COMPANY, "2026-03-10", "Telephone Expenses", {"Freight": 5})
		self.assertRaisesRegex(frappe.ValidationError, "Telephone", self.split, doc, every_cost=0)
		made = self.split(doc, submit=1)
		rule = frappe.get_doc(monthly.SPLIT_RULE, made.document)
		self.assertEqual((made.treatment, rule.docstatus), ("Created", 1))
		self.assertEqual(
			{r.cost_center: r.percentage for r in rule.allocation_percentages},
			{center("Local Freight"): 60, center("Export Freight"): 40},
		)
		again = self.split(doc, valid_from="2026-04-15")
		self.assertEqual((again.treatment, again.document), ("Reused", rule.name))
		self.spend({"Freight": 1000})
		doc.reload()
		doc.save()
		self.assertEqual({c.ledger for c in doc.checks}, {600, 400})
		self.assertEqual({c.given for c in doc.checks}, {0})

	def test_after_posting_it_is_analysis_only(self):
		self.spend({"Freight": 1000})
		doc = self.sheet(*self.rows())
		out = self.split(doc)
		self.assertEqual((out.treatment, out.document), ("Analytical Only", None))
		self.assertFalse(frappe.db.exists(monthly.SPLIT_RULE, {"company": COMPANY}))

	def test_two_policies_or_a_foreign_draft(self):
		doc = self.sheet(*self.rows(), *self.rows(OTHER, 50, "T"))
		self.assertRaisesRegex(frappe.ValidationError, "different ways", self.split, doc)
		doc = self.sheet(*self.rows())
		made = self.split(doc)
		self.assertEqual(frappe.db.get_value(monthly.SPLIT_RULE, made.document, "docstatus"), 0)
		other = self.sheet(*self.rows(first=70))
		self.assertRaisesRegex(frappe.ValidationError, "open draft", self.split, other)
		self.assertEqual(frappe.db.count(monthly.SPLIT_RULE, {"company": COMPANY}), 1)


class TestFile(MonthlyCase):
	def attach(self, doc, name, content):
		return frappe.get_doc(
			doctype="File",
			file_name=name,
			attached_to_doctype=doc.doctype,
			attached_to_name=doc.name,
			content=content,
			is_private=1,
		).insert()

	def test_a_csv_and_an_excel_file(self):
		self.spend({"Freight": 1000})
		doc = self.sheet(account=FREIGHT)
		head = "Row ID,Expense Account,Source Cost Center,Item,Weight Percent,value,Unknown\n"
		text = (
			head
			+ f'1,{FREIGHT},{center("Freight")},{P}H,,"1,500",x\n2,{FREIGHT},{center("Freight")},{P}D,,500,y\n\n'
		)
		self.assertEqual(doc.import_file(self.attach(doc, "april.csv", text.encode("utf-8-sig")).file_url), 2)
		self.assertEqual(self.amounts(doc), {"1": 750, "2": 250})
		from openpyxl import Workbook

		book, out = Workbook(), io.BytesIO()
		for row in (
			["row_id", "expense_account", "source_cost_center", "item_code", "value"],
			[7, FREIGHT, center("Freight"), f"{P}H", 1],
			[8, FREIGHT, center("Freight"), f"{P}D", 1.0],
		):
			book.active.append(row)
		book.save(out)
		self.assertEqual(doc.import_file(self.attach(doc, "april.xlsx", out.getvalue()).file_url), 2)
		self.assertEqual(self.amounts(doc), {"7": 500, "8": 500})

	def test_the_template_and_bad_files(self):
		self.spend({"Freight": 1000, "Office": 10})
		doc = self.sheet()
		self.assertEqual(len(doc.sources), 2)
		rows = monthly.read_file("x.csv", doc.file_template() + "")
		self.assertEqual({row["source_cost_center"] for row in rows}, {center("Freight"), center("Office")})
		for text, problem in (
			("row_id\n1", "no column"),
			("row_id,value\n", "no rows"),
			("row_id,row_id,expense_account,source_cost_center,value\n1,1,a,b,1", "twice"),
			("row_id,expense_account,source_cost_center,value\n1,a,b,many", "not a number"),
		):
			self.assertRaisesRegex(frappe.ValidationError, problem, monthly.read_file, "x.csv", text)

	def test_arabic_heads(self):
		labels = {
			"Row ID": "معرف",
			"Expense Account": "الحساب",
			"Source Cost Center": "المركز",
			"Weight, Percent or Amount": "الوزن",
		}
		with patch.object(monthly, "_", lambda text: labels.get(text, text)):
			(row,) = monthly.read_file("x.csv", "معرف;الحساب;المركز;الوزن\n1;a;b;2")
		self.assertEqual(row, {"row_id": "1", "expense_account": "a", "source_cost_center": "b", "value": 2})

	def test_the_file_of_another_sheet(self):
		doc, other = self.sheet(), self.sheet()
		file = self.attach(other, "april.csv", "row_id,x\n1,2")
		self.assertRaises(frappe.DoesNotExistError, doc.import_file, file.file_url)
