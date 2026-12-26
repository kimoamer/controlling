import re

import frappe
from frappe import _
from frappe.model.document import Document

CODE = re.compile(r"[A-Z0-9][A-Z0-9_-]*")


class SalesChannel(Document):
	"""How goods reach the market: local, export, online. A sale names it on its own row, never through the customer."""

	def autoname(self):
		self.channel_code = (self.channel_code or "").strip().upper()
		if not CODE.fullmatch(self.channel_code):
			frappe.throw(
				_("Write the code in English letters and digits, without spaces: {0}").format(
					self.channel_code
				)
			)
		self.name = self.channel_code
