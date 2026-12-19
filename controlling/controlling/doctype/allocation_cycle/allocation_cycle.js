// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Allocation Cycle", {
	setup(frm) {
		const company = () => ({ filters: { company: frm.doc.company } });
		const beneficiary = (type) => ({
			filters: type === "Cost Center" ? { company: frm.doc.company, is_group: 0 }
				: type === "Project" ? { company: frm.doc.company } : {},
		});
		frm.set_query("account", "segments", company);
		frm.set_query("source", "segments", (doc, cdt, cdn) =>
			locals[cdt][cdn].source_type === "Cost Center" ? company() : {});
		frm.set_query("key_figure", "segments", (doc, cdt, cdn) => ({
			filters: { target_type: locals[cdt][cdn].target_type } }));
		frm.set_query("target", "targets", (doc, cdt, cdn) => beneficiary(locals[cdt][cdn].target_type));
		frm.set_query("replaces", () => ({ filters: { company: frm.doc.company, docstatus: 1 } }));
	},
	refresh(frm) {
		if (frm.doc.docstatus !== 1) return;
		if (frappe.model.can_create("Allocation Run")) {
			frm.add_custom_button(__("Run for a Period"), () => run_for_period(frm)).addClass("btn-primary");
		}
		if (frappe.model.can_create("Allocation Cycle")) {
			frm.add_custom_button(__("New Revision"), () => {
				const copy = frappe.model.copy_doc(frm.doc);
				Object.assign(copy, { replaces: frm.doc.name, valid_from: null });
				frappe.set_route("Form", copy.doctype, copy.name);
			});
		}
	},
	before_save: set_target_types,
});

frappe.ui.form.on("Allocation Segment", {
	segments_add(frm, cdt, cdn) {
		const last = Math.max(0, ...frm.doc.segments.filter((s) => s.name !== cdn).map((s) => s.sequence || 0));
		frappe.model.set_value(cdt, cdn, "sequence", last + 1);
	},
	source_type: (frm, cdt, cdn) => frappe.model.set_value(cdt, cdn, "source", null),
	target_type: set_target_types,
	sequence: set_target_types,
});

frappe.ui.form.on("Allocation Segment Target", {
	targets_add(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		const previous = frm.doc.targets[row.idx - 2];
		const first = (frm.doc.segments || [])[0];
		frappe.model.set_value(cdt, cdn, "sequence", previous ? previous.sequence : first ? first.sequence : 1);
		set_target_types(frm);
	},
	sequence: set_target_types,
});

// a target has the type its segment gives to
function set_target_types(frm) {
	const types = Object.fromEntries((frm.doc.segments || []).map((s) => [s.sequence, s.target_type]));
	for (const row of frm.doc.targets || []) {
		const type = types[row.sequence];
		if (type && row.target_type !== type) {
			if (row.target_type) row.target = null;
			row.target_type = type;
		}
	}
	frm.refresh_field("targets");
}

function run_for_period(frm) {
	const last_month = frappe.datetime.add_months(frappe.datetime.month_start(), -1);
	frappe.prompt(
		[
			{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", reqd: 1, default: last_month },
			{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", reqd: 1,
				default: frappe.datetime.add_days(frappe.datetime.month_start(), -1) },
		],
		({ from_date, to_date }) =>
			frappe.call({
				method: "controlling.controlling.doctype.allocation_run.allocation_run.start",
				args: { cycle: frm.doc.name, from_date, to_date },
				freeze: true,
				freeze_message: __("Reading the ledger"),
			}).then((r) => r.message && frappe.set_route("Form", "Allocation Run", r.message)),
		__("Run for a Period"),
		__("Preview")
	);
}
