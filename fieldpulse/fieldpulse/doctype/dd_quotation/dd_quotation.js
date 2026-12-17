if (frappe.boot.dd_native_handover_active) {
const standardPricing = 'Live - USD project pricing';
const editable = frm => frm.is_new() || frm.doc.status === 'Draft';

async function applyPricing(frm) {
  if (!editable(frm) || frm.doc.pricing_mode !== standardPricing) return;
  const converting = frm.doc.currency && frm.doc.currency !== 'USD';
  await frm.set_value({ currency: 'USD', tax_inclusive: 0,
    ...(converting ? { discount_value: 0, student_discount: 0, discount_type: 'Fixed amount' } : {}) });
  updateDiscountPreview(frm);
}

async function choosePrice(frm, cdt, cdn) {
  if (!editable(frm) || frm.doc.pricing_mode !== standardPricing) return;
  const row = locals[cdt][cdn];
  const project = row.field_request;
  if (!project) {
    frappe.msgprint(__('Select a project first.'));
    return;
  }
  const prices = await frappe.xcall('fieldpulse.payments.quotation_services', { project });
  if (!editable(frm) || row.field_request !== project || !frm.doc.items.includes(row)) return;
  const labels = prices.map(([code, description, rate]) => `${code} | USD ${rate} | ${description}`);
  const custom = __('Custom price');
  const selection = prices.findIndex(([code]) => code === row.service_code);
  const dialog = new frappe.ui.Dialog({
    title: __('Choose project price'),
    fields: [
      {fieldname: 'service', label: __('Service'), fieldtype: 'Select',
        options: ['', ...labels, custom].join('\n'), reqd: 1,
        default: selection >= 0 ? labels[selection] : row.service_code === 'CUSTOM' ? custom : ''},
      {fieldname: 'manual_rate', label: __('Custom price (USD)'), fieldtype: 'Currency',
        precision: 2, default: row.manual_rate,
        depends_on: doc => doc.service === custom},
    ],
    primary_action_label: __('Apply price'),
    async primary_action(values) {
      if (!editable(frm) || row.field_request !== project || !frm.doc.items.includes(row)) {
        dialog.hide();
        return;
      }
      const manual = values.service === custom;
      const [code, description, rate] = manual
        ? ['CUSTOM', custom, Number(values.manual_rate)]
        : prices[labels.indexOf(values.service)];
      if (!Number.isFinite(rate) || rate < 0.01 || rate > 1e9) {
        frappe.msgprint(__('Enter a positive custom price in USD.'));
        return;
      }
      await frappe.model.set_value(cdt, cdn, {
        service_code: code, service_description: description, manual_rate: manual ? rate : 0,
        quantity: 1, rate, amount: rate,
      });
      updateDiscountPreview(frm);
      dialog.hide();
    },
  });
  dialog.show();
}

function updateDiscountPreview(frm) {
  const draft = frm.doc.pricing_mode === standardPricing && (frm.doc.status === "Draft" || frm.is_new());
  if (!draft) return;
  const subtotal = (frm.doc.items || []).reduce(
    (sum, row) => sum + (row.field_request && row.service_code ? Math.round(Number(row.rate || 0) * 100) : 0), 0) / 100;
  const round = value => Math.round((value + Number.EPSILON) * 100) / 100;
  const enteredDiscount = Number(frm.doc.discount_value || 0);
  const ordinaryDiscount = frm.doc.discount_type === 'Percentage'
    ? round(subtotal * enteredDiscount / 100) : round(enteredDiscount);
  const studentDiscount = frm.doc.is_student ? round(Number(frm.doc.student_discount || 0)) : 0;
  const discount = round(ordinaryDiscount + studentDiscount);
  const vatRate = round(Number(frm.doc.vat_rate ?? 16));
  const net = round(subtotal - discount);
  const complete = (frm.doc.items || []).length > 0
    && frm.doc.items.every(row => row.field_request && row.service_code && Number(row.rate) > 0);
  const valid = complete && Number.isFinite(net) && ordinaryDiscount >= 0
    && studentDiscount >= 0 && net > 0 && vatRate >= 0 && vatRate <= 100;
  const vat = valid ? round(net * vatRate / 100) : null;
  const total = valid ? round(net + vat) : null;
  const deposit = total >= 0.02 ? round(total / 2) : null;
  Object.assign(frm.doc, { subtotal, discount_amount: discount, taxable_amount: valid ? net : null,
    vat_amount: vat, total, deposit_amount: deposit, balance_amount: deposit === null ? null : round(total - deposit),
    discount_percentage: subtotal > 0 ? round(discount / subtotal * 100) : 0 });
  for (const field of ['subtotal', 'discount_amount', 'taxable_amount', 'vat_amount', 'total',
    'deposit_amount', 'balance_amount', 'discount_percentage']) frm.refresh_field(field);
}

frappe.ui.form.on("DD Quotation", {
  setup(frm) {
    frm.set_query('field_request', 'items', (_doc, _cdt, cdn) => {
      const used = (frm.doc.items || []).filter(row => row.name !== cdn && row.field_request).map(row => row.field_request);
      return { filters: { diaspora_request: frm.doc.request || '', ...(used.length ? { name: ['not in', used] } : {}) } };
    });
  },
  async refresh(frm) {
    frm.set_df_property("terms", "hidden", 1);
    frm.set_df_property("currency", "read_only", 1);
    frm.set_df_property('pricing_mode', 'read_only', !frm.is_new() && frm.doc.status !== 'Draft');
    if (frm.is_new()) {
      if (frm.doc.pricing_mode !== standardPricing) await frm.set_value('pricing_mode', standardPricing);
      await applyPricing(frm);
    }
    if (frm.doc.status === 'Draft' && !frm.is_new() && frm.doc.currency === 'KES') {
      frm.set_intro(__('Select current USD pricing before saving or issuing this draft.'), 'orange');
    }
    if (editable(frm) && frm.doc.currency === 'USD' && frm.doc.pricing_mode !== standardPricing) {
      await frm.set_value('pricing_mode', standardPricing);
    }
    for (const field of ['is_student', 'student_discount', 'discount_value']) {
      frm.set_df_property(field, 'read_only', !editable(frm));
    }
    frm.trigger("discount_type");
  },
  pricing_mode(frm) { return applyPricing(frm); },
  validate(frm) {
    const seen = new Set();
    for (const row of frm.doc.items || []) {
      if (row.field_request && seen.has(row.field_request)) frappe.throw('Each project can appear only once. Remove the duplicate row.');
      if (!row.field_request) continue;
      seen.add(row.field_request);
    }
    if (editable(frm) && frm.doc.items?.some(row => row.field_request && !row.service_code)) {
      frappe.throw(__('Open each project row and choose a service or a custom price.'));
    }
  },
  discount_type(frm) { updateDiscountPreview(frm); },
  discount_value(frm) { updateDiscountPreview(frm); },
  async is_student(frm) {
    if (!frm.doc.is_student) await frm.set_value('student_discount', 0);
    updateDiscountPreview(frm);
  },
  student_discount(frm) { updateDiscountPreview(frm); },
  vat_rate(frm) { updateDiscountPreview(frm); }

});
function updateDeadlinePreview(frm) {
  const rows = frm.doc.items || [];
  const dates = rows.map(row => row.agreed_work_deadline).filter(Boolean).sort();
  frm.set_value("agreed_completion_date", dates.length && dates.length === rows.length ? dates[dates.length - 1] : null);
}
frappe.ui.form.on("DD Quotation Item", {
  choose_price: choosePrice,
  async field_request(frm, cdt, cdn) {
    const row = locals[cdt][cdn];
    const selected = row.field_request;
    await frappe.model.set_value(cdt, cdn, {
      service_code: '', service_description: '', manual_rate: 0, rate: 0, amount: 0,
    });
    updateDiscountPreview(frm);
    if (selected && (frm.doc.items || []).some(other => other.name !== cdn && other.field_request === selected)) {
      await frappe.model.set_value(cdt, cdn, { field_request: null, agreed_work_deadline: null });
      updateDiscountPreview(frm);
      updateDeadlinePreview(frm);
      frappe.msgprint('This project is already in the quotation. Select a different project.');
      return;
    }
    const response = selected ? await frappe.db.get_value("Field Request", selected, "deadline") : null;
    if (row.field_request !== selected || !frm.doc.items.includes(row)) return;
    await frappe.model.set_value(cdt, cdn, "agreed_work_deadline", response?.message?.deadline || null);
    updateDeadlinePreview(frm);
    updateDiscountPreview(frm);
  },
  agreed_work_deadline(frm) { updateDeadlinePreview(frm); },
  items_remove(frm) { updateDiscountPreview(frm); updateDeadlinePreview(frm); }
});
// DD Quotation Withdrawal
frappe.ui.form.on("DD Quotation", { refresh(frm) { if (!frm.is_new() && frm.doc.status === "Issued" && frm.perm.some(p => p.write)) { frm.add_custom_button("Withdraw quotation", () => frappe.confirm("Withdraw this unaccepted quotation? You can then prepare its replacement.", async () => { const proof = await frappe.xcall("dd_payments", {action:"csrf"}); await frappe.xcall("dd_payments", {action:"withdraw_quote", quote:frm.doc.name, portal_csrf_token:proof.mutation_token}); await frm.reload_doc(); })); } } });

}
