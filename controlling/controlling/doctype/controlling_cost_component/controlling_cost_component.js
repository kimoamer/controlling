frappe.ui.form.on("Controlling Cost Component", {
	setup(frm) {
		const leaf = () => ({ filters: { company: frm.doc.company, is_group: 0, disabled: 0 } });
		frm.set_query("loading_account", leaf);
		frm.set_query("expense_account", "sources", () => ({
			filters: { ...leaf().filters, root_type: "Expense" },
		}));
		frm.set_query("cost_center", "sources", leaf);
	},
});
