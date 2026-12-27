"""CO-03 and CO-04: what a cost is, by its account, the cost center it was posted on and the month."""

from unittest.mock import patch

import frappe
from frappe.permissions import add_permission, update_permission_property
from frappe.tests.utils import FrappeTestCase
from frappe.utils import flt

from controlling import classification, install, profitability
from controlling.api.epm_v1 import read_actual
from controlling.classification import ACTIVE, COMPARE, LEGACY, RULE, TABLE, VERSION, Policy
from controlling.controlling.doctype.allocation_run.allocation_run import start
from controlling.controlling.report.cost_classification.cost_classification import execute as compare
from controlling.tests import demo, sales, training

COMPANY, ABBR = "_Test Classification", "TCLS"
FREIGHT, PHONE = f"Freight and Forwarding Charges - {ABBR}", f"Telephone Expenses - {ABBR}"
PARENT = f"Indirect Expenses - {ABBR}"
MONTH = {"from_date": "2026-04-01", "to_date": "2026-04-30"}
OTHER, FREIGHT_COST, SERVICE = "Overhead and Other", "Freight", "Other Cost to Serve"


def center(name):
	return f"{name} - {ABBR}"


def user(name, *roles):
	email = f"{name}@classification.example"
	if not frappe.db.exists("User", email):
		doc = frappe.get_doc(doctype="User", email=email, first_name=name, send_welcome_email=0)
		doc.append_roles(*roles)
		doc.insert()
	return email


class ClassificationCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Company", COMPANY):
			demo.build({"company": COMPANY, "abbr": ABBR, "centers": ["Office", "Selling"], "entries": []})
			for name, parent, group in (
				("Plants", COMPANY, 1),
				("Works", "Plants", 1),
				("Line One", "Works", 0),
				("Line Two", "Works", 0),
				("Yard", "Plants", 0),
			):
				frappe.get_doc(
					doctype="Cost Center",
					cost_center_name=name,
					company=COMPANY,
					is_group=group,
					parent_cost_center=center(parent),
				).insert()
		sales.item("_TC H", stock=0)
		cls.accountant = user("accountant", "Accounts User")
		cls.manager = user("manager", "Accounts Manager")

	def setUp(self):
		frappe.db.savepoint("classification_case")
		frappe.local.request_cache.clear()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="classification_case")
		frappe.clear_document_cache("Company", COMPANY)

	def rules(self, account, *rules):
		"""Put these on the account, as someone with the right to change it does."""
		doc = frappe.get_doc("Account", account)
		doc.set(TABLE, [])
		for rule in rules:
			doc.append(TABLE, {"valid_from": "2026-04-01", "reason": "test", "enabled": 1, **rule})
		doc.save()
		return doc

	def version(self, submit=True):
		doc = frappe.get_doc(doctype=VERSION, company=COMPANY)
		frappe.set_user(self.accountant)
		doc.insert()
		if submit:
			frappe.set_user(self.manager)
			doc = frappe.get_doc(VERSION, doc.name)
			doc.submit()
		frappe.set_user("Administrator")
		return doc

	def mode(self, mode):
		doc = frappe.get_doc("Company", COMPANY)
		doc.controlling_classification_mode = mode
		doc.save()

	def activate(self, *rules, account=FREIGHT):
		if rules:
			self.rules(account, *rules)
		doc = self.version()
		self.mode(ACTIVE)
		return doc

	def of(self, name=None, account=FREIGHT, when="2026-04-10", axis="component"):
		return Policy(COMPANY).of(account, center(name) if name else None, when).get(axis)

	def spend(self, amounts, account="Freight and Forwarding Charges", date="2026-04-10"):
		return demo.journal(COMPANY, date, account, amounts)

	def refused(self, text, call, *args, error=frappe.ValidationError, **kwargs):
		with self.assertRaises(error) as raised:
			call(*args, **kwargs)
		self.assertIn(text, str(raised.exception))
		frappe.clear_messages()


class TestPriority(ClassificationCase):
	"""D01: for each kind of value by itself, the account before the one above it, and the place before the general."""

	def test_place_before_general_before_own_value_before_parent(self):
		frappe.db.set_value("Account", FREIGHT, "controlling_margin_component", "Commission")
		self.rules(
			FREIGHT,
			{"margin_component": SERVICE},
			{"margin_component": OTHER, "cost_center": center("Plants")},
			{"margin_component": "Cost of Goods Sold", "cost_center": center("Works")},
			{"margin_component": FREIGHT_COST, "cost_center": center("Line One")},
		)
		self.rules(PARENT, {"margin_component": "Sales", "cost_center": center("Office")})
		self.version()
		self.mode(ACTIVE)
		found = {name: self.of(name) for name in ("Line One", "Line Two", "Yard", "Office", None)}
		self.assertEqual(
			found,
			{
				"Line One": FREIGHT_COST,
				"Line Two": "Cost of Goods Sold",
				"Yard": OTHER,
				"Office": SERVICE,  # a rule of every center on the account, before the parent's for this one
				None: SERVICE,
			},
		)

	def test_own_value_of_the_account_before_a_rule_of_its_parent(self):
		frappe.db.set_value("Account", FREIGHT, "controlling_margin_component", "Commission")
		self.rules(PARENT, {"margin_component": OTHER, "cost_center": center("Line One")})
		self.version()
		self.mode(ACTIVE)
		self.assertEqual(self.of("Line One"), "Commission")
		self.assertEqual(self.of("Line One", account=PHONE), OTHER)
		self.assertIsNone(self.of("Line Two", account=PHONE))

	def test_each_kind_of_value_is_looked_for_by_itself(self):
		self.activate(
			{"margin_component": FREIGHT_COST, "cost_center": center("Line One")},
			{"cost_behavior": "Variable", "cost_center": center("Works")},
			{"business_code": "SHIP", "business_label": "Shipping"},
		)
		policy = Policy(COMPANY)
		here = policy.of(FREIGHT, center("Line One"), "2026-04-10")
		self.assertEqual(
			(here.component, here.behavior, here.loading_component), (FREIGHT_COST, "Variable", None)
		)
		self.assertEqual(policy.business(FREIGHT, center("Line One"), "2026-04"), ("SHIP", "Shipping"))
		self.assertIn("Nothing", policy.explain(FREIGHT, center("Line One"), "2026-04")["loading_component"])

	def test_never_on_goods_ends_the_search_of_loading_alone(self):
		self.rules(PARENT, {"loading_component": "Electricity", "margin_component": OTHER})
		self.activate({"no_loading": 1, "cost_center": center("Line One")})
		self.assertIsNone(self.of("Line One", axis="loading_component"))
		self.assertEqual(self.of("Line Two", axis="loading_component"), "Electricity")
		self.assertEqual(self.of("Line One"), OTHER)

	def test_validity_by_the_month(self):
		self.activate(
			{"margin_component": FREIGHT_COST, "valid_from": "2026-04-01", "valid_to": "2026-04-30"},
			{"margin_component": SERVICE, "valid_from": "2026-06-01"},
		)
		self.assertEqual(
			[self.of("Yard", when=day) for day in ("2026-03-31", "2026-04-30", "2026-05-01", "2027-01-01")],
			[None, FREIGHT_COST, None, SERVICE],
		)

	def test_a_group_that_moves_and_a_center_with_another_name(self):
		self.activate(
			{"margin_component": FREIGHT_COST, "cost_center": center("Works")},
			{"margin_component": SERVICE, "cost_center": center("Yard")},
		)
		self.assertEqual(self.of("Line One"), FREIGHT_COST)
		doc = frappe.get_doc("Cost Center", center("Line One"))
		doc.parent_cost_center = center(COMPANY)
		doc.save()
		self.assertIsNone(self.of("Line One"))
		self.assertEqual(self.of("Line Two"), FREIGHT_COST)
		frappe.rename_doc("Cost Center", center("Yard"), center("Court"), force=True, show_alert=False)
		self.assertEqual(self.of("Court"), SERVICE)


class TestApproval(ClassificationCase):
	"""D02 and who may decide."""

	def test_two_rules_that_disagree(self):
		self.rules(
			FREIGHT,
			{"margin_component": SERVICE, "cost_center": center("Works")},
			{"margin_component": OTHER, "cost_center": center("Works"), "valid_from": "2026-06-01"},
		)
		doc = self.version(submit=False)
		self.assertEqual(doc.status, "Blocked")
		self.assertIn("Profitability Component", doc.problems)
		self.refused("two rules", doc.submit)
		# one after the other is no conflict, nor is another kind of value
		self.rules(
			FREIGHT,
			{"margin_component": SERVICE, "cost_center": center("Works"), "valid_to": "2026-05-31"},
			{"margin_component": OTHER, "cost_center": center("Works"), "valid_from": "2026-06-01"},
			{"cost_behavior": "Fixed", "cost_center": center("Works")},
		)
		self.assertEqual(self.version(submit=False).status, "Preview")

	def test_the_same_rule_twice(self):
		same = {"margin_component": SERVICE, "cost_center": center("Works")}
		self.refused("repeats", self.rules, FREIGHT, same, same)
		doc = self.rules(FREIGHT, same)
		row = frappe.copy_doc(doc.get(TABLE)[0])
		row.db_insert()  # as an import of another version might have left it
		version = self.version(submit=False)
		self.assertEqual((version.status, version.problems), ("Preview", ""))
		self.assertIn("counts once", version.notes)

	def test_what_a_rule_may_not_say(self):
		for text, rule in (
			("first day", {"margin_component": OTHER, "valid_from": "2026-04-10"}),
			("last day", {"margin_component": OTHER, "valid_to": "2026-05-10"}),
			("ends before", {"margin_component": OTHER, "valid_to": "2026-03-31"}),
			("says nothing", {}),
			("no component", {"loading_component": "Rent", "no_loading": 1}),
			("say why", {"margin_component": OTHER, "reason": " "}),
			("needs its code", {"business_label": "X", "margin_component": OTHER}),
		):
			with self.subTest(text):
				self.refused(text, self.rules, FREIGHT, rule)
		self.refused("expense account", self.rules, f"Sales - {ABBR}", {"cost_behavior": "Fixed"})
		self.refused("profit and loss", self.rules, f"Cash - {ABBR}", {"margin_component": OTHER})
		demo_company = frappe.db.get_value("Company", {"name": ("!=", COMPANY)})
		foreign = frappe.db.get_value("Cost Center", {"company": demo_company, "is_group": 0})
		if foreign:
			self.refused(
				"not a cost center of",
				self.rules,
				FREIGHT,
				{"margin_component": OTHER, "cost_center": foreign},
			)

	def test_one_code_has_one_label(self):
		self.rules(FREIGHT, {"business_code": "A", "business_label": "One"})
		self.rules(PHONE, {"business_code": "A", "business_label": "Two"})
		self.assertIn("more than one label", self.version(submit=False).problems)

	def test_a_draft_changes_nothing_in_force(self):
		self.activate({"margin_component": FREIGHT_COST})
		self.rules(FREIGHT, {"margin_component": SERVICE})
		draft = self.version(submit=False)
		self.assertIn("New", draft.changes)
		self.assertFalse(Policy(frappe.db.get_value("Company", {"name": ("!=", COMPANY)})).active)
		self.assertEqual(self.of("Yard"), FREIGHT_COST)
		# the account's own value waits for an approval too
		frappe.db.set_value("Account", PHONE, "controlling_margin_component", OTHER)
		self.assertIsNone(self.of("Yard", account=PHONE))
		frappe.set_user(self.manager)
		draft = frappe.get_doc(VERSION, draft.name)
		self.refused("changed since this preview", draft.submit)
		frappe.set_user("Administrator")
		self.version()
		self.assertEqual((self.of("Yard"), self.of("Yard", account=PHONE)), (SERVICE, OTHER))

	def test_a_conflict_after_the_preview(self):
		self.rules(FREIGHT, {"margin_component": SERVICE})
		draft = self.version(submit=False)
		doc = frappe.get_doc("Account", FREIGHT)
		doc.append(
			TABLE, {"valid_from": "2026-05-01", "margin_component": OTHER, "enabled": 1, "reason": "late"}
		)
		doc.save()
		frappe.set_user(self.manager)
		self.refused("changed since this preview", frappe.get_doc(VERSION, draft.name).submit)

	def test_another_version_approved_meanwhile(self):
		self.rules(FREIGHT, {"margin_component": SERVICE})
		first, second = self.version(submit=False), self.version(submit=False)
		frappe.set_user(self.manager)
		frappe.get_doc(VERSION, first.name).submit()
		self.refused("changed since this preview", frappe.get_doc(VERSION, second.name).submit)

	def test_who_writes_does_not_approve(self):
		self.rules(FREIGHT, {"margin_component": SERVICE})  # Administrator wrote it
		doc = self.version(submit=False)
		self.refused("You wrote", frappe.get_doc(VERSION, doc.name).submit)
		frappe.set_user(self.accountant)
		self.refused("", frappe.get_doc(VERSION, doc.name).submit, error=frappe.PermissionError)
		mine = frappe.get_doc(doctype=VERSION, company=COMPANY)
		frappe.set_user(self.manager)
		mine.insert()
		self.refused("someone else must approve", mine.submit)

	def test_rules_without_the_right_to_change_accounts(self):
		"""A role that may prepare a version and only read the chart of accounts."""
		role = "_TC Classifier"
		frappe.get_doc(doctype="Role", role_name=role).insert(ignore_if_duplicate=True)
		self.addCleanup(frappe.clear_cache)
		for doctype, rights in (("Account", ()), (VERSION, ("write", "create")), ("Company", ())):
			add_permission(doctype, role)
			for right in rights:
				update_permission_property(doctype, role, 0, right, 1)
		classifier, auditor = user("classifier", role), user("auditor", "Auditor")
		frappe.set_user(classifier)
		self.assertFalse(frappe.has_permission("Account", "write"))
		now = classification.rules_on(FREIGHT)
		rule = {"valid_from": "2026-04-01", "margin_component": SERVICE, "reason": "agreed", "enabled": 1}
		saved = classification.save_rules(
			FREIGHT,
			frappe.as_json([{**rule, "prepared_by": "Administrator", "account_company": "x"}]),
			now["seen"],
		)
		(row,) = saved["rules"]
		self.assertEqual(
			(row["prepared_by"], row["account_company"], row["account"]), (classifier, COMPANY, FREIGHT)
		)
		self.refused("meanwhile", classification.save_rules, FREIGHT, "[]", now["seen"])
		changed = classification.save_rules(
			FREIGHT, frappe.as_json([{**row, "valid_to": "2026-05-31"}]), saved["seen"]
		)
		self.assertEqual((len(changed["rules"]), changed["rules"][0]["name"]), (1, row["name"]))
		self.refused(
			"says nothing",
			classification.save_rules,
			FREIGHT,
			frappe.as_json([{"valid_from": "2026-04-01", "reason": "x", "enabled": 1}]),
			changed["seen"],
		)
		self.assertEqual(classification.save_rules(FREIGHT, "[]", changed["seen"])["rules"], [])
		frappe.set_user(auditor)
		self.refused("", classification.save_rules, FREIGHT, "[]", "", error=frappe.PermissionError)

	def test_the_chart_of_accounts_gives_no_right_to_rules(self):
		frappe.db.delete("Custom DocPerm", {"parent": VERSION})
		doc = frappe.get_doc("Account", FREIGHT)
		doc.append(
			TABLE, {"valid_from": "2026-04-01", "margin_component": OTHER, "enabled": 1, "reason": "r"}
		)
		frappe.set_user(self.manager)
		has = frappe.has_permission
		with patch.object(
			classification.frappe,
			"has_permission",
			side_effect=lambda doctype, *a, **kw: doctype != VERSION and has(doctype, *a, **kw),
		):
			self.refused("may not write classification rules", doc.save, error=frappe.PermissionError)
			plain = frappe.get_doc("Account", FREIGHT)
			plain.save()  # the rest of the account is theirs to change

	def test_the_server_says_who_wrote_a_rule(self):
		doc = self.rules(FREIGHT, {"margin_component": OTHER, "prepared_by": self.manager})
		self.assertEqual(doc.get(TABLE)[0].prepared_by, "Administrator")
		doc = frappe.get_doc("Account", FREIGHT)
		doc.get(TABLE)[0].prepared_by = self.manager
		doc.save()
		self.assertEqual(doc.get(TABLE)[0].prepared_by, "Administrator")

	def test_the_modes(self):
		self.refused("Approve a", self.mode, ACTIVE)
		self.rules(FREIGHT, {"margin_component": SERVICE})
		doc = self.version()
		self.assertIsNone(self.of("Yard"))  # Legacy
		self.mode(COMPARE)
		self.assertIsNone(self.of("Yard"))
		self.mode(ACTIVE)
		self.assertEqual(self.of("Yard"), SERVICE)
		self.refused("in force", frappe.get_doc(VERSION, doc.name).cancel)
		self.mode(LEGACY)
		self.assertIsNone(self.of("Yard"))
		frappe.get_doc(VERSION, doc.name).cancel()
		self.refused("Approve a", self.mode, ACTIVE)

	def test_a_cancelled_version_gives_way_to_the_one_before(self):
		self.rules(FREIGHT, {"margin_component": SERVICE})
		first = self.version()
		self.rules(FREIGHT, {"margin_component": OTHER})
		second = self.version()
		self.assertEqual(frappe.db.get_value(VERSION, first.name, "status"), "Replaced")
		frappe.get_doc(VERSION, second.name).cancel()
		self.assertEqual(classification.in_force(COMPANY), first.name)
		self.assertEqual(frappe.db.get_value(VERSION, first.name, "status"), "In Force")


class TestCompanies(FrappeTestCase):
	"""ERPNext copies a new account of a parent company to its children with all its rows."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.parent, cls.child = "_Test Class Parent", "_Test Class Child"
		if not frappe.db.exists("Company", cls.parent):
			for name, abbr, more in (
				(cls.parent, "TCPA", {"is_group": 1}),
				(
					cls.child,
					"TCCH",
					{
						"parent_company": cls.parent,
						"create_chart_of_accounts_based_on": "Existing Company",
						"existing_company": cls.parent,
					},
				),
			):
				frappe.get_doc(
					doctype="Company",
					company_name=name,
					abbr=abbr,
					default_currency="EGP",
					country="Egypt",
					chart_of_accounts="Standard",
					**more,
				).insert()

	def test_rules_stay_with_their_company(self):
		frappe.flags.ignore_root_company_validation = (
			False  # a new company leaves it on for the rest of the request
		)
		account = frappe.get_doc(
			doctype="Account",
			account_name="_TC Research",
			company=self.parent,
			parent_account="Indirect Expenses - TCPA",
			controlling_cost_behavior="Fixed",
		)
		account.append(
			TABLE,
			{
				"cost_center": "Main - TCPA",
				"valid_from": "2026-04-01",
				"margin_component": OTHER,
				"enabled": 1,
				"reason": "r",
			},
		)
		account.insert()
		self.assertEqual([row.account_company for row in account.get(TABLE)], [self.parent])
		copy = frappe.get_doc("Account", "_TC Research - TCCH")
		self.assertEqual((copy.company, copy.get(TABLE)), (self.child, []))
		self.assertEqual(frappe.get_all(RULE, {"parent": copy.name}), [])
		# the standard synchronisation still works, and leaves the child's own rules
		copy.append(
			TABLE,
			{
				"cost_center": "Main - TCCH",
				"valid_from": "2026-04-01",
				"cost_behavior": "Variable",
				"enabled": 1,
				"reason": "r",
			},
		)
		copy.save()
		account.reload()
		account.balance_must_be = "Debit"
		account.save()
		copy.reload()
		self.assertEqual(copy.balance_must_be, "Debit")
		self.assertEqual([row.cost_center for row in copy.get(TABLE)], ["Main - TCCH"])
		copy.append(TABLE, {**account.get(TABLE)[0].as_dict(), "name": None})
		with self.assertRaises(frappe.ValidationError):
			copy.save()


class TestReaders(ClassificationCase):
	"""One account, two cost centers, two meanings, in every reader."""

	def cycle(self, *segments, targets):
		doc = frappe.get_doc(
			doctype="Allocation Cycle",
			title="C",
			company=COMPANY,
			valid_from="2026-01-01",
			segments=[],
			targets=targets,
		)
		for i, segment in enumerate(segments, 1):
			doc.append(
				"segments",
				{
					"sequence": i,
					"title": f"Step {i}",
					"source_type": "Cost Center",
					"method": "Fixed Weight",
					"target_type": "Item",
					"take_from": "Ledger",
					"source_percent": 100,
					**segment,
				},
			)
		doc.insert()
		frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 0)
		doc.submit()
		frappe.db.set_value("Company", COMPANY, "controlling_separate_approver", 1)
		return doc

	def components(self):
		parts = profitability.posted(frappe._dict(company=COMPANY, **MONTH)).parts
		out = {}
		for part in parts:
			key = part.origin_cost_center or part.cost_center, part.component, "run" if part.run else "ledger"
			out[key] = flt(out.get(key, 0) + part.amount, 2)
		return {k: v for k, v in out.items() if v}

	def test_the_ledger_by_center(self):
		self.activate(
			{"margin_component": FREIGHT_COST, "cost_center": center("Selling")},
			{"margin_component": OTHER, "cost_center": center("Plants")},
		)
		self.spend({"Selling": 300, "Line One": 200, "Office": 100})
		self.assertEqual(
			{key[0]: key[1] for key in self.components()},
			{
				center("Selling"): FREIGHT_COST,
				center("Line One"): OTHER,
				center("Office"): profitability.OTHER,
			},
		)

	def test_what_a_run_gave_is_what_it_was_where_it_came_from(self):
		self.activate(
			{"margin_component": FREIGHT_COST, "cost_center": center("Selling")},
			{"margin_component": "Commission", "cost_center": center("Line One")},
		)
		self.spend({"Selling": 300})
		cycle = self.cycle(
			{"source": center("Selling"), "target_type": "Cost Center"},
			targets=[{"sequence": 1, "target_type": "Cost Center", "target": center("Line One"), "value": 1}],
		)
		run = frappe.get_doc("Allocation Run", start(cycle.name, **MONTH))
		self.approve(run)
		self.assertEqual({key[1] for key in self.components()}, {FREIGHT_COST})
		return run

	def approve(self, run):
		frappe.set_user(self.manager)
		run = frappe.get_doc("Allocation Run", run.name)
		run.submit()
		frappe.set_user("Administrator")
		return run

	def test_an_approved_run_keeps_what_it_read(self):
		self.test_what_a_run_gave_is_what_it_was_where_it_came_from()
		run = frappe.get_doc("Allocation Run", {"company": COMPANY, "docstatus": 1})
		self.rules(FREIGHT, {"margin_component": SERVICE})
		self.version()
		self.spend({"Yard": 50})
		found = self.components()
		self.assertEqual(found[center("Yard"), SERVICE, "ledger"], 50)
		self.assertEqual({key[1] for key in found if key[0] == center("Selling")}, {FREIGHT_COST})
		self.assertIn(run.name, Policy(COMPANY).explain(FREIGHT, center("Selling"), "2026-04")["component"])
		self.assertEqual(self.of("Selling", when="2026-05-10"), SERVICE)
		frappe.rename_doc(
			"Cost Center", center("Selling"), center("Sales Team"), force=True, show_alert=False
		)
		frappe.rename_doc("Account", FREIGHT, f"Freight Out - {ABBR}", force=True, show_alert=False)
		self.assertEqual(self.of("Sales Team", account=f"Freight Out - {ABBR}"), FREIGHT_COST)
		self.assertEqual(
			{key[1] for key in self.components() if key[0] == center("Sales Team")}, {FREIGHT_COST}
		)
		run.reload()
		run.cancel()
		self.assertEqual(self.of("Sales Team", account=f"Freight Out - {ABBR}"), SERVICE)

	def test_a_preview_of_other_rules(self):
		self.activate({"margin_component": FREIGHT_COST})
		self.spend({"Selling": 300})
		cycle = self.cycle(
			{"source": center("Selling"), "target_type": "Cost Center"},
			targets=[{"sequence": 1, "target_type": "Cost Center", "target": center("Line One"), "value": 1}],
		)
		run = frappe.get_doc("Allocation Run", start(cycle.name, **MONTH))
		self.rules(FREIGHT, {"margin_component": SERVICE})
		self.version()
		frappe.set_user(self.manager)
		self.refused("changed since this preview", frappe.get_doc("Allocation Run", run.name).submit)

	def test_a_run_over_a_change(self):
		"""What a run gives is dated at its end, so its months may not differ."""
		self.activate({"margin_component": FREIGHT_COST, "valid_from": "2026-05-01"})
		self.spend({"Selling": 300})
		self.spend({"Selling": 300}, date="2026-05-10")
		cycle = self.cycle(
			{"source": center("Selling"), "target_type": "Cost Center"},
			targets=[{"sequence": 1, "target_type": "Cost Center", "target": center("Line One"), "value": 1}],
		)
		run = frappe.get_doc("Allocation Run", start(cycle.name, "2026-04-01", "2026-05-31"))
		self.assertEqual(run.status, "Blocked")
		self.assertIn("one by one", run.problems)
		self.assertEqual(frappe.get_doc("Allocation Run", start(cycle.name, **MONTH)).status, "Preview")

	def test_compare_shows_and_changes_nothing(self):
		self.spend({"Selling": 300, "Line One": 200})
		before = self.components()
		self.rules(FREIGHT, {"margin_component": FREIGHT_COST, "cost_center": center("Works")})
		filters = {"company": COMPANY, **MONTH, "rules": "Being Prepared"}
		rows = {row["cost_center"]: row for row in compare(filters)[1]}
		self.assertEqual(
			[(rows[center(c)]["component"], rows[center(c)]["status"]) for c in ("Line One", "Selling")],
			[(FREIGHT_COST, "Different"), (None, "Not Classified")],
		)
		self.assertIn(center("Works"), rows[center("Line One")]["component_why"])
		self.assertEqual(compare({**filters, "rules": "In Force"})[1], [])
		self.version()
		self.mode(COMPARE)
		rows = compare({**filters, "rules": "In Force", "only_differences": 1})[1]
		self.assertEqual([(row["cost_center"], row["amount"]) for row in rows], [(center("Line One"), 200)])
		self.assertEqual(self.components(), before)

	def test_the_books_and_the_queries(self):
		self.activate({"margin_component": FREIGHT_COST, "cost_center": center("Works")})
		self.spend({name: 10 for name in ("Line One", "Line Two", "Yard", "Office", "Selling")})
		before = demo.books(COMPANY)
		policy = Policy(COMPANY)
		with patch.object(frappe.db, "sql", side_effect=AssertionError("a query for a line")):
			for name in ("Line One", "Line Two", "Yard", "Office", "Selling"):
				policy.of(FREIGHT, center(name), "2026-04-10")
		compare({"company": COMPANY, **MONTH, "rules": "In Force"})
		self.assertEqual(demo.books(COMPANY), before)


class TestFields(FrappeTestCase):
	"""The fields are added once, and what the site did to them stays. A new column commits, so these work on a field of
	their own and take it away again."""

	name = "ToDo-controlling_test_kind"

	def setUp(self):
		fields = {
			"ToDo": [
				{
					"fieldname": "controlling_test_kind",
					"label": "Kind",
					"fieldtype": "Select",
					"options": "\nOne\nTwo",
					"insert_after": "status",
					"description": "New text",
				}
			]
		}
		change = patch.object(install, "CUSTOM_FIELDS", fields)
		change.start()
		self.addCleanup(frappe.clear_cache, doctype="ToDo")
		self.addCleanup(change.stop)
		self.addCleanup(frappe.delete_doc_if_exists, "Custom Field", self.name, force=True)

	def test_sync_twice_and_keep_what_the_site_changed(self):
		install.sync_custom_fields()
		doc = frappe.get_doc("Custom Field", self.name)
		doc.update(
			{"label": "Our Label", "options": "\nTwo\nMine", "hidden": 1, "description": "Old text"}
		).save()
		install.sync_custom_fields()
		install.sync_custom_fields()
		doc.reload()
		self.assertEqual(
			(doc.label, doc.options, doc.hidden, doc.description),
			("Our Label", "\nTwo\nMine\nOne", 1, "New text"),
		)
		install.remove_custom_fields()
		self.assertFalse(frappe.db.exists("Custom Field", self.name))

	def test_a_field_of_that_name_that_is_not_ours(self):
		frappe.get_doc(
			doctype="Custom Field",
			dt="ToDo",
			fieldname="controlling_test_kind",
			label="Theirs",
			fieldtype="Data",
		).insert()
		install.sync_custom_fields()
		install.remove_custom_fields()
		self.assertEqual(
			frappe.db.get_value("Custom Field", self.name, ["label", "fieldtype"]), ("Theirs", "Data")
		)
		self.assertTrue(frappe.db.exists("Error Log", {"method": ("like", f"%{self.name}%")}))

	def test_an_account_can_be_saved_where_the_table_is_another_field(self):
		doc = frappe.get_doc("Account", {"report_type": "Profit and Loss", "is_group": 0})
		with patch.object(classification, "has_table", return_value=False):
			doc.save()
			self.assertEqual(classification.rules_on(doc.name)["rules"], [])
			with self.assertRaises(frappe.ValidationError):
				classification.save_rules(doc.name, "[]", "")

	def test_a_company_starts_in_legacy(self):
		self.assertEqual(frappe.get_meta("Company").get_field(classification.MODE).default, LEGACY)


class TestSameFigures(FrappeTestCase):
	"""January by the specification, read three ways: by the values of the accounts, by a version of the same values, and
	by rules of the cost centers with the accounts emptied."""

	company, abbr = "_Test Class Month", "TCLM"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.month = training.Month(cls.company, cls.abbr, "_TK ").build()
		cls.month.prove(*cls.month.entries.values())
		run = frappe.get_doc("Allocation Run", start(cls.month.administer().name, **training.JAN))
		run.submit()

	def setUp(self):
		frappe.db.savepoint("same_figures")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="same_figures")
		frappe.clear_document_cache("Company", self.company)

	def figures(self):
		filters = {"company": self.company, **training.JAN}
		actual = read_actual(
			self.company, training.JAN["from_date"], training.JAN["to_date"], components=True
		)
		out = {"actual": actual["rows"], "status": actual["status"], "fingerprint": actual["fingerprint"]}
		for name in (
			"Sales Profitability",
			"Cost After Allocation",
			"Production Cost",
			"Advanced Profitability Statement",
		):
			report = frappe.get_doc("Report", name).execute_script_report(frappe._dict(filters))
			out[name] = frappe.as_json([list(report)[1], report[3:] if len(report) > 3 else None])
		return out

	def approve(self):
		doc = frappe.get_doc(doctype=VERSION, company=self.company).insert()
		doc.submit()
		frappe.db.set_value("Company", self.company, classification.MODE, ACTIVE)
		frappe.clear_document_cache("Company", self.company)
		return doc

	def test_the_same_answers(self):
		legacy = self.figures()
		self.assertEqual(legacy["status"], "COMPLETE")
		version = self.approve()
		self.assertEqual(self.figures(), legacy)
		self.assertEqual(
			read_actual(self.company, *training.JAN.values())["classification_version"], version.name
		)
		frappe.db.set_value("Company", self.company, classification.MODE, LEGACY)
		frappe.get_doc(VERSION, version.name).cancel()
		for name in (*self.month.conversion, *self.month.serving):
			loads = name in self.month.conversion
			account = frappe.get_doc("Account", self.month.account(name))
			field, own = (
				("loading_component", "controlling_loading_component")
				if loads
				else ("margin_component", "controlling_margin_component")
			)
			account.append(
				TABLE,
				{
					field: account.get(own),
					"cost_center": self.month.center("1001" if loads else "3001"),
					"valid_from": "2027-01-01",
					"valid_to": "2027-01-31",
					"reason": "By center",
					"enabled": 1,
				},
			)
			account.set(own, None)
			account.save()
		self.approve()
		self.assertEqual(self.figures(), legacy)

	def test_two_departments_of_one_account(self):
		"""The wages of the factory go on goods, those of the freight department do not, and are cost to serve."""
		doc = frappe.get_doc("Account", self.month.account("Labour"))
		doc.append(
			TABLE,
			{
				"cost_center": self.month.center("3001"),
				"valid_from": "2027-01-01",
				"no_loading": 1,
				"margin_component": SERVICE,
				"reason": "Loading the trucks",
				"enabled": 1,
			},
		)
		doc.save()
		self.approve()
		self.month.journal("Labour", "3001", 700)
		rows = {}
		filters = frappe._dict(company=self.company, **training.JAN)
		for part in profitability.posted(filters).parts:
			if part.account == self.month.account("Labour"):
				rows[part.cost_center] = part.component
		self.assertEqual(rows[self.month.center("3001")], SERVICE)
		self.assertNotEqual(rows[self.month.center("1001")], SERVICE)
		policy = Policy(self.company)
		self.assertIsNone(
			policy.of(self.month.account("Labour"), self.month.center("3001"), "2027-01-10").loading_component
		)
