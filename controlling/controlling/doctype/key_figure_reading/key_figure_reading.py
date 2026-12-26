import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

from controlling import drivers, rules


class KeyFigureReading(Document):
	def validate(self):
		figure = frappe.get_cached_doc("Statistical Key Figure", self.key_figure)
		if figure.source != drivers.READINGS:
			frappe.throw(_("{0} is read from documents; no reading is entered for it").format(figure.name))
		if getdate(self.from_date) > getdate(self.to_date):
			frappe.throw(_("From Date must be on or before To Date"))
		seen = set()
		for row in self.readings:
			where = _("Row {0}").format(row.idx)
			if row.target_type != figure.target_type:
				frappe.throw(
					_("{0}: the key figure is measured for {1}").format(where, _(figure.target_type))
				)
			if row.customer and row.target_type != "Item":
				frappe.throw(_("{0}: only an item is measured for a customer").format(where))
			if (row.target, row.customer or None) in seen:
				frappe.throw(_("{0}: {1} is listed twice").format(where, row.target))
			if row.quantity < 0:
				frappe.throw(_("{0}: the quantity is negative").format(where))
			seen.add((row.target, row.customer or None))
			rules.check_target(row.target_type, row.target, self.company, where)
			if row.customer:
				rules.check_target("Customer", row.customer, self.company, where)
		self.total = sum(row.quantity for row in self.readings)
		self.check_repeated()

	def check_repeated(self):
		"""One approved figure per beneficiary and day: two would be added together. Two approvals of a key figure wait
		for each other."""
		reads = [""]
		if self._action == "submit":
			frappe.db.get_value("Statistical Key Figure", self.key_figure, "name", for_update=True)
			# what was approved since this request began; one still waiting for us is not approved, so it is left out
			reads.append("for update skip locked")
		for latest in reads:
			repeated = frappe.db.sql(
				f"""select p.name, v.target from `tabKey Figure Reading` p
				join `tabKey Figure Reading Value` v on v.parent = p.name
				where p.docstatus = 1 and p.name != %s and p.company = %s and p.key_figure = %s
					and p.from_date <= %s and p.to_date >= %s and v.target in %s limit 1 {latest}""",
				(
					self.name or "",
					self.company,
					self.key_figure,
					self.to_date,
					self.from_date,
					[r.target for r in self.readings],
				),
			)
			if repeated:
				frappe.throw(
					_("{0} already has an approved reading in this period: {1}").format(
						repeated[0][1], repeated[0][0]
					)
				)

	def before_submit(self):
		rules.check_approver(self)
