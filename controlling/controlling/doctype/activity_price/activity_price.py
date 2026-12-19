import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from controlling import rules


class ActivityPrice(Document):
	def validate(self):
		if getdate(self.from_date) > getdate(self.to_date):
			frappe.throw(_("From Date must be on or before To Date"))
		rules.check_target("Cost Center", self.cost_center, self.company, _("Cost Center"))
		if flt(self.normal_hours) <= 0:
			frappe.throw(_("Normal Hours must be more than zero"))
		self.fixed_rate = flt(self.fixed_cost) / flt(self.normal_hours)
		self.variable_rate = flt(self.variable_cost) / flt(self.normal_hours)
		self.hourly_rate = self.fixed_rate + self.variable_rate
		if not self.hourly_rate:
			frappe.throw(_("Enter the fixed or the variable cost"))
		self.check_overlap()

	def check_overlap(self):
		other = frappe.db.get_value(
			"Activity Price",
			{
				"cost_center": self.cost_center,
				"docstatus": 1,
				"name": ("!=", self.name or ""),
				"from_date": ("<=", self.to_date),
				"to_date": (">=", self.from_date),
			},
		)
		if other:
			frappe.throw(
				_("{0} already has an approved price in this period: {1}").format(self.cost_center, other)
			)

	def before_submit(self):
		rules.check_approver(self)
