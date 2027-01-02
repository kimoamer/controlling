// Copyright (c) 2026, kimoamer and contributors
// For license information, please see license.txt

(() => {
	const DOCTYPE = "Production Cost Settlement";
	const MOVING = ["Approved", "Posting", "Waiting for Repost", "Reversing"];
	const STOPPED = ["Not Posted", "Partly Failed", ...MOVING, "Reversal Failed"];
	const POSTED = ["Completed", "Needs Review", "Partly Failed", "Not Posted"];

	const text = (value) => frappe.utils.escape_html(String(value ?? ""));

	const run = async (frm, method, args = {}) => {
		if (frm.is_dirty()) await frm.save();
		// An approved document is called by its name: for the page's copy of it Frappe asks the right to submit,
		// which who prepared it does not have. The method checks what it needs itself.
		const { message } = frm.doc.docstatus === 0
			? await frm.call({ doc: frm.doc, method, args, freeze: true })
			: await frappe.call({ method: "run_doc_method", args: { dt: DOCTYPE, dn: frm.docname, method, args }, freeze: true });
		await frm.reload_doc();
		return message;
	};

	const table = (heads, rows) => `<div style="overflow-x: auto"><table class="table table-bordered table-sm">
		<thead><tr>${heads.map((head) => `<th>${head}</th>`).join("")}</tr></thead>
		<tbody>${rows.map((row) => `<tr>${row.map((cell) => (cell?.number !== undefined
			? `<td dir="ltr" class="text-right" style="white-space: nowrap">${cell.number}</td>`
			: `<td>${cell ?? ""}</td>`)).join("")}</tr>`).join("")}</tbody></table></div>`;

	const writer = (currency) => ({
		money: (value) => ({ number: format_number(value, get_number_format(currency)) }),
		qty: (value) => ({ number: format_number(value, null, cint(frappe.boot.sysdefaults.float_precision) || 3) }),
		link: (type, name) => (name ? frappe.utils.get_form_link(type, name, true) : ""),
	});

	const show_goods_sold = async (frm) => {
		const rows = await run(frm, "goods_sold");
		const { money, qty, link } = writer(frm.doc.currency);
		if (!rows.length) return frappe.msgprint(__("None of these goods was sold in the month"));
		const total = rows.reduce((sum, row) => sum + row.settled, 0);
		frappe.msgprint({
			title: __("Difference of the Goods Sold"),
			wide: true,
			message: `<p>${__("Beside what ERPNext already has as the cost of these sales.")}
				<b dir="ltr">${money(total).number}</b></p>${table(
				[__("Posting Date"), __("Voucher"), __("Customer"), __("Item"), __("Warehouse"), __("Quantity"), __("Difference")],
				rows.map((row) => [frappe.datetime.str_to_user(row.posting_date), link(row.voucher_type, row.voucher_no),
					text(row.customer), text(row.item_code), text(row.warehouse), qty(row.qty), money(row.settled)]),
			)}`,
		});
	};

	const show_books = async (frm) => {
		const out = await run(frm, "reconcile");
		const { money, qty, link } = writer(out.currency);
		const parts = [];
		const wrong = out.count || out.stock.some((row) => row.differs);
		if (out.count) {
			parts.push(`<h5>${__("What Changed Since the Approval")}: ${out.count}</h5>`, table(
				["", __("Finding"), __("Voucher"), __("At the Approval"), __("Now")],
				out.changes.map((row) => [text(__(row.table)), text(row.kind), text(row.voucher),
					{ number: text(row.before ?? "–") }, { number: text(row.after ?? "–") }]),
			), out.count > out.changes.length
				? `<p>${__("The first {0} of {1} are listed; the difference is of them all.", [out.changes.length, out.count])}</p>` : "",
			`<p>${__("Difference in the ledger")}: <b dir="ltr">${money(out.difference).number}</b></p>`);
		} else {
			parts.push(`<p>${__("The entries of the month are as they were approved.")}</p>`);
		}
		if (out.stock.length) {
			parts.push(`<h5>${__("Closing Stock")}</h5>`, table(
				[__("Item"), __("Warehouse"), __("Settled Quantity"), __("Quantity Now"), __("Settled Value"), __("Value Now"), ""],
				out.stock.map((row) => [text(row.item_code), text(row.warehouse), qty(row.wanted_qty), qty(row.qty),
					money(row.wanted_value), money(row.value), row.differs ? `<b class="text-danger">${__("Differs")}</b>` : "✓"]),
			));
		}
		if (out.documents.length) {
			parts.push(`<h5>${__("What Was Posted")}</h5>`, table(
				[__("Document"), __("Account"), __("Cost Center"), __("Debit"), __("Credit")],
				out.documents.flatMap((row) => row.entries.map((entry) => [link(row.document_type, row.document),
					text(entry.account), text(entry.cost_center), money(entry.debit), money(entry.credit)])),
			));
		}
		parts.push(`<h5>${__("Free for an Allocation Now")}</h5>`, table(
			[__("Expense Account"), __("Cost Center"), __("Actual Cost"), __("Settled"), __("Cost of the Period"),
				__("Released"), __("Already Allocated"), __("Free")],
			out.available.map((row) => [text(row.expense_account), text(row.cost_center),
				...["actual", "settled", "period_cost", "released", "moved", "open"].map((name) => money(row[name]))]),
		));
		const waiting = Object.values(out.waiting).flat();
		if (waiting.length) {
			parts.push(`<p>${__("Stock is still being valued again: {0}", [text(waiting.join(", "))])}</p>`);
		}
		frappe.msgprint({
			title: wrong ? __("The books differ from the settlement") : __("The books agree with the settlement"),
			indicator: wrong ? "orange" : "green",
			message: parts.join(""),
			wide: true,
		});
	};

	const ask_reason = (title, label, warning, action) => {
		const dialog = new frappe.ui.Dialog({
			title,
			fields: [
				{ fieldtype: "HTML", options: `<p class="text-muted">${warning}</p>` },
				{ fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1 },
			],
			primary_action_label: label,
			primary_action: async ({ reason }) => {
				dialog.hide();
				await action(reason);
			},
		});
		dialog.show();
	};

	const release = (frm) => {
		const rows = frm.doc.sources.filter((row) => flt(row.period_cost));
		const { money } = writer(frm.doc.currency);
		const dialog = new frappe.ui.Dialog({
			title: __("Release Cost of the Period"),
			fields: [
				{ fieldtype: "HTML", options: `<p class="text-muted">${__("An allocation may then give it away. It is a decision of the analysis: nothing is posted.")}</p>` },
				{ fieldname: "row", label: __("Cost"), fieldtype: "Select", reqd: 1, default: rows[0].name,
					options: rows.map((row) => ({ value: row.name,
						label: `${row.expense_account} · ${row.cost_center} · ${money(row.period_cost).number}` })) },
				{ fieldname: "amount", label: __("Released in All"), fieldtype: "Currency", options: "currency", reqd: 1,
					default: rows[0].period_cost },
				{ fieldname: "currency", fieldtype: "Data", hidden: 1, default: frm.doc.currency },
				{ fieldname: "reason", label: __("Reason"), fieldtype: "Small Text", reqd: 1 },
			],
			primary_action_label: __("Release"),
			primary_action: async ({ row, amount, reason }) => {
				dialog.hide();
				await run(frm, "release_period_cost", { row, amount, reason });
			},
		});
		dialog.show();
	};

	async function generate(frm) {
		if (frm.is_dirty()) await frm.save();
		const eligible = frm.doc.sources.filter((row) => ["Weight of Each Receipt", "Amount of Each Receipt"].includes(row.basis));
		const selected = new Set(frm.fields_dict.sources.grid.get_selected_children().map((r) => r.name));
		const choices = eligible.map((row) => ({ value: row.name, label: text(`${row.expense_account} · ${row.cost_center} · ${__(row.basis)}`),
			checked: eligible.length === 1 || selected.has(row.name) }));
		const dialog = new frappe.ui.Dialog({
			title: __("Generate Weights & Amounts"), size: "large",
			fields: [
				{ fieldname: "sources", label: __("Expense Sources"), fieldtype: "MultiCheck", columns: 1, select_all: true, options: choices },
				{ fieldname: "method_name", fieldtype: "Select", label: __("Data Source"), reqd: 1, default: "Stock Quantity",
					options: ["Stock Quantity", "Approved Key Figure", "Job Card Hours"] },
				{ fieldname: "unit", fieldtype: "Link", options: "UOM", label: __("Common Unit"),
					depends_on: "eval:doc.method_name == 'Stock Quantity'" },
				{ fieldname: "figure", fieldtype: "Link", options: "Statistical Key Figure", label: __("Key Figure"),
					depends_on: "eval:doc.method_name == 'Approved Key Figure'",
					get_query: () => ({ filters: { target_type: "Item", source: "Approved Readings" } }) },
			],
			primary_action_label: __("Preview"),
			primary_action: async (args) => {
				if (!args.sources?.length) frappe.throw(__("Select at least one expense source"));
				const call = async (values) => (await frappe.call({
					method: "run_doc_method", args: { dt: DOCTYPE, dn: frm.docname, method: "generate_basis", args: values }, freeze: true,
				})).message;
				const out = await call(args);
				const { money, qty } = writer(frm.doc.currency);
				const sums = table([__("Expense Account"), __("Cost Center"), __("Receipts"), __("Eligible"), __("Loaded"),
					__("Difference"), __("Values"), __("Remaining")], out.summary.map((r) => [
					text(r.account), text(r.center), r.receipts, money(r.eligible), money(r.loaded), money(r.difference), qty(r.values), money(r.remaining),
				]));
				if (out.problems.length) {
					return frappe.msgprint({ title: __("Check the basis"), indicator: "orange", wide: true,
						message: sums + out.problems.map((p) => text(p)).join("<br>") });
				}
				const sample = table([__("Stock Entry"), __("Item"), __("Source Reference"), __("Value"), __("Difference")],
					out.sample.map((r) => [text(r.stock_entry), text(r.item_code), text(r.source_reference), qty(r.value), money(r.adjustment)]));
				const preview = new frappe.ui.Dialog({
					title: __("Preview"), size: "extra-large",
					fields: [{ fieldtype: "HTML", options: sums + "<p>" + __("Amount includes existing loading. Only the difference is added or deducted.")
						+ "</p>" + __("First 10 receipts") + sample + __("Replace {0} existing rows of the selected sources, including their exceptions?", [out.replace]) }],
					primary_action_label: __("Apply to Draft"),
					primary_action: async () => {
						await call({ ...args, preview_token: out.token });
						preview.hide();
						dialog.hide();
						await frm.reload_doc();
					},
				});
				preview.show();
			},
		});
		dialog.show();
	}

	const add_exceptions = (frm) => {
		frm.add_custom_button(__("Download Exceptions Template"), async () => {
			const link = document.createElement("a");
			link.href = URL.createObjectURL(new Blob([await run(frm, "exception_template")], { type: "text/csv;charset=utf-8" }));
			link.download = `${frm.docname}-exceptions.csv`;
			link.click();
			URL.revokeObjectURL(link.href);
		}, __("Weights and Amounts"));
		frm.add_custom_button(__("Import Exceptions"), () => new frappe.ui.FileUploader({
			doctype: DOCTYPE, docname: frm.docname, frm, folder: "Home/Attachments", make_attachments_public: false,
			restrictions: { allowed_file_types: [".csv", ".xlsx"], max_number_of_files: 1 },
			on_success: async (file) => {
				const count = await run(frm, "import_exceptions", { file_url: file.file_url });
				frappe.show_alert(__("{0} rows imported", [count]));
			},
		}), __("Weights and Amounts"));
	};

	const add_file_buttons = (frm) => {
		if (frm.doc.status === "Under Review") return;
		frm.add_custom_button(__("Generate Weights & Amounts"), () => generate(frm), __("Weights and Amounts"));
		if ((frm.doc.basis || []).some((r) => r.generated_from)) return add_exceptions(frm);
		frm.add_custom_button(__("Download Template"), async () => {
			const link = document.createElement("a");
			link.href = URL.createObjectURL(new Blob([await run(frm, "basis_template")], { type: "text/csv;charset=utf-8" }));
			link.download = `${frm.docname}.csv`;
			link.click();
		}, __("Weights and Amounts"));
		frm.add_custom_button(__("Import"), () => new frappe.ui.FileUploader({
			doctype: DOCTYPE,
			docname: frm.docname,
			frm,
			folder: "Home/Attachments",
			make_attachments_public: false,
			restrictions: { allowed_file_types: [".csv", ".xlsx"], max_number_of_files: 1 },
			on_success: async (file) => {
				// what is wrong with the file is in the message of the server, in red: nothing is added to it here
				const count = await run(frm, "import_basis", { file_url: file.file_url }).catch(() => null);
				if (count === null) return;
				const stopped = frm.doc.status !== "Ready";
				frappe.show_alert({
					message: [__("{0} rows imported", [count]),
						...(stopped ? [__("Something else still stops the settlement. It is written on the page.")] : [])].join("<br>"),
					indicator: stopped ? "orange" : "green",
				}, stopped ? 15 : 7);
			},
		}), __("Weights and Amounts"));
	};

	// The currency is on the document; without its sign the amounts fit their columns
	const show_columns = (frm) => {
		const amount = (value) => `<div style="text-align: right" dir="ltr">${
			value ? format_number(value, get_number_format(frm.doc.currency)) : "–"}</div>`;
		const entry = (value) => (value ? frappe.utils.get_form_link("Stock Entry", value, true) : "");
		for (const name of ["sources", "receipts", "balances", "documents"]) {
			const grid = frm.get_field(name).grid;
			for (const { fieldname, fieldtype } of frappe.meta.get_docfields(grid.doctype)) {
				const formatter = fieldtype === "Currency" ? amount : fieldname === "stock_entry" ? entry : null;
				if (formatter) grid.update_docfield_property(fieldname, "formatter", formatter);
			}
		}
	};

	// Frappe reads 0,5 as 5, and an empty cell of a pasted column as 0, before the server sees them. A weight that the
	// page would read otherwise than it is written is refused here, and the row keeps the value it had.
	const read_weights_as_written = (field) => {
		const { grid } = field;
		const { decimal_str, group_sep } = get_number_format_info(get_number_format());
		const point = decimal_str || (group_sep === "." ? "" : ".");
		const decimals = cint(frappe.boot.sysdefaults.float_precision) || 3;
		const read = (written) => {
			const [whole, part = "", ...more] = point ? written.split(point) : [written];
			// the page itself writes 1,250.5 when that is the number format of the site
			const plain = !more.length && /^\d*$/.test(part) && (/^\d+$/.test(whole) || whole === format_number(flt(whole), null, 0));
			return plain && !/[1-9]/.test(part.slice(decimals));
		};
		const refuse = (event, message) => {
			event.preventDefault();
			event.stopImmediatePropagation();
			frappe.msgprint({ title: __("Weight or Amount"), indicator: "red", message });
		};
		const guide = (written) => __("{0} is not written as this page reads a number, so it was not taken. Write it as {1}, with nothing between the thousands and no more than {2} decimals, or import it from a file.",
			[`<b dir="ltr">${text(written)}</b>`, `<b dir="ltr">1234${point || ""}${point ? 5 : ""}</b>`, decimals]);
		const box = field.$wrapper.get(0);
		box.addEventListener("change", (event) => {
			const written = event.target.value?.trim();
			if (event.target.dataset.fieldname !== "value" || !written || read(written)) return;
			refuse(event, guide(written));
			grid.grid_rows_by_docname[$(event.target).closest(".grid-row").data("name")].refresh_field("value");
		}, true);
		box.addEventListener("paste", (event) => {
			const cells = frappe.utils.csv_to_array(event.clipboardData.getData("text") || "", "\t");
			if ($(event.target).closest(".form-in-grid").length || (cells.length === 1 && cells[0].length === 1)) return;
			const heads = cells[0].map((head) => field.get_field(head));
			const shown = grid.grid_rows[0].get_visible_columns().map((column) => column.fieldname);
			const place = heads[0] ? heads.indexOf("value") : shown.indexOf("value") - shown.indexOf(event.target.dataset.fieldname);
			if (place < 0) return;
			const written = cells.slice(heads[0] ? 1 : 0).filter((row) => row.some(Boolean)).map((row) => (row[place] ?? "").trim());
			const wrong = written.findIndex((value) => !value || !read(value));
			if (wrong < 0) return;
			const line = __("Line {0}", [wrong + (heads[0] ? 2 : 1)]);
			refuse(event, written[wrong] ? `${line}: ${guide(written[wrong])}`
				: __("{0}: there is no value. Write 0 for a receipt that takes nothing.", [line]));
		}, true);
	};

	const say_where_it_is = (frm) => {
		const { doc } = frm;
		const said = {
			Draft: [__("Get the costs of the policy, then decide what belongs to the period."), "blue"],
			Blocked: [__("This cannot be settled yet. What stops it is written below."), "red"],
			"Preview Only": [__("These figures are to look at. Posting is closed for the reasons written below."), "orange"],
			Ready: [__("The figures are complete. Look at them, then send them for review."), "blue"],
			"Under Review": [__("Submit approves the reviewed figures and starts posting. Company approval rules apply."), "blue"],
			Approved: [__("The documents of ERPNext are posted in the background in a moment. If nothing changes, choose Continue."), "blue"],
			Posting: [__("The documents of ERPNext are being posted."), "blue"],
			"Waiting for Repost": [__("ERPNext is still valuing the stock again. The rest follows by itself."), "orange"],
			"Not Posted": [__("Nothing was posted. Look at the reason, then continue or reverse."), "red"],
			"Partly Failed": [__("Some documents were posted and one was not. Look at the reason, then continue or reverse."), "red"],
			"Needs Review": [__("Something changed in the books of the month after the approval."), "orange"],
			Reversing: [doc.documents.some((row) => row.document && !row.reversed_on)
				? __("The documents of ERPNext are being taken back.")
				: __("The documents of ERPNext are taken back, and ERPNext is still valuing the stock again. The rest follows by itself."), "orange"],
			"Reversal Failed": [__("A document could not be taken back. Look at the reason, then continue."), "red"],
		}[doc.status];
		if (said) frm.set_intro(said[0], said[1]);
	};

	const follow = (frm) => {
		clearTimeout(frm.settlement_timer);
		if (!MOVING.includes(frm.doc.status)) return;
		const name = frm.docname;
		frm.settlement_timer = setTimeout(() => {
			if (cur_frm === frm && frm.docname === name && !frm.is_dirty()) frm.reload_doc();
		}, 4000);
	};

	frappe.ui.form.on(DOCTYPE, {
		setup(frm) {
			// the field says its status in the words of the page, not in those another page has for the same English word
			frappe.meta.get_docfield(DOCTYPE, "status").formatter = (value) => __(value, null, DOCTYPE);
			const of_company = (more) => () => ({ filters: { company: frm.doc.company, is_group: 0, ...more } });
			frm.set_query("policy", () => ({ filters: { company: frm.doc.company, docstatus: 1 } }));
			for (const name of ["sources", "basis"]) {
				frm.set_query("expense_account", name, of_company({ root_type: "Expense" }));
				frm.set_query("cost_center", name, of_company());
			}
			// Frappe puts the time zone behind it first and looks for a translation of both after that
			const closing = frm.get_docfield("closing_on");
			closing.description = __(closing.description);
			frm.ignore_doctypes_on_cancel_all = ["Stock Reconciliation", "Journal Entry"];
			read_weights_as_written(frm.get_field("basis"));
		},
		refresh(frm) {
			show_columns(frm);
			frm.set_intro("");
			if (frm.is_new()) return;
			say_where_it_is(frm);
			follow(frm);
			const { docstatus, status } = frm.doc;
			const [rights] = frm.perm;
			if (docstatus === 0 && rights.write) {
				frm.add_custom_button(__("Get Costs"), () => run(frm, "get_sources"));
				if ((frm.doc.sources || []).some((row) => ["Weight of Each Receipt", "Amount of Each Receipt"].includes(row.basis))) {
					add_file_buttons(frm);
				}
				if (status === "Ready") {
					frm.add_custom_button(__("Send for Review"), () => run(frm, "send_for_review")).addClass("btn-primary");
				}
			}
			if ((frm.doc.receipts || []).length) {
				frm.add_custom_button(__("Goods Sold"), () => show_goods_sold(frm));
			}
			if (docstatus !== 1) return;
			frm.page.clear_secondary_action(); // Reverse asks for a reason and takes back ERPNext's documents first
			frm.add_custom_button(__("Compare With the Books"), () => show_books(frm));
			const reversing = ["Reversing", "Reversal Failed"].includes(status);
			if (STOPPED.includes(status) && (reversing ? rights.cancel : rights.submit)) {
				frm.add_custom_button(__("Continue"), () => run(frm, "resume")).addClass("btn-primary");
			}
			if (status === "Needs Review" && rights.submit) {
				frm.add_custom_button(__("Confirm Review"), () => run(frm, "confirm_review"));
			}
			if (status === "Completed" && rights.submit && frm.doc.sources.some((row) => flt(row.period_cost))) {
				frm.add_custom_button(__("Release Cost of the Period"), () => release(frm));
			}
			if (POSTED.includes(status) && rights.cancel) {
				frm.add_custom_button(__("Reverse"), () => ask_reason(
					__("Reverse the Settlement"), __("Reverse"),
					__("The documents of ERPNext are cancelled, the last one first, and the cost is free again."),
					(reason) => run(frm, "reverse", { reason }),
				));
			}
		},
	});
})();
