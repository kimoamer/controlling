// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Loading Evidence", {
	setup(frm) {
		frm.set_query("expense_account", "rows", () => ({
			filters: { company: frm.doc.company, root_type: "Expense", is_group: 0 } }));
		frm.set_query("cost_center", "rows", () => ({ filters: { company: frm.doc.company, is_group: 0 } }));
		frm.set_query("stock_entry", "rows", () => ({ filters: { company: frm.doc.company, docstatus: 1 } }));
	},
	refresh(frm) {
		if (frm.doc.docstatus) return;
		frm.add_custom_button(__("Get Costs Without Proof"), async () => {
			const { company, from_date, to_date } = frm.doc;
			if (!company || !from_date || !to_date) {
				frappe.throw(__("Company, From Date and To Date are required"));
			}
			const { message } = await frappe.call({
				method: "controlling.controlling.doctype.loading_evidence.loading_evidence.unproven_rows",
				args: { company, from_date, to_date },
				freeze: true,
			});
			const have = new Set((frm.doc.rows || []).map((row) => row.cost_row));
			const added = message.filter((row) => !have.has(row.cost_row));
			frm.doc.rows = (frm.doc.rows || []).filter((row) => row.cost_row);
			added.forEach((row) => frm.add_child("rows", row));
			frm.refresh_field("rows");
			frappe.show_alert(__("{0} rows added. Say which account and cost center each cost came from.", [added.length]));
		});
	},
});
