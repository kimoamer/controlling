"""Checks shared by the cycle, the readings and the run."""

import frappe
from frappe import _


def check_target(doctype, name, company, where):
	"""A beneficiary must exist, be usable and belong to the company, whatever its type."""
	meta = frappe.get_meta(doctype)
	fields = [f for f in ("company", "is_group", "disabled") if meta.has_field(f)]
	found = frappe.db.get_value(doctype, name, ["name", *fields], as_dict=True)
	if not found:
		frappe.throw(_("{0}: {1} {2} does not exist").format(where, _(doctype), name))
	if "company" in fields and found.company and found.company != company:
		frappe.throw(_("{0}: {1} does not belong to {2}").format(where, name, company))
	if found.get("disabled"):
		frappe.throw(_("{0}: {1} is disabled").format(where, name))
	if doctype == "Cost Center" and found.is_group:
		frappe.throw(_("{0}: {1} is a group; choose the centers under it").format(where, name))


def check_approver(doc):
	"""Whoever prepared a policy, a reading or a run does not approve it, unless the company allows it."""
	if frappe.session.user == doc.owner and frappe.db.get_value(
		"Company", doc.company, "controlling_separate_approver"
	):
		frappe.throw(
			_(
				"{0} prepared this document, so someone else must approve it. The company setting Separate Allocation Approver controls this."
			).format(frappe.utils.get_fullname(doc.owner)),
			title=_("Another approver is needed"),
		)
