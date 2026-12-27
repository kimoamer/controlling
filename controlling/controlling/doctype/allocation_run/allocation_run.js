// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Allocation Run", {
	setup(frm) {
		frm.set_query("cycle", () => ({ filters: { docstatus: 1 } }));
		// the sheet follows its run and may not be cancelled before it, so Cancel leaves it out
		frm.ignore_doctypes_on_cancel_all = [...(frm.ignore_doctypes_on_cancel_all || []), "Monthly Cost Allocation"];
	},
	refresh(frm) {
		const { docstatus, status } = frm.doc;
		if (frm.is_new()) return;
		if (docstatus === 0) {
			frm.add_custom_button(__("Refresh Preview"), () => {
				// not returned: Frappe calls finally() on what a button returns, and this promise has none
				frm.call({ method: "refresh_preview", doc: frm.doc, freeze: true }).then(() => frm.reload_doc());
			});
			frm.set_intro(
				status === "Blocked"
					? __("This run cannot be approved yet. See what to resolve below.")
					: __("Preview only: no report uses these figures until the run is submitted."),
				status === "Blocked" ? "orange" : "blue"
			);
		} else {
			frm.add_custom_button(__("Cost After Allocation"), () =>
				frappe.set_route("query-report", "Cost After Allocation", {
					company: frm.doc.company, from_date: frm.doc.from_date, to_date: frm.doc.to_date }));
			frm.add_custom_button(__("Line Items"), () =>
				frappe.set_route("List", "Management Accounting Line Item", { allocation_run: frm.doc.name }));
		}
	},
});
