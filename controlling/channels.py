"""The sales channel of a sale: named on its own row, and nowhere else.

It is never taken from the customer, the cost center, the brand or the head of the invoice. A return belongs to the
channel of the row it returns, whatever it names itself. A row that names none is counted and shown, not guessed."""

import frappe
from frappe import _

FIELD = "controlling_sales_channel"
CHANNEL = "Sales Channel"
ORDER, DELIVERY, INVOICE = "Sales Order", "Delivery Note", "Sales Invoice"
# the row a return's row came from
ORIGINAL = {DELIVERY: "dn_detail", INVOICE: "sales_invoice_item"}


def columns(kind):
	"""(columns, join) that give a row `i` of the document `p` its channel, and the one it names itself."""
	if not frappe.get_meta(f"{kind} Item").has_field(FIELD):  # the field comes with the next migrate
		return "null sales_channel, null own_channel, null returned_row", ""
	source = ORIGINAL[kind]
	return (
		f"""if(p.is_return = 1 and c.name is not null, c.`{FIELD}`, i.`{FIELD}`) sales_channel,
			i.`{FIELD}` own_channel, if(p.is_return = 1, c.name, null) returned_row""",
		f"left join `tab{kind} Item` c on c.name = i.`{source}`",
	)


def fill_returns(doc, method=None):
	"""A return takes the channel of the rows it returns."""
	source = doc.get("is_return") and ORIGINAL.get(doc.doctype)
	names = [row.get(source) for row in doc.items if row.get(source)] if source else []
	if not names:
		return
	table = f"{doc.doctype} Item"
	sold = dict(frappe.get_all(table, {"name": ("in", names)}, ["name", FIELD], as_list=True))
	for row in doc.items:
		if row.get(source) in sold:
			row.set(FIELD, sold[row.get(source)])


def require(doc, method=None):
	"""Where the company asks for it, nothing is sold without its channel."""
	if doc.get("is_opening") == "Yes" or doc.get("is_consolidated") or doc.get("is_return"):
		return
	missing = [str(row.idx) for row in doc.items if not row.get(FIELD)]
	if missing and frappe.get_cached_value("Company", doc.company, "controlling_require_sales_channel"):
		frappe.throw(
			_("Choose the sales channel of rows: {0}").format(", ".join(missing)),
			title=_("Sales Channel is missing"),
		)


def coverage(rows, field="base_net_amount"):
	"""{rows, named, value, named_value} of rows of profitability.sales_rows."""
	out = frappe._dict(rows=0, named=0, value=0, named_value=0)
	for row in rows:
		out.rows += 1
		out.value += abs(row[field] or 0)
		if row.sales_channel:
			out.named += 1
			out.named_value += abs(row[field] or 0)
	return out
