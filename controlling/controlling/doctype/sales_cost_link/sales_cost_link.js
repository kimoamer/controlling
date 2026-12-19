// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Sales Cost Link", {
	setup(frm) {
		frm.set_query("source", () => ({ filters: { docstatus: 1 } }));
		frm.set_query("target", () => ({
			filters: {
				docstatus: 1,
				...(frm.doc.company && frm.doc.target_type !== "Shipment" ? { company: frm.doc.company } : {}),
			},
		}));
	},
	refresh: offer_rows,
	source_type: (frm) => frm.set_value({ source: null, source_row: null }),
	source: offer_rows,
	source_row: show_row,
	target_type: (frm) => frm.set_value("target", null),
});

async function offer_rows(frm) {
	frm.cost_rows = [];
	if (frm.doc.source) {
		const { message } = await frappe.call({
			method: "controlling.controlling.doctype.sales_cost_link.sales_cost_link.cost_rows",
			args: { source_type: frm.doc.source_type, source: frm.doc.source },
		});
		frm.cost_rows = message || [];
	}
	if (frm.is_new()) {
		// the cost document's company, not the user's default one: the sales offered depend on it
		const found = frm.doc.source && (await frappe.db.get_value(frm.doc.source_type, frm.doc.source, "company"));
		await frm.set_value("company", found?.message?.company || null);
	}
	frm.fields_dict.source_row.set_data(frm.cost_rows);
	if (frm.is_new() && frm.cost_rows.length === 1) await frm.set_value("source_row", frm.cost_rows[0].value);
	show_row(frm);
}

// the row's key means nothing to a person: show its account and amount
function show_row(frm) {
	const row = (frm.cost_rows || []).find((r) => r.value === frm.doc.source_row);
	if (!row || !frm.is_new()) return;
	frm.set_value({ account: row.account, amount: row.amount });
}
