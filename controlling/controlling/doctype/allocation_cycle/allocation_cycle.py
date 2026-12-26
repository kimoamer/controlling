from collections import defaultdict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, flt, getdate

from controlling import allocation, rules

COST_CENTER = allocation.COST_CENTER


class AllocationCycle(Document):
	def validate(self):
		self.check_period()
		self.revision = 1
		if self.replaces:
			old = frappe.db.get_value(
				"Allocation Cycle", self.replaces, ["company", "docstatus", "revision"], as_dict=True
			)
			if old.company != self.company or old.docstatus != 1:
				frappe.throw(_("{0} is not an approved cycle of {1}").format(self.replaces, self.company))
			self.revision = old.revision + 1
		targets = defaultdict(list)
		for row in self.targets:
			targets[row.sequence].append(row)
		sources, seen, divided = [], set(), []
		for segment in sorted(self.segments, key=lambda s: s.sequence):
			where = _("Segment {0}").format(segment.sequence)
			if segment.sequence < 1 or segment.sequence in seen:
				frappe.throw(_("{0}: give every segment its own number, from 1").format(where))
			self.check_source(segment, where, first=not seen)
			seen.add(segment.sequence)
			sources.append((segment.source_type, segment.source))
			rows = targets.pop(segment.sequence, [])
			self.check_targets(segment, rows, where, sources)
			self.check_method(segment, rows, where)
			if segment.source_type == "Item":
				for names, step in divided:
					if not names or segment.source in names:
						frappe.throw(
							_(
								"{0}: segment {1} divides the cost of {2} among customers, so it cannot be taken on from the item"
							).format(where, step, segment.source)
						)
			if segment.target_type != "Item":
				segment.customer_basis = None
			elif segment.customer_basis:
				divided.append(([row.target for row in rows], segment.sequence))
			self.check_channel(segment, where)
			if segment.customer_basis == allocation.DRIVER and segment.method != allocation.DRIVER:
				frappe.throw(
					_("{0}: only a key figure says the customers of an item by itself").format(where)
				)
			if segment.customer_basis in (None, "", allocation.DRIVER):
				segment.customer_allocation_scope = None
			elif (
				segment.customer_allocation_scope == allocation.SOURCE_SALES
				and segment.source_type != COST_CENTER
			):
				frappe.throw(
					_(
						"{0}: {1} is not a cost center, so it has no sales of its own. Take the cost from a cost center, or choose All Company Sales."
					).format(where, segment.source)
				)
		if targets:
			frappe.throw(
				_("Targets of segment {0}: there is no such segment").format(", ".join(map(str, targets)))
			)

	def check_channel(self, segment, where):
		if segment.target_type != "Item":
			segment.sales_channel = None
		if not segment.sales_channel:
			if segment.customer_basis and segment.customer_allocation_scope == allocation.CHANNEL_SALES:
				frappe.throw(_("{0}: choose the sales channel").format(where))
			return
		if frappe.db.get_value("Sales Channel", segment.sales_channel, "disabled"):
			frappe.throw(_("{0}: {1} is disabled").format(where, segment.sales_channel))
		if segment.method == allocation.DRIVER:
			measured = frappe.db.get_value("Statistical Key Figure", segment.key_figure, "sales_channel")
			if measured != segment.sales_channel:  # the weights of all channels would divide the cost of one
				frappe.throw(
					_("{0}: {1} is not measured for the sales channel {2}").format(
						where, segment.key_figure, segment.sales_channel
					)
				)

	def check_period(self):
		if self.valid_to and getdate(self.valid_from) > getdate(self.valid_to):
			frappe.throw(_("Valid From must be on or before Valid To"))

	def check_source(self, segment, where, first):
		if segment.take_from != allocation.EARLIER and segment.source_type != COST_CENTER:
			frappe.throw(_("{0}: only a cost center holds ledger amounts").format(where))
		if first and segment.take_from != allocation.LEDGER:
			frappe.throw(_("{0}: the first segment has no earlier ones to take from").format(where))
		if segment.source_type == COST_CENTER:
			if frappe.db.get_value(COST_CENTER, segment.source, "company") != self.company:
				frappe.throw(_("{0}: {1} does not belong to {2}").format(where, segment.source, self.company))
		else:
			rules.check_target(segment.source_type, segment.source, self.company, where)
		if segment.account and frappe.db.get_value("Account", segment.account, "company") != self.company:
			frappe.throw(_("{0}: {1} does not belong to {2}").format(where, segment.account, self.company))
		if not 0 < flt(segment.source_percent) <= 100:
			frappe.throw(_("{0}: the part of the source is more than 0% and at most 100%").format(where))

	def check_targets(self, segment, rows, where, sources):
		names = [row.target for row in rows]
		if len(set(names)) != len(names):
			frappe.throw(_("{0}: a target is listed twice").format(where))
		for row in rows:
			if row.target_type != segment.target_type:
				frappe.throw(_("{0}: {1} is not a {2}").format(where, row.target, _(segment.target_type)))
			rules.check_target(row.target_type, row.target, self.company, where)
			if flt(row.fixed_amount) < 0 or flt(row.value) < 0:
				frappe.throw(_("{0}: {1} has a negative value").format(where, row.target))
			if row.fixed_amount and row.value:
				frappe.throw(
					_("{0}: {1} has both a fixed amount and a percentage or weight").format(where, row.target)
				)
			for source_type, source in sources:
				if source_type == row.target_type and (
					source == row.target or (source_type == COST_CENTER and self.is_under(row.target, source))
				):
					frappe.throw(
						_("{0}: {1} would return an amount to {2}, already allocated").format(
							where, row.target, source
						),
						title=_("Circular allocation"),
					)

	def is_under(self, center, group):
		top = frappe.db.get_value(COST_CENTER, group, ["lft", "rgt"], as_dict=True)
		return top.lft <= frappe.db.get_value(COST_CENTER, center, "lft") <= top.rgt

	def check_method(self, segment, rows, where):
		shared = [row for row in rows if not row.fixed_amount]
		if segment.method == allocation.DRIVER:
			measured = frappe.db.get_value("Statistical Key Figure", segment.key_figure, "target_type")
			if measured != segment.target_type:
				frappe.throw(
					_("{0}: {1} is measured for {2}").format(where, segment.key_figure, _(measured or ""))
				)
			return
		if not rows:
			frappe.throw(_("{0}: add its targets").format(where))
		if segment.method == allocation.FIXED and shared:
			frappe.throw(_("{0}: every target needs a fixed amount").format(where))
		if segment.method == allocation.PERCENTAGE:
			total = flt(sum(flt(row.value) for row in shared), 6)
			if total != 100:
				frappe.throw(
					_(
						"{0}: the percentages total {1}, not 100. To allocate a part only, set Part of the Source."
					).format(where, total)
				)
		if segment.method in (allocation.PERCENTAGE, allocation.WEIGHT) and not all(
			row.value for row in shared
		):
			frappe.throw(_("{0}: every target needs a percentage or weight, or a fixed amount").format(where))

	def before_submit(self):
		rules.check_approver(self)

	def on_submit(self):
		if self.replaces:
			old = frappe.get_doc("Allocation Cycle", self.replaces)
			if getdate(old.valid_from) >= getdate(self.valid_from):
				frappe.throw(_("Valid From must be after that of {0}").format(old.name))
			if not old.valid_to or getdate(old.valid_to) >= getdate(self.valid_from):
				old.valid_to = add_days(self.valid_from, -1)
				old.save()

	def on_update_after_submit(self):
		self.check_period()
		later = self.valid_to and frappe.db.get_value(
			"Allocation Run", {"cycle": self.name, "docstatus": 1, "to_date": (">", self.valid_to)}
		)
		if later:
			frappe.throw(_("{0} is applied after {1}; reverse it first").format(later, self.valid_to))
