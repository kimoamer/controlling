# Copyright (c) 2026, kimoamer and contributors
# For license information, please see license.txt

"""A document of its own, not a field on the carrier's invoice: ERPNext would then refuse to cancel the delivery,
or offer to cancel the carrier's invoice with it."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, formatdate

from controlling import capabilities, settled

PL = "Profit and Loss"


class SalesCostLink(Document):
	def validate(self):
		self.check_source()
		self.check_target()
		self.check_not_divided()
		self.check_shares()

	def check_source(self):
		frappe.has_permission(self.source_type, "read", doc=self.source, throw=True)
		source = frappe.db.get_value(self.source_type, self.source, ["company", "docstatus"], as_dict=True)
		if source.docstatus != 1:
			frappe.throw(_("{0} is not submitted").format(self.source))
		rows = {row.value: row for row in cost_rows(self.source_type, self.source)}
		if not self.source_row and len(rows) == 1:
			self.source_row = next(iter(rows))
		row = rows.get(self.source_row)
		if not row:
			frappe.throw(
				_("Choose a row of {0} that is a cost of the Profit and Loss statement").format(self.source)
			)
		self.company, self.account, self.amount = source.company, row.account, row.amount

	def check_not_divided(self):
		"""A cost the Temporary Allocation of Financial Budget splits among cost centers is not a sale's as well, nor one a
		Production Cost Settlement gave to goods.

		Decided with the lock an allocation run and that setting take too, before the row of the source is locked."""
		if not self.has_value_changed("source_row") and not self.has_value_changed("share"):
			return
		frappe.db.get_value("Company", self.company, "name", for_update=True)
		(row,) = [r for r in cost_rows(self.source_type, self.source) if r.value == self.source_row]
		line = frappe._dict(row, report_type=PL)
		temporary = capabilities.temporary_allocation(
			self.company, line.posting_date, line.posting_date, lock=True
		)
		if temporary.covers(line):
			frappe.throw(
				temporary.problem
				or _(
					"The Temporary Allocation of Financial Budget splits the cost of {0} on {1} among other cost centers, so this row cannot belong to a sale as well. Take the cost center or the date out of it first."
				).format(line.cost_center, formatdate(line.posting_date)),
				title=_("Divided already"),
			)
		if found := settled.settled_by(
			self.company, line.account, line.cost_center, line.posting_date, lock=True
		):
			frappe.throw(
				_(
					"{0} gave the cost of {1} on {2} in this month to the goods it was spent on, so this row cannot belong to a sale as well. Reverse it first."
				).format(found, line.account, line.cost_center),
				title=_("Divided already"),
			)

	def check_target(self):
		frappe.has_permission(self.target_type, "read", doc=self.target, throw=True)
		if frappe.db.get_value(self.target_type, self.target, "docstatus") != 1:
			frappe.throw(_("{0} is not submitted").format(self.target))
		if self.target_type == "Shipment":
			companies = frappe.db.sql_list(
				"""select distinct n.company from `tabShipment Delivery Note` d
				join `tabDelivery Note` n on n.name = d.delivery_note where d.parent = %s""",
				self.target,
			)
		else:
			companies = [frappe.db.get_value(self.target_type, self.target, "company")]
		if companies != [self.company]:
			frappe.throw(_("{0} does not belong to {1}").format(self.target, self.company))

	def check_shares(self):
		for field in ("share", "covers"):
			if not 0 <= flt(self.get(field)) <= 100:
				frappe.throw(_("{0} is from 0 to 100").format(_(self.meta.get_label(field))))
		if not flt(self.share):
			frappe.throw(_("Enter the share of the row that belongs to this sale"))
		# two people linking the same row wait for each other, so it is never given out twice
		frappe.db.sql(f"select name from `tab{self.source_type}` where name = %s for update", self.source)
		others = frappe.db.sql(
			"select sum(share) from `tabSales Cost Link` where source_row = %s and name != %s lock in share mode",
			(self.source_row, self.name or ""),
		)[0][0]
		if flt(others) + flt(self.share) > 100.000001:
			frappe.throw(
				_("{0}% of this row is already linked to other sales").format(flt(others, 2)),
				title=_("More than the whole row"),
			)


@frappe.whitelist()
def cost_rows(source_type: str, source: str):
	"""Rows of the cost document that reach the Profit and Loss statement, for the choice on the form."""
	if source_type not in ("Purchase Invoice", "Journal Entry"):
		frappe.throw(_("{0} cannot hold the cost of a sale").format(_(source_type)))
	frappe.has_permission(source_type, "read", doc=source, throw=True)
	table, account, amount, text = (
		("Purchase Invoice Item", "expense_account", "base_net_amount", "item_name")
		if source_type == "Purchase Invoice"
		else ("Journal Entry Account", "account", "debit - credit", "user_remark")
	)
	center = (
		"coalesce(r.cost_center, p.cost_center)" if source_type == "Purchase Invoice" else "r.cost_center"
	)
	rows = frappe.db.sql(
		f"""select r.name value, r.idx, r.{account} account, {amount} amount, r.{text} text,
			{center} cost_center, p.posting_date
		from `tab{table}` r join `tab{source_type}` p on p.name = r.parent
		join `tabAccount` a on a.name = r.{account} and a.report_type = %s
		where r.parent = %s and r.parenttype = %s order by r.idx""",
		(PL, source, source_type),
		as_dict=True,
	)
	for row in rows:
		row.label = f"{row.idx}. {row.account}: {frappe.format_value(row.amount, 'Currency')}"
		row.description = row.text or ""
	return rows
