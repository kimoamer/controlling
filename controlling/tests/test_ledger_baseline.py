"""CO-01: an entry posted after a month was approved is found, whatever it does to the total."""

import frappe
from frappe.utils import flt

from controlling.tests import demo, sales
from controlling.tests.test_monthly import ABBR, COMPANY, FREIGHT, MONTH, OTHER, MonthlyCase, P, center, share


class TestReconcileLedger(MonthlyCase):
	def approved(self, *rows, applied=True, **fields):
		self.entry = self.spend({"Freight": 1500})
		doc = self.sheet(*(rows or (share("1", "Freight", 3, "H"), share("2", "Freight", 2, "D"))), **fields)
		if applied:
			self.apply(doc)
		else:
			doc.prepare_analysis()
			doc.submit()
		return doc

	def found(self, doc):
		out = doc.reconcile()
		return out, sorted((row["kind"], flt(row["difference"], 2)) for row in out["rows"])

	def test_the_approval_and_its_own_run_are_no_change(self):
		doc = self.approved(applied=False)
		self.assertEqual(self.found(doc)[1], [])
		run = frappe.get_doc("Allocation Run", doc.preview())
		run.submit()
		doc.reload()
		out, rows = self.found(doc)
		self.assertEqual((out["changed"], out["ledger"], out["rules"], rows), (False, False, [], []))
		self.assertEqual((out["entries"], out["difference"]), (1, 0))

	def test_what_another_run_takes_later_is_no_change(self):
		doc = self.approved(share("1", "Freight", 900, "H", basis="Amount"))
		self.apply(self.sheet(share("1", "Freight", 1, to="Office")))
		self.assertEqual(self.found(doc)[1], [])
		self.assertFalse(doc.reconcile()["changed"])

	def test_one_new_entry(self):
		"""T09-07: 125 more on the center after the run."""
		doc = self.approved()
		run = doc.run()
		before = self.ledger()
		new = self.spend({"Freight": 125}, date="2026-04-29")
		out, rows = self.found(doc)
		self.assertTrue(out["changed"])
		self.assertEqual((rows, out["difference"]), ([("New", 125)], 125))
		(row,) = out["rows"]
		self.assertEqual(
			(row["voucher_no"], row["account"], row["cost_center"]), (new.name, FREIGHT, center("Freight"))
		)
		self.assertTrue(out["next_step"])
		# nothing is applied by itself
		self.assertEqual(frappe.db.get_value("Allocation Run", run, "docstatus"), 1)
		self.assertEqual(len(self.ledger()[0]), len(before[0]) + 2)

	def test_two_new_entries_that_add_up_to_nothing(self):
		doc = self.approved()
		self.spend({"Freight": 125}, date="2026-04-29")
		self.spend({"Freight": -125}, date="2026-04-29")
		out, rows = self.found(doc)
		self.assertTrue(out["changed"])
		self.assertEqual((rows, out["difference"]), ([("New", -125), ("New", 125)], 0))

	def test_cancelled_and_posted_again(self):
		"""The same amount under another key: the total says nothing, the keys do."""
		doc = self.approved(applied=False)
		self.entry.cancel()
		self.spend({"Freight": 1500})
		out, rows = self.found(doc)
		self.assertTrue(out["changed"])
		self.assertEqual((rows, out["difference"]), ([("Gone", -1500), ("New", 1500)], 0))
		gone = next(row for row in out["rows"] if row["kind"] == "Gone")
		self.assertIn("ancelled", gone["what"])

	def test_an_entry_that_is_nowhere(self):
		doc = self.approved()
		name = frappe.db.get_value("GL Entry", {"voucher_no": self.entry.name, "account": FREIGHT})
		frappe.db.delete("GL Entry", {"name": name})
		(row,) = doc.reconcile()["rows"]
		self.assertEqual((row["kind"], row["difference"]), ("Gone", -1500))
		self.assertIn("cannot be", row["what"])

	def test_the_same_key_with_other_values(self):
		doc = self.approved()
		name = frappe.db.get_value("GL Entry", {"voucher_no": self.entry.name, "account": FREIGHT})
		frappe.db.set_value("GL Entry", name, {"debit": 1600})
		self.assertEqual(self.found(doc)[1], [("Changed", 100)])
		frappe.db.set_value("GL Entry", name, {"debit": 1500, "voucher_detail_no": "another row"})
		out, rows = self.found(doc)
		self.assertEqual(rows, [("Changed", 0)])
		self.assertIn("another row", out["rows"][0]["what"])

	def test_more_than_the_sheet_lists(self):
		"""2,150 entries, 2,000 of them shown: one more is found among them."""
		entry = self.spend({"Freight": 2150})
		name = frappe.db.get_value("GL Entry", {"voucher_no": entry.name, "account": FREIGHT})
		values = frappe.db.get_value("GL Entry", name, "*", as_dict=True)
		frappe.db.set_value("GL Entry", name, {"debit": 1, "debit_in_account_currency": 1})
		fields = list(values)
		frappe.db.bulk_insert(
			"GL Entry",
			fields,
			[
				tuple(
					{**values, "name": f"TMSH-{i:05}", "debit": 1, "debit_in_account_currency": 1}[f]
					for f in fields
				)
				for i in range(2149)
			],
		)
		doc = self.sheet(share("1", "Freight", 1, "H"))
		self.apply(doc)
		self.assertEqual(len(doc.sources), 2000)
		out, rows = self.found(doc)
		self.assertEqual((out["entries"], rows), (2150, []))
		frappe.db.set_value("GL Entry", "TMSH-02147", {"debit": 1.5})
		self.spend({"Freight": 125})
		out, rows = self.found(doc)
		self.assertEqual((rows, out["difference"]), ([("Changed", 0.5), ("New", 125)], 125.5))

	def test_what_is_outside_the_sheet(self):
		"""Another month, another center, another account, another book and another company."""
		doc = self.approved()
		self.spend({"Freight": 125}, date="2026-05-02")
		self.spend({"Freight": 125}, date="2026-03-31")
		self.spend({"Office": 125})
		self.spend({"Freight": 125}, account="Telephone Expenses")
		book = sales.master("Finance Book", "TMSH Tax", finance_book_name="TMSH Tax")
		tax = self.spend({"Freight": 125})
		frappe.db.set_value("GL Entry", {"voucher_no": tax.name}, "finance_book", book)
		other = "_Test Monthly Other"
		demo.build({"company": other, "abbr": "TMOT", "centers": ["Freight"], "entries": []})
		demo.open_year(other, 2026)
		demo.journal(other, "2026-04-20", "Freight and Forwarding Charges", {"Freight": 125})
		out, rows = self.found(doc)
		self.assertEqual((out["changed"], rows), (False, []))

	def test_the_books_of_the_approval(self):
		"""The company takes another default book afterwards: said as a setting, and the old book is still read."""
		doc = self.approved()
		book = sales.master("Finance Book", "TMSH Tax", finance_book_name="TMSH Tax")
		frappe.db.set_value("Company", COMPANY, "default_finance_book", book)
		frappe.clear_document_cache("Company", COMPANY)
		tax = self.spend({"Freight": 125})
		frappe.db.set_value("GL Entry", {"voucher_no": tax.name}, "finance_book", book)
		try:
			out, rows = self.found(doc)
		finally:
			frappe.db.set_value("Company", COMPANY, "default_finance_book", None)
			frappe.clear_document_cache("Company", COMPANY)
		self.assertEqual((out["ledger"], rows), (False, []))
		self.assertTrue(out["changed"])
		self.assertIn("TMSH Tax", " ".join(out["rules"]))

	def test_a_setting_is_not_the_ledger(self):
		doc = self.approved()
		frappe.db.set_value("Account", FREIGHT, "controlling_loading_component", "Rent")
		try:
			out = doc.reconcile()
		finally:
			frappe.db.set_value("Account", FREIGHT, "controlling_loading_component", None)
		self.assertEqual((out["changed"], out["ledger"], out["rows"]), (True, False, []))
		self.assertIn(FREIGHT, out["rules"][0])

	def test_a_link_to_a_sale_is_not_the_ledger(self):
		sale = sales.invoice(COMPANY, "2026-04-05", f"{P}Nile", [(f"{P}H", 10, 100)], "Herbs")
		bill = sales.bill(
			COMPANY, "2026-04-06", f"{P}Carrier", f"{P}Trip", 300, "Freight and Forwarding Charges", "Freight"
		)
		doc = self.approved()
		sales.link(bill, sale)
		out = doc.reconcile()
		self.assertEqual((out["changed"], out["ledger"], out["rows"]), (True, False, []))
		self.assertIn(bill.name, out["rules"][0])

	def test_a_new_name_is_no_change(self):
		doc = self.approved()
		new = frappe.rename_doc("Cost Center", center("Freight"), f"Road Freight - {ABBR}", force=True)
		doc.reload()
		out, rows = self.found(doc)
		self.assertEqual((out["changed"], rows, out["rules"]), (False, [], []))
		self.spend({"Road Freight": 125})
		(row,) = doc.reconcile()["rows"]
		self.assertEqual(row["cost_center"], new)

	def test_approved_before_the_list_was_kept(self):
		"""Nothing to compare with is said, never that the ledger is the same."""
		doc = self.approved()
		frappe.db.set_value(doc.doctype, doc.name, "ledger_baseline", None)
		doc.reload()
		out = doc.reconcile()
		self.assertIsNone(out["changed"])
		self.assertFalse(out["baseline"])
		self.assertTrue(out["next_step"])
		self.entry.cancel()
		self.assertTrue(doc.reconcile()["changed"])

	def test_only_who_sees_the_whole_ledger(self):
		doc = self.approved()
		user = "monthly.part@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				doctype="User",
				email=user,
				first_name="Part",
				send_welcome_email=0,
				roles=[{"role": "Accounts User"}],
			).insert()
		frappe.get_doc(
			doctype="User Permission",
			user=user,
			allow="Cost Center",
			for_value=center("Herbs"),
			apply_to_all_doctypes=0,
			applicable_for="GL Entry",
		).insert()
		self.spend({"Freight": 125})
		frappe.set_user(user)
		self.assertRaises(frappe.PermissionError, frappe.get_doc(doc.doctype, doc.name).reconcile)

	def test_a_source_the_ledger_divided(self):
		"""Its entries are on other centers: one more on them after the approval is found, one of theirs is not."""
		frappe.get_doc(
			doctype="Cost Center Allocation",
			company=COMPANY,
			main_cost_center=center("Freight"),
			valid_from="2026-04-01",
			allocation_percentages=[
				{"cost_center": center("Herbs"), "percentage": 60},
				{"cost_center": center("Dates"), "percentage": 40},
			],
		).submit()
		self.spend({"Freight": 1000})
		doc = self.sheet(
			share("1", "Freight", 70, to="Herbs"),
			share("2", "Freight", 30, to="Dates"),
			include_ledger_allocated=1,
		)
		self.apply(doc)
		out, rows = self.found(doc)
		self.assertEqual((out["changed"], out["entries"], rows), (False, 2, []))
		self.spend({"Herbs": 50})
		self.assertEqual(self.found(doc)[1], [])
		self.spend({"Freight": 100})
		self.assertEqual(self.found(doc)[1], [("New", 40), ("New", 60)])
