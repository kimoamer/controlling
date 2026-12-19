// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Statistical Key Figure", {
	setup(frm) {
		frm.set_query("document_type", () => ({ filters: { istable: 0, issingle: 0 } }));
	},
	refresh: suggest_fields,
	document_type: suggest_fields,
	table_field: suggest_fields,
	target_type: suggest_fields,
});

// the field names a key figure can use, shown under each box
async function suggest_fields(frm) {
	if (!frm.doc.document_type) return;
	await frappe.model.with_doctype(frm.doc.document_type);
	const names = (doctype, test) =>
		frappe.get_meta(doctype).fields.filter(test).map((f) => f.fieldname).join(", ") || __("none");
	const parent = frm.doc.document_type;
	const table = frappe.get_meta(parent).fields.find((f) => f.fieldname === frm.doc.table_field);
	const rows = table?.fieldtype === "Table" ? table.options : parent;
	await frappe.model.with_doctype(rows);
	const numbers = ["Float", "Int", "Currency", "Percent", "Duration"];
	const hints = {
		table_field: names(parent, (f) => f.fieldtype === "Table"),
		date_field: names(parent, (f) => ["Date", "Datetime"].includes(f.fieldtype)),
		target_field: names(rows, (f) => f.fieldtype === "Link" && f.options === frm.doc.target_type),
		quantity_field: names(rows, (f) => numbers.includes(f.fieldtype)),
	};
	for (const [field, text] of Object.entries(hints)) {
		frm.set_df_property(field, "description", __("Choose from: {0}", [text]));
	}
}
