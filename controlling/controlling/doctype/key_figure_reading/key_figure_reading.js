// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Key Figure Reading", {
	setup(frm) {
		frm.set_query("key_figure", () => ({ filters: { source: "Approved Readings" } }));
		frm.set_query("target", "readings", () => ({
			filters: frm.doc.target_type === "Cost Center" ? { company: frm.doc.company, is_group: 0 }
				: frm.doc.target_type === "Project" ? { company: frm.doc.company } : {},
		}));
	},
	target_type: set_types,
	before_save: set_types,
});

frappe.ui.form.on("Key Figure Reading Value", { readings_add: set_types });

function set_types(frm) {
	for (const row of frm.doc.readings || []) {
		if (row.target_type && row.target_type !== frm.doc.target_type) row.target = null;
		row.target_type = frm.doc.target_type;
	}
	frm.refresh_field("readings");
}
