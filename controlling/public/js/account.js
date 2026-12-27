// The classification rules of an account: which cost centers a rule may name, and what the rules in force are.
frappe.ui.form.on("Account", {
	setup(frm) {
		frm.set_query("cost_center", "controlling_classification_rules", () => ({
			filters: { company: frm.doc.company } }));
	},
	refresh(frm) {
		if (frm.is_new() || !(frm.doc.controlling_classification_rules || []).length) return;
		if (!frappe.model.can_read("Controlling Classification Version")) return;
		frm.add_custom_button(__("Classification Versions"), () =>
			frappe.set_route("List", "Controlling Classification Version", { company: frm.doc.company }));
	},
});
