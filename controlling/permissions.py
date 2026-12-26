"""The customers a user may see, where Frappe does not look for them.

A User Permission filters a document by its own link fields. A run, a cycle or a reading names customers in its tables,
or through a dynamic link; a ledger line or a cost link names only the customer's document. Used by the hooks
permission_query_conditions and has_permission, so lists, exports, prints and the API follow the same rule."""

import frappe
from frappe.permissions import get_user_permissions

LINE = "Management Accounting Line Item"
# (table, field of the kind, field of the name). No kind: a customer. No name: any row counts, for the notes of a run that divides cost
# among customers also tell what the others bought.
TABLES = {
	"Allocation Cycle": (
		("Allocation Segment", "source_type", "source"),
		("Allocation Segment Target", "target_type", "target"),
	),
	"Key Figure Reading": (
		("Key Figure Reading Value", "target_type", "target"),
		("Key Figure Reading Value", None, "customer"),
	),
	"Monthly Cost Allocation": (("Monthly Allocation Detail", None, "customer"),),
	"Allocation Run": (
		("Allocation Run Segment", "source_type", "source"),
		("Allocation Run Share", "target_type", "target"),
		("Allocation Run Customer Share", None, None),
	),
}
DOCUMENTS = {"Sales Invoice": "customer", "Delivery Note": "customer", "Shipment": "delivery_customer"}


def permitted(user=None):
	"""{dimension: names} the user is limited to. The ledger has no customer or item, so it cannot filter them."""
	found = get_user_permissions(user or frappe.session.user)
	out = {}
	for doctype, field in (
		("Customer", "customer"),
		("Customer Group", "customer_group"),
		("Territory", "territory"),
		("Item", "item_code"),
		("Item Group", "item_group"),
		("Sales Channel", "sales_channel"),
	):
		names = {
			d.doc
			for d in found.get(doctype, [])
			if d.applicable_for in (None, "", "Sales Invoice", "Delivery Note")
		}
		if names:
			out[field] = names
	return out


def customers(user=None):
	"""The query of the customers the user is limited to, by their group and territory of today; None without a limit."""
	limits = permitted(user)
	where = [
		f"`{column}` in ({', '.join(frappe.db.escape(name, percent=False) for name in sorted(limits[field]))})"
		for field, column in (
			("customer", "name"),
			("customer_group", "customer_group"),
			("territory", "territory"),
		)
		if field in limits
	]
	return f"(select name from `tabCustomer` where {' and '.join(where)})" if where else None


def is_hidden(own, name):
	return f"(ifnull({name}, '') != '' and {name} not in {own})"


def is_hidden_target(own, kind, name):
	return f"(ifnull({kind}, '') = 'Customer' and {is_hidden(own, name)})"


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


def query_conditions(user=None, doctype=None):
	own = customers(user)
	if not own:
		return ""
	table = f"`tab{doctype}`"
	if doctype == LINE:
		hidden = f"{is_hidden_target(own, f'{table}.holder_type', f'{table}.holder')} or {is_hidden(own, f'{table}.customer')}"
	elif doctype == "Sales Cost Link":
		hidden = is_hidden_document(own, f"{table}.target_type", f"{table}.target")
	else:
		hidden = " or ".join(
			f"exists (select 1 from `tab{child}` t where t.parent = {table}.name"
			+ (
				f" and {is_hidden_target(own, f't.{kind}', f't.{name}')})"
				if kind
				else f" and {is_hidden(own, f't.{name}')})"
				if name
				else ")"
			)
			for child, kind, name in TABLES[doctype]
		)
	return f"not ({hidden})"


def has_permission(doc, user=None):
	"""False for a stored document the lists leave out; None lets Frappe decide."""
	condition = query_conditions(user, doc.doctype)
	if condition and frappe.db.sql(
		f"select name from `tab{doc.doctype}` where name = {frappe.db.escape(doc.name or '', percent=False)} and not ({condition})"
	):
		return False
