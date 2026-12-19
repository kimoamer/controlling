// Opens a Sales Cost Link for the carrier's or partner's document on screen.
// Both forms load this file: the handlers are added once.
if (!frappe.controlling_sales_cost_source) {
	frappe.controlling_sales_cost_source = true;
	for (const doctype of ["Purchase Invoice", "Journal Entry"]) {
		frappe.ui.form.on(doctype, {
			refresh(frm) {
				if (frm.doc.docstatus !== 1 || !frappe.model.can_create("Sales Cost Link")) return;
				frm.add_custom_button(
					__("Link to a Sale"),
					() => frappe.new_doc("Sales Cost Link", { source_type: frm.doctype, source: frm.doc.name }),
					__("Create")
				);
			},
		});
	}
}
