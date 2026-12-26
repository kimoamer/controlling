import frappe
from frappe import _
from frappe.model.document import Document

from controlling import channels, drivers


class StatisticalKeyFigure(Document):
	def validate(self):
		if self.target_type != "Item":
			self.sales_channel = None
		if self.source != drivers.DOCUMENTS:
			if self.aggregation == drivers.COUNT:
				frappe.throw(_("Number of Rows needs Documents as the source"))
			return
		if self.aggregation == drivers.IN_FORCE:
			frappe.throw(_("In Force at Period End needs Approved Readings as the source"))
		meta = frappe.get_meta(self.document_type)
		if meta.istable or meta.issingle:
			frappe.throw(_("{0} is not a document; choose its parent").format(self.document_type))
		self.check_field(meta, self.date_field, ("Date", "Datetime"), _("Date Field"))
		if self.table_field:
			self.check_field(meta, self.table_field, ("Table",), _("Table in the Document"))
			meta = frappe.get_meta(meta.get_field(self.table_field).options)
		self.check_field(meta, self.target_field, ("Link",), _("Beneficiary Field"))
		if meta.get_field(self.target_field).options != self.target_type:
			frappe.throw(_("{0} is not a link to {1}").format(self.target_field, _(self.target_type)))
		if self.sales_channel and not meta.has_field(channels.FIELD):
			frappe.throw(_("The rows of {0} do not name a sales channel").format(_(meta.name)))
		if self.aggregation != drivers.COUNT:
			self.check_field(
				meta,
				self.quantity_field,
				("Float", "Int", "Currency", "Percent", "Duration"),
				_("Quantity Field"),
			)
		if not self.factor or self.factor < 0:
			frappe.throw(_("Multiply By must be more than zero"))

	def check_field(self, meta, fieldname, types, label):
		field = meta.get_field(fieldname)
		if not field or field.fieldtype not in types or field.get("is_virtual"):
			frappe.throw(_("{0}: {1} has no such field {2}").format(label, _(meta.name), fieldname))
