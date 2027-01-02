(() => {
	const text = (value) => frappe.utils.escape_html(String(value ?? ""));
	const leaf = (frm) => ({ company: frm.doc.company, is_group: 0, disabled: 0 });
	// Frappe initializes a mandatory child table with one blank row on a new form.
	const entered = (r) => r.cost_row || r.stock_entry || r.expense_account || r.cost_center || r.amount || r.note;
	const fetch = async (frm) => {
		const { company, from_date, to_date } = frm.doc;
		if (!company || !from_date || !to_date) frappe.throw(__("Company, From Date and To Date are required"));
		const { message } = await frappe.call({
			method: "controlling.controlling.doctype.loading_evidence.loading_evidence.unproven_rows",
			args: { company, from_date, to_date }, freeze: true,
		});
		return message;
	};

	function split(frm, cost, candidates) {
		const siblings = frm.doc.rows.filter((r) => r.cost_row === cost.cost_row);
		const existing = siblings.filter((r) => r.expense_account || r.cost_center);
		const original = flt(cost.original_amount);
		const proven = flt(cost.previously_proven);
		const decimals = cost.digits ?? cint(frappe.boot.sysdefaults.currency_precision || 2);
		const sum = (rows) => flt(rows.reduce((n, r) => n + flt(r.amount), 0), decimals);
		const parts = existing.length ? existing : (cost.suggested_parts?.length ? cost.suggested_parts : candidates);
		const data = parts.map((r) => ({
			expense_account: r.expense_account, cost_center: r.cost_center, amount: r.amount,
			note: r.note, exception_reason: r.exception_reason,
		}));
		const update = () => {
			const total = sum(d.fields_dict.parts.df.data);
			const left = flt(original - proven - total, decimals);
			const summary = [[__("Original"), original], [__("Previously Proven"), proven],
				[__("Distributed"), total], [__("Remaining"), left]];
			d.fields_dict.summary.$wrapper.html(`<p><b>${text(cost.stock_entry)} · ${text(cost.loading_account)}</b></p>
				<p class="text-muted">${text(cost.issue || cost.note)}</p><p class="${left < 0 ? "text-danger" : ""}">
				${summary.map(([k, v]) => `${k} <b dir="ltr">${format_number(v, null, decimals)}</b>`).join(" · ")}</p>`);
		};
		const d = new frappe.ui.Dialog({
			title: __("Split Additional Cost"), size: "extra-large",
			fields: [
				{ fieldtype: "HTML", fieldname: "summary" },
				{ fieldtype: "Table", fieldname: "parts", label: __("Expense Sources"), data,
					in_place_edit: true, fields: [
						{ fieldtype: "Link", options: "Account", fieldname: "expense_account", label: __("Source Expense Account"),
							reqd: 1, in_list_view: 1, columns: 3, get_query: () => ({ filters: { ...leaf(frm), root_type: "Expense" } }) },
						{ fieldtype: "Link", options: "Cost Center", fieldname: "cost_center", label: __("Source Cost Center"),
							reqd: 1, in_list_view: 1, columns: 3, get_query: () => ({ filters: leaf(frm) }) },
						{ fieldtype: "Currency", fieldname: "amount", label: __("Amount"), reqd: 1, in_list_view: 1, columns: 2, onchange: update },
						{ fieldtype: "Data", fieldname: "note", label: __("Evidence"), in_list_view: 1, columns: 2 },
					] },
				{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason for Different Sources or Amounts"),
					default: existing.find((r) => r.exception_reason)?.exception_reason },
			],
			primary_action_label: __("Apply Split"),
			primary_action({ parts, reason }) {
				if (!parts?.length || parts.some((r) => !r.expense_account || !r.cost_center || !(flt(r.amount) > 0))) {
					frappe.throw(__("Give an expense, a center and a positive amount for each part"));
				}
				if (new Set(parts.map((r) => JSON.stringify([r.expense_account, r.cost_center]))).size !== parts.length) {
					frappe.throw(__("A source occurs twice"));
				}
				if (flt(sum(parts) + proven - original, decimals) > 0) frappe.throw(__("More than the cost itself"));
				frm.doc.rows = frm.doc.rows.filter((r) => entered(r) && r.cost_row !== cost.cost_row);
				for (const r of parts) {
					frm.add_child("rows", {
						stock_entry: cost.stock_entry, cost_row: cost.cost_row, loading_account: cost.loading_account,
						item_code: cost.item_code, batch_no: cost.batch_no, source_rule: cost.source_rule,
						original_amount: original, previously_proven: proven, expense_account: r.expense_account,
						cost_center: r.cost_center, amount: r.amount, note: r.note || cost.note, exception_reason: reason,
					});
				}
				frm.doc.rows.forEach((row, i) => { row.idx = i + 1; });
				frm.refresh_field("rows");
				frm.dirty();
				d.hide();
			},
		});
		d.show();
		d.fields_dict.parts.$wrapper.on("change click", () => setTimeout(update, 50));
		update();
	}

	frappe.ui.form.on("Loading Evidence", {
		setup(frm) {
			frm.set_query("expense_account", "rows", () => ({ filters: { ...leaf(frm), root_type: "Expense" } }));
			frm.set_query("cost_center", "rows", () => ({ filters: leaf(frm) }));
			frm.set_query("stock_entry", "rows", () => ({ filters: { company: frm.doc.company, docstatus: 1 } }));
		},
		refresh(frm) {
			if (frm.doc.docstatus || !(frm.perm[0].write || frm.perm[0].create)) return;
			frm.add_custom_button(__("Get Costs Without Proof"), async () => {
				const result = await fetch(frm);
				const have = new Set((frm.doc.rows || []).map((r) => r.cost_row));
				const pending = result.filter((r) => !have.has(r.cost_row));
				const added = pending.filter((r) => !r.issue);
				if (added.length) frm.doc.rows = (frm.doc.rows || []).filter(entered);
				added.forEach((r) => frm.add_child("rows", r));
				frm.refresh_field("rows");
				if (added.length) frm.dirty();
				frappe.msgprint(__("{0} rows added. Use Split to review {1} unresolved costs.", [added.length, pending.length - added.length]));
			});
			frm.add_custom_button(__("Split"), async () => {
				const selected = frm.fields_dict.rows.grid.get_selected_children();
				if (selected.length > 1) frappe.throw(__("Select one additional cost"));
				const result = await fetch(frm);
				const costs = new Map();
				for (const row of result) {
					if (!costs.has(row.cost_row)) costs.set(row.cost_row, []);
					costs.get(row.cost_row).push(row);
				}
				const open = (key) => {
					const rows = costs.get(key);
					if (!rows) frappe.throw(__("This cost has no balance left for evidence"));
					split(frm, rows[0], rows);
				};
				if (selected.length) return open(selected[0].cost_row);
				if (!costs.size) return frappe.msgprint(__("This cost has no balance left for evidence"));
				const choices = [...costs.values()].sort((a, b) => Number(!!b[0].issue) - Number(!!a[0].issue));
				const options = choices.map(([r], i) => ({ value: String(i), label:
					text(`${r.stock_entry} · #${r.cost_idx} · ${r.loading_account} · ${flt(r.original_amount - r.previously_proven, r.digits)} · ${r.issue || ""}`) }));
				if (choices.length > 1) options.unshift({ value: "", label: "" });
				frappe.prompt([{ fieldtype: "Select", fieldname: "cost", label: __("Additional Cost"), options, default: options[0].value, reqd: 1 }],
					({ cost }) => open(choices[Number(cost)][0].cost_row), __("Select one additional cost"), __("Split"));
			});
		},
	});
})();
