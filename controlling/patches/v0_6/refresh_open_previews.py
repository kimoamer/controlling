"""0.6.0 calculates differently (temporary allocation by line, cost already in goods, reuse by ledger line).

A preview made before cannot be approved as it stands: it is blocked and asks to be refreshed, which takes one
click. Approved and reversed runs are records of what was decided and are left exactly as they are."""

import frappe


def execute():
	reason = "Refresh the preview: controlling 0.6.0 calculates this run differently."
	for name in frappe.get_all("Allocation Run", {"docstatus": 0}, pluck="name"):
		frappe.db.set_value(
			"Allocation Run",
			name,
			{"status": "Blocked", "fingerprint": None, "problems": reason},
			update_modified=False,
		)
