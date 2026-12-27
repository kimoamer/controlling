// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Production Settlement Policy", {
	setup(frm) {
		const of_company = (more) => () => ({ filters: { company: frm.doc.company, is_group: 0, ...more } });
		for (const name of ["contra_account", "sold_account"]) {
			frm.set_query(name, of_company({ root_type: "Expense" }));
		}
		for (const name of ["contra_cost_center", "sold_cost_center"]) frm.set_query(name, of_company());
		frm.set_query("expense_account", "sources", of_company({ root_type: "Expense" }));
		frm.set_query("cost_center", "sources", of_company());
	},
	refresh(frm) {
		frm.set_intro("");
		if (frm.doc.docstatus === 0) {
			frm.set_intro(__("Posting stays closed until it is opened here, for the kind of goods that was tested, and someone else approves the policy."), "blue");
		} else if (frm.doc.docstatus === 1 && !frm.doc.post_plain_items && !frm.doc.post_pooled_batches) {
			frm.set_intro(__("Settlements of this policy are previews: posting is not open."), "orange");
		}
	},
});
