// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

(() => {
	const DOCTYPE = "Monthly Cost Allocation";

	const run = async (frm, method, args = {}) => {
		if (frm.is_dirty()) await frm.save();
		const { message } = await frm.call({ doc: frm.doc, method, args, freeze: true });
		await frm.reload_doc();
		return message;
	};

	const import_file = (frm) => new frappe.ui.FileUploader({
		doctype: DOCTYPE,
		docname: frm.docname,
		frm,
		folder: "Home/Attachments",
		make_attachments_public: false,
		restrictions: { allowed_file_types: [".csv", ".xlsx"], max_number_of_files: 1 },
		on_success: async (file) => {
			const count = await run(frm, "import_file", { file_url: file.file_url });
			frappe.show_alert({ message: __("{0} rows imported", [count]), indicator: "green" });
		},
	});

	const split_center = (frm) => {
		const centers = [...new Set((frm.doc.details || []).filter((row) => !row.item_code)
			.map((row) => row.source_cost_center))];
		const dialog = new frappe.ui.Dialog({
			title: __("Divide a Cost Center in the Ledger"),
			fields: [
				{ fieldtype: "HTML", options: `<p class="text-muted">${__("Before posting only. ERPNext will divide every cost posted on this center from this date on, of any account, until another rule takes its place.")}</p>` },
				{ fieldname: "cost_center", label: __("Cost Center"), fieldtype: "Select", options: centers, reqd: 1, default: centers[0] },
				{ fieldname: "valid_from", label: __("Valid From"), fieldtype: "Date", reqd: 1, default: frm.doc.from_date },
				{ fieldname: "every_cost", label: __("These percentages hold for every cost of this center"), fieldtype: "Check" },
				{ fieldname: "submit", label: __("Approve It Now"), fieldtype: "Check" },
			],
			primary_action_label: __("Continue"),
			primary_action: async (values) => {
				dialog.hide();
				const out = await run(frm, "split_center", values);
				if (out.message) frappe.msgprint({ title: __(out.treatment), message: out.message });
				else frappe.set_route("Form", "Cost Center Allocation", out.document);
			},
		});
		dialog.show();
	};

	// The currency is on the sheet; without its sign the amounts fit their columns
	const show_columns = (frm) => {
		const amount = (value) => `<div style="text-align: right">${
			value ? format_number(value, get_number_format(frm.doc.currency)) : "–"}</div>`;
		const voucher = (value, _df, _options, row) =>
			row && value ? frappe.utils.get_form_link(row.voucher_type, value, true) : value || "";
		for (const table of ["sources", "details", "checks"]) {
			const grid = frm.get_field(table).grid;
			for (const { fieldname, fieldtype } of frappe.meta.get_docfields(grid.doctype)) {
				const formatter = fieldtype === "Currency" ? amount : fieldname === "voucher_no" ? voucher : null;
				if (formatter) grid.update_docfield_property(fieldname, "formatter", formatter);
			}
		}
	};

	frappe.ui.form.on(DOCTYPE, {
		setup(frm) {
			const company = () => ({ filters: { company: frm.doc.company } });
			const leaf = () => ({ filters: { company: frm.doc.company, is_group: 0 } });
			frm.set_query("account", () => ({ filters: { company: frm.doc.company, root_type: "Expense" } }));
			frm.set_query("cost_center", company);
			frm.set_query("expense_account", "details", () => ({
				filters: { company: frm.doc.company, root_type: "Expense", is_group: 0 } }));
			frm.set_query("source_cost_center", "details", leaf);
			frm.set_query("cost_center", "details", leaf);
		},
		refresh(frm) {
			show_columns(frm);
			if (frm.is_new()) return;
			const draft = frm.doc.docstatus === 0;
			if (draft && frm.perm[0].write) {
				frm.add_custom_button(__("Get Expense Sources"), () => run(frm, "reconcile"));
				frm.add_custom_button(__("Download Template"), async () => {
					const text = await run(frm, "file_template");
					const link = document.createElement("a");
					link.href = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
					link.download = `${frm.docname}.csv`;
					link.click();
				}, __("File"));
				frm.add_custom_button(__("Import Allocation"), () => import_file(frm), __("File"));
				if ((frm.doc.details || []).some((row) => !row.item_code)) {
					frm.add_custom_button(__("Divide in the Ledger"), () => split_center(frm));
				}
				if (["Ready", "Prepared"].includes(frm.doc.status)) {
					const button = frm.add_custom_button(__("Prepare Analysis"), () => run(frm, "prepare_analysis"));
					if (frm.doc.status === "Ready") button.addClass("btn-primary");
				}
			}
			if (frm.doc.docstatus === 1) {
				frm.add_custom_button(__("Reconcile Ledger"), async () => {
					const out = await run(frm, "reconcile");
					frappe.msgprint(out.changed
						? (out.applied ? __("Entries behind the applied run changed. Reverse the run and repeat it.")
							: __("The ledger changed since the approval. Cancel this sheet and make a new revision."))
						: __("The ledger is as it was approved."));
				});
				if (frm.doc.status !== "Applied" && frappe.model.can_create("Allocation Run")) {
					frm.add_custom_button(__("Preview"), async () => {
						frappe.set_route("Form", "Allocation Run", await run(frm, "preview"));
					}).addClass("btn-primary");
				}
			}
		},
	});
})();
