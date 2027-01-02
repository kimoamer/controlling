from decimal import Decimal

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

from controlling import rules
from controlling.loading_sources import check_source


class ControllingCostComponent(Document):
	"""A dated instruction from finance, never a second classification hierarchy."""

	def validate(self):
		if self.valid_to and getdate(self.valid_from) > getdate(self.valid_to):
			frappe.throw(_("Valid To cannot precede Valid From"))
		rules.check_target("Account", self.loading_account, self.company, _("Account Credited"))
		if frappe.db.get_value("Account", self.loading_account, "is_group"):
			frappe.throw(_("Choose a posting account"))
		total, seen = Decimal(0), set()
		for row in self.sources:
			key = row.expense_account, row.cost_center
			check_source(self.company, self.loading_account, *key)
			if key in seen:
				frappe.throw(_("A source occurs twice"))
			seen.add(key)
			part = Decimal(str(row.percentage or 0))
			if not part.is_finite() or (part != 0 if self.variable else not 0 < part <= 100):
				frappe.throw(_("Either give positive fixed shares or leave all variable shares blank"))
			total += part
		if not self.variable and total != 100:
			frappe.throw(_("Fixed shares must total 100 percent"))

	def before_submit(self):
		rules.check_approver(self)
