"""The customers and items a user may see, where Frappe does not look for them.

A User Permission filters a document by its own link fields. A run, a cycle or a reading names customers and items in its
tables, or through a dynamic link; a ledger line or a cost link names only the customer's document. The rows of a table
can also be asked for without their document. Used by the hooks permission_query_conditions and has_permission, so
lists, exports, prints and the API follow the same rule.

Some limits are on what no figure here names. A smaller figure cannot be made from a total, so such a user is refused."""

import frappe
from frappe import _
from frappe.model.db_query import DatabaseQuery
from frappe.permissions import get_user_permissions

LINE = "Management Accounting Line Item"
# documents that name customers and items in their tables
WITH_TABLES = (
	"Allocation Cycle",
	"Allocation Run",
	"Key Figure Reading",
	"Monthly Cost Allocation",
	"Loading Evidence",
)
# any row counts for a user of some customers: the notes of a run that divides cost among customers also tell what the others bought
OF_CUSTOMERS = "Allocation Run Customer Share"
# tables that are asked for by themselves: the documents they are in
TABLES = {
	"Allocation Segment": ("Allocation Cycle",),
	"Allocation Segment Target": ("Allocation Cycle",),
	"Allocation Run Segment": ("Allocation Run",),
	"Allocation Run Share": ("Allocation Run",),
	OF_CUSTOMERS: ("Allocation Run",),
	"Key Figure Reading Value": ("Key Figure Reading",),
	"Controlling Component Source": ("Controlling Cost Component",),
	"Loading Evidence Row": ("Loading Evidence",),
	"Monthly Allocation Source": ("Monthly Cost Allocation",),
	"Monthly Allocation Detail": ("Monthly Cost Allocation",),
	"Monthly Allocation Retention": ("Monthly Cost Allocation",),
	"Monthly Allocation Document": ("Monthly Cost Allocation",),
	"Monthly Allocation Check": ("Monthly Cost Allocation",),
	"Controlling Classification Rule": ("Controlling Classification Version", "Account"),
}
# of the goods, the customers and the ledger of a whole company, in tables, notes and messages: a part of it cannot be shown
WHOLE = ("Production Cost Settlement", "Production Settlement Policy", "Production Settlement Line")
TABLES.update(
	{
		"Production Settlement Policy Source": (WHOLE[1],),
		**{
			f"Production Settlement {name}": (WHOLE[0],)
			for name in ("Source", "Basis", "Receipt", "Balance", "Document", "Claim")
		},
	}
)
DOCUMENTS = {"Sales Invoice": "customer", "Delivery Note": "customer", "Shipment": "delivery_customer"}
# {master: ((what limits it, its column),)}
MASTERS = {
	"Customer": (("Customer", "name"), ("Customer Group", "customer_group"), ("Territory", "territory")),
	"Item": (("Item", "name"), ("Item Group", "item_group"), ("Brand", "brand")),
}
OF_SALES = {
	"Customer": "customer",
	"Customer Group": "customer_group",
	"Territory": "territory",
	"Item": "item_code",
	"Item Group": "item_group",
	"Brand": "brand",
	"Sales Channel": "sales_channel",
}


def names(found, doctype, *used_in):
	"""The names of the doctype the user is limited to, in the documents figures are read from; empty without a limit."""
	return {
		d.doc
		for d in found.get(doctype, [])
		if d.applicable_for in (None, "", "Sales Invoice", "Delivery Note", *used_in)
	}


def permitted(user=None):
	"""{dimension: names} the user is limited to. The ledger has no customer or item, so it cannot filter them."""
	found = get_user_permissions(user or frappe.session.user)
	return {field: own for doctype, field in OF_SALES.items() if (own := names(found, doctype))}


def unnamed(user=None, ledger=False):
	"""DocTypes that limit the user and that no figure names: whoever sold, or a party other than a customer. ledger:
	also those a line of the ledger does not name, though a sale does. Not an employee: ERPNext limits the user of
	every employee to their own record, which is about their personal data and not about the accounts."""
	found = get_user_permissions(user or frappe.session.user)
	if not found:
		return []
	kinds = {"Sales Person", *frappe.get_all("Party Type", pluck="name")} - {"Customer", "Employee"}
	if ledger:
		kinds |= {"Item", "Item Group", "Brand", "Sales Channel"}
	return sorted(kind for kind in kinds if names(found, kind, "GL Entry"))


def refuse_unnamed(ledger=False):
	found = unnamed(ledger=ledger)
	if not found:
		return
	limits = ", ".join(_(doctype) for doctype in found)
	if set(found) <= OF_SALES.keys():
		frappe.throw(
			_(
				"The ledger does not name what your access is limited by: {0}. Its totals are of all of them, so they are not shown. Sales Profitability shows your part."
			).format(limits),
			frappe.PermissionError,
		)
	frappe.throw(
		_("These figures do not name what your access is limited by: {0}. They are not shown.").format(
			limits
		),
		frappe.PermissionError,
	)


def listed(values):
	return f"({', '.join(frappe.db.escape(value, percent=False) for value in sorted(values))})"


def master(kind, user=None):
	"""The query of the customers or items the user is limited to, by their group, territory or brand of today; None
	without a limit."""
	found = get_user_permissions(user or frappe.session.user)
	where = [
		f"`{column}` in {listed(own)}" for doctype, column in MASTERS[kind] if (own := names(found, doctype))
	]
	return f"(select name from `tab{kind}` where {' and '.join(where)})" if where else None


def customers(user=None):
	return master("Customer", user)


def items(user=None):
	return master("Item", user)


class Limits:
	"""What the user is limited to, as conditions on the fields of a table."""

	def __init__(self, user, doctype):
		found = get_user_permissions(user or frappe.session.user)
		self.own = {kind: query for kind in MASTERS if (query := master(kind, user))}
		for kind in found:
			# as Frappe reads the links of a document and of its rows
			if kind not in self.own and (allowed := names(found, kind, doctype)):
				self.own[kind] = listed(allowed)
		# a group of customers or items is a total of others, unless the limit is that group
		self.totals = [
			group
			for kind, limits in MASTERS.items()
			for group, _column in limits[1:]
			if kind in self.own and group not in self.own
		]

	def hides(self, table, alias):
		"""The condition of a row of the table that names what the user may not see; None when it can name nothing of it."""
		out = []
		for field in frappe.get_meta(table).fields:
			column = f"{alias}.`{field.fieldname}`"
			if field.fieldtype == "Link" and field.options in self.own and not field.ignore_user_permissions:
				out.append(is_hidden(self.own[field.options], column))
			elif field.fieldtype == "Dynamic Link":
				out += self.hides_target(f"{alias}.`{field.options}`", column)
		return " or ".join(out)

	def hides_target(self, kind, name):
		out = [
			f"(ifnull({kind}, '') = {frappe.db.escape(doctype)} and {is_hidden(own, name)})"
			for doctype, own in self.own.items()
		]
		if self.totals:
			out.append(f"ifnull({kind}, '') in {listed(self.totals)}")
		return out


def is_hidden(own, name):
	return f"(ifnull({name}, '') != '' and {name} not in {own})"


def is_hidden_document(own, kind, name):
	return " or ".join(
		f"(ifnull({kind}, '') = '{doctype}' and ifnull({name}, '') in "
		f"(select name from `tab{doctype}` where {is_hidden(own, field)}))"
		for doctype, field in DOCUMENTS.items()
	)


def is_hidden_voucher(own):
	"""Of a line of `tabGL Entry`: its document is of a customer the user may not see, or posts to one."""
	line = "`tabGL Entry`"
	return f"""({is_hidden_document(own, f"{line}.voucher_type", f"{line}.voucher_no")}
		or ({line}.voucher_type, {line}.voucher_no) in (select p.voucher_type, p.voucher_no from `tabGL Entry` p
			where p.party_type = 'Customer' and {is_hidden(own, "p.party")}))"""


def limits_of_whole(user=None):
	"""What the user is limited to that a settlement of production cost names. Company is not of it: a settlement is of one."""
	found = get_user_permissions(user or frappe.session.user)
	kinds = {*OF_SALES, "Warehouse", "Batch", "Account", "Cost Center"}
	used = (*WHOLE, "GL Entry", "Stock Ledger Entry", "Stock Reconciliation")
	return sorted({kind for kind in kinds if names(found, kind, *used)} | {*unnamed(user)})


def query_conditions(user=None, doctype=None):
	if doctype in TABLES:
		return rows_of_documents(user, doctype)
	if doctype in WHOLE:
		return "1=0" if limits_of_whole(user) else ""
	limits = Limits(user, doctype)
	if not limits.own:
		return ""
	table = f"`tab{doctype}`"
	if doctype == LINE:
		# its other links are of the moment it was written, and Frappe looks at those it should
		hidden = [
			*limits.hides_target(f"{table}.holder_type", f"{table}.holder"),
			*([is_hidden(own, f"{table}.customer")] if (own := limits.own.get("Customer")) else []),
		]
	elif doctype == "Sales Cost Link":
		own = limits.own.get("Customer")
		hidden = [is_hidden_document(own, f"{table}.target_type", f"{table}.target")] if own else []
	else:
		hidden = []
		for field in frappe.get_meta(doctype).get_table_fields():
			condition = limits.hides(field.options, "t")
			if field.options == OF_CUSTOMERS and "Customer" in limits.own:
				condition = "1=1"
			if condition:
				hidden.append(
					f"exists (select 1 from `tab{field.options}` t where t.parent = {table}.name"
					f" and t.parenttype = {frappe.db.escape(doctype)} and ({condition}))"
				)
	return f"not ({' or '.join(hidden)})" if hidden else ""


def rows_of_documents(user, table):
	"""The rows of the documents the user may list, with their User Permissions: Frappe checks only the role."""
	user = user or frappe.session.user
	if user == "Administrator":
		return ""
	seen = []
	for parent in TABLES[table]:
		if not frappe.has_permission(parent, "read", user=user):
			continue
		own = DatabaseQuery(parent, user=user).build_match_conditions()
		row = f"`tab{table}`"
		seen.append(
			f"({row}.parenttype = {frappe.db.escape(parent)}"
			+ (f" and {row}.parent in (select `name` from `tab{parent}` where {own})" if own else "")
			+ ")"
		)
	return f"({' or '.join(seen)})" if seen else "1=0"


def has_permission(doc, user=None):
	"""False for a stored document the lists leave out; None lets Frappe decide."""
	condition = query_conditions(user, doc.doctype)
	if condition and frappe.db.sql(
		f"select name from `tab{doc.doctype}` where name = {frappe.db.escape(doc.name or '', percent=False)} and not ({condition})"
	):
		return False


# results that were made before they are asked for


def is_ours(report):
	report = frappe.get_cached_value("Report", report, ["module", "reference_report"], as_dict=True) or {}
	return report.get("module") == "Controlling" or bool(
		report.get("reference_report") and is_ours(report["reference_report"])
	)


def is_limited(user):
	"""Whether anything the reports read, or their totals are made of, is limited for the user."""
	kinds = (
		{f.options for f in frappe.get_meta("GL Entry").get_link_fields()} | OF_SALES.keys() | {"Warehouse"}
	)
	return bool(kinds & get_user_permissions(user).keys()) or bool(unnamed(user))


def may_open(prepared, user=None):
	"""The result of another person has what that person may see. A user with any limit has to make their own, and one
	of their own from before the limit is marked as outdated."""
	user = user or frappe.session.user
	return (prepared.owner == user and prepared.status != "Error") or (
		not is_limited(user) and frappe.has_permission("GL Entry", "read", user=user)
	)


def prepared_report_permission(doc, ptype=None, user=None):
	if doc.report_name and is_ours(doc.report_name) and not may_open(doc, user):
		return False


def check_prepared(report, filters):
	"""Frappe 15 up to some release gives a prepared result to whoever knows its name, without looking at the person."""
	filters = frappe.parse_json(filters) if isinstance(filters, str) else filters
	name = filters.get("prepared_report_name") if isinstance(filters, dict) else None
	if not name:
		return
	prepared = frappe.db.get_value("Prepared Report", name, ["owner", "report_name", "status"], as_dict=True)
	if prepared and is_ours(prepared.report_name) and not may_open(prepared):
		frappe.throw(
			_(
				"This result was prepared for another access than yours of today, which is limited. Run the report again."
			),
			frappe.PermissionError,
		)


def limits_changed(doc, method=None):
	"""User Permission: what was prepared for the user before is not shown again."""
	for user in {doc.user, (doc.get_doc_before_save() or doc).user}:
		for prepared in frappe.get_all(
			"Prepared Report", {"owner": user, "status": "Completed"}, ["name", "report_name"]
		):
			if is_ours(prepared.report_name):
				frappe.db.set_value(
					"Prepared Report",
					prepared.name,
					{
						"status": "Error",
						"error_message": _("Outdated: the access of the user changed. Run it again."),
					},
					update_modified=False,
				)
