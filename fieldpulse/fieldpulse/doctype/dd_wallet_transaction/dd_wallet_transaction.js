frappe.ui.form.on("DD Wallet Transaction", {
  refresh(frm) {
    if (!["Finance", "System Manager"].some(role => frappe.user.has_role(role))) return;
    frm.add_custom_button(__("Request correction"), () => frappe.prompt([
      {fieldname: "amount", label: __("Signed correction amount (KES)"), fieldtype: "Data", reqd: 1},
      {fieldname: "reason", label: __("Supporting reason"), fieldtype: "Small Text", reqd: 1}
    ], async values => {
      const {message} = await frappe.call({method: "fieldpulse.wallet.admin.request_adjustment",
        args: {...values, transaction: frm.doc.name}, freeze: true});
      frappe.set_route("Form", "DD Wallet Adjustment", message.adjustment);
    }, __("Request wallet correction"), __("Request review")));
  }
});
