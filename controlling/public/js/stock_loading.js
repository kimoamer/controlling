frappe.ui.form.on("Stock Entry", {
	setup(frm) {
		const table = "additional_costs";
		const leaf = () => ({ company: frm.doc.company, is_group: 0, disabled: 0 });
		frm.set_query("controlling_source_account", table, () => ({ filters: { ...leaf(), root_type: "Expense" } }));
		frm.set_query("controlling_source_center", table, () => ({ filters: leaf() }));
		frm.set_query("controlling_cost_component", table, (doc, dt, dn) => ({
			filters: { company: doc.company, docstatus: 1, loading_account: locals[dt][dn].expense_account,
				valid_from: ["<=", doc.posting_date] },
		}));
	},
});
