// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

(() => {
	const DOCTYPE = "Monthly Cost Allocation";

	const run = async (frm, method, args = {}) => {
		if (frm.is_dirty()) await frm.save();
		// An approved sheet is called by its name: for the page's copy of it Frappe asks the right to submit,
		// which who prepared the sheet does not have. The method checks what it needs itself.
		const { message } = frm.doc.docstatus === 0
			? await frm.call({ doc: frm.doc, method, args, freeze: true })
			: await frappe.call({ method: "run_doc_method", args: { dt: DOCTYPE, dn: frm.docname, method, args }, freeze: true });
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

	const text = (s) => frappe.utils.escape_html(String(s ?? ""));
	const money = (frm, n) => format_number(n, get_number_format(frm.doc.currency));
	const summary = (frm, out) => [
		[__("Available"), out.eligible], [__("Distributed"), out.given], [__("Remaining"), out.remaining],
	].map(([label, value]) => `${label} <b dir="ltr">${money(frm, value)}</b>`).join(" · ");

	async function add_shares(frm) {
		const selected = frm.fields_dict.sources.grid.get_selected_children();
		if (selected.length > 1) frappe.throw(__("Select one expense source before adding shares"));
		if (frm.is_dirty()) await frm.save();
		const sources = (frm.doc.sources || []).filter((r) => r.cost_center && flt(r.open_amount));
		const unique = new Map(sources.map((r) => [JSON.stringify([r.account, r.cost_center]), r]));
		const show = async (source) => {
			const preview = async (shares) => (await frm.call({
				doc: frm.doc, method: "preview_shares", args: { gl_entry: source.gl_entry, shares }, freeze: true,
			})).message;
			const before = await preview([]);
			const rows = frm.doc.details.filter((r) => r.expense_account === source.account && r.source_cost_center === source.cost_center);
			const header = `<p><b>${text(source.account)} · ${text(source.cost_center)}</b></p>
				<p>${__("All eligible entries of this account and center share one balance.")}</p>`;
			const dialog = new frappe.ui.Dialog({
				title: __("Add Shares"), size: "extra-large",
				fields: [
					{ fieldtype: "HTML", fieldname: "summary", options: header + summary(frm, before) },
					{ fieldtype: "Select", fieldname: "basis", label: __("Basis"), options: ["Weight", "Percent", "Amount"],
						default: rows[0]?.basis || "Percent", read_only: rows.length ? 1 : 0, reqd: 1 },
					{ fieldtype: "Table", fieldname: "parts", label: __("Beneficiaries"), in_place_edit: true, data: [], fields: [
						{ fieldtype: "Link", fieldname: "cost_center", options: "Cost Center", label: __("Receiving Cost Center"),
							in_list_view: 1, columns: 3, get_query: () => ({ filters: { company: frm.doc.company, is_group: 0, disabled: 0 } }) },
						{ fieldtype: "Link", fieldname: "item_code", options: "Item", label: __("Item"), in_list_view: 1, columns: 2 },
						{ fieldtype: "Link", fieldname: "customer", options: "Customer", label: __("Customer"), in_list_view: 1, columns: 2 },
						{ fieldtype: "Link", fieldname: "sales_channel", options: "Sales Channel", label: __("Sales Channel"), in_list_view: 1, columns: 1 },
						{ fieldtype: "Float", fieldname: "value", label: __("Share"), reqd: 1, in_list_view: 1, columns: 2 },
					] },
				],
				primary_action_label: __("Preview"),
				primary_action: async ({ basis, parts }) => {
					if (!parts?.length) frappe.throw(__("Add beneficiaries first"));
					const result = await preview(parts.map((r) => ({ ...r, basis, uom: rows[0]?.uom })));
					const list = result.rows.map((r) => `<li>${[r.cost_center, r.item_code, r.customer, r.sales_channel].filter(Boolean).map(text).join(" · ")}
						— ${text(r.value)} ${text(__(r.basis))} · <b dir="ltr">${money(frm, r.amount)}</b></li>`).join("");
					frappe.confirm(header + summary(frm, result) + `<ul>${list}</ul>` + __("Add these shares to the draft?"), async () => {
						result.rows.forEach((r) => frm.add_child("details", r));
						frm.refresh_field("details");
						frm.dirty();
						dialog.hide();
						await frm.save();
					});
				},
			});
			dialog.show();
		};
		if (selected.length) return show(selected[0]);
		if (!unique.size) return frappe.msgprint(__("Get Expense Sources"));
		if (unique.size === 1 && frm.doc.sources.length < 2000) return show(sources[0]);
		const options = [{ value: "", label: "" }, ...sources.map((s) => ({
			value: s.gl_entry, label: text(`${s.account} · ${s.cost_center} · ${s.voucher_no} · ${money(frm, s.open_amount)}`),
		}))];
		frappe.prompt([{ fieldname: "entry", label: __("Expense Source"), fieldtype: "Select", options, reqd: 1 }],
			({ entry }) => show(sources.find((r) => r.gl_entry === entry)), __("Select one expense source before adding shares"));
	}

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
				if (frm.is_dirty()) await frm.save();
				const { message: check } = await frm.call({ doc: frm.doc, method: "ledger_preview",
					args: { cost_center: values.cost_center, valid_from: values.valid_from } });
				if (check.message) return frappe.msgprint({ title: __(check.treatment), message: check.message });
				const parts = Object.entries(check.percentages || {}).map(([name, part]) => `<li>${text(name)} · ${part}%</li>`).join("");
				frappe.confirm(`<b>${text(__(check.treatment))}</b><ul>${parts}</ul>${__("Continue?")}`, async () => {
					dialog.hide();
					const out = await run(frm, "split_center", values);
					if (out.message) frappe.msgprint({ title: __(out.treatment), message: out.message });
					else frappe.set_route("Form", "Cost Center Allocation", out.document);
				});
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
		for (const table of ["sources", "details", "retained", "checks"]) {
			const grid = frm.get_field(table).grid;
			for (const { fieldname, fieldtype } of frappe.meta.get_docfields(grid.doctype)) {
				const formatter = fieldtype === "Currency" ? amount : fieldname === "voucher_no" ? voucher : null;
				if (formatter) grid.update_docfield_property(fieldname, "formatter", formatter);
			}
		}
	};

	// What the ledger holds now beside what the sheet was approved on. Nothing is applied from here.
	const show_ledger = (out) => {
		const text = (value) => frappe.utils.escape_html(String(value ?? ""));
		const money = (value) => format_number(value, get_number_format(out.currency));
		const kinds = { New: __("New Entry"), Changed: __("Changed Entry"), Gone: __("Entry No Longer There") };
		const parts = [];
		if (out.changed === false) {
			parts.push(`<p>${__("The {0} entries of the sources are as they were approved.", [out.entries])}</p>`);
		}
		if (out.broken_run) {
			parts.push(`<p>${__("Entries that {0} moved changed or were cancelled.", [text(out.broken_run)])}</p>`);
		}
		if (out.rows.length) {
			const found = Object.entries(out.counts).filter(([, count]) => count)
				.map(([kind, count]) => `${kinds[kind]}: ${count}`).join(" · ");
			parts.push(`<p>${found}<br>${__("Difference in the ledger")}: <b dir="ltr">${money(out.difference)}</b></p>
				<div style="overflow-x: auto"><table class="table table-bordered table-sm">
				<thead><tr>${[__("Finding"), __("Voucher"), __("Posting Date"), __("Account"), __("Cost Center"),
					__("At the Approval"), __("Now"), __("Details")].map((head) => `<th>${head}</th>`).join("")}</tr></thead>
				<tbody>${out.rows.map((row) => `<tr><td>${kinds[row.kind]}</td>
					<td>${frappe.utils.get_form_link(row.voucher_type, row.voucher_no, true)}</td>
					<td>${frappe.datetime.str_to_user(row.posting_date)}</td><td>${text(row.account)}</td>
					<td>${text(row.cost_center)}</td><td dir="ltr" class="text-right">${money(row.before)}</td>
					<td dir="ltr" class="text-right">${money(row.after)}</td><td>${text(row.what)}</td></tr>`).join("")}</tbody></table></div>`);
			const all = Object.values(out.counts).reduce((sum, count) => sum + count, 0);
			if (all > out.rows.length) {
				parts.push(`<p>${__("The first {0} of {1} are listed; the difference is of them all.", [out.rows.length, all])}</p>`);
			}
		}
		if (out.rules.length) {
			parts.push(`<p><b>${__("The entries are read differently now")}</b></p>
				<ul>${out.rules.map((rule) => `<li>${text(rule)}</li>`).join("")}</ul>`);
		}
		if (out.next_step) parts.push(`<p><b>${__("Next Step")}</b>: ${text(out.next_step)}</p>`);
		const title = out.changed ? __("Changed since the approval")
			: out.changed === false ? __("No change since the approval") : __("Cannot be compared");
		frappe.msgprint({
			title,
			message: parts.join(""),
			indicator: out.changed ? "orange" : out.changed === false ? "green" : "gray",
			wide: out.rows.length > 0,
		});
	};

	const release = (frm) => {
		const rows = (frm.doc.retained || []).filter((row) => !row.released_on);
		const say = (row) => `${row.expense_account} · ${row.source_cost_center} · ${
			format_number(row.amount, get_number_format(frm.doc.currency))}`;
		const dialog = new frappe.ui.Dialog({
			title: __("Release Retained Cost"),
			fields: [
				{ fieldtype: "HTML", options: `<p class="text-muted">${__("The cost is free again for another allocation. The shares and the run of this sheet stay as they are.")}</p>` },
				{ fieldname: "row", label: __("Retained"), fieldtype: "Select", reqd: 1, default: rows[0].name,
					options: rows.map((row) => ({ value: row.name, label: say(row) })) },
				{ fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1 },
			],
			primary_action_label: __("Release"),
			primary_action: async (values) => {
				dialog.hide();
				await run(frm, "release_retained", values);
			},
		});
		dialog.show();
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
			frm.set_query("expense_account", "retained", () => ({
				filters: { company: frm.doc.company, root_type: "Expense", is_group: 0 } }));
			frm.set_query("source_cost_center", "retained", leaf);
		},
		refresh(frm) {
			show_columns(frm);
			if (frm.is_new()) return;
			const draft = frm.doc.docstatus === 0;
			if (draft && frm.perm[0].write) {
				if (frm.doc.sources?.length) frm.add_custom_button(__("Add Shares"), () => add_shares(frm));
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
				if (["Ready", "Prepared"].includes(frm.doc.status) && (frm.doc.details || []).length) {
					const button = frm.add_custom_button(__("Prepare Analysis"), () => run(frm, "prepare_analysis"));
					if (frm.doc.status === "Ready") button.addClass("btn-primary");
				}
			}
			if (frm.doc.docstatus === 1) {
				frm.add_custom_button(__("Reconcile Ledger"), async () => show_ledger(await run(frm, "reconcile")));
				const shares = (frm.doc.documents || []).some((row) => row.document_type === "Allocation Cycle");
				if ((frm.doc.status === "Applied" || !shares) && frm.perm[0].submit
					&& (frm.doc.retained || []).some((row) => !row.released_on)) {
					frm.add_custom_button(__("Release Retained Cost"), () => release(frm));
				}
				// the preview writes its run on the approved sheet, which takes the right to submit
				if (shares && frm.doc.status !== "Applied" && frm.perm[0].submit && frappe.model.can_create("Allocation Run")) {
					frm.add_custom_button(__("Preview"), async () => {
						frappe.set_route("Form", "Allocation Run", await run(frm, "preview"));
					}).addClass("btn-primary");
				}
			}
		},
	});
})();
