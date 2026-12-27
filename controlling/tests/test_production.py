"""Production cost on a site, with the plan's own numbers. Everything is rolled back."""

import copy
from collections import defaultdict
from unittest.mock import patch

import frappe
from frappe.desk.query_report import run as run_report
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import production as pr
from controlling.tests import demo, orders, sales

APRIL = {"from_date": "2026-04-01", "to_date": "2026-04-30"}
RAW, EXTRA, PRODUCT = "_Test Pr Raw", "_Test Pr Extra", "_Test Pr Product"
WORK = "_Test Pr Preparation"
MARKS = ("has_operating_cost", "operation_id", "has_corrective_cost")


class TestProduction(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		activity = copy.deepcopy(demo.ACTIVITIES["factory"])
		activity.update(company="_Test Production", abbr="TPRD")
		cls.company = demo.build(activity).name
		frappe.db.set_value("Company", cls.company, "controlling_separate_approver", 0)
		frappe.db.set_single_value("Manufacturing Settings", "disable_capacity_planning", 1)
		for code in (RAW, EXTRA, PRODUCT):
			frappe.db.set_value("Item", sales.item(code), "valuation_method", "Moving Average")
		sales.receive(cls.company, "2026-04-01", RAW, 5000, 10)
		sales.receive(cls.company, "2026-04-01", EXTRA, 5000, 20)
		orders.workstation(cls.company, WORK, 10, "Preparation")

	def setUp(self):
		frappe.db.savepoint("production_test")
		self.addCleanup(frappe.db.rollback, save_point="production_test")

	def read(self, doc, until="2026-04-30", **filters):
		found = pr.read(
			{
				"company": self.company,
				"from_date": "2026-04-01",
				"to_date": until,
				"orders": pr.OPEN,
				**filters,
			}
		).orders
		return next((o for o in found if o.name == doc.name), None)

	def report(self, view, **filters):
		result = run_report(
			"Production Cost",
			filters={"company": self.company, "view": view, "orders": pr.PRODUCED, **APRIL, **filters},
			ignore_prepared_report=True,
		)
		return [frappe._dict(r) for r in result["result"] if isinstance(r, dict)], result

	def assertAdds(self, order):
		"""What came in equals what left: nothing is lost between stock, ledger and the order."""
		self.assertEqual((order.stock_difference, order.ledger_difference), (0, 0))
		self.assertAlmostEqual(order.incurred, order.into_stock + order.scrap + order.not_loaded, places=2)
		for d in order.differences:
			self.assertAlmostEqual(d.price + d.usage + d.other, d.cost - d.standard, places=6)

	def test_four_departments(self):
		orders.needs_marks(self, "reads what each operation loaded")
		doc = orders.four_departments(self.company, "_Test Pr4")
		rows, result = self.report("Operations")
		self.assertEqual([r.hours for r in rows[:4]], [200, 300, 400, 100])
		self.assertEqual([r.cost for r in rows[:4]], [30000, 60000, 72000, 18000])
		self.assertEqual([r.loaded for r in rows[:4]], [30000, 60000, 72000, 18000])
		self.assertEqual({r.evidence for r in rows[:4]}, {frappe._(pr.BY_OPERATION)})
		self.assertEqual(
			[r.cost_center for r in rows[:4]],
			[f"{name} - TPRD" for name, _hours, _rate in orders.DEPARTMENTS],
		)
		self.assertEqual((rows[-1].cost, rows[-1].not_loaded), (180000, 0))
		# the ledger credits it all on the center of the goods; each department gets its own
		result = run_report(
			"Cost After Allocation",
			filters={"company": self.company, "view": "Cost Centers", **APRIL},
			ignore_prepared_report=True,
		)["result"]
		loaded = {r["cost_center"]: r["loaded"] for r in result if isinstance(r, dict) and r.get("loaded")}
		self.assertEqual(
			loaded,
			{
				"Main - TPRD": 180000,
				"Preparation - TPRD": -30000,
				"Processing - TPRD": -60000,
				"Packing - TPRD": -72000,
				"Wrapping - TPRD": -18000,
			},
		)
		self.assertEqual((rows[-1].rate, rows[-1].hours), (None, 1000))  # hours add up, rates do not
		rows, result = self.report("Department Capacity")
		self.assertEqual({(r.normal_hours, r.used_percent, r.unused) for r in rows[:4]}, {(None, None, None)})
		rows, result = self.report("Orders")
		self.assertEqual(rows[0].work_order, doc.name)
		self.assertEqual((rows[0].materials, rows[0].into_stock, rows[0].unit_cost), (10000, 190000, 1900))
		self.assertEqual((rows[0].review, rows[0].variance), ("", 0))
		self.assertIn("controlling", result["message"])
		order = pr.read({"company": self.company, "orders": pr.PRODUCED, **APRIL}).orders[0]
		self.assertAdds(order)

	def open_order(self):
		"""40 of 100 finished at 400; the hours reach 1,200 when the rest is done."""
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 100)], [(WORK, 100)])
		doc = orders.order(self.company, recipe, 100)
		orders.work(doc, WORK, 40, 40, "2026-04-02 08:00:00")
		return doc, orders.produce(doc, 40, "2026-04-05")

	def test_open_order(self):
		orders.needs_marks(self, "reads what each operation loaded")
		doc, _first = self.open_order()
		orders.work(doc, WORK, 80, 60, "2026-04-06 08:00:00")
		order = self.read(doc)
		# not finished: what is done ahead is in process, not waste
		self.assertEqual(
			(order.finished, order.operating, order.loaded, order.in_process), (False, 1200, 400, 800)
		)
		self.assertEqual((order.differences, order.variance), ([], None))
		self.assertAdds(order)
		# as it was on the 5th, whatever was entered later
		order = self.read(doc, "2026-04-05")
		self.assertEqual((order.operating, order.loaded, order.in_process), (400, 400, 0))

		last = orders.produce(doc, 60, "2026-04-12")
		self.assertEqual(last.total_additional_costs, 800)
		order = self.read(doc, orders=pr.PRODUCED)
		self.assertEqual((order.finished, order.loaded, order.not_loaded, order.review), (True, 1200, 0, ""))
		self.assertAdds(order)
		self.assertIsNone(self.read(doc))  # nothing open in it any more
		last.cancel()
		self.assertEqual(self.read(doc).not_loaded, 800)

	def test_open_order_from_older_version(self):
		orders.needs_marks(self, "takes the marks off and puts them back")
		doc, first = self.open_order()
		# as an entry made before operations were marked
		frappe.db.set_value(
			"Landed Cost Taxes and Charges",
			{"parent": first.name},
			{"has_operating_cost": 0, "operation_id": None, "qty": 0},
		)
		orders.work(doc, WORK, 80, 60, "2026-04-06 08:00:00")
		last = orders.produce(doc, 60, "2026-04-12")
		self.assertEqual(last.total_additional_costs, 720)  # 1,120 in all, 80 short
		order = self.read(doc, orders=pr.PRODUCED)
		self.assertEqual((order.loaded, order.unidentified, order.not_loaded), (720, 400, 480))
		self.assertEqual((order.incurred, order.variance, order.in_process), (None, None, None))
		self.assertIn(frappe._("Additional cost without a mark, it may be operating cost"), order.review)
		self.assertNotIn(frappe._("Finished, operating cost not fully loaded"), order.review)
		self.assertEqual((order.stock_difference, order.ledger_difference), (0, 0))

		# the same rows read by an ERPNext without the columns: the cause is the version, not the entry
		meta = frappe.get_meta("Landed Cost Taxes and Charges")
		with patch.object(
			type(meta), "has_field", lambda self, name: name not in MARKS and bool(self.get_field(name))
		):
			older = self.read(doc, orders=pr.PRODUCED)
		self.assertIn(frappe._("This ERPNext does not mark"), older.review)
		self.assertNotIn(frappe._("Additional cost without a mark"), older.review)

		# once someone identifies the 400 as operating cost, 80 is left short and is only shown, never posted
		frappe.db.set_value(
			"Landed Cost Taxes and Charges",
			{"parent": first.name},
			{"has_operating_cost": 1, "operation_id": doc.operations[0].name},
		)
		order = self.read(doc, orders=pr.PRODUCED)
		self.assertEqual((order.loaded, order.unidentified, order.not_loaded), (1120, 0, 80))
		self.assertIn(frappe._("Finished, operating cost not fully loaded"), order.review)

	def test_differences_after_normal_loss(self):
		orders.needs_marks(self, "compares what each operation loaded with its price")
		orders.price(
			self.company, "Preparation", 100, fixed=600, variable=200
		)  # 8 an hour; the order pays 10
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 200)], [(WORK, 50)], loss=10)
		doc = orders.order(self.company, recipe, 100)
		orders.work(doc, WORK, 60, 100, "2026-04-02 08:00:00")
		sales.receive(self.company, "2026-04-03", RAW, 5000, 12)  # the average price goes from 10 to 11
		orders.produce(doc, 100, "2026-04-06", used={RAW: 210})
		order = self.read(doc, orders=pr.PRODUCED)
		self.assertEqual((order.good, order.finished), (90, True))  # the loss is normal: all is allowed
		material, operation = order.differences
		self.assertEqual((material.allowed, material.actual), (200, 210))
		self.assertEqual((flt(material.price, 2), flt(material.usage, 2)), (210, 100))
		self.assertEqual((operation.allowed, operation.actual, operation.standard_rate), (50, 60, 8))
		self.assertEqual((flt(operation.price, 2), flt(operation.usage, 2)), (120, 80))
		self.assertEqual((flt(order.variance, 2), flt(order.standard, 2)), (510, 2400))
		self.assertAdds(order)
		rows, _result = self.report("Differences")
		self.assertEqual(
			(flt(rows[-1].price, 2), flt(rows[-1].usage, 2), flt(rows[-1].total, 2)), (330, 180, 510)
		)

	def test_replaced_material_is_not_split(self):
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 100)])
		frappe.db.set_value("Item", RAW, "allow_alternative_item", 1)
		if not frappe.db.exists("Item Alternative", {"item_code": RAW, "alternative_item_code": EXTRA}):
			frappe.get_doc(doctype="Item Alternative", item_code=RAW, alternative_item_code=EXTRA).insert()
		doc = orders.order(self.company, recipe, 100, allow_alternative_item=1)
		entry = orders.produce(doc, 100, "2026-04-06", submit=False)
		row = next(r for r in entry.items if r.item_code == RAW)
		row.qty = row.transfer_qty = 60
		entry.append(
			"items",
			{
				"item_code": EXTRA,
				"original_item": RAW,
				"qty": 40,
				"s_warehouse": row.s_warehouse,
				"uom": "Nos",
				"conversion_factor": 1,
			},
		)
		frappe.db.set_single_value(
			"Manufacturing Settings",
			"backflush_raw_materials_based_on",
			"Material Transferred for Manufacture",
		)
		entry.save().submit()
		order = self.read(doc, orders=pr.PRODUCED)
		self.assertEqual(
			{d.resource: (d.price, d.usage) for d in order.differences}, {RAW: (0, 0), EXTRA: (0, 0)}
		)
		self.assertEqual(sorted(d.other for d in order.differences), [-400, 800])
		self.assertAdds(order)

	def test_bill_in_another_unit(self):
		code = sales.item("_Test Pr Box")
		doc = frappe.get_doc("Item", code)
		if not any(u.uom == "Box" for u in doc.uoms):
			doc.append("uoms", {"uom": "Box", "conversion_factor": 12})
			doc.save()
		sales.receive(self.company, "2026-04-01", code, 1200, 5)
		recipe = orders.bom(
			self.company, PRODUCT, [{"item_code": code, "qty": 10, "uom": "Box", "conversion_factor": 12}]
		)
		work = orders.order(self.company, recipe, 100)
		orders.produce(work, 100, "2026-04-06")
		(material,) = self.read(work, orders=pr.PRODUCED).differences
		self.assertEqual((material.allowed, material.standard_rate, flt(material.total, 2)), (120, 5, 0))
		# an order made before ERPNext kept the price of the stock unit has that of the box
		for kept in (60, 5, 66, 4.2):
			frappe.db.set_value("Work Order Item", {"parent": work.name, "item_code": code}, "rate", kept)
			(material,) = self.read(work, orders=pr.PRODUCED).differences
			self.assertEqual(flt(material.standard_rate, 6), kept / 12 if kept > 12 else kept)

	def test_materials_in_process(self):
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 100)])
		doc = orders.order(self.company, recipe, 100, transfer=True)
		orders.produce(doc, 100, "2026-04-02", purpose=pr.TRANSFER)
		orders.produce(doc, 40, "2026-04-05")
		order = self.read(doc)
		self.assertEqual((order.materials, order.left, order.in_process), (400, 600, 600))
		self.assertAdds(order)
		rows, _result = self.report("Orders", orders=pr.OPEN)
		self.assertEqual((rows[-1].left, rows[0].variance), (600, None))

	def test_rework_is_loaded_apart(self):
		orders.needs_marks(self, "reads what each operation loaded")
		frappe.db.set_single_value(
			"Manufacturing Settings", "add_corrective_operation_cost_in_finished_good_valuation", 1
		)
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 100)], [(WORK, 100)])
		doc = orders.order(self.company, recipe, 100)
		card = orders.work(doc, WORK, 100, 100, "2026-04-02 08:00:00")
		orders.work(
			doc,
			WORK,
			5,
			100,
			"2026-04-08 08:00:00",
			is_corrective_job_card=1,
			for_job_card=card.name,
			for_operation=WORK,
			hour_rate=10,
		)
		orders.produce(doc, 100, "2026-04-12")
		order = self.read(doc, orders=pr.PRODUCED)
		self.assertEqual((order.operating, order.rework, order.not_loaded), (1000, 50, 0))
		self.assertEqual((flt(order.variance, 2), order.review), (50, ""))
		self.assertAdds(order)

	def test_no_time_recorded(self):
		orders.needs_marks(self, "reads what each operation loaded")
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 100)], [(WORK, 100)])
		doc = orders.order(self.company, recipe, 100)
		card = orders.work(doc, WORK, 100, 100, "2026-04-02 08:00:00")
		orders.produce(doc, 100, "2026-04-12")
		frappe.db.delete("Job Card Time Log", {"parent": card.name})  # loaded by plan, as older versions do
		order = self.read(doc, orders=pr.PRODUCED)
		self.assertEqual(
			(order.operations[0].evidence, order.operating, order.not_loaded), (pr.PLANNED, 1000, 0)
		)
		self.assertIn(frappe._("Planned cost loaded, no time recorded"), order.review)
		self.assertAdds(order)

	def capacity_row(self, **filters):
		rows, result = self.report("Department Capacity", **filters)
		return next(r for r in rows if r.cost_center == "Preparation - TPRD"), result

	def test_capacity(self):
		"""The plan's example, a hundredth of it: 80 of 100 hours, 1,000 planned and 1,100 spent."""
		orders.behavior(self.company, "Office Rent", pr.FIXED)
		orders.behavior(self.company, "Travel Expenses", pr.VARIABLE)
		orders.price(self.company, "Preparation", 100, fixed=1000, variable=200)
		demo.journal(self.company, "2026-04-10", "Office Rent", {"Preparation": 1100})
		demo.journal(self.company, "2026-04-10", "Travel Expenses", {"Preparation": 170})
		demo.journal(self.company, "2026-04-10", "Telephone Expenses", {"Preparation": 30})
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 100)], [(WORK, 100)])
		doc = orders.order(self.company, recipe, 100)
		orders.work(doc, WORK, 80, 80, "2026-04-02 08:00:00")
		orders.produce(doc, 80, "2026-04-12")
		row, _result = self.capacity_row()
		self.assertEqual((row.hours, row.used_percent, row.absorbed_fixed), (80, 80, 800))
		self.assertEqual((row.unused, row.spending, row.fixed_difference), (200, 100, 300))
		self.assertEqual((row.variable_difference, row.unclassified, row.charged), (10, 30, 800))

		# 120 hours: 1,200 charged for 1,100 spent, to be reviewed
		orders.work(doc, WORK, 40, 20, "2026-04-15 08:00:00")
		row, _result = self.capacity_row()
		self.assertEqual((row.hours, row.unused, row.fixed_difference), (120, -200, -100))

		# half of the month takes half of the price, and says so
		row, result = self.capacity_row(from_date="2026-04-16")
		self.assertEqual((row.normal_hours, row.fixed_cost), (50, 500))
		self.assertIn("ACP-", result["message"])

	def test_prices_do_not_overlap(self):
		first = orders.price(self.company, "Preparation", 100, fixed=1000)
		self.assertEqual((first.fixed_rate, first.hourly_rate), (10, 10))
		for values in (
			{"hours": 0, "fixed": 5},
			{"hours": 5},
			{"hours": 5, "fixed": 5, "start": "2026-04-30"},
		):
			with self.assertRaises(frappe.ValidationError):
				orders.price(self.company, "Preparation", **{"end": "2026-05-31", **values})
		first.cancel()
		orders.price(self.company, "Preparation", 100, fixed=1000)
		frappe.db.set_value("Company", self.company, "controlling_separate_approver", 1)
		with self.assertRaises(frappe.ValidationError):
			orders.price(self.company, "Packing", 100, fixed=1000)

	def test_limited_users(self):
		recipe = orders.bom(self.company, PRODUCT, [(RAW, 100)])
		orders.produce(orders.order(self.company, recipe, 100), 100, "2026-04-06")
		user = frappe.get_doc(
			doctype="User",
			email="_test_production@example.com",
			first_name="Cost",
			send_welcome_email=0,
			roles=[{"role": "Accounts User"}],
		).insert()
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(user.name)
		for view in (
			"Orders",
			"Operations",
			"Differences",
			"Department Capacity",
		):  # no right on work orders is needed
			self.report(view)
		self.assertEqual(len(self.report("Orders")[0]), 2)
		frappe.set_user("Administrator")
		frappe.permissions.add_user_permission("Item", RAW, user.name)
		frappe.set_user(user.name)
		self.assertEqual(self.report("Orders")[0], [])
		frappe.set_user("Administrator")
		frappe.permissions.add_user_permission("Cost Center", "Packing - TPRD", user.name)
		frappe.set_user(user.name)
		for view in ("Orders", "Department Capacity"):
			with self.assertRaises(frappe.PermissionError):
				self.report(view)

	def test_company_without_production(self):
		rows, result = self.report("Orders", from_date="2026-01-01", to_date="2026-01-31")
		self.assertEqual((rows, result["report_summary"]), ([], []))

	# The 0.6.0 follow-up review on a site: operations of Preparation load 400 of labour on goods in April. Its
	# salaries (1,000, labour) and Packing's (500, labour, no operations) are merged in Processing, then split
	# over two items. Office rent of Preparation (300) is a component the operations do not load.
	def through_a_department(self):
		_doc, entry = self.open_order()
		frappe.db.set_value("Account", "Salary - TPRD", "controlling_loading_component", "Labour")
		frappe.db.set_value("Account", "Office Rent - TPRD", "controlling_loading_component", "Rent")
		orders.prove(entry)
		demo.journal(self.company, "2026-04-10", "Salary", {"Preparation": 1000, "Packing": 500})
		demo.journal(self.company, "2026-04-10", "Office Rent", {"Preparation": 300})
		other = sales.item("_Test Pr Other")
		self.policy = demo.cycle(
			self.company,
			"_Test through a department",
			[
				{"source": "Preparation", "method": "Equal Parts"},
				{"source": "Packing", "method": "Equal Parts"},
				{
					"source": "Processing",
					"take_from": "Earlier Segments",
					"method": "Fixed Weight",
					"target_type": "Item",
				},
			],
			[
				(1, "Processing", {}),
				(2, "Processing", {}),
				(3, PRODUCT, {"value": 1}),
				(3, other, {"value": 1}),
			],
		)

	def books(self):
		return demo.books(self.company)

	def preview(self):
		return frappe.get_doc(doctype="Allocation Run", cycle=self.policy.name, **APRIL).insert()

	def test_loaded_cost_reaches_no_item_through_a_department(self):
		self.through_a_department()
		run = self.preview()
		merge, products = run.segments[0], run.segments[2]
		# the transfer between departments is allowed in full: 1,300 and 500 reach Processing
		self.assertEqual((merge.allocated, run.segments[1].allocated), (1300, 500))
		# at the items: 400 of Preparation's salaries is in the goods and stays there; the other 600, Packing's and the
		# rent go on, since the only entry of the month is proven
		self.assertEqual((products.loaded, products.held, products.allocated), (400, 0, 1400))
		items = {s.target: s.amount for s in run.shares if s.sequence == 3}
		self.assertEqual(sorted(items.values()), [700, 700])
		self.assertTrue(any("Preparation" in note and "600" in note for note in run.review_notes.split("\n")))

		# a part sold or kept in stock changes nothing: the loading is already in the goods' value either way
		buyer = sales.customer("_Test Pr Buyer")
		sales.document(
			"Delivery Note",
			self.company,
			"2026-04-20",
			customer=buyer,
			items=[
				{
					"item_code": PRODUCT,
					"qty": 20,
					"rate": 50,
					"warehouse": f"Finished Goods - {frappe.get_cached_value('Company', self.company, 'abbr')}",
					"cost_center": f"Selling - {frappe.get_cached_value('Company', self.company, 'abbr')}",
				}
			],
		)
		self.assertEqual(self.preview().segments[2].allocated, 1400)

		books = self.books()
		run.reload()
		run.refresh_preview()
		self.assertEqual(self.books(), books)
		run.submit()
		self.assertEqual(self.books(), books)
		lines = frappe.get_all(
			"Management Accounting Line Item",
			{"allocation_run": run.name},
			["sequence", "account", "origin_cost_center", "holder_type", "amount", "gl_entry"],
		)
		for sequence in (1, 2, 3):
			self.assertEqual(sum(line.amount for line in lines if line.sequence == sequence), 0)
		to_items = [line for line in lines if line.holder_type == "Item"]
		self.assertEqual(sum(line.amount for line in to_items), 1400)
		by_origin = defaultdict(float)
		for line in to_items:
			by_origin[line.origin_cost_center.split(" - ")[0], line.account.split(" - ")[0]] += line.amount
		self.assertEqual(
			dict(by_origin),
			{("Packing", "Salary"): 500, ("Preparation", "Office Rent"): 300, ("Preparation", "Salary"): 600},
		)
		# each ledger line is taken at most once, at its source
		for gl, moved in frappe.db.sql(
			"""select gl_entry, sum(-amount) from `tabManagement Accounting Line Item`
			where allocation_run = %s and gl_entry is not null group by gl_entry""",
			run.name,
		):
			self.assertLessEqual(moved, frappe.db.get_value("GL Entry", gl, "debit"))

		# cancelled and done again: the same figures
		run.reload().cancel()
		self.assertEqual(self.books(), books)
		again = self.preview()
		self.assertEqual((again.segments[2].loaded, again.segments[2].held, again.moved), (400, 0, 1800))

	def test_classification_changed_between_preview_and_approval(self):
		self.through_a_department()
		run = self.preview()
		frappe.db.set_value("Account", "Salary - TPRD", "controlling_loading_component", None)
		self.assertRaisesRegex(frappe.ValidationError, "changed since this preview", run.submit)
		run.reload()
		run.refresh_preview()
		# unclassified, the salaries of Preparation may be its loading: as much as was loaded waits, named. Where a paper
		# names them (this ERPNext marks nothing), they are its loading whatever the account says today
		self.assertEqual(
			(run.segments[2].loaded, run.segments[2].held), (400, 0) if self.papers() else (0, 400)
		)
		self.assertIn("Salary", run.review_notes)

	def papers(self):
		return frappe.db.exists("Loading Evidence", {"company": self.company, "docstatus": 1})

	def test_step_order_does_not_change_what_is_eligible(self):
		"""The pre-allocation pass on a site: Preparation's salaries (1,000) and office rent (300) go to an
		item in two steps, salaries first or rent first. Its operations loaded 400 of labour."""
		_doc, entry = self.open_order()
		frappe.db.set_value("Account", "Office Rent - TPRD", "controlling_loading_component", None)
		demo.journal(self.company, "2026-04-10", "Salary", {"Preparation": 1000})
		demo.journal(self.company, "2026-04-10", "Office Rent", {"Preparation": 300})
		fields = ("loaded", "pending_review", "unclassified_held", "pool", "allocated")

		def run(order, title):
			policy = demo.cycle(
				self.company,
				title,
				[
					{
						"source": "Preparation",
						"account": account,
						"method": "Equal Parts",
						"target_type": "Item",
					}
					for account in order
				],
				[(i, PRODUCT, {}) for i in range(1, len(order) + 1)],
			)
			doc = frappe.get_doc(doctype="Allocation Run", cycle=policy.name, **APRIL).insert()
			return tuple(sum(s.get(f) for s in doc.segments) for f in fields), doc

		for salary, expected in (
			# labour is classified: it meets the loading, and what is left of it moves, as does the rent
			("Labour", (400, 0, 0, 900, 900)),
			# nothing is classified: the 400 is held once, shared by cost, never per step; on the salaries alone where
			# a paper names them
			(None, (0, 0, 400, 900, 900)),
		):
			frappe.db.set_value("Account", "Salary - TPRD", "controlling_loading_component", salary)
			if salary:
				orders.prove(entry)
			elif self.papers():
				expected = (400, 0, 0, 900, 900)
			first, doc = run(("Salary", "Office Rent"), f"_Test salaries first {salary}")
			second, _doc = run(("Office Rent", "Salary"), f"_Test rent first {salary}")
			self.assertEqual(first, expected)
			self.assertEqual(second, expected)
			self.assertEqual(doc.moved, expected[-1])

	def test_manufacturing_cycle_to_item_profitability(self):
		"""Scenario N of the 0.6.2 review, on a site: a bill of materials, a work order with a job card and a
		manufacture entry (40 made, 400 of Preparation's labour loaded), half sold on an invoice that moves stock,
		half kept. Preparation's salaries (1,000, labour) and rent (300, unclassified), Selling's telephone
		(200). The cycle charges the item; profitability must show the loading once, in cost of goods sold."""
		_doc, entry = self.open_order()
		abbr = frappe.get_cached_value("Company", self.company, "abbr")
		frappe.db.set_value("Account", f"Salary - {abbr}", "controlling_loading_component", "Labour")
		orders.prove(entry)
		frappe.db.set_value("Account", f"Office Rent - {abbr}", "controlling_loading_component", None)
		demo.journal(self.company, "2026-04-10", "Salary", {"Preparation": 1000})
		demo.journal(self.company, "2026-04-10", "Office Rent", {"Preparation": 300})
		demo.journal(self.company, "2026-04-10", "Telephone Expenses", {"Selling": 200})
		sales.invoice(
			self.company,
			"2026-04-20",
			sales.customer("_Test Pr Buyer"),
			[(PRODUCT, 20, 50)],
			"Selling",
			update_stock=1,
			set_warehouse=f"Finished Goods - {abbr}",
		)
		policy = demo.cycle(
			self.company,
			"_Test manufacturing to profitability",
			[
				{"source": "Preparation", "method": "Equal Parts", "target_type": "Item"},
				{
					"source": "Selling",
					"account": "Telephone Expenses",
					"method": "Equal Parts",
					"target_type": "Item",
				},
			],
			[(1, PRODUCT, {}), (2, PRODUCT, {})],
		)
		books = self.books()
		run = frappe.get_doc(doctype="Allocation Run", cycle=policy.name, **APRIL).insert()
		step = run.segments[0]
		self.assertEqual(
			(step.ledger, step.loaded, step.pending_review, step.unclassified_held, step.allocated),
			(1300, 400, 0, 0, 900),
		)
		self.assertEqual((run.segments[1].allocated, run.moved), (200, 1100))
		run.submit()
		self.assertEqual(self.books(), books)  # nothing posted, no stock moved
		applied = frappe.get_all("Management Accounting Line Item", {"allocation_run": run.name}, ["amount"])
		self.assertEqual(sum(flt(r.amount) for r in applied), 0)

		# lifecycle: applied once; a second run of the period finds nothing and cannot be approved
		from controlling import management_lines
		from controlling.controlling.doctype.allocation_run.allocation_run import start

		self.assertEqual(start(policy.name, **APRIL), run.name)
		twice = frappe.get_doc(doctype="Allocation Run", cycle=policy.name, **APRIL).insert()
		self.assertEqual((twice.status, twice.moved), ("Blocked", 0))
		self.assertRaises(frappe.ValidationError, twice.submit)
		twice.delete()
		# reversed: its lines no longer count, nothing is posted; recalculated and applied again, the same
		run.reload().cancel()
		self.assertEqual(management_lines.consumed(self.company, "2026-04-01", "2026-04-30"), {})
		again = frappe.get_doc(doctype="Allocation Run", cycle=policy.name, **APRIL).insert()
		self.assertEqual(
			[(s.loaded, s.pending_review, s.allocated) for s in again.segments],
			[(400, 0, 900), (0, 0, 200)],
		)
		self.assertEqual(again.fingerprint, run.fingerprint)
		again.submit()
		self.assertEqual(self.books(), books)

		# 20 at 20 each: 10 of material and 10 of loaded labour; the other 20 stay in stock with theirs
		value = frappe.db.get_value(
			"Bin", {"item_code": PRODUCT, "warehouse": f"Finished Goods - {abbr}"}, "stock_value"
		)
		self.assertEqual(flt(value), 400)
		rows = run_report(
			"Sales Profitability",
			filters={"company": self.company, "basis": "Posting Period", "group_by": "Item", **APRIL},
			ignore_prepared_report=True,
		)["result"]
		item = next(frappe._dict(r) for r in rows if isinstance(r, dict) and r.get("key_1") == PRODUCT)
		# the loading reaches the item once, in cost of goods sold (200 of it); the 200 in stock is no cost of
		# the period; the 600 of wages that no operation took is overhead of the period
		self.assertEqual((flt(item.net), flt(item.cogs), flt(item.overhead)), (1000, 400, 1100))
		self.assertEqual(flt(item.profit), -500)

	def test_credit_for_loading_never_reaches_products(self):
		"""The ledger credits operating cost loaded on goods on the goods' center: that credit is the loading
		itself. A step to products that takes it would take the loading off the products a second time."""
		_doc, entry = self.open_order()
		frappe.db.set_value("Account", "Salary - TPRD", "controlling_loading_component", "Labour")
		orders.prove(entry)
		demo.journal(self.company, "2026-04-10", "Salary", {"Preparation": 1000})
		policy = demo.cycle(
			self.company,
			"_Test the credit for loading",
			[
				{"source": "Preparation", "method": "Equal Parts", "target_type": "Item"},
				{"source": "Main", "method": "Equal Parts", "target_type": "Item"},
			],
			[(1, PRODUCT, {}), (2, PRODUCT, {})],
		)
		run = frappe.get_doc(doctype="Allocation Run", cycle=policy.name, **APRIL).insert()
		self.assertEqual((run.segments[0].loaded, run.segments[0].allocated), (400, 600))
		credit = frappe.db.sql(
			"""select sum(debit - credit) from `tabGL Entry` where company = %s and cost_center = 'Main - TPRD'
			and voucher_type = 'Stock Entry' and is_cancelled = 0 and account = 'Expenses Included In Valuation - TPRD'""",
			self.company,
		)[0][0]
		self.assertEqual(flt(credit), -400)
		# the items must not receive -400: the run says why and cannot be approved as it is
		self.assertIn("Expenses Included In Valuation", run.problems)
		self.assertEqual(run.status, "Blocked")
		self.assertRaises(frappe.ValidationError, run.submit)
		# with the account left out, the step to products finds nothing of the loading's credit
		frappe.db.set_value(
			"Allocation Segment",
			{"parent": policy.name, "sequence": 2},
			"account",
			"Indirect Expenses - TPRD",
		)
		run.reload()
		run.refresh_preview()
		self.assertNotIn("Expenses Included In Valuation", run.problems)  # only: nothing is left to allocate
		# the balance sheet lines on Main (cash, stock, opening) are never a cost to allocate
		self.assertEqual(run.segments[1].ledger, 0)


class TestLoadingRows(FrappeTestCase):
	def test_lump_detail_and_independent_cost_counted_once(self):
		"""Kit V06: one entry carrying operating cost by operation, a lump operating row of an order with
		several operations, a rework charge and a freight-in charge. Each row is counted in one place only."""
		D = frappe._dict
		ops = [
			D(name="OP1", rework=0, loaded=0.0, evidence=None, cost=600),
			D(name="OP2", rework=0, loaded=0.0, evidence=None, cost=600),
			D(name="RW", rework=1, loaded=0.0, evidence=None, cost=100),
		]
		order = D(entries=["SE1"], operations=ops, use_multi_level_bom=0)
		rows = [
			D(parent="SE1", amount=500, operating=1, corrective=0, operation_id="OP1"),
			D(parent="SE1", amount=300, operating=1, corrective=0, operation_id="OP2"),
			D(parent="SE1", amount=200, operating=1, corrective=0, operation_id=None),
			D(parent="SE1", amount=90, operating=0, corrective=1, operation_id=None),
			D(parent="SE1", amount=70, operating=0, corrective=0, operation_id=None),
		]
		with patch.object(pr, "in_batches", return_value=rows):
			pr.add_loading({"WO": order})
		self.assertEqual(([op.loaded for op in ops], order.loaded_total), ([500, 300, 90], 200))
		self.assertEqual((order.other, order.unidentified, order.additional), (70, 0, 1160))
		self.assertEqual(sum(op.loaded for op in ops) + order.loaded_total + order.other, order.additional)
