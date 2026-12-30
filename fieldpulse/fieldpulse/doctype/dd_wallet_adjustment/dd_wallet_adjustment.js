frappe.ui.form.on("DD Wallet Adjustment", {
  refresh(frm) {
    if (frm.doc.status !== "Pending" || frm.doc.owner === frappe.session.user ||
      !["Finance", "System Manager"].some(role => frappe.user.has_role(role))) return;
    for (const [decision, label] of [["Approved", __("Approve correction")], ["Rejected", __("Reject correction")]]) {
      frm.add_custom_button(label, () => frappe.prompt(
        [{fieldname: "reason", label: __("Review reason"), fieldtype: "Small Text", reqd: 1}],
        async values => {
          await frappe.call({method: "fieldpulse.wallet.admin.review_adjustment",
            args: {adjustment: frm.doc.name, reason: values.reason, decision}, freeze: true});
          await frm.reload_doc();
        }, label, label
      ));
    }
  }
});
