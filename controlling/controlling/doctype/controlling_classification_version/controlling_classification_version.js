// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

frappe.ui.form.on("Controlling Classification Version", {
	refresh(frm) {
		const { docstatus, status, company } = frm.doc;
		if (frm.is_new()) {
			frm.set_intro(__("Choose the company and save: the rules are read from its accounts."), "blue");
			return;
		}
		const month = frappe.datetime.month_start();
		frm.add_custom_button(__("What the Rules Change"), () =>
			frappe.set_route("query-report", "Cost Classification", {
				company, rules: docstatus === 0 ? "Being Prepared" : "In Force", from_date: month,
				to_date: frappe.datetime.month_end() }));
		if (docstatus !== 0) return;
		frm.add_custom_button(__("Change the Rules of an Account"), () => choose_account(frm));
		frm.add_custom_button(__("Read the Rules Again"), () => {
			// not returned: Frappe calls finally() on what a button returns, and this promise has none
			frm.call({ method: "refresh_preview", doc: frm.doc, freeze: true }).then(() => frm.reload_doc());
		});
		frm.set_intro(
			status === "Blocked"
				? __("These rules cannot be approved yet. See what to resolve below.")
				: __("Preview only: the rules in force stay as they are until this version is submitted."),
			status === "Blocked" ? "orange" : "blue"
		);
	},
});

const API = "controlling.classification";

function choose_account(frm) {
	frappe.prompt(
		{ fieldname: "account", fieldtype: "Link", options: "Account", label: __("Account"), reqd: 1,
			get_query: () => ({ filters: { company: frm.doc.company, report_type: "Profit and Loss" } }) },
		({ account }) => change_rules(frm, account),
		__("Change the Rules of an Account"),
		__("Open")
	);
}

async function change_rules(frm, account) {
	await new Promise((done) => frappe.model.with_doctype("Controlling Classification Rule", done));
	const { message } = await frappe.call({ method: `${API}.rules_on`, args: { account } });
	const hidden = ["account", "account_company", "kind", "prepared_by"];
	const fields = frappe.get_meta("Controlling Classification Rule").fields
		.filter((df) => !hidden.includes(df.fieldname) && !["Section Break", "Column Break"].includes(df.fieldtype))
		.map((df) => ({ ...df, mandatory_depends_on: "", reqd: ["valid_from", "reason"].includes(df.fieldname) ? 1 : 0,
			...(df.fieldname === "cost_center"
				? { get_query: () => ({ filters: { company: frm.doc.company } }) } : {}) }));
	const dialog = new frappe.ui.Dialog({
		title: account,
		size: "extra-large",
		fields: [{ fieldname: "rules", fieldtype: "Table", label: __("Classification Rules"), fields,
			data: message.rules, in_place_edit: false, cannot_add_rows: false }],
		primary_action_label: __("Save"),
		async primary_action({ rules }) {
			await frappe.call({
				method: `${API}.save_rules`,
				args: { account, rules: rules || [], seen_before: message.seen },
				freeze: true,
			});
			dialog.hide();
			frm.call({ method: "refresh_preview", doc: frm.doc, freeze: true }).then(() => frm.reload_doc());
		},
	});
	dialog.show();
}
